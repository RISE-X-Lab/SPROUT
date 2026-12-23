"""C10 delivery on private PostgreSQL, with scripted C8 journals and the D7 consumer."""

import json
import secrets
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import asdict, replace
from decimal import Decimal as D
from hashlib import sha256

import pytest

from sprout_ext.history import Conflict, Parent, RecordID
from sprout_ext.leases import hold_expired
from sprout_ext.ledger import Receipt
from sprout_ext.service import Forbidden, Principal, Service
from sprout_ext.store import Store
from sprout_ext.worker import Result, WorkerLeases
from tests.extension import test_d7_consumer as d7
from tests.extension.test_accounting import units
from tests.extension.test_d7_consumer import sink as sink
from tests.extension.test_fencing import Experiment
from tests.extension.test_history import VALUE


@pytest.fixture
def lab(store, tmp_path):
    from sprout_ext import sampling

    exp = Experiment(store, tmp_path)
    sampling.initialize_sampling(store)
    exp.lab.study.leases = exp.api
    exp.reader = exp.lab.reader
    exp.scope = sampling.Request("study", "tree", "reader", "batch")
    exp.feed = sampling.Sampling(exp.lab.study.service, exp.scope)
    return exp


def request(lab, task=None, scope=None):
    from sprout_ext.sampling import request_result

    with lab.store.transaction() as db:
        request_result(db, scope or lab.scope, task or lab.task)


def bind(lab, stream, seq=1, call="a"):
    from sprout_ext.sampling import bind_call

    with lab.store.transaction() as db:
        bind_call(db, RecordID(stream, seq), call)


def charge(lab, lease, call="a", *, status="settled"):
    assert lab.api.reserve(lab.token, lease, call, units())
    if status != "pending":
        receipt = Receipt("provider", D(".07"), None if status == "cost-only" else units(1, 3))
        assert lab.book.settle(lease.attempt, call, receipt) == "settled"


def finish(lab, grant=None, *, status="settled", linked=True):
    grant = grant or lab.first
    stream = lab.publish(grant)
    charge(lab, grant.lease, status=status)
    if linked:
        bind(lab, stream)
    assert lab.report(grant) == "success"
    return stream


def payload(item):
    assert sha256(item["payload"].encode()).hexdigest() == item["digest"]
    return json.loads(item["payload"], parse_float=D)


def count(lab):
    with lab.store.transaction() as db:
        return db.execute("SELECT count(*) FROM sample_requests WHERE delivery IS NOT NULL").fetchone()[0]


def test_replay(lab, sink, cluster):
    request(lab)
    stream = finish(lab)
    assert lab.feed.publish(lab.reader) == 1
    (item,) = lab.feed.poll(lab.reader)
    assert (item["consumer"], item["result"], item["run"]) == ("reader", stream.attempt, stream.run)
    command = {"item": item, "choice": d7.KEEP}
    d7.worker(sink, command, crash="after_commit")
    lab.store.close()
    cluster.stop()
    cluster.start()
    with closing(Store(sink)) as reopened:
        from sprout_ext.sampling import Sampling

        lab.store = reopened
        lab.feed = Sampling(Service(reopened, lab.lab.study.keys), lab.scope)
        recover(lab, sink, item)


def recover(lab, sink, item):
    request(lab)
    assert lab.feed.publish(lab.reader) == 0
    (again,) = lab.feed.poll(lab.reader, cursor=item["cursor"])
    assert again == item
    ack = d7.worker(sink, {"item": again, "choice": d7.STALE})
    assert ack == {"delivery": item["delivery"], "decision": d7.KEEP}
    assert lab.feed.ack(lab.reader, ack["delivery"])
    assert d7.worker(sink, {"recover": item["delivery"]}) == ack
    assert lab.feed.ack(lab.reader, ack["delivery"])
    print(f"delivery={item['delivery']} replay={again['delivery']}")
    d7.worker(sink, {"receipt": ack})
    assert not lab.feed.poll(lab.reader) and count(lab) == 1
    with d7.connect(sink) as db:
        assert db.execute("SELECT delivery,pending FROM queue JOIN decisions USING(delivery)").fetchall() == [
            (item["delivery"], False)
        ]
    print(
        "consumer=reader publications=1 replay=same-ID queue=1 ACK=accepted duplicate=accepted outstanding=0"
    )


def seal(lab, stream, rewards):
    lease = lab.lab.leases[stream.run]
    data = json.dumps(asdict(Result(lease.task, lease.attempt, stream.run, rewards, None))).encode()
    worker = WorkerLeases(lab.lab.study.service, lab.lab.study.admit)
    worker.record(lab.token, lease, data)
    worker.finish(lab.token, lease, "sha256:" + sha256(data).hexdigest())
    return lease.task


@pytest.mark.parametrize(
    "rewards,scalar",
    [({"reward": 1}, 1), ({"reward": 0}, 0), (None, None), ({"x": 2, "y": 3}, None), ({"x": 4}, 4)],
    ids=["one", "zero", "missing", "multiple", "sole"],
)
def test_verifier(lab, sink, rewards, scalar):
    stream = lab.lab.publish("scored", [1], seal=False)
    charge(lab, lab.lab.leases["scored"])
    bind(lab, stream)
    request(lab, seal(lab, stream, rewards))
    assert lab.feed.publish(lab.reader) == 1
    for _ in range(2):
        (item,) = lab.feed.poll(lab.reader)
        d7.worker(sink, {"item": item, "choice": d7.KEEP})
        with d7.connect(sink) as db:
            ((saved,),) = db.execute("SELECT envelope FROM decisions JOIN queue USING(delivery)").fetchall()
        assert saved == item and (saved["result"], saved["run"]) == (stream.attempt, stream.run)
        outcome = payload(saved)["outcome"]
        assert outcome["rewards"] == rewards and outcome["reward"] == scalar
        assert outcome["present"] is (scalar is not None)
    print(f"verifier={rewards} received={scalar} present={outcome['present']} paired=2 queue=1")


def test_lineage(lab):
    parent = lab.lab.publish("parent", [1, 1, 2], seal=False)
    for seq, call in enumerate(["z", "y", "x"], 1):
        charge(lab, lab.lab.leases["parent"], call)
        bind(lab, parent, seq, call)
    seal(lab, parent, {"reward": 0})
    child = lab.lab.publish("child", [2], Parent(lab.lab.trial("parent"), parent, 1), seal=False)
    charge(lab, lab.lab.leases["child"])
    bind(lab, child, 2)
    request(lab, seal(lab, child, {"reward": 1}))
    assert lab.feed.publish(lab.reader) == 1
    (item,) = lab.feed.poll(lab.reader)
    data = payload(item)
    assert data["trajectory"] == list(lab.lab.export(child).records)
    assert data["trajectory"][0]["request"]["scale"] == VALUE
    assert data["edges"] == [{"parent": asdict(parent), "child": asdict(child), "step": 1}]
    calls = data["calls"]
    assert [(c["run"], c["seq"], c["call"]) for c in calls] == [
        ("parent", 1, "z"),
        ("parent", 2, "y"),
        ("child", 2, "a"),
    ]
    assert all(c["account"] == "budget" and c["units"] == units(1, 3) for c in calls)
    assert sum(D(c["cost"]) for c in calls) == D(".21")
    assert lab.book.balance().confirmed == D(".28")
    print("steps=1,1,2 calls=z,y,a fork=1 accounts=budget sample=0.21 ledger=0.28")


@pytest.mark.parametrize("seq", [1, 2], ids=["gap", "tail"])
def test_gap(lab, seq):
    request(lab)
    stream = finish(lab)
    lab.lab.delete(stream, seq)
    assert lab.feed.publish(lab.reader) == 0 and not lab.feed.poll(lab.reader)
    lab.lab.sender(stream).sync(lab.token, closed=True)
    assert lab.feed.publish(lab.reader) == 1 and count(lab) == 1
    print(f"missing={seq} withheld=1 restored=1")


@pytest.mark.parametrize("state", ["pending", "cost-only", "unbound", "conflict", "extra"])
def test_usage(lab, state):
    request(lab)
    if state == "extra":
        charge(lab, lab.first.lease, "other")
    stream = finish(lab, status=state, linked=state != "unbound")
    if state == "conflict":
        assert lab.book.settle(stream.attempt, "a", Receipt("provider", D(".08"), units(2, 3))) == "conflict"
    assert not lab.feed.publish(lab.reader) and count(lab) == 0
    if state == "pending":
        assert lab.book.settle(stream.attempt, "a", Receipt("usage", units=units(1, 3))) == "settled"
    if state == "unbound":
        bind(lab, stream)
    recovered = lab.feed.publish(lab.reader)
    assert recovered == int(state in ("pending", "unbound"))
    print(f"usage={state} initial=0 next={recovered}")


def test_late_charge(lab):
    request(lab)
    stream = finish(lab)
    assert lab.feed.publish(lab.reader) == 1
    (original,) = lab.feed.poll(lab.reader)
    assert count(lab) == 1 and lab.book.balance().confirmed == D(".07")
    adjustment = Receipt("provider", D(".09"), units(3, 3))
    assert lab.book.settle(stream.attempt, "a", adjustment) == "conflict"
    assert lab.book.reconcile(stream.attempt, "a", adjustment, revision=2)
    assert lab.book.balance().confirmed == D(".09")
    request(lab)
    assert lab.feed.publish(lab.reader) == 0 and count(lab) == 1
    assert lab.feed.poll(lab.reader) == [original]
    assert payload(original)["calls"][0]["cost"] == "0.07"
    print("ledger=0.07->0.09 samples=1->1 replay=unchanged")


def test_fenced(lab, monkeypatch):
    request(lab)
    loser = lab.publish(lab.first)
    charge(lab, lab.first.lease)
    bind(lab, loser)
    monkeypatch.setattr("sprout_ext.leases._now", lambda db: lab.first.expires_at)
    with lab.store.transaction() as db:
        assert hold_expired(db, "study", lab.task)
    new = lab.retry()
    assert lab.report(lab.first) == "late"
    assert not lab.feed.publish(lab.reader)
    winner = finish(lab, new)
    assert lab.feed.publish(lab.reader) == 1
    (item,) = lab.feed.poll(lab.reader)
    assert loser != winner and item["result"] == winner.attempt
    assert len(lab.rows()[0]["late"]) == 1 and count(lab) == 1
    print("generation=1 archived=1 deliveries=0 generation=2 deliveries=1")


def test_concurrent(lab):
    finish(lab)
    assert lab.feed.publish(lab.reader) == 0

    def race(_):
        request(lab)
        return lab.feed.publish(lab.reader)

    with ThreadPoolExecutor(4) as pool:
        assert sum(pool.map(race, range(4))) == 1
    assert count(lab) == 1
    print("unrequested=0 publishers=4 deliveries=1")


def test_scope(lab):
    from sprout_ext.sampling import Sampling

    finish(lab)
    request(lab)
    assert lab.feed.publish(lab.reader) == 1
    (first,) = lab.feed.poll(lab.reader)
    second = replace(lab.scope, request="second")
    request(lab, scope=second)
    other = Sampling(lab.lab.study.service, second)
    assert other.publish(lab.reader) == 1
    (item,) = other.poll(lab.reader)
    assert item["result"] == first["result"] and item["delivery"] != first["delivery"]
    assert not other.ack(lab.reader, first["delivery"])
    with pytest.raises(Forbidden):
        Sampling(lab.lab.study.service, replace(lab.scope, consumer="another")).poll(lab.reader)
    assert lab.feed.poll(lab.reader) == [first]
    principal = Principal("another", "reader", "study")
    secret = secrets.token_urlsafe(32)
    service = Service(lab.store, {**lab.lab.study.keys, principal: secret})
    token = service.login(secret)[1]
    peer = Sampling(service, replace(lab.scope, consumer="another"))
    request(lab, scope=peer.scope)
    assert peer.publish(token) == 1
    (copy,) = peer.poll(token)
    assert copy["payload"] == first["payload"] and copy["delivery"] != first["delivery"]
    assert peer.ack(token, copy["delivery"]) and lab.feed.poll(lab.reader) == [first]
    print("requests=2 consumers=2 IDs=3 cross-ACK=refused wrong consumer=refused")


def test_cursor(lab):
    request(lab)
    delayed = finish(lab, linked=False)
    ready = lab.lab.publish("fast", [1], seal=False)
    charge(lab, lab.lab.leases["fast"])
    bind(lab, ready)
    request(lab, seal(lab, ready, {"reward": 0}))
    assert lab.feed.publish(lab.reader) == 1
    (fast,) = lab.feed.poll(lab.reader)
    bind(lab, delayed)
    assert lab.feed.publish(lab.reader) == 1
    behind, replay = lab.feed.poll(lab.reader, cursor=fast["cursor"])
    assert behind["cursor"] < fast["cursor"] and behind["result"] == delayed.attempt
    assert replay == fast
    assert lab.feed.poll(lab.reader, cursor=behind["cursor"], limit=1) == [fast]
    print("cursor=2 recovered=1 replay=2 page-after-1=2")


def test_binding(lab):
    request(lab)
    charge(lab, lab.first.lease, "b")
    stream = finish(lab)
    bind(lab, stream)
    with pytest.raises(Conflict):
        bind(lab, stream, call="b")
    with pytest.raises(Conflict):
        bind(lab, stream, seq=2)
    assert lab.feed.publish(lab.reader) == 0
    print("identical=accepted changed-call=refused reused-call=refused deliveries=0")


def test_pending_winner(lab, cluster):
    from sprout_ext.sampling import Sampling

    request(lab)
    stream = lab.publish(lab.first)
    charge(lab, lab.first.lease)
    bind(lab, stream)
    assert lab.feed.publish(lab.reader) == 0
    assert lab.report(lab.first) == "success"
    lab.store.close()
    cluster.stop()
    cluster.start()
    with closing(Store(cluster.directory)) as store:
        feed = Sampling(Service(store, lab.lab.study.keys), lab.scope)
        assert feed.publish(lab.reader) == 1
        (item,) = feed.poll(lab.reader)
        assert item["result"] == stream.attempt
    print("before seal=0 after restart=1 resubmissions=0")
