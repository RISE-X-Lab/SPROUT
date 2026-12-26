"""Run the same metered rollout through independent, durable trainer decisions."""

import asyncio
import json
from contextlib import contextmanager
from dataclasses import replace
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import httpx
import pytest

from sprout_ext.rl.history import Conflict
from sprout_ext.rl.sampling import Request, Sampling, request_result
from tests.extension.test_live_worker import agent_fixture, setup_run
from tests.extension.test_submission import worker_host as worker_host
from tests.extension.test_submission import worker_study as worker_study


@contextmanager
def engine(fault):
    loads, sent = [], []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path == "/load":
                loads.append(body["version"])
                answer = {"loaded": loads[-1]}
            elif self.path == "/generate":
                sent.append(self.path)
                assert body["input_ids"] == [1, 2, 3, 4]
                assert body["logprob_start_len"] == 0 and body["return_logprob"]
                assert body["sampling_params"]["max_new_tokens"] == 0
                if fault == "unavailable":
                    self.send_error(503)
                    return
                scores = [[None, 1, None], [-0.3, 2, " "], [0, 3, "字"], [-1, 4, "!"]]
                if fault == "shift":
                    scores[2][1] = 4
                answer = dict(
                    meta_info=dict(
                        input_token_logprobs=scores,
                        weight_version="late" if fault == "late_score" else "score",
                        prompt_tokens=4,
                        completion_tokens=0,
                        id="prefill",
                    )
                )
            else:
                sent.append(self.path)
                assert self.path == "/v1/chat/completions" and body["logprobs"] and body["return_token_ids"]
                spans = [dict(version=v, start=i, end=i + 1) for i, v in enumerate(loads)]
                if fault == "missing":
                    del spans[1]
                if fault == "conflicting":
                    spans.append(dict(version="other", start=1, end=2))
                probs = [
                    dict(token=t, bytes=[ord(t)], logprob=-0.1, token_id=i) for i, t in enumerate("abc", 5)
                ]
                if fault == "small_logprob":
                    probs[0]["logprob"] = -1.3232318451628089e-05
                if fault == "short":
                    probs.pop()
                choice = dict(
                    index=0,
                    message=dict(role="assistant", content="abc"),
                    finish_reason="stop",
                    prompt_token_ids=[1, 2, 3, 4],
                    response_token_ids=[5, 6, 7],
                    logprobs=dict(content=probs),
                )
                if fault == "stop_token":
                    choice["matched_stop"] = 7
                    stop = "<|im_end|>"
                    probs[-1].update(token=stop, bytes=list(stop.encode()))
                    keep = body.get("no_stop_trim") and not body.get("skip_special_tokens", True)
                    choice["message"]["content"] = "ab" + (stop if keep else "")
                if fault in ("reasoning", "bad_reasoning", "bad_answer"):
                    choice["message"].update(reasoning_content="a", content="bc")
                if fault in ("bad_plain", "bad_reasoning", "bad_answer"):
                    probs[0 if fault == "bad_reasoning" else 2]["bytes"] = [120]
                answer = dict(
                    id="generation",
                    model=body["model"],
                    choices=[choice],
                    metadata=dict(weight_versions=spans),
                    usage=dict(prompt_tokens=4, completion_tokens=3, total_tokens=7),
                )
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(answer).encode())

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, args=(0.02,))
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", sent
        finally:
            server.shutdown()
            thread.join()


def rollout(s, store, monkeypatch, fault=None):
    from sprout_ext.rl.policy import Insertion, Policy, register_load

    agent_fixture(monkeypatch, "openhands", {"messages": [dict(role="user", content="A 字!")]}, [])
    with engine(fault) as (url, sent):
        r = setup_run(s, store, url, "openhands", True, rate=Decimal(".001"), policy=Policy())
        for version, step in [("alpha", 100), ("beta", 101), ("v999", 103), ("score", 140)]:
            if version != "score":
                with httpx.Client(trust_env=False) as http:
                    assert http.post(url + "/load", json={"version": version}).json()["loaded"] == version
            if fault == "unregistered" and step == 101:
                continue
            register_load(store, "study", "example-model", version, "a" * 64, "seq", step)

        def insert(request, response):
            text = request["messages"][0]["content"]
            ids = tuple("A 字!".index(c) + 1 for c in text)
            if fault == "boundary":
                ids = ids[1:]
            return Insertion(ids, 1, tuple(text[1:3]), " 字", "tok1", "template1", score=fault != "off")

        live = replace(r.live, insertion=insert)
        result = asyncio.run(s.connect(live=live).run_once())
        assert result and not result.error
    assert sent == ["/v1/chat/completions"] + ([] if fault in ("off", "boundary") else ["/generate"])
    assert len(r.book.entries(result.attempt)) == len(sent)
    return r


def another(r, key, **kwargs):
    from sprout_ext.rl.policy import Policy

    scope = Request("study", "tree", "observer", key)
    with r.store.transaction() as db:
        request_result(db, scope, r.task.task_id, policy=Policy(**kwargs))
    feed = Sampling(r.s.service, scope, scoped=True)
    feed.publish(r.s.reader)
    return feed


def test_scientific_logprob_survives_journal(worker_study, store, monkeypatch):
    r = rollout(worker_study, store, monkeypatch, "small_logprob")
    assert not r.feed.issues(r.s.reader)
    (item,) = r.feed.poll(r.s.reader)
    sample = json.loads(item["payload"])
    assert sample["policy"]["generated"][0]["logprob"] == -1.3232318451628089e-05


def test_stop_token_with_prefill(worker_study, store, monkeypatch):
    r = rollout(worker_study, store, monkeypatch, "stop_token")
    assert not r.feed.issues(r.s.reader)
    (item,) = r.feed.poll(r.s.reader)
    sample = json.loads(item["payload"])
    choice = sample["trajectory"][0]["response"]["choices"][0]
    assert choice["message"]["content"] == "ab"
    assert choice["logprobs"]["content"][-1]["bytes"] == list(b"<|im_end|>")
    assert sample["policy"]["generated"][-1]["token_id"] == choice["matched_stop"]
    assert sample["policy"]["insertions"][0]["scorer_step"] == 140


def test_loop(worker_study, store, monkeypatch):
    from sprout_ext.rl.trainer import Trainer

    r = rollout(worker_study, store, monkeypatch)
    token = r.s.reader
    before = r.book.balance()
    assert before.confirmed == Decimal(".011") and before.pending == 0
    for limit in (8, 9, 10):
        feed = r.feed if limit == 8 else another(r, str(limit))
        (item,) = feed.poll(token)
        body = json.loads(item["payload"])
        gen = body["policy"]["generated"]
        assert [t["weight_version"] for t in gen] == ["alpha", "beta", "v999"]
        assert [t["policy_step"] for t in gen] == [100, 101, 103]
        assert [t["token_id"] for t in gen] == [5, 6, 7]
        assert all(t["logprob"] == -0.1 and t["loss_mask"] == 1 for t in gen)
        (ins,) = body["policy"]["insertions"]
        assert ins["origin"] == "inserted" and ins["loss_mask"] == [0, 0] and ins["scorer_step"] == 140
        assert ins["logprobs"] == [-0.3, 0] and ins["units"] == {"input": 4, "output": 0}
        assert item["score_revision"] and feed.poll(token) == [item]
        summary = body["policy"]["summary"]
        assert (summary["min_policy_step"], summary["max_policy_step"]) == (100, 103)
        trainer = Trainer(store)
        receipt = trainer.commit(item, "seq", 110, limit)
        outcome = "consumed" if limit == 10 else "dropped_stale"
        assert receipt["decision"]["outcome"] == outcome
        assert Trainer(store).commit(item, "seq", 120, 0) == receipt
        assert feed.receipt(token, **receipt) == receipt
        assert not Sampling(r.s.service, feed.scope, scoped=True).poll(token)
        assert receipt in Trainer(store).pending()
        trainer.confirm(feed.receipt(token, **receipt))
        assert not trainer.pending()
        with pytest.raises(Conflict):
            feed.receipt(
                token,
                item["delivery"],
                dict(outcome="consumed") if limit < 10 else dict(outcome="dropped_stale", lag=10),
            )
        assert not feed.ack(token, item["delivery"])
        assert len(trainer.queue()) == int(limit == 10)
        print(
            f"steps=100,101,103 current=110 limit={limit} outcome={outcome} "
            f"queue={len(trainer.queue())} replay=0"
        )
    assert before == r.book.balance()
    print(f"inserted=2 scorer=140 mask=0,0 forwards=2 simulated={before.confirmed}")


@pytest.mark.parametrize("fault", ["missing", "conflicting", "unregistered"])
def test_unknown(worker_study, store, monkeypatch, fault):
    from sprout_ext.rl.trainer import Trainer

    r = rollout(worker_study, store, monkeypatch, fault)
    (item,) = r.feed.poll(r.s.reader)
    policy = json.loads(item["payload"])["policy"]
    assert policy["summary"]["has_unknown_policy"] and policy["generated"][1]["policy_step"] is None
    t = Trainer(store)
    assert t.commit(item, "seq", 110, 8) is None
    ack = t.commit(item, "seq", 110, 8, reject_unknown=True)
    reason = "conflicting" if fault == "conflicting" else "missing"
    assert ack["decision"] == dict(outcome="dropped_incomparable", reason=reason)
    with pytest.raises(ValueError):
        r.feed.receipt(r.s.reader, item["delivery"], dict(ack["decision"], lag=1))
    assert r.feed.receipt(r.s.reader, **ack) == ack
    assert not r.feed.poll(r.s.reader) and not t.queue()


@pytest.mark.parametrize("fault", [None, "off", "shift", "boundary", "unavailable"])
def test_masks(worker_study, store, monkeypatch, fault):
    r = rollout(worker_study, store, monkeypatch, fault)
    (item,) = another(r, "opt", inserted_loss=True).poll(r.s.reader)
    (ins,) = json.loads(item["payload"])["policy"]["insertions"]
    assert ins["origin"] == "inserted" and ins["loss_mask"] == ([1, 1] if not fault else [0, 0])
    assert bool(another(r, "need", require_prefill=True).poll(r.s.reader)) == (fault is None)
    assert (ins["logprobs"] is None) == bool(fault)
    assert (
        ins["score_issue"]
        == {
            None: None,
            "off": "disabled",
            "shift": "invalid_scores",
            "boundary": "prompt_mismatch",
            "unavailable": "upstream_error",
        }[fault]
    )


def test_short(worker_study, store, monkeypatch):
    r = rollout(worker_study, store, monkeypatch, "short")
    assert not r.feed.poll(r.s.reader)
    assert r.feed.issues(r.s.reader) == {r.task.task_id: "generated alignment"}


def test_external_receipt(worker_study, store, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from sprout_ext.coord.client import Client, SubmissionConflict
    from sprout_ext.rl.trainer import Trainer
    from tests.extension.test_sampling import boundary

    r = rollout(worker_study, store, monkeypatch)
    app, keys = boundary(r.s.service, "study", r.write, r.s.reader, ["tree"])
    with httpx.Client(transport=httpx.WSGITransport(app=app), base_url="https://strategy.invalid") as http:
        client = Client(http, keys["tree"])
        query = dict(search="tree", key="batch")
        (item,) = client.strategy("poll", **query)
        trainer = Trainer(store)
        decision = trainer.commit(item, "seq", 110, 8)
        assert client.strategy("poll", **query) == [item]
        with pytest.raises(Conflict):
            trainer.commit(dict(item, delivery="remapped"), "seq", 110, 10)
        with ThreadPoolExecutor(3) as workers:
            assert (
                list(workers.map(lambda _: client.strategy("ack", **query, **decision), range(3)))
                == [decision] * 3
            )
        with pytest.raises(SubmissionConflict):
            client.strategy("ack", **query, delivery=item["delivery"], decision=dict(outcome="consumed"))
        assert not client.strategy("poll", **query)
        (pending,) = Trainer(store).pending()
        trainer.confirm(client.strategy("ack", **query, **pending))
        assert not trainer.pending() and not trainer.queue()
        spec = dict(
            search="tree",
            key="next",
            tasks=[dict(input=r.bundle.digest)],
            parameters={k: r.bundle.manifest["run"][k] for k in ("model", "options")},
            outputs=["trajectory", "policy"],
            policy={"inserted_loss": True},
        )
        reply = client.strategy("submit", **spec)
        assert client.strategy("submit", **spec) == reply
        with pytest.raises(SubmissionConflict):
            client.strategy("submit", **(spec | {"policy": {}}))


def test_binding_conflict(worker_study, store, monkeypatch):
    from sprout_ext.rl.policy import register_load

    r = rollout(worker_study, store, monkeypatch)
    frozen = r.feed.poll(r.s.reader)
    args = store, "study", "example-model", "beta", "a" * 64, "seq"
    for step in (True, 1.0, "100", -1):
        with pytest.raises(ValueError):
            register_load(*args, step)
    assert register_load(*args, 101)
    assert not register_load(*args, 0)
    assert not register_load(*args, 101)
    assert r.feed.poll(r.s.reader) == frozen
    (other,) = another(r, "other").poll(r.s.reader)
    token = json.loads(other["payload"])["policy"]["generated"][1]
    assert token["reason"] == "conflicting" and token["policy_step"] is None


def test_selection():
    from sprout_ext.rl.policy import summary
    from sprout_ext.rl.trainer import decide

    token = dict(model="m", sequence="seq", origin="generated", policy_step=100, reason=None, loss_mask=1)
    ignored = [dict(token, origin="inserted", policy_step=140), dict(token, loss_mask=0, policy_step=None)]
    assert decide(summary(ignored), "seq", 110, 8, reject_unknown=True) is None
    valid = summary([token, *ignored, dict(token, policy_step=103)])
    assert not valid["has_unknown_policy"] and valid["count"] == 2
    assert decide(valid, "seq", 110, 10) == {"outcome": "consumed"}
    assert decide(valid, "reset", 110, 10, reject_unknown=True)["reason"] == "different_sequence"
    assert decide(valid, "seq", 102, 0, reject_unknown=True) is None
    mixed = summary([token, dict(token, model="other")])
    assert mixed["min_policy_step"] is mixed["max_policy_step"] is None
    assert decide(mixed, "seq", 110, 0, reject_unknown=True)["reason"] == "different_sequence"
    assert decide(summary([dict(token, policy_step=0)]), "seq", 0, 0) == {"outcome": "consumed"}


def test_evidence_faults():
    from sprout_ext.rl.policy import _probabilities, _versions

    assert _versions({}, 1) == [(None, "missing")]
    assert _versions({"weight_version": "x", "weight_versions": [dict(version="y", start=0, end=1)]}, 1) == [
        (None, "conflicting")
    ]
    for field in (
        {"bytes": [120]},
        {"token_id": 6},
        {"logprob": None},
        {"index": 1},
        {"logprob": float("nan")},
    ):
        row = dict(token="a", token_id=5, logprob=0) | field
        assert _probabilities(dict(logprobs=dict(content=[row]), message=dict(content="a")), [5]) is None


def test_restart(worker_study, store, monkeypatch, cluster):
    from contextlib import closing

    from sprout_ext.coord.service import Service
    from sprout_ext.coord.store import Store
    from sprout_ext.rl.trainer import Trainer

    r = rollout(worker_study, store, monkeypatch)
    token = worker_study.reader
    (item,) = r.feed.poll(token)
    trainer = Trainer(store)
    receipt = trainer.commit(item, "seq", 110, 8)
    assert receipt["decision"] == {"outcome": "dropped_stale", "lag": 10}
    store.close()
    cluster.stop()
    cluster.start()
    with closing(Store(cluster.directory)) as db:
        trainer = Trainer(db)
        feed = Sampling(Service(db, worker_study.keys), r.scope, scoped=True)
        assert feed.poll(token) == [item] and trainer.pending() == [receipt]
        assert trainer.commit(item, "seq", 110, 10) == receipt
        assert feed.receipt(token, **receipt) == receipt
        with pytest.raises(Conflict):
            trainer.confirm(dict(receipt, decision=dict(outcome="consumed")))
    cluster.stop()
    cluster.start()
    with closing(Store(cluster.directory)) as db:
        trainer = Trainer(db)
        feed = Sampling(Service(db, worker_study.keys), r.scope, scoped=True)
        assert not feed.poll(token)
        (saved,) = trainer.pending()
        trainer.confirm(feed.receipt(token, **saved))
        assert not trainer.pending() and not trainer.queue()
        assert trainer.commit(item, "seq", 110, 10) is None
        print("restart=2 pending=0 stale=1 queue=0 replay=0")


@pytest.mark.parametrize("fault", ["bad_plain", "reasoning", "bad_reasoning", "bad_answer"])
def test_reasoning_bytes(worker_study, store, monkeypatch, fault):
    from sprout_ext.rl.trainer import Trainer

    r = rollout(worker_study, store, monkeypatch, fault)
    items = r.feed.poll(r.s.reader)
    trainer = Trainer(store)
    for item in items:
        trainer.commit(item, "seq", 110, 10)
    issues = list(r.feed.issues(r.s.reader).values())
    print(f"{fault} issues={issues} deliveries={len(items)} queue={len(trainer.queue())}")
    valid = fault == "reasoning"
    assert issues == ([] if valid else ["generated alignment"])
    assert len(items) == len(trainer.queue()) == int(valid)


def test_independent_consumers(worker_study, store, monkeypatch):
    import secrets

    from sprout_ext.coord.service import Forbidden, Principal, Service
    from sprout_ext.rl.policy import Policy
    from sprout_ext.rl.trainer import Trainer

    r = rollout(worker_study, store, monkeypatch)
    token = r.s.reader
    (first,) = r.feed.poll(token)
    other = replace(r.scope, consumer="second")
    secret = secrets.token_urlsafe(32)
    service = Service(store, {Principal(other.consumer, "reader", "study"): secret})
    second = service.login(secret)[1]
    feed = Sampling(service, other, scoped=True)
    with store.transaction() as db:
        request_result(db, other, r.task.task_id, policy=Policy())
    assert feed.publish(second) == 1
    before = r.s.results(), r.book.entries(first["result"]), r.book.balance()
    trainer = Trainer(store)
    drop = trainer.commit(first, "seq", 110, 8)
    assert drop["decision"] == dict(outcome="dropped_stale", lag=10)
    trainer.confirm(r.feed.receipt(token, **drop))
    assert not r.feed.poll(token) and not trainer.queue()
    (item,) = feed.poll(second)
    assert item["result"] == first["result"] and item["payload"] == first["payload"]
    with pytest.raises(Forbidden):
        feed.receipt(second, **drop)
    assert feed.poll(second) == [item]
    keep = trainer.commit(item, "seq", 110, 10)
    assert keep["decision"] == dict(outcome="consumed")
    trainer.confirm(feed.receipt(second, **keep))
    assert not feed.poll(second) and trainer.queue() == [item]
    assert before == (r.s.results(), r.book.entries(first["result"]), r.book.balance())
    (after,) = another(r, "verify").poll(token)
    assert after["payload"] == first["payload"]
    print("A=dropped_stale cross=forbidden B=consumed queue=1 same_payload=True ledger_unchanged=True")


def test_initial_revision_survives_late_registration(worker_study, store, monkeypatch):
    from sprout_ext.rl.policy import register_load

    r = rollout(worker_study, store, monkeypatch, "late_score")
    reader = r.s.reader
    (first,) = r.feed.poll(reader)
    (before,) = json.loads(first["payload"])["policy"]["insertions"]
    assert before["revision"] and before["scorer_version"] == "late"
    assert before["scorer_step"] is None and before["scorer_reason"] == "unregistered"

    assert register_load(store, "study", "example-model", "late", "c" * 64, "seq", 160)
    (second,) = another(r, "after-registration").poll(reader)
    (after,) = json.loads(second["payload"])["policy"]["insertions"]
    assert r.feed.poll(reader) == [first]
    assert first["delivery"] != second["delivery"]
    assert before["revision"] == after["revision"] and before["logprobs"] == after["logprobs"]
    print("same revision, old replay unchanged, steps:", before["scorer_step"], after["scorer_step"])
    assert after["scorer_step"] is None
    assert after == before


def test_masked_generation_preserves_positions(worker_study, store, monkeypatch):
    r = rollout(worker_study, store, monkeypatch)
    (item,) = r.feed.poll(r.s.reader)
    original = json.loads(item["payload"])
    call = original["calls"][0]["call"]
    (masked,) = another(r, "masked", masked_calls=[call]).poll(r.s.reader)
    payload = json.loads(masked["payload"])
    assert payload["calls"] == original["calls"]
    assert payload["policy"]["generated"] == [dict(t, loss_mask=0) for t in original["policy"]["generated"]]
    assert payload["policy"]["summary"]["count"] == 0
    assert payload["policy"]["summary"]["min_policy_step"] is None
    assert r.feed.poll(r.s.reader) == [item]


@pytest.mark.parametrize("fault", ["missing", "other_id", "length", "text", "stop_bytes", "prefix_bytes"])
def test_trimmed_stop_requires_exact_evidence(fault):
    from sprout_ext.rl.policy import _probabilities

    stop = "<|im_end|>"
    rows = [dict(token=t, bytes=list(t.encode()), logprob=-0.25) for t in ["a", stop]]
    choice = dict(
        finish_reason="stop", matched_stop=7, message=dict(content="a"), logprobs=dict(content=rows)
    )
    if fault == "missing":
        choice.pop("matched_stop")
    elif fault == "other_id":
        choice["matched_stop"] = 6
    elif fault == "length":
        choice["finish_reason"] = "length"
    elif fault == "text":
        rows[-1]["token"] = "x"
    elif fault == "stop_bytes":
        rows[-1]["bytes"] = [120]
    else:
        rows[0]["bytes"] = [120]
    assert _probabilities(choice, [6, 7]) is None
