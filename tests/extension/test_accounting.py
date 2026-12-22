"""UC-5 ledger tests. Each case uses a private cluster and one scripted worker."""

import secrets
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal as D
from pathlib import Path
from threading import Barrier

import pytest

from sprout_ext.client import initialize_submissions, submit
from sprout_ext.inputs import pack_task
from sprout_ext.leases import LeaseLost, hold_expired, install
from sprout_ext.ledger import Denied, FundedLeases, Ledger, Receipt
from sprout_ext.service import Principal, Service

RATES = {"input": D("0.01"), "output": D("0.02"), "cache": D("0.005"), "reasoning": D("0.03")}


def units(inputs=10, outputs=10, cache=0, reasoning=0):
    return dict(input=inputs, output=outputs, cache=cache, reasoning=reasoning)


class Study:
    def __init__(self, store):
        self.store = store
        initialize_submissions(store)
        with store.transaction() as db:
            install(db)
        worker = secrets.token_urlsafe(32)
        writer = secrets.token_urlsafe(32)
        self.service = Service(
            store,
            {
                Principal("worker", "worker", "study"): worker,
                Principal("writer", "submitter", "study"): writer,
            },
        )
        self.worker = self.service.login(worker)[1]
        self.writer = self.service.login(writer)[1]
        self.bundle = pack_task(
            Path(__file__).parents[1] / "fixtures/harbor/shell-task",
            model="openai/scripted",
            platform="linux/amd64",
            resolve=lambda *_: "docker.io/library/python@sha256:" + "a" * 64,
        )
        self.book = Ledger(store, "budget")
        self.book.open("study", D("1"), RATES)
        self.bound = units()
        self.leases = FundedLeases(self.service, lambda *_: True, self.book, lambda _: self.bound)

    def claim(self, key="root"):
        task = submit(self.service, self.writer, "study", key, self.bundle)
        return self.leases.claim(self.worker, "study", task.task_id, key).lease

    def reserve(self, lease, call="1", bound=None):
        return self.leases.reserve(self.worker, lease, call, units() if bound is None else bound)

    def check(self, confirmed, pending, available, *, frozen=False):
        view = self.book.balance()
        assert (view.confirmed, view.pending, view.available, view.frozen) == (
            D(confirmed),
            D(pending),
            D(available),
            frozen,
        )
        print(
            f"confirmed={view.confirmed:f} pending={view.pending:f} "
            f"available={view.available:f} frozen={frozen}"
        )
        return view


@pytest.fixture
def s(store):
    return Study(store)


def test_conversion(s):
    lease = s.claim()
    assert lease == s.claim()
    assert s.check("0", "0.30", "0.70").calls == {lease.attempt: 0}
    assert s.reserve(lease, bound=units(20, 30))
    assert not s.reserve(lease, bound=units(20, 30))
    with pytest.raises(Denied):
        s.reserve(lease, bound=units(1, 1))
    assert s.check("0", "0.80", "0.20").calls == {lease.attempt: 1}
    assert s.reserve(lease, "2", units(10, 5))
    s.check("0", "1", "0")
    print("hold=0.30 converted=0.80 increase=0.50 forwards=2 replay=0")


def test_exhaustion(s):
    lease = s.claim()
    with pytest.raises(Denied) as error:
        s.reserve(lease, bound=units(1, 50))
    assert not error.value.retryable
    s.check("0", "0.30", "0.70")
    assert s.reserve(lease, bound=units(20, 40))
    with pytest.raises(Denied):
        s.reserve(lease, "2")
    with pytest.raises(Denied):
        s.claim("blocked")
    with s.store.transaction() as db:
        assert db.execute("SELECT count(*) FROM task_leases").fetchone() == (1,)
        assert db.execute("SELECT count(*) FROM submitted_tasks WHERE state='queued'").fetchone() == (1,)
    assert s.check("0", "1", "0").calls == {lease.attempt: 1}
    print("claim rolled back, denied forwards=0 retryable=false")


@pytest.mark.parametrize("fault", ["output", "input", "extra", "negative", "float", "empty", "nan", "tariff"])
def test_bounds(s, fault):
    if fault in ("input", "output"):
        del s.bound[fault]
    elif fault == "extra":
        del s.bound["reasoning"]
    elif fault == "negative":
        s.bound["cache"] = -1
    elif fault == "float":
        s.bound["output"] = 1.5
    elif fault == "empty":
        s.bound = {}
    elif fault == "nan":
        s.bound["output"] = D("NaN")
    else:
        with pytest.raises(Denied):
            Ledger(s.store, "other").open("study", D("1"), {})
        with pytest.raises(Denied):
            s.book.open("study", D("1"), dict(RATES, input=D(0)))
        s.bound = units(1, 0)
    with pytest.raises(Denied):
        s.claim()
    assert not s.check("0", "0", "1").calls
    print(fault, "blocked before grant")


def test_receipts(s):
    lease = s.claim()
    a = lease.attempt
    for call in ("1", "2", "3"):
        assert s.reserve(lease, call)
    receipts = [
        (a, "1", Receipt("provider", D("0.12"), request_id="p1")),
        (a, "2", Receipt("usage", units=units(4, 2, 4, 1), request_id="p2")),
        (a, "3", Receipt("provider", D("0.12"), request_id="p3")),
    ]
    for attempt, call, receipt in receipts:
        assert s.book.settle(attempt, call, receipt) == "settled"
        assert s.book.settle(attempt, call, receipt) == "duplicate"
    rows = s.book.entries(a)
    assert {(a, row.call_id, row.receipt) for row in rows if row.receipt.source == "provider"} == {
        receipts[0],
        receipts[2],
    }
    assert rows[1].receipt == receipts[1][2]
    expected = {(a, "1"): D(".12"), (a, "2"): D(".04") + D(".04") + D(".02") + D(".03"), (a, "3"): D(".12")}
    assert {(a, r.call_id): r.actual for r in rows} == expected
    actual = sum(expected.values())
    assert s.check(actual, "0", D("1") - actual).calls == {a: 3}
    print("call 1=0.12 2=0.13 3=0.12 distinct=3 duplicates=3")


def test_conflict(s):
    lease = s.claim()
    assert s.reserve(lease)
    a = lease.attempt
    one = Receipt("provider", D(".10"), request_id="p1")
    two = Receipt("provider", D(".24"), request_id="p1")
    assert s.book.settle(a, "1", one) == "settled"
    assert s.book.settle(a, "1", two) == "conflict"
    assert s.book.settle(a, "1", two) == "duplicate"
    (row,) = s.book.entries(a)
    assert row.conflict and row.receipt == one and row.evidence == (one, two)
    s.check(".10", ".20", ".70")
    with pytest.raises(Denied):
        s.book.reconcile(a, "1", Receipt("provider", D(".11")))
    assert s.book.reconcile(a, "1", two)
    assert not s.book.reconcile(a, "1", two)
    assert s.book.settle(a, "1", one) == "duplicate"
    assert not s.book.entries(a)[0].conflict
    s.check(".24", "0", ".76")
    print("quarantined=1 reconciled=1 rows=1")


@pytest.mark.parametrize("source", ["child_total", "cumulative", "gateway.raw", "tap", "route_zero"])
def test_unattributed(s, source):
    lease = s.claim()
    assert s.reserve(lease)
    for _ in range(2):
        with pytest.raises(Denied):
            s.book.settle(lease.attempt, "1", Receipt(source, D("0") if source == "route_zero" else D(".5")))
    assert s.book.entries(lease.attempt)[0].actual is None
    s.check("0", ".30", ".70")
    print(source, "excluded twice")


def test_unknown_and_late(s):
    old = s.claim()
    assert s.reserve(old)
    unknown = Receipt("unknown", request_id="p1")
    assert s.book.settle(old.attempt, "1", unknown) == "pending"
    assert s.book.settle(old.attempt, "1", unknown) == "duplicate"
    with s.store.transaction() as db:
        db.execute("UPDATE task_leases SET expires_at=0 WHERE attempt=%s", (old.attempt,))
        assert hold_expired(db, "study", old.task)
    with pytest.raises(LeaseLost):
        s.reserve(old, "2")
    with pytest.raises(LeaseLost):
        s.leases.release_unused(s.worker, old)
    s.check("0", ".30", ".70")
    other = s.claim("replacement")
    assert s.reserve(other)
    assert s.book.settle(other.attempt, "1", Receipt("provider", D(".15"))) == "settled"
    s.leases.finish(s.worker, other, "scripted-result")
    s.check(".15", ".30", ".55")
    late = Receipt("usage", units=units(4, 3), request_id="p1")
    assert s.book.settle(old.attempt, "1", late) == "settled"
    assert s.book.entries(old.attempt)[0].evidence == (unknown, late)
    assert s.check(".25", "0", ".75").calls == {old.attempt: 1, other.attempt: 1}
    print("expired pending=0.30 sealed surrogate=0.15 original late=0.10")


def test_overage(s):
    lease = s.claim()
    assert s.reserve(lease)
    assert s.book.settle(lease.attempt, "1", Receipt("provider", D("1.25"))) == "settled"
    with pytest.raises(Denied):
        s.reserve(lease, "2")
    with pytest.raises(Denied):
        s.claim("blocked")
    s.check("1.25", "0", "0", frozen=True)
    print("excess=0.25 additional forwards=0")


def test_local(s):
    lease = s.claim()
    assert s.leases.inserted(s.worker, lease, "local")
    assert not s.leases.inserted(s.worker, lease, "local")
    assert s.check("0", ".30", ".70").calls == {lease.attempt: 0}
    assert s.book.entries(lease.attempt)[0].actual == 0
    assert s.leases.release_unused(s.worker, lease)
    assert not s.leases.release_unused(s.worker, lease)
    with pytest.raises(Denied):
        s.reserve(lease)
    s.check("0", "0", "1")
    print("inserted=1 upstream=0 unused hold released once")


def test_unresolved(s):
    lease = s.claim()
    assert s.reserve(lease)
    assert not s.leases.release_unused(s.worker, lease)
    with pytest.raises(Denied):
        s.book.settle(lease.attempt, "1", Receipt("usage", units={"input": 1}))
    with pytest.raises(Denied):
        s.book.settle(lease.attempt, "2", Receipt("provider", D(".1")))
    assert Ledger(s.store, "budget").balance().pending == D(".30")
    s.check("0", ".30", ".70")
    print("no receipt after dispatch, reopen retained pending")


def test_concurrent(s):
    leases = [s.claim("first"), s.claim("second")]
    barrier = Barrier(2)
    connections = set()

    def admit(db, *_):
        connections.add(db.info.backend_pid)
        barrier.wait(timeout=5)
        return True

    racing = FundedLeases(s.service, admit, s.book, lambda _: units())

    def reserve(lease):
        try:
            return racing.reserve(s.worker, lease, "1", units(20, 20))
        except Denied:
            return False

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(reserve, leases)) == [False, True]
    assert len(connections) == 2
    assert sum(s.check("0", ".90", ".10").calls.values()) == 1
    print("connections=2 holds=0.60 requests=2 admitted=1 denied=1")


def test_store_down(s):
    lease = s.claim()
    s.store.close()
    forwarded = []
    with pytest.raises(RuntimeError, match="closed"):
        if s.reserve(lease):
            forwarded.append(True)
    assert not forwarded
    print("store closed forwards=0")


def test_exact(s):
    price = D("0.00000000000000000000000000001")
    rates = {"input": price, "output": price}
    book = Ledger(s.store, "precision")
    book.open("study", D("1"), rates)
    rates["input"] = D("1")
    bounds = {"input": 1, "output": 2}
    leases = FundedLeases(s.service, lambda *_: True, book, lambda _: bounds)
    task = submit(s.service, s.writer, "study", "exact", s.bundle)
    lease = leases.claim(s.worker, "study", task.task_id, "exact").lease
    assert leases.reserve(s.worker, lease, "1", bounds)
    book.settle(lease.attempt, "1", Receipt("usage", units=bounds))
    view = book.balance()
    assert view.confirmed == D("3e-29") and view.available == D("0.99999999999999999999999999997")
    print(f"confirmed={view.confirmed:f} available={view.available:f}")


def test_expired_hold(s):
    lease = s.claim()
    assert not s.book.reconcile_unused(lease.attempt)
    with s.store.transaction() as db:
        db.execute("UPDATE task_leases SET expires_at=0 WHERE attempt=%s", (lease.attempt,))
    s.check("0", ".30", ".70")
    assert s.book.reconcile_unused(lease.attempt)
    assert not s.book.reconcile_unused(lease.attempt)
    s.check("0", "0", "1")
    print("expired unconverted hold retained until explicit reconciliation")


def test_conflicting_identity(s):
    lease = s.claim()
    assert s.reserve(lease)
    a = lease.attempt
    assert s.book.settle(a, "1", Receipt("unknown", request_id="p1")) == "pending"
    wrong = Receipt("provider", D(".01"), request_id="p2")
    assert s.book.settle(a, "1", wrong) == "conflict"
    s.check("0", ".30", ".70")
    right = Receipt("provider", D(".09"), request_id="p1")
    assert s.book.settle(a, "1", right) == "conflict"
    assert s.book.reconcile(a, "1", right)
    s.check(".09", "0", ".91")
    print("differing provider reference quarantined, adjudicated charge=0.09")


def test_smaller(s):
    lease = s.claim()
    with pytest.raises(Denied):
        s.reserve(lease, bound={"input": 1})
    s.check("0", ".30", ".70")
    assert s.reserve(lease, bound=units(2, 1))
    s.check("0", ".04", ".96")
    other = Ledger(s.store, "other")
    other.open("study", D(2), RATES)
    with pytest.raises(Denied):
        other.settle(lease.attempt, "1", Receipt("provider", D(".01")))
    assert other.balance().confirmed == 0
    s.check("0", ".04", ".96")
    print("incomplete request denied, smaller bound returned 0.26, cross-account receipt denied")
