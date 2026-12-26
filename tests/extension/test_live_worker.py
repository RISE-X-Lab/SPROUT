"""One funded Worker with a loopback provider and a scripted agent commands."""

import asyncio
import json
import subprocess
import sys
from contextlib import contextmanager
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from sprout_ext.coord.client import RootOptions, submit
from sprout_ext.coord.ledger import Ledger
from sprout_ext.host.inputs import pack_task
from sprout_ext.rl.history import initialize_history
from sprout_ext.rl.sampling import Request, Sampling, initialize_sampling, request_result
from sprout_ext.rl.search import Searches, initialize_searches
from tests.extension.test_submission import SOURCE, WRITER
from tests.extension.test_submission import worker_host as worker_host
from tests.extension.test_submission import worker_study as worker_study


@contextmanager
def provider():
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            assert self.path == "/v1/chat/completions"
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append(body)
            choice = {"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}
            if body.get("logprobs"):
                choice["logprobs"] = {"content": [{"token": "ok", "logprob": -0.125, "bytes": [111, 107]}]}
            if body.get("return_token_ids"):
                choice.update(prompt_token_ids=[10], response_token_ids=[42])
            response = dict(
                id=uuid4().hex,
                model=body["model"],
                choices=[choice],
                metadata={"weight_version": "default"},
                usage={"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3},
            )
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(response).encode())

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, args=(0.02,))
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", seen
        finally:
            server.shutdown()
            thread.join()


@pytest.mark.parametrize("url", ["http://localhost:8000", "http://[::1]/v1", "http://127.0.0.1"])
def test_loopback(url):
    from sprout_ext.rl.meter import upstream_url

    assert upstream_url(url, None).endswith("/v1/chat/completions")


@pytest.mark.parametrize(
    "url",
    [
        "http://example.invalid",
        "http://localhost.example.invalid",
        "http://127.0.0.1@example.invalid",
        "http://[::1]evil",
        "http://0.0.0.0",
        "https://example.invalid",
    ],
)
def test_reject_upstream(url):
    from sprout_ext.rl.meter import upstream_url

    with pytest.raises(ValueError):
        upstream_url(url, None)
    if url.startswith("http:"):
        with pytest.raises(ValueError):
            upstream_url(url, "key")


def setup_run(s, store, url, agent, flags, *, rate=Decimal(0), **options):
    from sprout_ext.host.runtime import Live

    bundle = pack_task(
        SOURCE,
        model="openai/example-model",
        agent=agent,
        platform="linux/amd64",
        resolve=lambda *_: "docker.io/library/python@sha256:" + "a" * 64,
    )
    write = s.service.login(s.keys[WRITER])[1]
    initialize_history(store)
    book = Ledger(store, "tree")
    book.open("study", Decimal(1), dict(input=rate, output=rate))
    initialize_searches(store)
    initialize_sampling(store)
    searches = Searches(s.service, "study")
    task = submit(s.service, write, "study", "root", bundle, options=RootOptions(search="tree"))
    searches.create(write, "tree", (task.task_id,))
    searches.bind(write, "tree", task.task_id, None)
    scope = Request("study", "tree", "observer", "batch")
    with store.transaction() as db:
        request_result(db, scope, task.task_id, **options)
    live = Live(scope, s.reader, url, {"input": 128, "output": 16}, token_evidence=flags)
    worker = s.connect(live=live)
    feed = Sampling(s.service, scope, scoped=True)
    return SimpleNamespace(**locals())


def agent_fixture(monkeypatch, agent, fields, events, block=None, *, followup=False):
    from harbor.agents.installed.mini_swe_agent import MiniSweAgent
    from harbor.agents.installed.openhands_sdk import OpenHandsSDK

    from sprout.harbor import PodmanEnvironment, SproutMiniSweAgent
    from tests.extension.test_submission import _scripted_trial

    _scripted_trial(monkeypatch)
    stop = PodmanEnvironment.stop

    async def stopped(self, delete):
        await stop(self, delete)
        if delete:
            events.append("container removed")

    async def skip_install(self, environment):
        pass

    async def ask(self, instruction, environment, context):
        assert self.model_name == "openai/example-model"
        env = environment._merge_env(None)
        key, base = (
            ("LLM_API_KEY", "LLM_BASE_URL") if agent == "openhands" else ("OPENAI_API_KEY", "OPENAI_BASE_URL")
        )
        url = env[base].replace("host.containers.internal", "127.0.0.1")
        events.append("trial")
        async with httpx.AsyncClient(trust_env=False) as client:
            response = await client.post(
                url + "/chat/completions",
                headers={"Authorization": "Bearer " + env[key]},
                json={
                    "model": "example-model",
                    "messages": [{"role": "user", "content": instruction}],
                    **fields,
                },
            )
            response.raise_for_status()
            if followup:
                assistant = response.json()["choices"][0]["message"]
                messages = [
                    {"role": "user", "content": instruction},
                    assistant,
                    {"role": "tool", "tool_call_id": "first", "content": "ok"},
                ]
                reply = await client.post(
                    url + "/chat/completions",
                    headers={"Authorization": "Bearer " + env[key]},
                    json={"model": "example-model", "messages": messages, **fields},
                )
                reply.raise_for_status()
            events.append("forward")
            if block:
                block.set()
                try:
                    await asyncio.Future()
                finally:
                    events.append("stopped")

    monkeypatch.setattr(SproutMiniSweAgent, "install", skip_install)
    monkeypatch.setattr(MiniSweAgent, "run", ask)
    monkeypatch.setattr(OpenHandsSDK, "run", ask)
    monkeypatch.setattr(PodmanEnvironment, "stop", stopped)


@pytest.mark.parametrize(
    "agent,flags,fields",
    [
        ("mini-swe-agent", True, {}),
        ("openhands", True, {}),
        ("openhands", False, {}),
        ("openhands", True, {"no_stop_trim": False, "skip_special_tokens": True}),
        ("openhands", True, {"logprobs": False}),
        ("mini-swe-agent", True, {"logprobs": False, "return_token_ids": False}),
    ],
)
def test_delivery(worker_study, store, monkeypatch, agent, flags, fields):
    events = []
    agent_fixture(monkeypatch, agent, fields, events)
    with provider() as (url, seen):
        r = setup_run(worker_study, store, url, agent, flags)
        answer = asyncio.run(r.worker.run_once())
    assert answer.error is None and events == ["trial", "forward", "container removed"]
    (body,) = seen
    defaults = dict(logprobs=True, return_token_ids=True)
    actual = {key: body[key] for key in (*defaults, "no_stop_trim", "skip_special_tokens") if key in body}
    assert actual == (defaults if flags else {}) | fields
    (item,) = r.feed.poll(r.s.reader)
    sample = json.loads(item["payload"])
    assert sample["calls"][0]["units"] == dict(input=2, output=1)
    response = sample["trajectory"][0]["response"]
    assert response["metadata"]["weight_version"] == "default"
    if flags and not fields:
        choice = response["choices"][0]
        assert choice["prompt_token_ids"] == [10] and choice["response_token_ids"] == [42]
        assert choice["logprobs"]["content"][0]["logprob"] == -0.125
        print(f"agent={agent} forwards=1 samples=1 token=42 logprob=-0.125")
    from sprout_ext.host.runtime import cancel

    assert not cancel(r.s.service, r.write, "study", r.task.task_id)
    assert not list((r.worker._root / "pins").iterdir())
    assert r.feed.ack(r.s.reader, item["delivery"])
    assert not r.feed.poll(r.s.reader)


def test_cancel(worker_study, store, monkeypatch):
    from sprout_ext.host.runtime import cancel

    async def exercise():
        started = asyncio.Event()
        events = []
        agent_fixture(monkeypatch, "openhands", {}, events, started)
        with provider() as (url, seen):
            r = setup_run(worker_study, store, url, "openhands", True)
            task = asyncio.create_task(r.worker.run_once())
            await asyncio.wait_for(started.wait(), 20)
            for _ in range(2):
                assert cancel(r.s.service, r.write, "study", r.task.task_id)
            assert await asyncio.wait_for(task, 5) is None
            assert events == ["trial", "forward", "stopped", "container removed"] and len(seen) == 1
            assert r.s.states() == ["cancelled"] and not r.feed.poll(r.s.reader)
            assert r.book.balance().pending == 0
            print("cancel=twice trial=stopped container=removed forwards=1 samples=0")

    asyncio.run(exercise())


def test_cli():
    assert "worker" in subprocess.check_output([sys.executable, "-m", "sprout_ext", "--help"], text=True)


def test_fork(worker_study, store, monkeypatch):
    from dataclasses import replace

    from sprout_ext.host.parents import Local, Parents, install
    from sprout_ext.host.worker import NotReady
    from sprout_ext.rl.policy import Policy, register_load
    from sprout_ext.rl.search import Fork

    s = worker_study
    events = []
    agent_fixture(monkeypatch, "openhands", {}, events)
    with provider() as (url, seen):
        r = setup_run(s, store, url, "openhands", True)
        install(store)
        volume = s.host.pool.store.path
        marker, filesystem, snapshot = map(str, (uuid4(), uuid4(), uuid4()))
        (volume / ".sprout-store-id").write_text(marker)
        local = Local(r.worker._root, volume, lambda _: filesystem, lambda _: (snapshot, True))
        parents = Parents(s.service, r.worker.session.principal, marker, filesystem)
        baseline = asyncio.run(r.worker.run_once())
        assert not baseline.error
        register_load(store, "study", "example-model", "default", "a" * 64, "seq", 0)
        pid = asyncio.run(parents.record(r.worker._token, baseline.task_id, 1, local))
        branch = parents.queue(r.write, pid)
        child = submit(s.service, r.write, "study", "child", r.bundle, options=RootOptions(search="tree"))
        r.searches.bind(r.write, "tree", child.task_id, Fork(baseline.attempt, 1))
        with store.transaction() as db:
            request_result(db, r.scope, child.task_id, policy=Policy())
        with pytest.raises(NotReady, match="parent binding"):
            asyncio.run(r.worker.run_once())
        assert s.states() == ["finished", "queued"] and len(seen) == 1
        worker = s.connect(
            live=replace(r.live, parents=parents, local=local, branches={child.task_id: branch})
        )
        resumed = asyncio.run(worker.run_once())
        assert not resumed.error
        (item,) = r.feed.poll(s.reader, result_id=resumed.attempt)
        sample = json.loads(item["payload"])
        assert len(seen) == 2
        assert [e["from_parent"] for e in sample["trajectory"]] == [True, False]
        assert [e["step"] for e in sample["trajectory"]] == [1, 2]
        assert sample["edges"][0]["parent"]["attempt"] == baseline.attempt
        assert [t["run"] for t in sample["policy"]["generated"]] == [
            e["run_id"] for e in sample["trajectory"]
        ]
        assert [t["policy_step"] for t in sample["policy"]["generated"]] == [0, 0]
        print("fork=1 inherited=1 child=1 forwards=2")


def test_queued_cancel(worker_study, store):
    from sprout_ext.host.runtime import cancel

    with provider() as (url, seen):
        r = setup_run(worker_study, store, url, "openhands", False)
        assert cancel(r.s.service, r.write, "study", r.task.task_id)
        assert asyncio.run(r.worker.run_once()) is None
        assert r.book.balance().calls == {} and not seen


def test_cli_once(worker_study, store, monkeypatch):
    from types import ModuleType

    from sprout_ext.__main__ import main

    agent_fixture(monkeypatch, "openhands", {}, [])
    with provider() as (url, seen):
        configured = setup_run(worker_study, store, url, "openhands", True)
        module = ModuleType("operator_config")
        module.make_worker = lambda: configured.worker
        monkeypatch.setitem(sys.modules, module.__name__, module)
        monkeypatch.setattr(sys, "argv", ["sprout_ext", "operator_config:make_worker", "--once"])
        main()
        assert len(seen) == len(configured.feed.poll(configured.s.reader)) == 1
        print("once=1 samples=1")


def test_parallel_slots_share_session(worker_study, monkeypatch):
    import sprout

    s = worker_study
    tasks = [s.submit(str(i)) for i in range(3)]
    worker = s.connect(slots=2)
    both = asyncio.Barrier(3)
    release = asyncio.Event()

    async def run(path, **kwargs):
        await both.wait()
        await release.wait()
        return sprout.TrialRun(kwargs["trial_name"], path, "root", {"reward": 1})

    monkeypatch.setattr(sprout, "run", run)

    async def check():
        running = [asyncio.create_task(worker.run_once(t.task_id)) for t in tasks[:2]]
        try:
            await asyncio.wait_for(both.wait(), timeout=10)
            assert await worker.run_once(tasks[2].task_id) is None
            assert s.states().count("leased") == 2
        finally:
            release.set()
        assert all(r and not r.error for r in await asyncio.gather(*running))

    asyncio.run(check())
    assert s.states().count("finished") == 2
    assert s.states().count("queued") == 1


@pytest.mark.parametrize("path", ["sweep", "reclaim", "settled", "late", "held"])
def test_cancel_disconnected(worker_study, store, path):
    from sprout_ext.coord.leases import hold_expired
    from sprout_ext.coord.ledger import Receipt
    from sprout_ext.host.runtime import cancel

    s = worker_study
    with provider() as (url, seen):
        r = setup_run(s, store, url, "openhands", True, rate=Decimal(".001"))
        api = r.searches.recovery("tree", lambda *_: True, lambda _: r.live.ceiling)
        task = r.task.task_id
        lease = api.claim(r.worker._token, "study", task, "first").lease
        charged = path in ("settled", "late")
        receipt = Receipt("usage", units={"input": 2, "output": 1})
        if charged:
            assert api.reserve(r.worker._token, lease, "sent", r.live.ceiling)
            if path == "settled":
                r.book.settle(lease.attempt, "sent", receipt)
        if path != "held":
            assert cancel(s.service, r.write, "study", task)
            with store.transaction() as db:
                assert not hold_expired(db, "study", task)
            assert s.states() == ["cancelling"]
        with store.transaction() as db:
            db.execute("UPDATE task_leases SET expires_at=0 WHERE attempt=%s", (lease.attempt,))
            if path != "reclaim":
                assert hold_expired(db, "study", task)
        if path == "held":
            assert s.states() == ["held"]
            assert cancel(s.service, r.write, "study", task)
        if path == "sweep":
            assert s.states() == ["cancelled"] and r.book.balance().pending == 0
        replacement = s.connect(live=r.live)
        assert api.reclaim(replacement._token, "study", task, "next") is None
        assert s.states() == ["cancelled"]
        assert cancel(s.service, r.write, "study", task)
        # A client may still reconcile after the sweep has released the unused hold.
        assert r.book.reconcile_unused(lease.attempt) is (not charged)
        assert cancel(s.service, r.write, "study", task)
        if path == "late":
            assert r.book.balance().pending > 0
            r.book.settle(lease.attempt, "sent", receipt)
        balance = r.book.balance()
        print(path, s.states()[0], "confirmed", balance.confirmed, "pending", balance.pending)
        assert not seen and not r.feed.poll(s.reader)
        assert balance.calls == {lease.attempt: int(charged)}
        assert balance.pending == 0 and balance.confirmed == (Decimal(".003") if charged else 0)
        assert balance.available == 1 - balance.confirmed
        with store.transaction() as db:
            assert not hold_expired(db, "study", task)
            assert db.execute("SELECT cause FROM task_leases WHERE task_id=%s", (task,)).fetchall() == [
                ("cancelled",)
            ]


@pytest.mark.parametrize("agent", ["mini-swe-agent", "openhands"])
@pytest.mark.parametrize("explicit", [False, True])
def test_stop_token_round_trip(worker_study, store, monkeypatch, agent, explicit):
    from functools import partial

    from sprout_ext.host import runtime
    from sprout_ext.rl.policy import Policy
    from tests.support.http import chat_completion

    seen = []
    marker = "<|im_end|>"
    fields = dict(no_stop_trim=True, skip_special_tokens=False) if explicit else {}

    def engine(request):
        body = json.loads(request.content)
        seen.append(body)
        keep = body.get("no_stop_trim") and not body.get("skip_special_tokens", True)
        first = len(seen) == 1
        # The final answer intentionally ends in the same text, encoded as ordinary tokens.
        pieces = ["Working."] if first else ["Done.", "<|im", "_end|>"]
        content = "".join(pieces) + (marker if keep else "")
        out = chat_completion("echo ok", content=content, reasoning="", ids=("first",))
        out.update(id=str(len(seen)), model=body["model"])
        choice = out["choices"][0]
        if not first:
            choice["message"].pop("tool_calls")
            choice.update(finish_reason="stop", matched_stop=248046)
        choice.update(
            prompt_token_ids=[1],
            response_token_ids=[*range(10, 10 + len(pieces)), 248046],
            logprobs={
                "content": [dict(token=t, bytes=list(t.encode()), logprob=-0.125) for t in [*pieces, marker]]
            },
        )
        return httpx.Response(200, json=out)

    agent_fixture(monkeypatch, agent, fields, [], followup=True)
    monkeypatch.setattr(runtime, "Meter", partial(runtime.Meter, transport=httpx.MockTransport(engine)))
    with provider() as (url, _):
        r = setup_run(worker_study, store, url, agent, True, policy=Policy())
        assert asyncio.run(r.worker.run_once()).error is None
    expected = "Working." + (marker if explicit else "")
    assert seen[1]["messages"][1]["content"] == expected
    assert not r.feed.issues(r.s.reader)
    (item,) = r.feed.poll(r.s.reader)
    sample = json.loads(item["payload"])
    first, second = sample["trajectory"]
    assert first["response"]["choices"][0]["message"]["content"] == expected
    assert second["request"]["messages"][1]["content"] == expected
    final = second["response"]["choices"][0]
    assert final["message"]["content"] == "Done." + marker * (2 if explicit else 1)
    assert final["logprobs"]["content"][-1]["bytes"] == list(marker.encode())
    tokens = sample["policy"]["generated"]
    assert [t["token_id"] for t in tokens] == [10, 248046, 10, 11, 12, 248046]
    assert all(t["logprob"] == -0.125 for t in tokens)
