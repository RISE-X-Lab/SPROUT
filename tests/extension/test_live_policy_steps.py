"""C31. Opt in with SPROUT_C31 pointing to an exclusive private run directory.

Supply engine.sock (a private relay to an offline loopback SGLang engine),
weights.digest, image (pinned engine image) and align (offline tokenizer on stdin).
Run pytest -s tests/extension/test_live_policy_steps.py. Never use a shared engine.
"""

import json
import os
import secrets
import ssl
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from sprout._run.events import CHECKPOINT_CAPTURED, FORK_ORIGIN, GATEWAY_RAW, RUN_FINISHED
from sprout._run.export import export_records, parse_json_number
from sprout._run.journal import JournalWriter, encode_json
from sprout_ext.coord.client import RootOptions, StrategyApp, submit
from sprout_ext.coord.ledger import Ledger, Receipt
from sprout_ext.coord.service import Principal, Service, Strategy
from sprout_ext.host.inputs import pack_task
from sprout_ext.host.worker import Evidence, initialize_worker
from sprout_ext.rl.history import History, Parent, RecordID, Uploader, initialize_history
from sprout_ext.rl.meter import Meter, UpstreamError
from sprout_ext.rl.policy import Insertion, Policy, register_load, summary
from sprout_ext.rl.sampling import Request, bind_call, initialize_sampling, request_result
from sprout_ext.rl.search import Searches, initialize_searches
from sprout_ext.rl.trainer import decide
from tests.extension.test_sampling import strategy_server

MODEL = "Qwen/Qwen3.5-9B"
SEARCH = "lineage"
LIMITS = dict(input=8192, output=128)
NOTE = " hello 世界"


def digest(data):
    return sha256(data).hexdigest()


def persist(path, data):
    # A single atomic file commits the decision and its queue effect together.
    temp = path.with_suffix(".tmp")
    with temp.open("w") as out:
        out.write(encode_json(data))
        out.flush()
        os.fsync(out.fileno())
    temp.replace(path)
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def consumer(command):
    """A fresh process for each invocation. Only a consumer capability and HTTPS are supplied."""
    path = Path("queue.json")
    state = json.loads(path.read_text()) if path.exists() else dict(queue=[], decisions={})
    if command.get("init"):
        assert not path.exists()
        persist(path, state)
        return state
    key = command["key"]
    with httpx.Client(
        base_url=command["url"],
        verify=ssl.create_default_context(cafile=command["cert"]),
        headers={"Authorization": "Bearer " + command["cap"]},
        trust_env=False,
        timeout=30,
    ) as client:

        def post(action, **fields):
            return client.post("/v1/strategy/" + action, json=dict(search=SEARCH, key=key, **fields))

        if "probe" in command:
            return post("ack", **command["probe"]).status_code
        items = post("poll").raise_for_status().json()
        if command.get("poll"):
            return items
        index = json.dumps([SEARCH, key, command["result"]])
        saved = state["decisions"].get(index)
        matches = [i for i in items if i["result"] == command["result"]]
        assert len(matches) <= 1
        if matches:
            item = matches[0]
            assert item["request"] == key and item["consumer"] == command["who"]
            assert digest(item["payload"].encode()) == item["digest"]
            if saved:
                assert saved["envelope"] == item
            else:
                policy = json.loads(item["payload"])["policy"]
                ref = command["reference"]
                choice = decide(policy["summary"], **ref)
                if choice is None:
                    return {"held": item["delivery"]}
                saved = dict(envelope=item, reference=ref, decision=choice, pending=True)
                state["decisions"][index] = saved
                if choice["outcome"] == "consumed":
                    state["queue"].append(item["delivery"])
                if command.get("fault") == "before_local":
                    os._exit(71)
                persist(path, state)
        assert saved and saved["pending"]
        if command.get("fault") == "before":
            os._exit(72)
        ack = dict(delivery=saved["envelope"]["delivery"], decision=saved["decision"])

        def send(_):
            receipt = post("ack", **ack).raise_for_status().json()
            assert receipt == ack
            return receipt

        if command.get("fault") == "after":
            try:
                send(0)
            except httpx.RemoteProtocolError:
                os._exit(73)
            raise AssertionError("expected missing response")
        with ThreadPoolExecutor(max_workers=2) as pool:
            receipts = list(pool.map(send, range(2)))
        assert receipts == [ack, ack]
        saved.update(pending=False, receipt=ack)
        persist(path, state)
        return dict(receipt=ack, replayed=bool(matches), outstanding=[i["delivery"] for i in items])


def invoke(directory, **command):
    run = subprocess.run(
        [sys.executable, "-m", "tests.extension.test_live_policy_steps"],
        input=json.dumps(command),
        text=True,
        capture_output=True,
        cwd=directory,
        timeout=90,
        env={
            "PYTHONPATH": os.pathsep.join(map(str, [Path.cwd(), Path.cwd() / "src"])),
            "PATH": os.environ["PATH"],
            "HOME": str(directory),
            "LITELLM_LOCAL_MODEL_COST_MAP": "True",
        },
    )
    expected = {"before_local": 71, "before": 72, "after": 73}.get(command.get("fault"), 0)
    assert run.returncode == expected, run.stderr[-600:]
    return json.loads(run.stdout) if not expected else None


@contextmanager
def serve(lab, *, lose=False):
    # Rebuild the application and its sessions from durable state on every restart.
    service = Service(lab.store, lab.keys)
    app = StrategyApp(service, lab.experiment, lab.write, lab.grants)

    def boundary(environ, start):
        if lose and environ["PATH_INFO"].endswith("/ack"):
            status = []
            app(environ, lambda code, headers: status.append(code))
            assert status == ["200 OK"]
            # Drop all response bytes after the transaction has committed.
            start("200 OK", [("Content-Length", "1")])
            return []
        return app(environ, start)

    server, cert = strategy_server(boundary, lab.private)
    thread = Thread(target=server.serve_forever, args=(0.02,))
    thread.start()
    try:

        def call(who, key, **options):
            return invoke(
                lab.out / who,
                who=who,
                key=key,
                cap=lab.caps[who],
                url=f"https://{server.server_address[0]}:{server.server_port}",
                cert=str(cert),
                **options,
            )

        yield call
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


class Engine(httpx.BaseTransport):
    """Use an exclusive engine. Observe the body and request ID on both sides of Meter."""

    def __init__(self, root, store, experiment):
        self.http = httpx.Client(
            transport=httpx.HTTPTransport(uds=str(root / "engine.sock")),
            base_url="http://localhost",
            timeout=240,
            trust_env=False,
        )
        self.store = store
        self.experiment = experiment
        self.weights = (root / "weights.digest").read_text().strip()
        self.loads = {}
        self.trace = {}
        self.inject = None
        self.prefill_step = 140
        self.started = Event()
        self.resume = Event()
        self.ready = self.http.get("/model_info").raise_for_status().json()
        self.path = self.ready["model_path"]
        self.raw = root / "raw"
        self.raw.mkdir()

    def load(self, step, *, sequence="seq-2", fault=None):
        version = "v999" if step == 103 and "v999" not in self.loads else uuid4().hex
        start = time.time_ns()
        updated = (
            self.http.post(
                "/update_weights_from_disk",
                json=dict(
                    model_path=self.path,
                    weight_version=version,
                    load_format="auto",
                    abort_all_requests=False,
                ),
            )
            .raise_for_status()
            .json()
        )
        info = self.http.get("/model_info").raise_for_status().json()
        assert updated["success"] and info["weight_version"] == version and info["model_path"] == self.path
        load = dict(
            version=version,
            step=step,
            sequence=sequence,
            digest=self.weights,
            start=start,
            confirmed=time.time_ns(),
            fault=fault,
        )
        self.loads[version] = load
        if fault != "missing":
            assert register_load(self.store, self.experiment, MODEL, version, self.weights, sequence, step)
        if fault == "conflicting":
            assert not register_load(self.store, self.experiment, MODEL, version, "0" * 64, sequence, step)
        self.current = version
        persist(self.raw / "loads.json", self.loads)
        print("loaded", version, step, sequence, "injected", fault, flush=True)

    def handle_request(self, request):
        key = request.headers["X-Client-Request-Id"]
        query = json.loads(request.content)
        assert key not in self.trace
        path = request.url.path
        if path == "/generate":
            assert query["sampling_params"]["max_new_tokens"] == 0
            if self.prefill_step != self.loads[self.current]["step"]:
                self.load(self.prefill_step)
        fault, self.inject = self.inject, None
        if fault == "slow":
            self.started.set()
            assert self.resume.wait(180)
        if fault == "503":
            response = httpx.Response(503, json={"error": "injected"})
        else:
            response = self.http.post(
                path, content=request.content, headers={"Content-Type": "application/json"}
            )
            response.raise_for_status()
        data = response.json()
        provider = None
        if path == "/generate":
            meta = data["meta_info"]
            provider = meta["id"]
            assert meta["weight_version"] == self.current
            assert [r[1] for r in meta["input_token_logprobs"]] == query["input_ids"]
        elif fault != "503":
            provider = data["id"]
            assert data["metadata"]["weight_version"] == self.current
            assert data["model"] == MODEL
        self.trace[key] = dict(
            path=path,
            provider=provider,
            load=self.current,
            fault=fault,
            http=response.status_code,
            received=time.time_ns(),
        )
        (self.raw / (key + ".request")).write_bytes(request.content)
        (self.raw / (key + ".response")).write_bytes(response.content)
        persist(self.raw / "calls.json", self.trace)
        if fault == "late":
            raise httpx.ReadTimeout("injected reply loss")
        return httpx.Response(
            response.status_code,
            content=response.content,
            headers={"x-request-id": provider} if provider else {},
        )


class Run:
    def __init__(self, store, root):
        self.out = root / "evidence"
        self.out.mkdir()
        self.private = root / "tls"
        self.private.mkdir()
        self.experiment = uuid4().hex
        self.store = store
        self.engine = Engine(root, store, self.experiment)
        self.keys = {
            Principal(p, role, self.experiment): secrets.token_hex(32)
            for p, role in [("A", "reader"), ("B", "reader"), ("operator", "submitter"), ("runner", "worker")]
        }
        self.service = Service(store, self.keys)
        self.a, self.b, self.write, self.worker = [self.service.login(k)[1] for k in self.keys.values()]
        self.caps = {p: secrets.token_hex(32) for p in "AB"}
        self.grants = {
            self.caps[p]: Strategy(SEARCH, tok) for p, tok in zip("AB", [self.a, self.b], strict=True)
        }
        initialize_worker(store)
        initialize_history(store)
        self.book = Ledger(store, SEARCH)
        self.book.open(self.experiment, Decimal(1), dict(input=Decimal(0), output=Decimal(0)))
        initialize_searches(store)
        initialize_sampling(store)
        self.search = Searches(self.service, self.experiment)
        self.history = History(self.service, self.experiment)
        source = root / "task"
        (source / "environment").mkdir(parents=True)
        (source / "tests").mkdir()
        image = (root / "image").read_text().strip()
        (source / "task.toml").write_text(f'schema_version="1.4"\n[environment]\ndocker_image="{image}"\n')
        (source / "environment" / "Dockerfile").write_text(f"FROM {image}\n")
        (source / "instruction.md").write_text("Reply with just the integer 4 to each arithmetic question.")
        (source / "tests" / "test.sh").write_text('test "$1" = 4\n')
        self.bundle = pack_task(source, model="openai/" + MODEL, platform="linux/amd64")
        self.verifier = source / "tests" / "test.sh"
        self.root = root
        self.api = self.search.recovery(SEARCH, lambda *_: True, lambda _: LIMITS)
        self.providers = {}
        self.source = {}
        self.tasks = {}
        self.trials = root / "trials"

    def claim(self, name, parent=None):
        task = submit(
            self.service,
            self.write,
            self.experiment,
            name,
            self.bundle,
            options=RootOptions(search=SEARCH, generated_logprobs=True, prefill=True),
        )
        if not self.tasks:
            self.search.create(self.write, SEARCH, (task.task_id,))
        self.search.bind(self.write, SEARCH, task.task_id, parent)
        grant = self.api.claim(self.worker, self.experiment, task.task_id, name)
        self.tasks[name] = grant.lease
        return grant.lease

    def locate(self, request, response):
        if NOTE not in request["messages"][-1]["content"]:
            return None
        proc = subprocess.run(
            [self.root / "align"],
            input=json.dumps(request),
            text=True,
            check=True,
            timeout=60,
            capture_output=True,
        )
        a = json.loads(proc.stdout)
        assert a["ids"] == response["choices"][0]["prompt_token_ids"]
        self.span = Insertion(
            tuple(a["ids"]),
            a["start"],
            tuple(a["pieces"]),
            NOTE,
            a["tokenizer"],
            a["template"],
            score=self.score,
        )
        return self.span

    def meter(self):
        return Meter(
            self.api,
            base_url="http://localhost",
            upstream="http://localhost",
            transport=self.engine,
            mount=False,
            token_evidence=True,
            bounds=lambda _: LIMITS,
            insertion=self.locate,
            on_completion=lambda identifier, call: self.providers.update({identifier: call}),
        )

    def run(self, name, steps, *, parent=None, score=True, held=False):
        fork = self.search.parent(self.a, SEARCH, parent.stream.attempt, 2) if parent else None
        lease = self.claim(name, fork)
        trial = self.trials / name
        journal = trial / "agent" / "trajectory.jsonl"
        stream = self.history.register(self.api, self.worker, lease, uuid4().hex)
        origin = None
        messages = []
        calls = []
        meter = self.meter()
        turn = 0
        self.score = score
        with JournalWriter(journal, run_id=stream.run) as writer, meter.gateway(self.worker, lease) as route:
            if parent:
                turn = 2
                origin = Parent(parent.trial, parent.stream, turn)
                data = (parent.trial / "checkpoint").read_bytes()
                assert digest(data) == parent.snapshot
                messages = json.loads(data)
                writer.emit(
                    FORK_ORIGIN,
                    source_trial=str(parent.trial),
                    source_run_id=parent.stream.run,
                    source_step=turn,
                    branch_step=turn,
                    snapshot_id=parent.snapshot,
                )
            with httpx.Client(
                transport=httpx.WSGITransport(app=meter),
                base_url=route.base_url,
                headers={"Authorization": "Bearer " + route.api_key},
                trust_env=False,
            ) as gateway:
                for step, fault in steps:
                    if not held:
                        self.engine.load(
                            step,
                            fault=fault if fault in ("missing", "conflicting") else None,
                            sequence="seq-1" if fault == "other" else "seq-2",
                        )
                    if fault != "retry":
                        turn += 1
                        prompt = "What is 2 + 2? Answer with the single digit only."
                        if fault in ("503", "insert"):
                            prompt += "\nOperator note:" + NOTE + "\n"
                        messages.append(dict(role="user", content=prompt))
                    payload = dict(
                        model=MODEL,
                        messages=messages,
                        max_tokens=48,
                        temperature=0,
                        chat_template_kwargs={"enable_thinking": False},
                        logprobs=True,
                        return_token_ids=True,
                    )
                    self.engine.inject = fault if fault in ("503", "slow") else None
                    reply = gateway.post("/v1/chat/completions", json=payload)
                    if fault == "503":
                        (call,) = [cid for cid, t in self.engine.trace.items() if t["fault"] == "503"]
                    else:
                        reply.raise_for_status()
                        call = self.providers[reply.json()["id"]]
                    audit = self.engine.trace[call]
                    raw = (self.engine.raw / (call + ".response")).read_bytes()
                    data = json.loads(raw, parse_float=parse_json_number)
                    if fault == "503":
                        assert audit["http"] == 503 and reply.status_code == 502
                        assert (
                            self.book.settle(
                                lease.attempt, call, Receipt("usage", units=dict(input=0, output=0))
                            )
                            == "settled"
                        )
                    else:
                        assert reply.status_code == 200 and reply.content == raw
                        assert self.providers[data["id"]] == call and audit["provider"] == data["id"]
                    event = writer.emit(
                        GATEWAY_RAW,
                        step=turn,
                        http_status=audit["http"],
                        request=payload,
                        response=data,
                        status="upstream_503" if fault == "503" else "ok",
                    )
                    calls.append((event["seq"], call))
                    if fault == "503":
                        continue
                    answer = data["choices"][0]["message"]["content"]
                    messages.append(dict(role="assistant", content=answer))
                    state = json.dumps(messages, ensure_ascii=False).encode()
                    snapshot = digest(state)
                    assert b"<|im_end|>" not in state
                    (trial / "checkpoint").write_bytes(state)
                    writer.emit(CHECKPOINT_CAPTURED, step=turn, captured=True, snapshot_id=snapshot)
            writer.emit(RUN_FINISHED, status="completed")
        Uploader(self.history, stream, journal, self.root / "pins", origin).sync(self.worker, closed=True)
        with self.api.writing(self.worker, lease) as db:
            for seq, call in calls:
                bind_call(db, RecordID(stream, seq), call)
        reward = int(subprocess.run(["sh", self.verifier, answer.strip()]).returncode == 0)
        assert self.api.report(self.worker, lease, Evidence("completed", {"reward": reward})) in (
            "success",
            "unsuccessful",
        )
        records = export_records(trial, output=trial / "export.jsonl")
        sample = self.search.sample(self.a, SEARCH, lease.attempt)
        labels = {str(trial): lease.attempt}
        if parent:
            labels[str(parent.trial)] = parent.stream.attempt
        for record, actual in zip(records, sample.records, strict=True):
            record["trial"] = labels[record["trial"]]
            if record["parent"]:
                record["parent"] = labels[record["parent"]]
            assert record == actual
        result = SimpleNamespace(
            stream=stream,
            trial=trial,
            snapshot=snapshot,
            lease=lease,
            calls=calls,
            reward=reward,
            records=records,
        )
        self.source[lease.attempt] = result
        print("accepted", name, stream.run, "raw", len(records), "reward", reward, flush=True)
        return result

    def request(self, who, key, result, *, masked=(), loss=False):
        with self.store.transaction() as db:
            request_result(
                db,
                Request(self.experiment, SEARCH, who, key),
                result.lease.task,
                policy=Policy(masked_calls=masked, inserted_loss=loss),
            )

    def stored(self, who, key, result):
        with self.store.transaction() as db:
            return db.execute(
                """SELECT delivery,acknowledged,decision FROM sample_requests
                   WHERE experiment=%s AND search=%s AND consumer=%s AND request=%s AND task=%s""",
                (self.experiment, SEARCH, who, key, result.lease.task),
            ).fetchone()

    def disk(self, who):
        return json.loads((self.out / who / "queue.json").read_text())

    def scenario(self, who, key, result, control, *, limit, expected, masked=(), fault=None):
        self.request(who, key, result, masked=masked, loss=True)
        self.request(who, key, control)
        ref = dict(current=110, sequence="seq-2", limit=limit, reject_unknown=True)
        args = dict(result=result.lease.attempt, reference=ref)
        with serve(self, lose=fault == "after") as call:
            items = call(who, key, poll=True)
            assert len(items) == 2
            (item,) = [i for i in items if i["result"] == result.lease.attempt]
            (d2,) = [i for i in items if i["result"] == control.lease.attempt]
            if fault:
                call(who, key, fault=fault, **args)
            else:
                response = call(who, key, **args)
        delivery = item["delivery"]
        decision = dict(outcome=expected)
        if expected == "dropped_stale":
            decision.update(lag=10)
        elif expected != "consumed":
            decision = dict(outcome="dropped_incomparable", reason=expected)
        ack = dict(delivery=delivery, decision=decision)
        if fault:
            committed = fault == "after"
            assert self.stored(who, key, result) == (delivery, committed, decision if committed else None)
            prior = [r for r in self.disk(who)["decisions"].values() if r["envelope"]["delivery"] == delivery]
            if fault == "before_local":
                assert not prior
            else:
                assert len(prior) == 1 and prior[0]["pending"] and prior[0]["decision"] == decision
                ref["current"] = 120
            with serve(self) as restarted:
                response = restarted(who, key, **args)
                assert response["replayed"] == (not committed)
                assert d2["delivery"] in response["outstanding"]
            print(
                "cut", key, fault, "db_commit", committed, "replay", response["replayed"], "control=visible"
            )
        assert response["receipt"] == ack
        assert self.stored(who, key, result) == (delivery, True, decision)
        with serve(self) as call:
            assert call(who, key, poll=True) == [d2]
            contrary = (
                dict(outcome="consumed") if expected != "consumed" else dict(outcome="dropped_stale", lag=10)
            )
            assert call(who, key, probe=dict(delivery=delivery, decision=contrary)) == 409
        disk = self.disk(who)
        (saved,) = [r for r in disk["decisions"].values() if r["envelope"]["delivery"] == delivery]
        assert saved["receipt"] == ack and not saved["pending"] and saved["reference"]["current"] == 110
        assert saved["envelope"] == item
        queued = disk["queue"].count(delivery)
        assert queued == int(expected == "consumed")
        print("trainer", who, key, "allowance", limit, "queue", queued, "decision", decision, flush=True)
        return ack

    def audit(self):
        with self.store.transaction() as db:
            rows = db.execute("""SELECT experiment,search,consumer,request,task,delivery,result,run,payload,
                              digest,decision,acknowledged,revisions FROM sample_requests
                              ORDER BY position""").fetchall()
            assert db.execute("SELECT count(*) FROM submitted_tasks").fetchone()[0] == len(self.tasks)
        bills = {
            entry.call_id: (lease.attempt, entry)
            for lease in self.tasks.values()
            for entry in self.book.entries(lease.attempt)
        }
        assert bills.keys() == self.engine.trace.keys()
        ledger = []
        for key, (attempt, bill) in bills.items():
            trace = self.engine.trace[key]
            load = self.engine.loads[trace["load"]]
            assert bill.actual == bill.pending == 0
            if trace["fault"] != "503":
                raw = json.loads((self.engine.raw / (key + ".response")).read_bytes())
                usage = raw["meta_info"] if trace["path"] == "/generate" else raw["usage"]
                assert bill.receipt.units == dict(
                    input=usage["prompt_tokens"], output=usage["completion_tokens"]
                )
                assert bill.receipt.request_id == trace["provider"]
            ledger.append(
                dict(
                    call=key,
                    attempt=attempt,
                    revision=bill.revision,
                    units=bill.receipt.units,
                    conflict=bill.conflict,
                    trace=trace,
                    manifest=load,
                )
            )
        persist(self.out / "ledger.json", ledger)
        joins = []
        for (
            exp,
            search,
            who,
            key,
            task,
            delivery,
            result,
            run,
            body,
            checksum,
            decision,
            ack,
            revisions,
        ) in rows:
            assert exp == self.experiment and search == SEARCH and delivery
            source = self.source[result]
            assert source.stream.run == run and source.lease.task == task
            assert digest(body.encode()) == checksum
            payload = json.loads(body, parse_float=parse_json_number)
            assert payload["trajectory"] == source.records
            assert payload["outcome"]["reward"] == source.reward
            state = self.disk(who)
            saved = [s for s in state["decisions"].values() if s["envelope"]["delivery"] == delivery]
            if decision:
                assert ack and len(saved) == 1 and not saved[0]["pending"]
                assert saved[0]["receipt"] == dict(delivery=delivery, decision=decision)
                assert saved[0]["envelope"]["payload"] == body
            else:
                assert not saved
            assert state["queue"].count(delivery) == int(bool(decision and decision["outcome"] == "consumed"))
            facts = payload.get("policy", {})
            gen = facts.get("generated", [])
            if facts:
                assert facts["summary"] == summary(gen)
            assert len({(t["call"], t["offset"]) for t in gen}) == len(gen)
            for call, record in zip(payload["calls"], source.records, strict=True):
                cid = call["call"]
                trace = self.engine.trace[cid]
                load = self.engine.loads[trace["load"]]
                assert bills[cid][0] == call["attempt"] and call["run"] == record["run_id"]
                assert (call["seq"], cid) in self.source[call["attempt"]].calls
                assert call["provider_request"] == trace["provider"]
                assert record["response"] == json.loads(
                    (self.engine.raw / (cid + ".response")).read_bytes(), parse_float=parse_json_number
                )
                tokens = [t for t in gen if t["call"] == cid]
                if record["status"] == "ok" and facts:
                    choice = record["response"]["choices"][0]
                    assert "<|im_end|>" not in choice["message"]["content"]
                    assert all("<|im_end|>" not in m["content"] for m in record["request"]["messages"])
                    assert [t["token_id"] for t in tokens] == choice["response_token_ids"]
                    for i, t in enumerate(tokens):
                        assert (t["run"], t["seq"], t["offset"]) == (call["run"], call["seq"], i)
                        assert t["weight_version"] == load["version"]
                        if load["fault"]:
                            assert t["policy_step"] is None
                        else:
                            assert (t["sequence"], t["policy_step"], t["weights_sha256"]) == (
                                load["sequence"],
                                load["step"],
                                load["digest"],
                            )
                else:
                    assert not tokens
                insertions = [i for i in facts.get("insertions", []) if i["call"] == cid]
                for i in insertions:
                    assert i["origin"] == "inserted" and "policy_step" not in i
                    if i["revision"]:
                        rid = i["revision"]
                        assert rid in revisions and i["scorer_version"] == self.engine.trace[rid]["load"]
                        assert i["scorer_step"] == self.engine.loads[i["scorer_version"]]["step"]
                        assert i["provider_request"] == self.engine.trace[rid]["provider"]
                        assert bills[rid][0] == i.get("scoring_attempt", call["attempt"])
                        raw = json.loads(
                            (self.engine.raw / (rid + ".response")).read_bytes(), parse_float=Decimal
                        )
                        scored = raw["meta_info"]["input_token_logprobs"][i["start"] : i["end"]]
                        assert [x[1] for x in scored] == i["token_ids"]
                        assert [x[0] for x in scored] == [Decimal(str(p)) for p in i["logprobs"]]
                joins.append(
                    dict(
                        experiment=exp,
                        search=search,
                        consumer=who,
                        request=key,
                        task=task,
                        delivery=delivery,
                        result=result,
                        run=run,
                        hash=checksum,
                        decision=decision,
                        receipt=ack,
                        reference=saved[0]["reference"] if saved else None,
                        queued=delivery in state["queue"],
                        reward=source.reward,
                        call=call,
                        load=load,
                        turn=record["step"],
                        snapshot=record["snapshot_id"],
                        lineage=payload["edges"],
                        http=record["http_status"],
                        positions=tokens,
                        insertions=insertions,
                        ledger_revision=bills[cid][1].revision,
                    )
                )
        persist(self.out / "joins.json", joins)
        print(
            "joined",
            len(rows),
            "deliveries",
            len(joins),
            "occurrences",
            len(bills),
            "ledger calls",
            flush=True,
        )


def walkthrough(lab):
    e = lab.engine
    with lab.store.transaction() as db:
        start = time.time_ns()
        now = db.execute("SELECT extract(epoch from clock_timestamp())").fetchone()[0]
        end = time.time_ns()
        counts = [
            db.execute("SELECT count(*) FROM " + table).fetchone()[0]
            for table in ("sample_requests", "ledger_calls", "policy_rescores", "policy_loads")
        ]
    assert counts == [0] * 4
    print("same weight files, distinct load labels and declared steps, no training or external charges")
    print(
        "start",
        lab.experiment,
        SEARCH,
        "seq-2",
        counts,
        "budget",
        lab.book.balance(),
        "db-clock-offset-ns",
        int(now * 10**9) - end,
        int(now * 10**9) - start,
        flush=True,
    )
    for who in "AB":
        directory = lab.out / who
        directory.mkdir()
        assert invoke(directory, init=True) == dict(queue=[], decisions={})

    e.load(0)
    with ThreadPoolExecutor(max_workers=1) as pool:
        slow = pool.submit(lab.run, "slow", [(0, "slow")], held=True)
        try:
            assert e.started.wait(20)
            control = lab.run("control", [(0, None)], held=True)
            lab.request("A", "early", control)
            with serve(lab) as call:
                (fast,) = call("A", "early", poll=True)
                assert json.loads(fast["payload"])["policy"]["summary"]["min_policy_step"] == 0
                assert not slow.done()
                print("control received while slow lease active", fast["delivery"], flush=True)
        finally:
            e.resume.set()
        slow.result()

    parent = lab.run("parent", [(100, None), (101, None)])
    print("parent accepted, checkpoint", parent.snapshot)
    unscored = lab.run("unscored", [(103, "insert")], parent=parent, score=False)
    lab.request("A", "unscored", unscored)
    with serve(lab) as call:
        (plain,) = call("A", "unscored", poll=True)
        (unfilled,) = json.loads(plain["payload"])["policy"]["insertions"]
        assert (
            unfilled["revision"] is None and unfilled["logprobs"] is None and not any(unfilled["loss_mask"])
        )
    child = lab.run("child", [(80, "503"), (103, "retry"), (90, None)], parent=parent)
    assert [r["http_status"] for r in child.records] == [200, 200, 503, 200, 200]
    assert [r["step"] for r in child.records] == [1, 2, 3, 3, 4]
    masked = (child.calls[-1][1],)
    lab.request("A", "original", child, masked=masked, loss=True)
    with serve(lab) as call:
        (first,) = call("A", "original", poll=True)
    policy = json.loads(first["payload"])["policy"]
    (first_span,) = policy["insertions"]
    assert first_span["scorer_step"] == 140 and all(first_span["loss_mask"])
    selected = [t for t in policy["generated"] if t["loss_mask"]]
    assert {t["policy_step"] for t in selected} == {100, 101, 103}
    assert all(not t["loss_mask"] for t in policy["generated"] if t["policy_step"] == 90)
    assert summary(policy["generated"]) == dict(
        min_policy_step=100,
        max_policy_step=103,
        sequence="seq-2",
        reasons=[],
        has_unknown_policy=False,
        count=len(selected),
    )
    assert summary([dict(t, loss_mask=1) for t in policy["generated"]])["min_policy_step"] == 90
    print("injected=503 retry=103 masked=90 bounds=100..103 unscored=masked", flush=True)
    e.prefill_step = 150
    score = lab.claim("rescore")
    revision = lab.meter().rescore(lab.worker, score, first["delivery"], first_span["call"], lab.span)
    lab.api.finish(lab.worker, score, revision)
    lab.request("A", "rescored", child, masked=masked, loss=True)
    with serve(lab) as call:
        assert call("A", "original", poll=True) == [first]
        (second,) = call("A", "rescored", poll=True)
        (updated,) = json.loads(second["payload"])["policy"]["insertions"]
        assert updated["revision"] == revision != first_span["revision"] and updated["scorer_step"] == 150
    print("scorer 140 -> 150 d1 unchanged", first["delivery"], second["delivery"], flush=True)

    # Lose a real scoring response at the adapter. Settle from the captured engine usage after ACKs.
    late = lab.claim("late")
    e.inject = "late"
    with pytest.raises(UpstreamError):
        lab.meter().rescore(lab.worker, late, first["delivery"], first_span["call"], lab.span)
    lab.api.report(lab.worker, late, Evidence("infrastructure", None, "ConnectionError"), handback=True)
    (pending,) = lab.book.entries(late.attempt)
    assert pending.actual is None
    foreign = None
    for who in "AB":
        for limit in (8, 9, 10):
            key = "limit-" + str(limit)
            if who == "B" and limit == 8:
                lab.request(who, key, child, masked=masked, loss=True)
                with serve(lab) as call:
                    (other,) = call(who, key, poll=True)
                    assert call(who, key, probe=foreign) == 403
                    assert call(who, key, poll=True) == [other]
            ack = lab.scenario(
                who,
                key,
                child,
                control,
                limit=limit,
                expected="dropped_stale" if limit < 10 else "consumed",
                masked=masked,
            )
            if who == "A" and limit == 8:
                foreign = ack
        assert len(lab.disk(who)["queue"]) == 1

    for fault in ("before", "after", "before_local"):
        lab.scenario(
            "A",
            "loss-" + fault,
            child,
            control,
            limit=8,
            expected="dropped_stale",
            masked=masked,
            fault=fault,
        )

    for reason in ("missing", "conflicting", "different_sequence"):
        steps = (
            [(100, "other"), (101, "other"), (103, "other")]
            if reason == "different_sequence"
            else [(100, None), (101, reason), (103, None)]
        )
        case = lab.run(reason, steps)
        for fault in ("before", "after", None):
            lab.scenario("A", reason + str(fault), case, control, limit=8, expected=reason, fault=fault)
        lab.request("B", reason, case)
        with serve(lab) as call:
            (other,) = call("B", reason, poll=True)
            for invalid in [
                dict(outcome="dropped_incomparable", reason="invalid"),
                dict(outcome="dropped_incomparable", reason=reason, lag=0),
            ]:
                assert call("B", reason, probe=dict(delivery=other["delivery"], decision=invalid)) == 400
            assert call("B", reason, poll=True) == [other]
    future = lab.run("future", [(100, None), (111, None)])
    lab.request("A", "future", future)
    with serve(lab) as call:
        (item,) = call("A", "future", poll=True)
        assert call(
            "A",
            "future",
            result=future.lease.attempt,
            reference=dict(sequence="seq-2", current=110, limit=8, reject_unknown=True),
        ) == {"held": item["delivery"]}
        assert call("A", "future", poll=True) == [item]
    before = lab.book.balance()
    key = pending.call_id
    meta = json.loads((e.raw / (key + ".response")).read_bytes())["meta_info"]
    actual = Receipt(
        "usage",
        units=dict(input=meta["prompt_tokens"], output=meta["completion_tokens"]),
        request_id=meta["id"],
    )
    assert lab.book.settle(late.attempt, key, actual) == "settled"
    assert lab.book.settle(late.attempt, key, actual) == "duplicate"
    assert lab.book.settle(late.attempt, key, Receipt("usage", units=dict(input=1, output=0))) == "conflict"
    (row,) = lab.book.entries(late.attempt)
    assert row.conflict and row.receipt == actual
    assert lab.book.balance() == before
    print("future=held late=settled duplicate=ignored injected_conflict=isolated zero tariff")
    lab.audit()


@pytest.mark.skipif(not os.getenv("SPROUT_C31"), reason="requires an exclusive offline C31 engine")
def test_live_policy_steps(store):
    root = Path(os.environ["SPROUT_C31"])
    assert root.is_absolute() and not root.stat().st_mode & 0o077
    lab = Run(store, root)
    try:
        walkthrough(lab)
    finally:
        lab.engine.http.close()


if __name__ == "__main__":
    print(json.dumps(consumer(json.load(sys.stdin))))
