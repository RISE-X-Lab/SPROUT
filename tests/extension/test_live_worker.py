"""One funded Worker with a loopback provider and a sandbox-free agent fixture."""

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

from sprout._run.events import RUN_FINISHED
from sprout._run.journal import JournalWriter
from sprout.gateway.routing import DEFAULT_ROUTE, ModelRoute, RoutingTable
from sprout.gateway.server import GatewayServer
from sprout_ext.client import RootOptions, submit
from sprout_ext.history import initialize_history
from sprout_ext.inputs import pack_task
from sprout_ext.ledger import Ledger
from sprout_ext.sampling import Request, Sampling, initialize_sampling, request_result
from sprout_ext.search import Searches, initialize_searches
from tests.extension.test_submission import (
    SOURCE,
    WRITER,
    worker_host as worker_host,
    worker_study as worker_study,
)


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
    from sprout_ext.meter import upstream_url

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
    from sprout_ext.meter import upstream_url

    with pytest.raises(ValueError):
        upstream_url(url, None)
    if url.startswith("http:"):
        with pytest.raises(ValueError):
            upstream_url(url, "key")


def setup_run(s, store, url, agent, flags):
    from sprout_ext.runtime import Live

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
    book.open("study", Decimal(1), dict(input=Decimal(0), output=Decimal(0)))
    initialize_searches(store)
    initialize_sampling(store)
    searches = Searches(s.service, "study")
    task = submit(s.service, write, "study", "root", bundle, options=RootOptions(search="tree"))
    searches.create(write, "tree", (task.task_id,))
    searches.bind(write, "tree", task.task_id, None)
    scope = Request("study", "tree", "observer", "batch")
    with store.transaction() as db:
        request_result(db, scope, task.task_id)
    live = Live(scope, s.reader, url, {"input": 128, "output": 16}, token_evidence=flags)
    worker = s.connect(live=live)
    feed = Sampling(s.service, scope, scoped=True)
    return SimpleNamespace(**locals())


def agent_fixture(monkeypatch, agent, fields, events, block=None):
    async def run(path, **kw):
        assert kw["model"] == "openai/example-model" and kw["agent"] == agent
        env = kw["agent_env"]
        key, base = (
            ("LLM_API_KEY", "LLM_BASE_URL") if agent == "openhands" else ("OPENAI_API_KEY", "OPENAI_BASE_URL")
        )
        table = RoutingTable({DEFAULT_ROUTE: ModelRoute(env[base], env[key])})
        token = table.mint(agent)
        trial = kw["trials_dir"] / kw["trial_name"]
        events.append("trial")
        with JournalWriter(trial / "agent" / "trajectory.jsonl") as log:
            with GatewayServer(table, journal=log) as gateway:
                async with httpx.AsyncClient(trust_env=False) as client:
                    response = await client.post(
                        gateway.base_url + "/v1/chat/completions",
                        headers={"Authorization": "Bearer " + token.token},
                        json={
                            "model": "example-model",
                            "messages": [{"role": "user", "content": "hi"}],
                            **fields,
                        },
                    )
                    response.raise_for_status()
                    events.append("forward")
                    if block:
                        block.set()
                        try:
                            await asyncio.Future()
                        finally:
                            events.append("stopped")
            log.emit(RUN_FINISHED, status="completed")
        return SimpleNamespace(trial_dir=trial, rewards={"reward": 1}, exception_type=None)

    monkeypatch.setattr("sprout.run", run)


@pytest.mark.parametrize(
    "agent,flags,fields",
    [
        ("mini-swe-agent", True, {}),
        ("openhands", True, {}),
        ("openhands", False, {}),
        ("mini-swe-agent", True, {"logprobs": False, "return_token_ids": False}),
    ],
)
def test_delivery(worker_study, store, monkeypatch, agent, flags, fields):
    events = []
    agent_fixture(monkeypatch, agent, fields, events)
    with provider() as (url, seen):
        r = setup_run(worker_study, store, url, agent, flags)
        answer = asyncio.run(r.worker.run_once())
    assert answer.error is None and events == ["trial", "forward"]
    (body,) = seen
    actual = {key: body[key] for key in ("logprobs", "return_token_ids") if key in body}
    assert actual == (fields or (dict(logprobs=True, return_token_ids=True) if flags else {}))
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
    assert r.feed.ack(r.s.reader, item["delivery"])
    assert not r.feed.poll(r.s.reader)


def test_cancel(worker_study, store, monkeypatch):
    from sprout_ext.runtime import cancel

    async def exercise():
        started = asyncio.Event()
        events = []
        agent_fixture(monkeypatch, "openhands", {}, events, started)
        with provider() as (url, seen):
            r = setup_run(worker_study, store, url, "openhands", True)
            task = asyncio.create_task(r.worker.run_once())
            await asyncio.wait_for(started.wait(), 5)
            for _ in range(2):
                assert cancel(r.s.service, r.write, "study", r.task.task_id)
            assert await asyncio.wait_for(task, 5) is None
            assert events == ["trial", "forward", "stopped"] and len(seen) == 1
            assert r.s.states() == ["cancelled"] and not r.feed.poll(r.s.reader)
            assert r.book.balance().pending == 0

    asyncio.run(exercise())


def test_cli():
    assert "worker" in subprocess.check_output([sys.executable, "-m", "sprout_ext", "--help"], text=True)
