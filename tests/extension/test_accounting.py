"""UC-5 ledger tests. Each case uses a private cluster and one scripted worker."""

import secrets
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal as D
from pathlib import Path
from threading import Barrier

import pytest

from sprout_ext.coord.client import initialize_submissions, submit
from sprout_ext.coord.leases import LeaseLost, hold_expired, install
from sprout_ext.coord.ledger import Denied, FundedLeases, Ledger, Receipt
from sprout_ext.coord.service import Principal, Service
from sprout_ext.host.inputs import pack_task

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


def _dispute(s):
    lease = s.claim()
    assert s.reserve(lease)
    key = (lease.attempt, "1")
    first, chosen, late = [Receipt("provider", D(amount), request_id="p") for amount in (".10", ".12", ".29")]
    assert s.book.settle(*key, first) == "settled"
    assert s.book.settle(*key, chosen) == "conflict"
    return lease, key, chosen, late


def _denied_next(s, lease):
    try:
        return not s.reserve(lease, "2", units(5, 40))
    except Denied:
        return True


def test_lost_reply(s):
    lease, key, chosen, late = _dispute(s)
    assert s.book.reconcile(*key, chosen)
    assert s.book.settle(*key, late) == "conflict"
    s.check(".12", ".18", ".70")
    assert _denied_next(s, lease)
    changed = s.book.reconcile(*key, chosen)
    view = s.book.balance()
    denied = _denied_next(s, lease)
    print(
        f"old replay changed={changed} pending={view.pending} available={view.available} denied 0.85={denied}"
    )
    assert denied and not changed
    assert s.book.entries(lease.attempt)[0].conflict
    assert s.check(".12", ".18", ".70").calls == {lease.attempt: 1}


@pytest.mark.parametrize("kind", ["amount", "identity"])
@pytest.mark.parametrize("versioned", [False, True], ids=["write", "ack"])
def test_interleaved_dispute(s, kind, versioned):
    from threading import Event

    lease, key, chosen, late = _dispute(s)
    if kind == "identity":
        late = Receipt("unknown", request_id="different")
    args = {"revision": s.book.entries(lease.attempt)[0].revision} if versioned else {}
    assert s.book.reconcile(*key, chosen, **args)
    locked = Event()
    retrying = Event()
    connections = set()

    class Reporter(Ledger):
        def _lock(self, db, lease=None):
            rates = super()._lock(db, lease)
            connections.add(db.info.backend_pid)
            locked.set()
            assert retrying.wait(5)
            return rates

    class Reconciler(Ledger):
        def _lock(self, db, lease=None):
            connections.add(db.info.backend_pid)
            retrying.set()
            return super()._lock(db, lease)

    with ThreadPoolExecutor(2) as pool:
        report = pool.submit(Reporter(s.store, s.book.account).settle, *key, late)
        assert locked.wait(5)
        retry = pool.submit(Reconciler(s.store, s.book.account).reconcile, *key, chosen, **args)
        assert report.result(timeout=10) == "conflict"
        result = retry.result(timeout=10)
    assert len(connections) == 2
    (row,) = s.book.entries(lease.attempt)
    print(kind, "connections=2 conflict", row.conflict, "pending", row.pending, "retry result", result)
    assert result is versioned and row.conflict and len(row.evidence) == 3
    assert _denied_next(s, lease)
    s.check(".12", ".18", ".70")


def test_restart_dispute(s, socket_dir, cluster):
    from contextlib import closing

    from sprout_ext.coord.store import Store

    lease, key, chosen, late = _dispute(s)
    assert s.book.reconcile(*key, chosen)
    s.store.close()
    cluster.stop()
    cluster.start()
    with closing(Store(socket_dir)) as reopened:
        book = Ledger(reopened, s.book.account)
        assert book.settle(*key, late) == "conflict"
        book.reconcile(*key, chosen)
        assert book.settle(*key, late) == "duplicate"
        applied = book.reconcile(*key, late)
        (row,) = book.entries(lease.attempt)
        print("after restart fresh applied", applied, "confirmed", row.actual)
        assert applied and row.actual == D(".29") and not row.conflict


def test_hold_guard(s):
    lease, key, chosen, late = _dispute(s)
    assert s.book.reconcile(*key, chosen)
    assert s.book.settle(*key, late) == "conflict"
    assert not s.leases.release_unused(s.worker, lease)
    assert s.book.settle(*key, chosen) == "duplicate"
    with s.store.transaction() as db:
        db.execute("UPDATE task_leases SET expires_at=0 WHERE attempt=%s", (lease.attempt,))
    assert not s.book.reconcile_unused(lease.attempt)
    assert s.book.entries(lease.attempt)[0].conflict
    s.check(".12", ".18", ".70")
    print("duplicate observation, live release and expired release preserve dispute")


def test_versioned_acknowledgement(s, socket_dir, cluster):
    from contextlib import closing

    from sprout_ext.coord.store import Store

    lease, key, chosen, late = _dispute(s)
    revision = s.book.entries(lease.attempt)[0].revision
    assert revision == 2
    first = s.book.reconcile(*key, chosen, revision=revision)
    assert first is True
    assert s.book.settle(*key, late) == "conflict"
    before = s.book.entries(lease.attempt)
    assert before[0].revision == 3
    s.store.close()
    cluster.stop()
    cluster.start()
    with closing(Store(socket_dir)) as reopened:
        book = Ledger(reopened, s.book.account)
        replay = book.reconcile(*key, chosen, revision=revision)
        assert replay is first and book.entries(lease.attempt) == before
        view = book.balance()
        assert (view.confirmed, view.pending, view.available) == (D(".12"), D(".18"), D(".70"))
        assert not book.reconcile(*key, before[0].evidence[0], revision=revision)
        assert book.reconcile(*key, late, revision=3)
        assert book.reconcile(*key, chosen, revision=2) is first
        assert book.reconcile(*key, late, revision=3)
        assert not book.reconcile(*key, chosen, revision=3)
        assert book.balance().confirmed == D(".29") and book.balance().pending == 0
        print("restart revision=2 first=True replay=True pending=0.18 available=0.70")
        print("revision=3 confirmed=0.29 pending=0 old and current acknowledgements stable")


def test_reviewed_evidence(s):
    lease, key, chosen, late = _dispute(s)
    (row,) = s.book.entries(lease.attempt)
    assert s.book.settle(*key, late) == "conflict"
    assert not s.book.reconcile(*key, chosen, revision=row.revision)
    assert s.book.settle(*key, late) == "duplicate"
    (current,) = s.book.entries(lease.attempt)
    assert current.revision == 3 and current.conflict
    s.check(".10", ".20", ".70")
    assert _denied_next(s, lease)
    assert s.book.reconcile(*key, chosen, revision=current.revision)
    s.check(".12", "0", ".88")
    print("uncommitted revision 2 refused, revision 3 chose the earlier 0.12 receipt")


def test_earlier_charge(s):
    lease = s.claim()
    key = lease.attempt, "1"
    assert s.reserve(lease)
    reports = [Receipt("provider", D(value), request_id="p") for value in (".10", ".65", ".42")]
    assert [s.book.settle(*key, r) for r in reports] == ["settled", "conflict", "conflict"]
    (row,) = s.book.entries(lease.attempt)
    assert not s.book.reconcile(*key, reports[1])
    s.check(".10", ".55", ".35")
    assert s.book.reconcile(*key, reports[1], revision=row.revision)
    assert all(s.book.settle(*key, r) == "duplicate" for r in reports)
    s.check(".65", "0", "0", frozen=True)
    print("revision=3 selected earlier 0.65, excess frozen, duplicate receipts=3")


class Script:
    """One deterministic provider. The scripted tokenizer counts one unit per text character."""

    def __init__(self, study):
        import httpx

        from sprout_ext.rl.meter import Meter

        self.s = study
        self.lease = study.claim()
        self.key = secrets.token_urlsafe(32)
        self.calls = []
        self.replies = []
        self.meter = Meter(
            study.leases,
            base_url="https://meter.invalid/v1",
            upstream="https://upstream.invalid/v1",
            provider_key=self.key,
            bounds=self.bounds,
            transport=httpx.MockTransport(self.receive),
        )
        self.client = httpx.Client(transport=httpx.WSGITransport(app=study.service))
        self.payload = {
            "model": "scripted",
            "messages": [{"role": "user", "content": "abcd"}],
            "max_tokens": 8,
        }

    @staticmethod
    def bounds(payload):
        if payload["model"] != "scripted" or set(payload) != {"model", "messages", "max_tokens"}:
            raise Denied("unsupported model or options")
        return units(sum(len(m["content"]) for m in payload["messages"]), payload["max_tokens"])

    def receive(self, request):
        import httpx

        assert str(request.url) == "https://upstream.invalid/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer " + self.key
        call = request.headers["X-Client-Request-Id"]
        assert call not in self.calls
        self.calls.append(call)
        rows = self.s.book.entries(self.lease.attempt)
        (row,) = [r for r in rows if r.call_id == call]
        assert row.pending == row.reserved and row.actual is None
        print(f"attempt=A call={call} reserved={row.reserved:f}")
        reply = self.replies.pop(0)
        headers = {"X-Request-Id": f"req-{len(self.calls)}"}
        if reply == "timeout":
            raise httpx.ReadTimeout("scripted")
        if reply == "malformed":
            return httpx.Response(200, content=b"{", headers=headers)
        if reply == "redirect":
            return httpx.Response(307, headers={"Location": "/again", **headers})
        if reply == "error":
            return httpx.Response(503, headers=headers, text="not for relay")
        return httpx.Response(
            200,
            headers=headers,
            json={"choices": [{"message": {"role": "assistant", "content": "ok"}}], "usage": reply},
        )

    def send(self, token=None, **options):
        return self.client.post(
            self.route.base_url + "/v1/chat/completions",
            json={**self.payload, **options},
            headers={"Authorization": "Bearer " + (token or self.route.resolve_key())},
        )

    def verify(self, actual, pending):
        rows = self.s.book.entries(self.lease.attempt)
        assert sorted(r.call_id for r in rows) == sorted(self.calls)
        assert sum(r.actual or D(0) for r in rows) == D(actual)
        assert sum(r.pending for r in rows) == D(pending)
        assert self.s.check(actual, pending, 1 - D(actual) - D(pending)).calls == {
            self.lease.attempt: len(self.calls)
        }
        return rows


@pytest.fixture
def meter(s):
    script = Script(s)
    with script.client, script.meter.gateway(s.worker, script.lease) as route:
        script.route = route
        yield script


def test_meter_gateway(meter, monkeypatch):
    import httpx

    from sprout._run import control
    from sprout.gateway.routing import DEFAULT_ROUTE, RoutingTable
    from sprout.gateway.server import GatewayServer, LocalReply

    class Policy:
        control = None
        local = True

        def prepare_model_request(self, payload):
            return LocalReply({"role": "assistant", "content": "local"}) if self.local else payload

    def bridge(url, *, content, headers, **kwargs):
        assert headers["Authorization"] == "Bearer " + meter.route.resolve_key()
        return meter.client.post(url, content=content, headers=headers)

    monkeypatch.setattr(control, "post", bridge)
    policy = Policy()
    table = RoutingTable({DEFAULT_ROUTE: meter.route})
    slot = table.mint("agent")
    meter.replies.extend([{"cost_usd": "0.07"}, {"billable_units": units(4, 3)}])
    with GatewayServer(table, request_policy=policy) as gateway, httpx.Client(trust_env=False) as client:
        env = gateway.env_for(slot)
        assert slot.token not in (meter.key, meter.route.resolve_key())
        assert all(meter.key not in v and meter.route.resolve_key() not in v for v in env.values())

        def ask():
            response = client.post(
                env["OPENAI_BASE_URL"] + "/chat/completions",
                json=meter.payload,
                headers={"Authorization": "Bearer " + slot.token},
            )
            assert response.status_code == 200
            return response.json()["choices"][0]["message"]["content"]

        assert ask() == "local" and not meter.calls
        meter.s.check("0", ".30", ".70")
        policy.local = False
        assert ask() == ask() == "ok"
        assert gateway._current_step == 1
    rows = meter.verify(".17", "0")
    assert len(rows) == 2 and all(r.bounds == units(4, 8) for r in rows)
    assert {r.receipt for r in rows if r.receipt.units is None} == {
        Receipt("provider", D(".07"), request_id="req-1")
    }
    assert any(r.receipt == Receipt("usage", units=units(4, 3), request_id="req-2") for r in rows)
    print("step=1 local=1 forwards=2 sources=provider,usage charges=0.07+0.10")


def test_meter_replay(meter):
    meter.replies.append({"cost_usd": "0.12345678901234567890123456789"})
    assert meter.send().status_code == 200
    amount = "0.12345678901234567890123456789"
    (row,) = meter.s.book.entries(meter.lease.attempt)
    key = (meter.lease.attempt, meter.calls[0])
    assert row.actual == D(amount)
    assert meter.s.book.settle(*key, row.receipt) == "duplicate"
    assert meter.s.book.settle(*key, Receipt("provider", D(".19"), request_id="req-1")) == "conflict"
    (new,) = meter.s.book.entries(key[0])
    assert new.revision == 2 and new.conflict and new.actual == row.actual
    assert meter.s.book.reconcile(*key, new.evidence[1], revision=new.revision)
    meter.verify(".19", "0")
    print("one forward, exact decimal, duplicate ignored, dispute resolved at revision 2")


@pytest.mark.parametrize("failure", ["timeout", "malformed", "redirect", "error"])
def test_meter_ambiguous(meter, failure):
    meter.replies.append(failure)
    response = meter.send()
    assert response.status_code == 502 and "not for relay" not in response.text
    (row,) = meter.verify("0", ".20")
    assert row.evidence[0].request_id == (None if failure == "timeout" else "req-1")
    with meter.s.store.transaction() as db:
        db.execute("UPDATE task_leases SET expires_at=0 WHERE attempt=%s", (meter.lease.attempt,))
    late = Receipt("provider", D(".17"), request_id="req-1")
    key = (meter.lease.attempt, row.call_id)
    assert meter.s.book.settle(*key, late) == "settled"
    assert meter.s.book.settle(*key, late) == "duplicate"
    meter.verify(".17", "0")
    print(f"{failure} status=502 forwards=1 late receipt after expiry counted once")


@pytest.mark.parametrize(
    "usage",
    [
        {},
        {"cumulative": True, "cost_usd": "0.07"},
        {"cost_usd": 0},
        {"billable_units": {"input": 4, "output": 2}},
        {"cost_usd": "NaN"},
        {"trial_total": 3, "raw": 1, "tap": 1},
    ],
    ids=["missing", "cumulative", "zero", "partial", "invalid", "events"],
)
def test_meter_unknown(meter, usage):
    meter.replies.append(usage)
    assert meter.send().status_code == 200
    (row,) = meter.verify("0", ".20")
    assert row.evidence == (Receipt("unknown", request_id="req-1"),)
    print("unattributed report held, provider reference retained")


def test_meter_budget(meter):
    meter.replies.append({})
    assert meter.send(max_tokens=48).status_code == 200
    response = meter.send()
    assert response.status_code == 400 and response.json()["error"]["retryable"] is False
    meter.verify("0", "1")
    print("hold=0.30 converted=1.00 increment=0.70 second denied without retry")


def test_meter_bounds(meter):
    for fields in (
        {"model": "wrong"},
        {"max_tokens": None},
        {"max_tokens": True},
        {"n": 2},
        {"stream": True},
    ):
        assert meter.send(**fields).status_code == 400
    assert not meter.calls
    meter.s.check("0", ".30", ".70")
    print("model, missing or boolean output, multiple choices and streaming rejected")


def test_meter_resume(meter):
    old = meter.route.resolve_key()
    assert meter.send(meter.s.worker).status_code == 401
    with meter.meter.gateway(meter.s.worker, meter.lease) as fresh:
        assert old != fresh.resolve_key()
        assert meter.send(old).status_code == 401
        meter.replies.append({"cost_usd": "0.08"})
        assert meter.send(fresh.resolve_key()).status_code == 200
    assert meter.send(fresh.resolve_key()).status_code == 401
    assert meter.send(old).status_code == 401
    meter.verify(".08", "0")
    print("worker, prior and closed credentials refused, fresh credential accepted")


def test_meter_expired(meter):
    with meter.s.store.transaction() as db:
        db.execute("UPDATE task_leases SET expires_at=0 WHERE attempt=%s", (meter.lease.attempt,))
    assert meter.send().status_code == 403 and not meter.calls
    meter.s.check("0", ".30", ".70")
    print("expired lease blocked before send")


def test_meter_unavailable(meter):
    meter.s.store.close()
    assert meter.send().status_code == 503 and not meter.calls
    print("store unavailable, no dispatch")


def test_meter_closed_during_bounds(meter, monkeypatch):
    route = meter.meter.gateway(meter.s.worker, meter.lease)
    key = route.__enter__().resolve_key()

    def close(payload):
        route.__exit__(None, None, None)
        return Script.bounds(payload)

    monkeypatch.setattr(meter.meter, "_bounds", close)
    meter.replies.append({"cost_usd": "0.12"})
    response = meter.send(key)
    assert response.status_code == 401 and not meter.calls
    meter.s.check("0", ".30", ".70")
    print("route closed during sizing, no reservation or send")


def test_meter_parallel(meter):
    barrier = Barrier(2)
    meter.replies.append({})

    def ask():
        barrier.wait(timeout=5)
        return meter.send(max_tokens=28).status_code

    with ThreadPoolExecutor(2) as pool:
        requests = [pool.submit(ask) for _ in range(2)]
        assert sorted(f.result(timeout=10) for f in requests) == [200, 400]
    meter.verify("0", ".60")
    print("two concurrent requests for 0.60 each, one send, one rejection")


def test_meter_dimensions(meter, monkeypatch):
    for limit in [None, units(4, 7), {"input": 4, "output": 8}, units(0, 8)]:
        monkeypatch.setattr(meter.meter, "_bounds", lambda payload, bound=limit: bound)
        assert meter.send().status_code == 400
    assert not meter.calls
    meter.s.check("0", ".30", ".70")
    print("absent, understated, partial and empty input ceilings refused")


def test_meter_provider_echo(meter):
    meter.replies.append({"cost_usd": "0.07", "detail": meter.key})
    response = meter.send()
    assert response.status_code == 502 and meter.key not in response.text
    meter.verify(".07", "0")
    print("unsafe response withheld, charge recorded once")


def _no_send(meter, response, status=403, *, committed=True):
    rows = meter.s.book.entries(meter.lease.attempt)
    view = meter.s.book.balance()
    print(
        f"status={response.status_code} sends={len(meter.calls)} "
        f"confirmed={view.confirmed} pending={view.pending}"
    )
    assert response.status_code == status and not meter.calls
    assert view.confirmed == 0 and view.calls[meter.lease.attempt] == 0
    if committed:
        (row,) = rows
        assert row.receipt.source == "unsent" and row.reserved == D(".20")
        assert row.actual == row.pending == view.pending == 0 and view.available == 1
        print(f"call={row.call_id} unsent released={row.reserved} available={view.available}")
    else:
        assert not rows and view.pending == D(".30")


@pytest.mark.parametrize("phase", ["immediate", "deferred"])
def test_meter_commit_expiry(meter, phase):
    with meter.s.store.transaction() as db:
        db.execute("""CREATE FUNCTION slow_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
            BEGIN PERFORM pg_sleep(1); RETURN NEW; END $$""")
        db.execute(f"""CREATE CONSTRAINT TRIGGER lag AFTER INSERT ON ledger_calls
            DEFERRABLE INITIALLY {phase} FOR EACH ROW EXECUTE FUNCTION slow_insert()""")
        db.execute("UPDATE task_leases SET expires_at=extract(epoch FROM clock_timestamp()) + 0.5")
    meter.replies.append({"cost_usd": "0.07"})
    _no_send(meter, meter.send(), committed=phase == "deferred")


@pytest.mark.parametrize("change", ["expire", "finish", "lost", "close", "rotate", "revoke"])
def test_meter_after_commit(meter, monkeypatch, change):
    from contextlib import ExitStack

    s = meter.s
    original = FundedLeases.reserve
    with ExitStack() as contexts:
        token = contexts.enter_context(meter.meter.gateway(s.worker, meter.lease)).resolve_key()

        def reserve(*args):
            assert original(*args)
            assert s.book.balance().pending == D(".20")
            if change == "close":
                contexts.close()
            elif change == "rotate":
                contexts.enter_context(meter.meter.gateway(s.worker, meter.lease))
            elif change == "finish":
                s.leases.finish(s.worker, meter.lease, "accepted")
            else:
                with s.store.transaction() as db:
                    if change == "expire":
                        db.execute("UPDATE task_leases SET expires_at=0")
                    elif change == "lost":
                        db.execute("UPDATE task_leases SET generation=generation+1")
                    else:
                        db.execute("UPDATE sessions SET token_hash=NULL WHERE role='worker'")
            return True

        monkeypatch.setattr(FundedLeases, "reserve", reserve)
        meter.replies.append({"cost_usd": "0.07"})
        _no_send(meter, meter.send(token), 401 if change in {"close", "rotate", "revoke"} else 403)


@pytest.mark.parametrize("delay", ["sizing", "lock"])
def test_meter_lease_wait(meter, monkeypatch, delay):
    from threading import Event

    sized = Event()
    store = meter.s.store

    def sizing(payload):
        sized.set()
        if delay == "sizing":
            with store.transaction() as db:
                db.execute("SELECT pg_sleep(0.6)")
        return Script.bounds(payload)

    monkeypatch.setattr(meter.meter, "_bounds", sizing)
    with store.transaction() as db:
        db.execute("UPDATE task_leases SET expires_at=extract(epoch FROM clock_timestamp())+0.4")
    with ThreadPoolExecutor(1) as pool:
        with store.transaction() as db:
            db.execute("SELECT id FROM ledger_accounts FOR UPDATE")
            send = pool.submit(meter.send)
            assert sized.wait(5)
            if delay == "lock":
                db.execute("SELECT pg_sleep(0.6)")
        _no_send(meter, send.result(5), committed=False)


def test_meter_unmounted(s):
    import httpx

    with httpx.Client(transport=httpx.WSGITransport(app=s.service)) as client:
        response = client.post("https://meter.invalid/v1/chat/completions", json={})
    assert response.status_code == 404 and not s.book.balance().calls
    print("unmounted status=404 no calls")


def test_meter_deadline(meter, monkeypatch):
    from contextlib import contextmanager

    store = meter.s.store
    reserve = FundedLeases.reserve
    transaction = store.transaction

    @contextmanager
    def slow_return():
        with transaction() as db:
            yield db
        monkeypatch.setattr(store, "transaction", transaction)
        with transaction() as db:
            db.execute("SELECT pg_sleep(1)")

    def arm(*args):
        assert reserve(*args)
        with transaction() as db:
            db.execute("UPDATE task_leases SET expires_at=extract(epoch FROM clock_timestamp())+0.5")
        monkeypatch.setattr(store, "transaction", slow_return)
        return True

    monkeypatch.setattr(FundedLeases, "reserve", arm)
    meter.replies.append({"cost_usd": "0.07"})
    _no_send(meter, meter.send())


def test_meter_preserve_pending(meter, monkeypatch):
    meter.replies.append("timeout")
    assert meter.send().status_code == 502
    (pending,) = meter.verify("0", ".20")

    def refuse(*args):
        raise Denied("admission withdrawn")

    reserve = FundedLeases.reserve

    def withdraw(*args):
        assert reserve(*args)
        monkeypatch.setattr(meter.s.leases, "_admit", refuse)
        return True

    monkeypatch.setattr(FundedLeases, "reserve", withdraw)
    assert meter.send().status_code == 400
    assert meter.calls == [pending.call_id]
    rows = meter.s.book.entries(meter.lease.attempt)
    assert pending in rows
    (unsent,) = [row for row in rows if row != pending]
    assert unsent.receipt.source == "unsent" and unsent.pending == 0
    with pytest.raises(Denied):
        meter.s.book.settle(meter.lease.attempt, unsent.call_id, Receipt("provider", D(".07")))
    assert meter.s.check("0", ".20", ".80").calls[meter.lease.attempt] == 1
    print("one timeout pending, next reservation released, unsent ID refuses settlement")


def _transition(meter, event):
    s = meter.s
    if event == "finish":
        assert s.leases.finish(s.worker, meter.lease, "accepted") == meter.lease.attempt
    elif event == "generation":
        with s.store.transaction() as db:
            db.execute("UPDATE task_leases SET generation=generation+1")
    else:
        assert s.leases.renew(s.worker, meter.lease, 1).sequence == 1


@pytest.mark.parametrize("event", ["renew", "finish", "generation"])
def test_meter_return(meter, monkeypatch, event):
    from contextlib import contextmanager
    from threading import Event

    checked, resume = Event(), Event()
    store = meter.s.store
    reserve = FundedLeases.reserve
    transaction = store.transaction

    @contextmanager
    def delay_return():
        with transaction() as db:
            yield db
        monkeypatch.setattr(store, "transaction", transaction)
        checked.set()
        assert resume.wait(5)

    def arm(*args):
        assert reserve(*args)
        monkeypatch.setattr(store, "transaction", delay_return)
        return True

    monkeypatch.setattr(FundedLeases, "reserve", arm)
    meter.replies.append({"cost_usd": "0.07"})
    with ThreadPoolExecutor(1) as pool:
        send = pool.submit(meter.send)
        try:
            assert checked.wait(5)
            _transition(meter, event)
            assert not meter.calls and meter.s.book.balance().pending == D(".20")
            print(event, "committed before handoff, sends=0 pending=0.20")
        finally:
            resume.set()
        response = send.result(5)
    if event == "renew":
        assert response.status_code == 200 and len(meter.calls) == 1
        meter.verify(".07", "0")
    else:
        _no_send(meter, response)


@pytest.mark.parametrize("event", ["finish", "renew", "generation"])
def test_meter_handoff_lock(meter, monkeypatch, event):
    from contextlib import contextmanager
    from threading import Event
    from time import monotonic

    import httpx

    from sprout_ext.rl.meter import _Handoff

    boundary, accept, provider, reply = (Event() for _ in range(4))
    original = _Handoff.handle_request
    owner = FundedLeases._owner
    windows = []

    @contextmanager
    def timed_owner(leases, *args, **kwargs):
        start = monotonic()
        with owner(leases, *args, **kwargs) as state:
            acquired = monotonic()
            yield state
        if leases is not meter.s.leases:
            windows.append((start, acquired, monotonic()))

    monkeypatch.setattr(FundedLeases, "_owner", timed_owner)

    def pause(transport, request):
        boundary.set()
        assert accept.wait(5)
        return original(transport, request)

    def slow_provider(request):
        provider.set()
        assert reply.wait(5)
        return meter.receive(request)

    monkeypatch.setattr(_Handoff, "handle_request", pause)
    meter.meter._transport = httpx.MockTransport(slow_provider)
    meter.replies.append({"cost_usd": "0.07"})
    with ThreadPoolExecutor(2) as pool:
        sending = pool.submit(meter.send)
        try:
            assert boundary.wait(5)
            start = monotonic()
            writer = pool.submit(_transition, meter, event)
            with meter.s.store.transaction() as db:
                while not db.execute(
                    """SELECT 1 FROM pg_stat_activity
                       WHERE datname=current_database() AND cardinality(pg_blocking_pids(pid))>0"""
                ).fetchone():
                    assert not writer.done() and monotonic() - start < 4
                    db.execute("SELECT pg_stat_clear_snapshot(), pg_sleep(0.005)")
            assert not writer.done() and not provider.is_set()
            unlocked = monotonic()
            accept.set()
            assert provider.wait(3)
            writer.result(3)
            done = monotonic()
            assert not sending.done() and not reply.wait(0.25)
            print(
                f"{event} blocked=True observed_ms={(unlocked - start) * 1000:.1f} "
                f"release_to_writer_ms={(done - unlocked) * 1000:.1f} response_still_held_ms=250"
            )
        finally:
            accept.set()
            reply.set()
        assert sending.result(5).status_code == 200
    begin, locked, end = windows[-1]
    assert begin <= locked <= start < unlocked <= end
    print(f"ownership_window_ms={(end - begin) * 1000:.1f} includes forced handoff pause")
    meter.verify(".07", "0")


def test_meter_uncertain_handoff(meter):
    import httpx

    def interrupt(request):
        meter.calls.append(request.headers["X-Client-Request-Id"])
        raise RuntimeError("interrupted after transport entry")

    meter.meter._transport = httpx.MockTransport(interrupt)
    assert meter.send().status_code == 503
    (row,) = meter.verify("0", ".20")
    assert row.receipt is None and row.actual is None and not row.evidence
    print("one handoff, no receipt, reservation remains open")


def test_meter_renewed_deadline(meter, monkeypatch):
    from contextlib import contextmanager

    s = meter.s
    reserve = FundedLeases.reserve
    transaction = s.store.transaction

    @contextmanager
    def renew_before_return():
        with transaction() as db:
            yield db
        monkeypatch.setattr(s.store, "transaction", transaction)
        _transition(meter, "renew")
        with transaction() as db:
            db.execute("SELECT pg_sleep(0.6)")

    def arm(*args):
        assert reserve(*args)
        with transaction() as db:
            db.execute("UPDATE task_leases SET expires_at=extract(epoch FROM clock_timestamp())+0.4")
        monkeypatch.setattr(s.store, "transaction", renew_before_return)
        return True

    monkeypatch.setattr(FundedLeases, "reserve", arm)
    meter.replies.append({"cost_usd": "0.07"})
    assert meter.send().status_code == 200 and len(meter.calls) == 1
    meter.verify(".07", "0")
    print("renewed before the old deadline, sent once after it")
