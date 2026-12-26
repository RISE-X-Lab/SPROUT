"""UC-5, one private PostgreSQL cluster per task. No external transports."""

import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from decimal import Decimal as D
from threading import Barrier

import pytest

from sprout._run.events import RUN_FINISHED
from sprout._run.journal import JournalWriter
from sprout_ext.coord.leases import (
    HEARTBEAT_SECONDS,
    ISOLATION_SECONDS,
    LEASE_SECONDS,
    Grant,
    Lease,
    LeaseLost,
    hold_expired,
)
from sprout_ext.coord.ledger import Ledger, Receipt
from sprout_ext.host import worker
from sprout_ext.rl.history import Withheld
from tests.extension.test_accounting import RATES, Script, Study, units
from tests.extension.test_history import Lab, raw


class Experiment:
    def __init__(self, store, root):
        self.lab = Lab(store, root)
        study = self.lab.study
        worker.initialize_worker(store)
        self.store = store
        self.book = Ledger(store, "budget")
        self.book.open("study", D("1"), RATES)
        self.parent = "sealed-step-3"
        self.api = worker.Recovery(
            study.service, study.admit, self.book, lambda _: units(), parent=lambda *_: self.parent
        )
        self.token = self.lab.worker
        self.task = study.task
        self.first = self.api.claim(self.token, "study", self.task, "initial")

    def retry(self, key="again"):
        return self.api.reclaim(self.token, "study", self.task, key)

    def report(self, grant, kind="completed", score=1, error=None, **kwargs):
        evidence = worker.Evidence(
            kind,
            {"reward": score} if score is not None else None,
            error,
            "details" if error else None,
            "script log",
        )
        return self.api.report(self.token, grant.lease, evidence, **kwargs)

    def rows(self):
        return self.api.attempts(self.lab.reader, "study", self.task)

    def publish(self, grant):
        run = f"r{grant.lease.generation}"
        stream = self.lab.api.register(self.api, self.token, grant.lease, run)
        with JournalWriter(self.lab.path(run), run_id=run) as writer:
            raw(writer, 1)
            writer.emit(RUN_FINISHED, status="completed")
        self.lab.sender(stream).sync(self.token, closed=True)
        return stream


@pytest.fixture
def exp(store, tmp_path):
    return Experiment(store, tmp_path)


def test_lost_reply(exp, monkeypatch):
    import sprout_ext.coord.leases as authority

    first = exp.first
    old = first.lease
    losing = exp.publish(first)
    clock = first.server_time
    monkeypatch.setattr(authority, "_now", lambda db: clock)
    clock += 30
    lost = exp.api.renew(exp.token, old, 1)
    assert lost.expires_at == first.expires_at + 30
    clock = first.expires_at
    assert exp.retry() is None
    clock = lost.expires_at
    with exp.store.transaction() as db:
        assert hold_expired(db, "study", old.task)
    new = exp.retry()
    assert new.lease == exp.retry().lease
    assert new.lease.generation == 2 and new.lease.token != old.token and new.lease.attempt != old.attempt
    assert exp.api.claim(exp.token, "study", old.task, "initial") is None
    with pytest.raises(LeaseLost):
        exp.api.renew(exp.token, old, 2)
    with exp.store.transaction() as db:
        assert not hold_expired(db, "study", old.task)
    winning = exp.publish(new)
    assert exp.report(new) == exp.report(new) == "success"
    assert exp.report(first) == exp.report(first) == "late"
    assert exp.retry("more") is None
    with pytest.raises(Withheld):
        exp.lab.export(losing)
    assert len(exp.lab.export(winning).ids) == 1
    assert [r.attempt for r in worker.read_results(exp.lab.study.service, exp.lab.reader, "study")] == [
        new.lease.attempt
    ]
    old_row, winner = exp.rows()
    assert old_row["cause"] == "expired" and len(old_row["late"]) == 1
    assert old_row["late"][0]["log"] == "script log" and winner["cause"] == "success"
    print("initial expiry=600 committed expiry=630 reclaim@600=no reclaim@630=yes")
    print("generations=1,2 token=fresh winner=2 archived=1 old exports=0 winning records=1")


def test_funded_limit(exp):
    grants = [exp.first]
    for i in range(3):
        g = grants[-1]
        assert exp.report(g, "infrastructure", None, "ConnectionError", handback=True) == "infrastructure"
        with pytest.raises(LeaseLost):
            exp.api.reserve(exp.token, g.lease, "after", units())
        next_grant = exp.retry(str(i))
        if i < 2:
            grants.append(next_grant)
        else:
            assert next_grant is None
    assert [g.lease.generation for g in grants] == [1, 2, 3]
    assert len({g.lease.token for g in grants}) == 3
    rows = exp.rows()
    assert len(rows) == 3 and all(
        r["cause"] == "infrastructure" and r["evidence"]["log"] == "script log" for r in rows
    )
    assert exp.lab.study.states() == ["exhausted"]
    print("faults=3 generations=1,2,3 retired writes=0 attempts=3 fourth=denied state=exhausted")


def test_input_gate(exp):
    assert exp.report(exp.first, "infrastructure", None, "OSError", handback=True) == "infrastructure"
    exp.lab.study.budget = False
    assert exp.retry() is None
    exp.lab.study.budget = True
    exp.parent = None
    assert exp.retry() is None
    exp.parent = "different"
    assert exp.retry() is None
    exp.parent = "sealed-step-3"
    with exp.store.transaction() as db:
        db.execute("UPDATE submitted_tasks SET request_body='changed'")
    assert exp.retry() is None
    assert len(exp.rows()) == 1
    print("closed gate, absent parent, different step and changed request denied before grant")


def test_race(exp):
    exp.report(exp.first, "infrastructure", None, "OSError", handback=True)
    barrier = Barrier(2)

    def reclaim(key):
        barrier.wait()
        return exp.retry(key)

    with ThreadPoolExecutor(2) as pool:
        (g,) = [x for x in pool.map(reclaim, ["left", "right"]) if x]

        def finish(score):
            barrier.wait()
            return exp.report(g, score=score)

        assert set(pool.map(finish, [0, 1])) in ({"success", "late"}, {"unsuccessful", "late"})
    rows = exp.rows()
    assert len(rows) == 2 and len(rows[-1]["late"]) == 1
    assert len(worker.read_results(exp.lab.study.service, exp.lab.reader, "study")) == 1
    with pytest.raises(LeaseLost):
        exp.api.report(
            exp.token, replace(g.lease, token="wrong"), worker.Evidence("completed", {"reward": 1})
        )
    print("two pulls → one replacement, two outcomes → one winner and one archive, forged report rejected")


@pytest.mark.parametrize(
    ("kind", "score", "error", "expected"),
    [
        ("completed", 0, None, "unsuccessful"),
        ("configuration", None, "ValueError", "configuration"),
        ("unknown", None, None, "ambiguous"),
        ("infrastructure", 1, "ConnectionError", "ambiguous"),
        ("infrastructure", None, "ValueError", "configuration"),
        ("completed", 1, "RuntimeError", "ambiguous"),
        ("budget", None, None, "budget"),
    ],
)
def test_outcomes(exp, kind, score, error, expected):
    assert exp.report(exp.first, kind, score, error) == expected
    assert exp.retry() is None
    (row,) = exp.rows()
    assert row["cause"] == expected and row["evidence"]["exception_type"] == error
    assert row["evidence"]["log"] == "script log"
    (state,) = exp.lab.study.states()
    assert state == {"unsuccessful": "finished", "budget": "budget_exhausted"}.get(expected, "blocked")
    print(f"worker={kind} reward={score} exception={error} cause={expected} state={state} attempts=1")


def test_budget(exp):
    old = exp.first.lease
    assert exp.api.reserve(exp.token, old, "call", units(20, 30))
    exp.report(exp.first, "infrastructure", None, "OSError", handback=True)
    assert exp.retry() is None
    assert len(exp.rows()) == 1 and exp.book.balance().pending == D(".80")
    assert exp.lab.study.states() == ["budget_exhausted"]
    exp.book.settle(old.attempt, "call", Receipt("provider", D(".05")))
    assert exp.retry("new") is None
    print("limit=1.00 pending=0.80 required=0.30 replacement denied even after late settlement")


def test_late_charge(exp):
    old = exp.first.lease
    assert exp.api.reserve(exp.token, old, "a", units())
    assert exp.book.settle(old.attempt, "a", Receipt("unknown")) == "pending"
    exp.report(exp.first, "infrastructure", None, "OSError", handback=True)
    new = exp.retry()
    assert exp.api.reserve(exp.token, new.lease, "b", units())
    assert exp.book.settle(new.lease.attempt, "b", Receipt("provider", D(".15"))) == "settled"
    exp.report(new)
    assert exp.book.balance().pending == D(".30")
    late = Receipt("provider", D(".10"))
    assert [exp.book.settle(old.attempt, "a", late) for _ in range(2)] == ["settled", "duplicate"]
    view = exp.book.balance()
    assert view.calls == {old.attempt: 1, new.lease.attempt: 1}
    assert (view.confirmed, view.available, view.pending) == (D(".25"), D(".75"), 0)
    print("original pending=0.30 winner=0.15 late=0.10 duplicate=0 confirmed=0.25 available=0.75")


def test_unacknowledged(exp):
    assert exp.report(exp.first, "infrastructure", None, "OSError") == "infrastructure"
    with pytest.raises(LeaseLost):
        exp.api.finish(exp.token, exp.first.lease, "rejected")
    assert exp.retry() is None
    assert exp.report(exp.first) == "late"
    with exp.store.transaction() as db:
        db.execute("UPDATE task_leases SET expires_at=0")
    assert exp.retry().lease.generation == 2
    print("fault closed writes immediately, no clean handback, replacement waited for server expiry")


CHILD = [
    sys.executable,
    "-c",
    """import signal,time,pathlib
signal.signal(signal.SIGTERM,signal.SIG_IGN)
pathlib.Path("running").touch()
time.sleep(60)
""",
]
CLEAN = [sys.executable, "-c", "from pathlib import Path; Path('container-stopped').touch()"]


def wait_file(path):
    deadline = time.monotonic() + 15
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert path.exists()


def test_isolation(exp, tmp_path):
    assert (HEARTBEAT_SECONDS, ISOLATION_SECONDS, LEASE_SECONDS) == (30, 540, 600)
    start = time.monotonic()
    run = worker.Isolation(exp.first, start, tmp_path, CHILD, CLEAN)
    wait_file(run.path / "running")
    assert run.allowed()
    later = exp.api.renew(exp.token, exp.first.lease, 1)
    sent = time.monotonic()
    assert run.acknowledge(later, sent)
    assert not run.acknowledge(exp.first, start)
    assert not run.acknowledge(
        replace(later, sequence=2, server_time=later.server_time + 599), time.monotonic()
    )
    assert run.deadline == pytest.approx(sent + 540, abs=0.001, rel=0)
    stop = run.stop()
    assert not run.allowed() and stop["confirmed"] and stop["forced"]
    assert sent <= stop["group_at"] <= stop["containers_at"] < start + 600
    assert (run.path / "container-stopped").exists()
    assert not run.acknowledge(later, sent)
    print("heartbeat=30 isolation=540 lease=600 old and expired ACK ignored")
    print("ownership lost: admission closed group forced down and container confirmed before expiry")


def test_timeout(tmp_path):
    start = time.monotonic()
    grant = Grant(Lease("study", "task", 1, "attempt", "token"), 0, 65)
    run = worker.Isolation(grant, start, tmp_path, CHILD, CLEAN)
    wait_file(run.path / "running")
    wait_file(run.path / "stop.json")
    stop = run.stop()
    assert stop["confirmed"] and not run.allowed()
    assert start + 5 <= stop["group_at"] <= stop["containers_at"] < start + 65
    print("short grant=65 missing ACK deadline=send+5 group and container stopped within margin=60")


def test_worker_exit(tmp_path):
    code = """from sprout_ext.host.worker import Isolation, Grant, Lease, Path, time
import os,sys,json
run=Isolation(Grant(Lease('study','task',1,'attempt','token'),0,600),time.monotonic(),
              Path(sys.argv[1]),json.loads(sys.argv[2]),json.loads(sys.argv[3]))
while not (run.path/'running').exists(): time.sleep(.02)
os._exit(0)
"""
    subprocess.run(
        [sys.executable, "-c", code, str(tmp_path), json.dumps(CHILD), json.dumps(CLEAN)],
        check=True,
        timeout=20,
    )
    path = tmp_path / "root-attempt"
    wait_file(path / "stop.json")
    assert json.loads((path / "stop.json").read_text())["confirmed"]
    assert (path / "container-stopped").exists()
    print("worker exited without teardown, supervisor confirmed group and container exit")


def test_uncertain(store, tmp_path):
    s = Study(store)
    s.leases = worker.Recovery(s.service, lambda *_: True, s.book, lambda _: units(), parent=lambda *_: None)
    lease = s.claim()
    grant = s.leases.claim(s.worker, "study", lease.task, "root")
    run = worker.Isolation(
        grant, time.monotonic(), tmp_path, CHILD, [sys.executable, "-c", "raise SystemExit(1)"]
    )
    wait_file(run.path / "running")
    script = Script(s)
    with script.client, script.meter.gateway(s.worker, lease) as route:
        script.route = route
        script.replies.append({"prompt_tokens": 4, "completion_tokens": 2})
        assert script.send().status_code == 200
        assert (
            run.complete(s.leases, s.worker, worker.Evidence("infrastructure", None, "OSError"))
            == "cleanup_uncertain"
        )
        assert script.send().status_code >= 400 and len(script.calls) == 1
    assert not run.stop()["confirmed"]
    assert s.leases.reclaim(s.worker, "study", lease.task, "next") is None
    print("cleanup unconfirmed, attempt blocked, forwards before=1 after=0 replacements=0")


def test_handback(exp, tmp_path):
    paths = []
    for n in range(2):
        grant = exp.first if not n else exp.retry()
        run = worker.Isolation(grant, time.monotonic(), tmp_path, CHILD, CLEAN)
        paths.append(run.path)
        wait_file(run.path / "running")
        assert (
            run.complete(exp.api, exp.token, worker.Evidence("infrastructure", None, "OSError"))
            == "infrastructure"
        )
        assert (run.path / "container-stopped").exists()
    rows = exp.rows()
    assert len(set(paths)) == 2 and paths[0].exists()
    assert rows[0]["parent"] == rows[1]["parent"] == exp.parent
    assert all(row["stop"]["confirmed"] for row in rows)
    assert exp.book.balance().pending == 0
    print("confirmed handback: two fresh directories, same frozen parent, unused holds=0")


def test_heartbeat(exp, tmp_path, monkeypatch):
    run = worker.Isolation(exp.first, time.monotonic(), tmp_path, CHILD, CLEAN)
    wait_file(run.path / "running")
    renew = exp.api.renew
    calls = []

    def lose_reply(token, lease, seq):
        calls.append(seq)
        grant = renew(token, lease, seq)
        if len(calls) == 1:
            raise TimeoutError
        return grant

    monkeypatch.setattr(exp.api, "renew", lose_reply)
    initial = run.deadline
    assert not run.heartbeat(exp.api, exp.token) and run.deadline == initial
    assert run.heartbeat(exp.api, exp.token) and calls == [1, 1]
    exp.lab.study.budget = False
    with pytest.raises(LeaseLost):
        run.heartbeat(exp.api, exp.token)
    assert not run.allowed() and run.stop()["confirmed"]
    exp.lab.study.budget = True
    assert run.complete(exp.api, exp.token, worker.Evidence("completed", {"reward": 1})) == "late"
    assert exp.retry() is None
    assert exp.rows()[0]["cause"] is None
    print("lost ACK kept deadline, sequence=1 replayed, rejection stopped group, post-stop output archived")


def test_local_dispatch(store, tmp_path):
    s = Study(store)
    api = worker.Recovery(s.service, lambda *_: True, s.book, lambda _: units(), parent=lambda *_: None)
    s.leases = api
    lease = s.claim()
    grant = api.claim(s.worker, "study", lease.task, "root")
    run = worker.Isolation(grant, time.monotonic(), tmp_path, CHILD, CLEAN)
    wait_file(run.path / "running")
    s.leases = run.dispatch(api)
    script = Script(s)
    with script.client, script.meter.gateway(s.worker, lease) as route:
        script.route = route
        assert run.stop()["confirmed"]
        assert script.send().status_code >= 400 and not script.calls
    assert api.renew(s.worker, lease, 1).sequence == 1
    print("server lease still renewable, local admission closed before settlement, forwards=0")


def test_monitor(exp, tmp_path, monkeypatch):
    monkeypatch.setattr(worker, "HEARTBEAT_SECONDS", 0.05)
    run = worker.Isolation(
        exp.first, time.monotonic(), tmp_path, [sys.executable, "-c", "import time; time.sleep(.3)"], CLEAN
    )
    stop = run.monitor(exp.api, exp.token)
    assert stop["confirmed"] and not stop["forced"]
    with exp.store.transaction() as db:
        assert db.execute("SELECT sequence FROM task_leases").fetchone()[0] > 0
    assert run.complete(exp.api, exp.token, worker.Evidence("completed", {"reward": 0})) == "unsuccessful"
    assert exp.api.counts(exp.lab.reader, "study") == {"unsuccessful": 1}
    print("short heartbeat loop renewed, clean group exit, unsuccessful=1 infrastructure=0")


@pytest.mark.parametrize("cleanup", ["confirmed", "uncertain"])
@pytest.mark.parametrize("order", ["stop", "accept", "interrupted"])
def test_cutoff(store, tmp_path, monkeypatch, order, cleanup):
    """Hold an already reserved forward on either side of HTTPX transport acceptance."""
    from threading import Event

    import httpx

    study = Study(store)
    study.leases = api = worker.Recovery(
        study.service, lambda *_: True, study.book, lambda _: units(), parent=lambda *_: None
    )
    sent = time.monotonic()
    lease = study.claim()
    grant = api.claim(study.worker, "study", lease.task, "root")
    command = [sys.executable, "-c", "import pathlib,time; pathlib.Path('running').touch(); time.sleep(30)"]
    run = worker.Isolation(
        grant, sent, tmp_path, command, ["/bin/true" if cleanup == "confirmed" else "/bin/false"]
    )
    paused, resume = Event(), Event()
    original = httpx.Client.send

    def delay(client, request, *args, **kwargs):
        if client is not script.client and order == "stop":
            paused.set()
            assert resume.wait(10)
        return original(client, request, *args, **kwargs)

    def receive(request):
        if order != "stop":
            paused.set()
            assert resume.wait(10)
        if order == "interrupted":
            script.calls.append(request.headers["X-Client-Request-Id"])
            raise RuntimeError("no provider receipt")
        return script.receive(request)

    try:
        wait_file(run.path / "running")
        study.leases = run.dispatch(api)
        script = Script(study)
        script.replies.append({"cost_usd": "0.07"})
        monkeypatch.setattr(httpx.Client, "send", delay)
        script.meter._transport = httpx.MockTransport(receive)
        with (
            script.client,
            script.meter.gateway(study.worker, lease) as script.route,
            ThreadPoolExecutor(2) as pool,
        ):
            response = pool.submit(script.send)
            try:
                assert paused.wait(5) and run.allowed()
                (reserved,) = study.book.entries(lease.attempt)
                assert reserved.pending == reserved.reserved == D(".20")
                stopped = pool.submit(run.stop).result(5)
                assert stopped["confirmed"] == (cleanup == "confirmed")
                assert not run.allowed() and not response.done()
            finally:
                resume.set()
            status = response.result(5).status_code
        (row,) = study.book.entries(lease.attempt)
        assert row.call_id == reserved.call_id
        balance = study.book.balance()
        source = row.receipt.source if row.receipt else "none"
        print(f"first={order} cleanup={cleanup} reserved=0.20 stop_before_response=True")
        print(
            f"HTTP={status} forwards={len(script.calls)} confirmed={balance.confirmed:f} "
            f"pending={balance.pending:f} receipt={source} same_id=True"
        )
        if order == "stop":
            assert status == 403 and not script.calls and source == "unsent"
            assert row.actual == row.pending == balance.pending == balance.confirmed == 0
            assert balance.available == 1
        else:
            assert script.calls == [reserved.call_id]
            if order == "accept":
                assert status == 200 and source == "provider"
                assert row.actual == balance.confirmed == D(".07") and balance.pending == 0
            else:
                assert status == 503 and row.receipt is None and row.actual is None
                assert balance.confirmed == 0 and row.pending == balance.pending == D(".20")
    finally:
        run.stop()


def test_m2g_live_fence():
    from tests.extension import hosts

    hosts.configuration()
    with hosts.recovery("fence") as gate:
        t = gate.drop_acknowledgments()
        assert t["last_send"] < t["process"] < t["earliest"]
        assert t["last_send"] < t["container"] < t["earliest"]
        assert t["earliest"] < t["latest"] < t["replacement"]
        assert t["winners"] == t["archived"] == 1
        print("C6", json.dumps(t, sort_keys=True))


def test_m2g_live_costs():
    from tests.extension import hosts

    hosts.configuration()
    with hosts.recovery("costs") as gate:
        results = gate.charges()
        assert results["attempts"] == [3, 1, 1]
        assert results["forwards"] == results["ledger_calls"]
        assert results["sum"] == results["confirmed"]
        assert results["pending"] > 0
        print("C7", results)
