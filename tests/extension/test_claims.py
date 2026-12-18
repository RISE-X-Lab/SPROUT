"""Local UC-1 checks using the single-owner SQLite service and synthetic workers."""

import secrets
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier, Event

import pytest

from sprout_ext.leases import LeaseLost, Leases, Watchdog, install, status
from sprout_ext.service import Forbidden, Principal, Service, Unauthorized
from sprout_ext.store import Store


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def keys():
    return {
        Principal(name, role, "exp"): secrets.token_urlsafe(32)
        for name, role in (("A", "worker"), ("B", "worker"), ("reader", "reader"))
    }


@pytest.fixture
def service(store, keys, clock):
    with store.transaction() as db:
        install(db)
        db.execute("CREATE TABLE output (body TEXT)")
    return Service(store, keys, clock=clock)


def login(service, keys, name):
    return service.login(next(key for p, key in keys.items() if p.subject == name))[1]


def admit(db, session, task):
    assert db.in_transaction and session.principal.experiment == "exp"
    return task in {"root", "other"}


@pytest.fixture
def leases(service, clock):
    return Leases(service, admit, clock=clock)


def test_one_claim_and_one_result(store, db_path, leases, service, keys, clock):
    tokens = {name: login(service, keys, name) for name in ("A", "B")}
    barrier = Barrier(2)

    def race(name):
        barrier.wait(timeout=5)
        return leases.claim(tokens[name], "exp", "root", "pull")

    with ThreadPoolExecutor(2) as pool:
        grants = dict(zip(tokens, pool.map(race, tokens), strict=True))
    (winner,) = [name for name, grant in grants.items() if grant is not None]
    grant = grants[winner]
    bearer = tokens[winner]
    lease = grant.lease
    assert grant.expires_at == 1600
    print("exp/root", winner, "generation", lease.generation, "interval", grant.server_time, grant.expires_at)
    with store.transaction() as db:
        assert db.execute(
            "SELECT subject, generation, claimed_at, expires_at FROM task_leases"
        ).fetchall() == [(winner, 1, 1000, 1600)]
    store.close()
    reopened = Store(db_path)
    try:
        resumed = Leases(Service(reopened, keys, clock=clock), admit, clock=clock)
        clock.now += 30
        replay = resumed.claim(bearer, "exp", "root", "pull")
        assert replay.lease == lease and replay.expires_at == 1600
        assert resumed.renew(bearer, lease).expires_at == 1630
        clock.now = 1601
        receipt = resumed.finish(bearer, lease, "result-1")
        assert resumed.finish(bearer, lease, "result-1") == receipt == lease.attempt
        with pytest.raises(LeaseLost):
            resumed.finish(bearer, lease, "result-2")
        with pytest.raises(LeaseLost):
            resumed.renew(bearer, lease)
        assert resumed.claim(bearer, "exp", "root", "again") is None
        with reopened.transaction() as db:
            assert db.execute("SELECT result_digest FROM task_leases").fetchall() == [("result-1",)]
    finally:
        reopened.close()
    assert lease.token not in repr(grant)
    assert lease.token.encode() not in db_path.read_bytes()


def test_preflight_and_scope(leases, service, keys):
    bearer = login(service, keys, "A")
    assert leases.claim(bearer, "exp", "ineligible", "pull") is None
    with pytest.raises(Forbidden):
        leases.claim(login(service, keys, "reader"), "exp", "root", "pull")
    with pytest.raises(Forbidden):
        leases.claim(bearer, "elsewhere", "root", "pull")
    assert leases.claim(bearer, "exp", "root", "pull")
    with pytest.raises(ValueError, match="changed task"):
        leases.claim(bearer, "exp", "other", "pull")


def assert_fenced(leases, bearer, lease, error=LeaseLost):
    with pytest.raises(error):
        leases.renew(bearer, lease)
    with pytest.raises(error):
        leases.finish(bearer, lease, "late")
    with pytest.raises(error), leases.writing(bearer, lease):
        pytest.fail("writer entered")


def test_session_and_attempt_fencing(leases, service, keys):
    bearer = login(service, keys, "A")
    lease = leases.claim(bearer, "exp", "root", "pull").lease
    for altered in (dict(token="wrong"), dict(attempt="wrong"), dict(generation=2), dict(task="other")):
        assert_fenced(leases, bearer, replace(lease, **altered))
    assert_fenced(leases, login(service, keys, "B"), lease)
    replacement = login(service, keys, "A")
    assert_fenced(leases, bearer, lease, Unauthorized)
    assert_fenced(leases, replacement, lease)
    assert leases.claim(replacement, "exp", "root", "pull") is None


def test_expiry_holds_attempt_without_retry(store, leases, service, keys, clock):
    bearer = login(service, keys, "A")
    lease = leases.claim(bearer, "exp", "root", "pull").lease
    with leases.writing(bearer, lease) as db:
        db.execute("INSERT INTO output VALUES ('kept')")
    clock.now = 1599.99
    with pytest.raises(LeaseLost), leases.writing(bearer, lease) as db:
        db.execute("INSERT INTO output VALUES ('late')")
        clock.now = 1600
    assert_fenced(leases, bearer, lease)
    with pytest.raises(LeaseLost):
        leases.claim(bearer, "exp", "root", "pull")
    assert leases.claim(login(service, keys, "B"), "exp", "root", "new") is None
    with store.transaction() as db:
        assert status(db, "exp", "root", now=clock()) == "held"
        assert db.execute("SELECT * FROM output").fetchall() == [("kept",)]
        assert db.execute("SELECT generation, expires_at, result_digest FROM task_leases").fetchall() == [
            (1, 1600, None)
        ]


def test_session_deadline_caps_renewal(leases, service, keys, clock):
    bearer = login(service, keys, "A")
    clock.now = 3950
    lease = leases.claim(bearer, "exp", "root", "pull").lease
    clock.now += 300
    assert leases.renew(bearer, lease).expires_at == 4600
    clock.now = 4600
    assert_fenced(leases, bearer, lease, Unauthorized)


def test_lost_renewal_reply(leases, service, keys, clock):
    bearer = login(service, keys, "A")
    grant = leases.claim(bearer, "exp", "root", "first")
    local = Clock()
    local.now = 10
    stops = []
    watch = Watchdog(grant, local(), lambda: stops.append(local()), clock=local)
    try:
        clock.now += 30
        acknowledged = leases.renew(bearer, grant.lease)
        local.now = 47  # sent at 40, seven seconds in transit
        assert watch.acknowledge(acknowledged, 40)
        assert not watch.acknowledge(grant, 10)
        assert not watch.acknowledge(acknowledged, 46)
        clock.now += 30
        lost = leases.renew(bearer, grant.lease)
        assert lost.expires_at == 1660
        local.now = 579.99
        assert watch.running()
        local.now = 580
        assert not watch.acknowledge(lost, 70)
        assert not watch.running()
        watch.lost()
        assert stops == [580]
        clock.now = 1631
        assert leases.claim(login(service, keys, "B"), "exp", "root", "second") is None
        with leases.writing(bearer, grant.lease):
            pass  # The server still honors the committed renewal.
        print("exp/root ack_sent=40 stopped=580 server_expiry=1660 (separate clocks)")
    finally:
        watch.close()


def test_watchdog_rejects_wrong_attempt_and_stops_on_rejection(leases, service, keys, clock):
    bearer = login(service, keys, "A")
    grant = leases.claim(bearer, "exp", "root", "first")
    stops = []
    watch = Watchdog(grant, clock(), lambda: stops.append(clock()), clock=clock)
    try:
        clock.now += 30
        other = leases.claim(bearer, "exp", "other", "second")
        assert not watch.acknowledge(other, clock())
        watch.lost()
        assert stops == [1030]
        assert not watch.running()
        assert not watch.acknowledge(leases.renew(bearer, grant.lease), clock())
    finally:
        watch.close()


def test_watchdog_short_or_delayed_claim(leases, service, keys, clock):
    bearer = login(service, keys, "A")
    grant = leases.claim(bearer, "exp", "root", "first")
    stopped = Event()
    with pytest.raises(LeaseLost):
        Watchdog(grant, clock() - 540, stopped.set, clock=clock)
    assert stopped.is_set()
    clock.now = 4550
    short = leases.claim(bearer, "exp", "other", "second")
    with pytest.raises(LeaseLost):
        Watchdog(short, clock(), stopped.set, clock=clock)


def test_timer_stops_without_polling(leases, service, keys):
    import time

    grant = leases.claim(login(service, keys, "A"), "exp", "root", "first")
    stopped = Event()
    sent = time.monotonic() - 539.9
    watch = Watchdog(grant, sent, stopped.set)
    try:
        assert stopped.wait(timeout=3)
        assert not watch.running()
    finally:
        watch.close()


def test_concurrent_finishes_leave_one_durable_receipt(store, db_path, leases, service, keys, clock):
    bearer = login(service, keys, "A")
    lease = leases.claim(bearer, "exp", "root", "first").lease
    barrier = Barrier(2)

    def finish(digest):
        barrier.wait(timeout=5)
        try:
            return leases.finish(bearer, lease, digest)
        except LeaseLost:
            return None

    with ThreadPoolExecutor(2) as pool:
        receipts = list(pool.map(finish, ["result-0", "result-1"]))
    assert receipts.count(None) == receipts.count(lease.attempt) == 1
    winner = f"result-{receipts.index(lease.attempt)}"
    assert_fenced(leases, bearer, lease)
    store.close()
    clock.now = 1700
    reopened = Store(db_path)
    try:
        resumed = Leases(Service(reopened, keys, clock=clock), admit, clock=clock)
        assert resumed.finish(bearer, lease, winner) == lease.attempt
        with reopened.transaction() as db:
            assert status(db, "exp", "root", now=clock()) == "finished"
            assert db.execute("SELECT result_digest FROM task_leases").fetchall() == [(winner,)]
        print("exp/root reopened", winner, "receipts=1")
    finally:
        reopened.close()
