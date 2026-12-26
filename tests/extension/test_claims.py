"""M1d local checks with M1c submissions and a private PostgreSQL cluster per case."""

import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from threading import Barrier, Event

import psycopg
import pytest

from sprout_ext.coord.client import initialize_submissions, read_input, reopen, submit
from sprout_ext.coord.leases import LeaseLost, Leases, Watchdog, hold_expired, install
from sprout_ext.coord.service import Forbidden, Principal, Service, Unauthorized
from sprout_ext.coord.store import Store
from sprout_ext.host.inputs import pack_task

SOURCE = Path(__file__).parents[1] / "fixtures/harbor/shell-task"


class Study:
    def __init__(self, store):
        initialize_submissions(store)
        with store.transaction() as db:
            install(db)
            db.execute("CREATE TABLE output (body TEXT)")
        self.keys = {
            Principal(name, role, "study"): secrets.token_urlsafe(32)
            for name, role in (
                ("A", "worker"),
                ("B", "worker"),
                ("writer", "submitter"),
                ("reader", "reader"),
            )
        }
        self.service = Service(store, self.keys)
        self.tokens = {p.subject: self.service.login(k)[1] for p, k in self.keys.items()}
        self.bundle = pack_task(
            SOURCE,
            model="openai/scripted",
            platform="linux/amd64",
            message=b"first",
            resolve=lambda *_: "docker.io/library/python@sha256:" + "a" * 64,
        )
        self.task = self.submit("root").task_id
        self.budget = True
        self.leases = Leases(self.service, self.admit)

    def admit(self, db, session, task):
        return (
            self.budget
            and task.digest == self.bundle.digest
            and session.principal.experiment == task.experiment
        )

    def submit(self, key):
        return submit(self.service, self.tokens["writer"], "study", key, self.bundle)

    def states(self):
        return [t.state for t in reopen(self.service, self.tokens["reader"], "study")]

    def claim(self):
        return self.leases.claim(self.tokens["A"], "study", self.task, "pull")


@pytest.fixture
def study(store):
    return Study(store)


def race(store, study, calls):
    barrier = Barrier(len(calls))
    connections = set()

    class Concurrent(Service):
        @contextmanager
        def authorized(self, token, *, role, experiment):
            with super().authorized(token, role=role, experiment=experiment) as auth:
                connections.add(auth[0].info.backend_pid)
                barrier.wait(timeout=5)
                yield auth

    server = Leases(Concurrent(store, study.keys), study.admit)

    def run(call):
        try:
            return call(server)
        except LeaseLost:
            return "rejected"

    with ThreadPoolExecutor(len(calls)) as pool:
        results = list(pool.map(run, calls))
    assert len(connections) == len(calls)
    return results


def test_claim_race(store, study):
    assert study.states() == ["queued"]

    def pull(name):
        return lambda server: server.claim(study.tokens[name], "study", study.task, "pull")

    grants = race(store, study, [pull("A"), pull("B")])
    assert grants.count(None) == 1
    winner = "AB"[1 - grants.index(None)]
    grant = grants["AB".index(winner)]
    assert grant.expires_at - grant.server_time == 600
    assert study.states() == ["leased"]
    lease = grant.lease
    assert lease.generation == 1 and lease.token not in repr(grant)
    bearer = study.tokens[winner]
    with study.leases.writing(bearer, lease) as db:
        assert read_input(db, "study", study.task).payload == study.bundle.payload
    assert study.leases.finish(bearer, lease, "result-1") == lease.attempt
    assert study.states() == ["finished"]
    print(f"study/root task={study.task[:8]} digest={study.bundle.digest[:15]} connections=2")
    print(f"winner={winner} grants=1 generation=1 seconds=600 input=verified")
    print("reopen=queued,leased,finished receipts=1")


def test_reply_recovery(study, store, cluster):
    bearer = study.tokens["A"]
    first = study.claim()
    store.close()
    cluster.stop()
    cluster.start()
    restarted = Store(cluster.directory)
    try:
        server = Leases(Service(restarted, study.keys), study.admit)
        replay = server.claim(bearer, "study", study.task, "pull")
        assert first.lease == replay.lease and first.expires_at == replay.expires_at
        lease = first.lease

        def renew(server):
            return server.renew(bearer, lease, 1)

        left, right = race(restarted, study, [renew, renew])
        retry = renew(server)
        assert left.sequence == right.sequence == retry.sequence == 1
        assert left.expires_at == right.expires_at == retry.expires_at > first.expires_at
        assert server.renew(bearer, lease, 2).sequence == 2
        with pytest.raises(ValueError):
            renew(server)
        print("restart=postgres claim=same renewal_connections=2 sequence=1 retries=stable older=denied")
    finally:
        restarted.close()


def test_independent_finishes(study, store, socket_dir):
    bearer = study.tokens["A"]
    lease = study.claim().lease

    def finish(digest):
        return lambda server: server.finish(bearer, lease, digest)

    results = race(store, study, [finish("left"), finish("right")])
    assert results.count("rejected") == results.count(lease.attempt) == 1
    winner = ["left", "right"][results.index(lease.attempt)]
    store.close()
    restarted = Store(socket_dir)
    try:
        service = Service(restarted, study.keys)
        server = Leases(service, study.admit)
        assert server.finish(bearer, lease, winner) == lease.attempt
        assert reopen(service, study.tokens["reader"], "study")[0].state == "finished"
        with restarted.transaction() as db:
            assert db.execute("SELECT result_digest FROM task_leases").fetchall() == [(winner,)]
        assert_fenced(server, bearer, lease)
        print(f"connections=2 accepted={winner} rejected=1 replay=same after_restart=finished")
    finally:
        restarted.close()


def assert_fenced(leases, bearer, lease, error=LeaseLost):
    with pytest.raises(error):
        leases.renew(bearer, lease, 1)
    with pytest.raises(error):
        leases.finish(bearer, lease, "late")
    with pytest.raises(error), leases.writing(bearer, lease):
        pytest.fail("writer entered")


def test_session_and_generation(study, store):
    a = study.tokens["A"]
    lease = study.claim().lease
    for changed in (
        dict(generation=0),
        dict(generation=2),
        dict(token="wrong"),
        dict(attempt="wrong"),
        dict(task="other"),
    ):
        assert_fenced(study.leases, a, replace(lease, **changed))
    assert_fenced(study.leases, study.tokens["B"], lease)
    assert_fenced(study.leases, study.tokens["reader"], lease, Forbidden)
    with pytest.raises(Forbidden):
        study.leases.claim(a, "other", study.task, "pull")
    fresh = study.service.login(study.keys[Principal("A", "worker", "study")])[1]
    assert_fenced(study.leases, a, lease, Unauthorized)
    assert_fenced(study.leases, fresh, lease)
    assert study.leases.claim(fresh, "study", study.task, "pull") is None
    with store.transaction() as db:
        assert db.execute("SELECT sequence,result_digest FROM task_leases").fetchall() == [(0, None)]
    print("wrong_owner,token,task,attempt,generation,role,epoch=denied renewals=0 winner=none")


def test_expiry(study, store):
    a = study.tokens["A"]
    lease = study.claim().lease
    with study.leases.writing(a, lease) as db:
        db.execute("INSERT INTO output VALUES ('kept')")
    with store.transaction() as db:
        assert not hold_expired(db, "study", study.task)
        db.execute("UPDATE task_leases SET expires_at=EXTRACT(EPOCH FROM clock_timestamp())+0.5")
    with pytest.raises(LeaseLost), study.leases.writing(a, lease) as db:
        db.execute("INSERT INTO output VALUES ('late')")
        db.execute("SELECT pg_sleep(0.55)")
    assert_fenced(study.leases, a, lease)
    with pytest.raises(LeaseLost):
        study.claim()
    assert study.leases.claim(study.tokens["B"], "study", study.task, "another") is None
    with store.transaction() as db:
        assert hold_expired(db, "study", study.task)
        assert db.execute("SELECT * FROM output").fetchall() == [("kept",)]
        assert db.execute("SELECT generation,result_digest FROM task_leases").fetchall() == [(1, None)]
    assert study.states() == ["held"]
    assert study.leases.claim(study.tokens["B"], "study", study.task, "again") is None
    print("expired=held generation=1 kept=1 late=rolled_back retries=0")


def test_admission_and_cancellation(study, store):
    a = study.tokens["A"]
    assert study.leases.claim(a, "study", "unknown", "pull") is None
    study.budget = False
    assert study.claim() is None
    assert study.states() == ["queued"]
    study.budget = True
    lease = study.claim().lease
    other = study.submit("other")
    with pytest.raises(ValueError):
        study.leases.claim(a, "study", other.task_id, "pull")
    study.budget = False
    assert_fenced(study.leases, a, lease)
    study.budget = True
    with store.transaction() as db:
        db.execute("UPDATE submitted_tasks SET state='cancel_requested'")
    assert_fenced(study.leases, a, lease)
    assert study.claim() is None
    assert study.leases.claim(a, "study", other.task_id, "other") is None
    assert study.states() == ["cancel_requested"] * 2
    print("missing=denied budget=denied reused_key=conflict cancellation=blocks_queued_and_leased")


def test_independent_roots(study, store):
    slow = study.claim()
    a = study.tokens["A"]
    fast = [study.submit(key) for key in ("fast1", "fast2")]
    with store.transaction() as db, ThreadPoolExecutor(1) as pool:
        db.execute("SELECT FROM submitted_tasks WHERE task_id=%s FOR UPDATE", (slow.lease.task,))

        def complete(task):
            grant = study.leases.claim(a, "study", task.task_id, task.task_id)
            return study.leases.finish(a, grant.lease, "done")

        receipts = [pool.submit(complete, task).result(timeout=4) for task in fast]
        assert len(set(receipts)) == 2
    assert study.states() == ["leased", "finished", "finished"]
    print("slow=locked fast_receipts=2 reopen=leased,finished,finished")


def test_waiting_writer(study, store):
    a = study.tokens["A"]
    lease = study.claim().lease
    with ThreadPoolExecutor(1) as pool:
        with store.transaction() as db:
            db.execute("SELECT FROM submitted_tasks FOR UPDATE")
            db.execute("UPDATE task_leases SET expires_at=EXTRACT(EPOCH FROM clock_timestamp())+0.5")
            renewal = pool.submit(study.leases.renew, a, lease, 1)
            until = time.monotonic() + 3
            while not db.execute(
                "SELECT 1 FROM pg_locks WHERE pg_backend_pid()=ANY(pg_blocking_pids(pid))"
            ).fetchone():
                time.sleep(0.01)
                assert time.monotonic() < until
            db.execute("SELECT pg_sleep(0.55)")
        with pytest.raises(LeaseLost):
            renewal.result(timeout=3)
    print("blocked_renewal=observed after_lock=expired renewal=denied")


def test_watchdog(study):
    first = study.claim()
    local = [10.0]
    stops = []
    watch = Watchdog(first, 10, lambda: stops.append(local[0]), clock=lambda: local[0])
    try:
        local[0] = 47
        ack = study.leases.renew(study.tokens["A"], first.lease, 1)
        assert watch.acknowledge(ack, 40)
        assert not watch.acknowledge(first, 10)
        assert not watch.acknowledge(replace(ack, lease=replace(ack.lease, attempt="other")), 45)
        lost = study.leases.renew(study.tokens["A"], first.lease, 2)
        assert lost.expires_at > ack.expires_at
        local[0] = 579.99
        assert watch.running()
        local[0] = 580
        assert not watch.acknowledge(lost, 70)
        watch.lost()
        assert stops == [580] and not watch.running()
        print("ack_send=40 ack_received=47 dropped_sequence=2 stop=580 callbacks=1")
    finally:
        watch.close()


def test_watchdog_failure(study, monkeypatch):
    grant = study.claim()
    stopped = Event()
    watch = Watchdog(grant, time.monotonic(), stopped.set)

    def fail(timer):
        raise RuntimeError("no timer")

    monkeypatch.setattr("sprout_ext.coord.leases.Timer.start", fail)
    sent = time.monotonic()
    renewed = study.leases.renew(study.tokens["A"], grant.lease, 1)
    assert not watch.acknowledge(renewed, sent)
    assert stopped.is_set() and not watch.running()
    print("timer_start=failed stop=signalled running=false")


def test_stop_signal(study):
    grant = study.claim()
    stopped = Event()
    with pytest.raises(LeaseLost):
        Watchdog(grant, time.monotonic() - 540, stopped.set)
    assert stopped.is_set()
    stopped.clear()
    watch = Watchdog(grant, time.monotonic(), stopped.set)
    watch.lost()
    assert stopped.is_set() and not watch.running()
    stopped.clear()
    watch = Watchdog(grant, time.monotonic() - 539.5, stopped.set)
    assert stopped.wait(timeout=3) and not watch.running()
    print("late_claim=denied explicit_loss=immediate autonomous_timer=stopped")


def test_disconnect(study, store):
    a = study.tokens["A"]
    lease = study.claim().lease
    with pytest.raises(psycopg.OperationalError), study.leases.writing(a, lease) as db:
        db.execute("INSERT INTO output VALUES ('interrupted')")
        db.execute("SELECT pg_terminate_backend(pg_backend_pid())")
    with study.leases.writing(a, lease) as db:
        assert db.execute("SELECT * FROM output").fetchall() == []
    with store.transaction() as db:
        assert db.execute("SELECT count(*) FROM task_leases").fetchone() == (1,)
    print("connection=lost uncommitted_rows=0 surviving_leases=1")


def test_session_deadline(study, store):
    a = study.tokens["A"]
    with store.transaction() as db:
        db.execute("UPDATE sessions SET expires_at=EXTRACT(EPOCH FROM now())::bigint+45 WHERE subject='A'")
    assert study.claim() is None
    with store.transaction() as db:
        db.execute("UPDATE sessions SET expires_at=EXTRACT(EPOCH FROM now())::bigint+300 WHERE subject='A'")
    grant = study.claim()
    assert 290 < grant.expires_at - grant.server_time < 310
    assert study.leases.renew(a, grant.lease, 1).expires_at == grant.expires_at
    with store.transaction() as db:
        db.execute("UPDATE sessions SET expires_at=0 WHERE subject='A'")
    assert_fenced(study.leases, a, grant.lease, Unauthorized)
    print("short_session=denied renewal=capped expired_session=denied")


def test_stale_finish(study, store):
    a = study.tokens["A"]
    lease = study.claim().lease
    results = race(
        store,
        study,
        [
            lambda server: server.finish(a, replace(lease, generation=0), "stale"),
            lambda server: server.finish(a, lease, "valid"),
        ],
    )
    assert results == ["rejected", lease.attempt]
    with store.transaction() as db:
        assert db.execute("SELECT result_digest FROM task_leases").fetchall() == [("valid",)]
    print("connections=2 generation_0=rejected generation_1=valid")
