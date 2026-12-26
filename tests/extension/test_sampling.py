"""C10 delivery on private PostgreSQL, with scripted C8 journals and the D7 consumer."""

import json
import secrets
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import asdict, replace
from decimal import Decimal as D
from hashlib import sha256

import pytest

from sprout_ext.coord.leases import hold_expired
from sprout_ext.coord.ledger import Receipt
from sprout_ext.coord.service import Forbidden, Principal, Service
from sprout_ext.coord.store import Store
from sprout_ext.host.worker import Result, WorkerLeases
from sprout_ext.rl.history import Conflict, Parent, RecordID
from tests.extension import test_d7_consumer as d7
from tests.extension.test_accounting import units
from tests.extension.test_d7_consumer import sink as sink
from tests.extension.test_fencing import Experiment
from tests.extension.test_history import VALUE


@pytest.fixture
def lab(store, tmp_path):
    from sprout_ext.rl import sampling

    exp = Experiment(store, tmp_path)
    sampling.initialize_sampling(store)
    exp.lab.study.leases = exp.api
    exp.reader = exp.lab.reader
    exp.scope = sampling.Request("study", "tree", "reader", "batch")
    exp.feed = sampling.Sampling(exp.lab.study.service, exp.scope)
    return exp


def request(lab, task=None, scope=None):
    from sprout_ext.rl.sampling import request_result

    with lab.store.transaction() as db:
        request_result(db, scope or lab.scope, task or lab.task)


def bind(lab, stream, seq=1, call="a"):
    from sprout_ext.rl.sampling import bind_call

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
        from sprout_ext.rl.sampling import Sampling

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
    monkeypatch.setattr("sprout_ext.coord.leases._now", lambda db: lab.first.expires_at)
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
    from sprout_ext.rl.sampling import Sampling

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
    from sprout_ext.rl.sampling import Sampling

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


def batch(owner, digest, parent=None):
    selection = {"input": digest}
    if parent:
        selection.update(parent=parent, step=1)
    return dict(
        search=owner,
        key="batch",
        tasks=[selection],
        parameters={"model": "openai/scripted", "options": {}},
        outputs=["trajectory"],
    )


def boundary(service, exp, writer, reader, owners):
    from sprout_ext.coord.client import StrategyApp
    from sprout_ext.coord.service import Strategy

    secrets_by_search = {owner: secrets.token_urlsafe(32) for owner in owners}
    grants = {secret: Strategy(owner, reader) for owner, secret in secrets_by_search.items()}
    return StrategyApp(service, exp, writer, grants), secrets_by_search


@pytest.fixture
def outside(store, tmp_path):
    import httpx

    from sprout_ext.coord.client import Client
    from sprout_ext.rl.sampling import initialize_sampling
    from tests.extension.test_search import Tree

    t = Tree(store, tmp_path)
    initialize_sampling(store)
    t.a, t.b = t.split()
    app, keys = boundary(t.study.service, "study", t.writer, t.reader, ["base", t.a, t.b])
    with httpx.Client(transport=httpx.WSGITransport(app=app), base_url="https://strategy.invalid") as http:
        t.http = http
        t.clients = {s: Client(http, k) for s, k in keys.items()}
        t.keys = keys
        t.batch = batch(t.a, t.study.bundle.digest, t.root.attempt)
        yield t


def counts(db):
    with db.transaction() as conn:
        return conn.execute("""SELECT (SELECT count(*) FROM submitted_tasks),
            (SELECT count(*) FROM strategy_requests),(SELECT count(*) FROM sample_requests),
            (SELECT count(*) FROM ledger_calls)""").fetchone()


def test_external_atomic(outside):
    import httpx

    from sprout_ext.coord.client import SubmissionConflict

    t = outside
    api = t.clients[t.a]
    spec = t.batch
    before = counts(t.store)
    with pytest.raises(httpx.HTTPStatusError) as bad:
        api.strategy("submit", **dict(spec, tasks=spec["tasks"] + [{"input": "unknown"}]))
    assert bad.value.response.status_code in (400, 403) and counts(t.store) == before
    two = dict(spec, tasks=spec["tasks"] * 2)
    with ThreadPoolExecutor(4) as pool:
        replies = list(pool.map(lambda _: api.strategy("submit", **two), range(4)))
    assert all(r == replies[0] for r in replies)
    assert len(set(replies[0]["handles"])) == 2
    for changes in [dict(parameters={"model": "changed"}), dict(outputs=[]), dict(tasks=spec["tasks"])]:
        with pytest.raises(SubmissionConflict):
            api.strategy("submit", **(two | changes))
    assert tuple(a - b for a, b in zip(counts(t.store), before, strict=True)) == (2, 1, 2, 0)
    print("rollback=complete concurrent=4 tasks=2 decisions=1 requests=2 calls=0 changed=409")


def test_external_scope(outside):
    import httpx

    t = outside
    a = t.clients[t.a]
    other = t.finish(t.b, "sibling", t.fork, ".02")
    for action, data in [
        ("read", dict(search=t.b)),
        ("read", dict(search=t.a, result=other.attempt)),
        ("poll", dict(search=t.b, key="batch")),
        ("poll", dict(search=t.a, key="batch", result=other.attempt)),
        ("ack", dict(search=t.b, key="batch", delivery="unknown")),
        ("submit", batch(t.a, t.study.bundle.digest, other.attempt)),
    ]:
        with pytest.raises(httpx.HTTPStatusError) as denied:
            a.strategy(action, **data)
        assert denied.value.response.status_code == 403
    for route in ("session", "reopen", "submit", "history", "export", "results", "strategy/export"):
        assert (
            t.http.post(
                "/v1/" + route, json={}, headers={"Authorization": "Bearer " + t.keys[t.a]}
            ).status_code
            == 404
        )
    from sprout_ext.coord.service import Unauthorized

    with pytest.raises(Unauthorized):
        t.lab.api.export(t.keys[t.a], other)
    assert (
        t.http.post(
            "/v1/strategy/read", json={"search": t.a}, headers={"Authorization": "Bearer " + t.reader}
        ).status_code
        == 401
    )
    assert a.strategy("read", search=t.a)["results"] == [t.root.attempt]
    print("sibling read,poll,parent,ack=403 coordinator routes=404 frozen=1")


def test_external_delivery(outside, sink):
    import httpx

    from sprout._run.events import RUN_FINISHED
    from sprout._run.journal import JournalWriter
    from sprout_ext.host import worker
    from tests.extension.test_history import raw

    t = outside
    client = t.clients["base"]
    spec = batch("base", t.study.bundle.digest)
    reply = client.strategy("submit", **spec)
    (task,) = reply["handles"]
    api = t.recovery("base")
    lease = api.claim(t.token, "study", task, "external").lease
    before = counts(t.store)
    api.report(t.token, lease, worker.Evidence("infrastructure", None, "ConnectionError"), handback=True)
    retry = api.reclaim(t.token, "study", task, "retry").lease
    stream = t.lab.api.register(api, t.token, retry, "winner")
    with JournalWriter(t.lab.path("winner"), run_id="winner") as writer:
        raw(writer, 1)
        writer.emit(RUN_FINISHED, status="completed")
    t.lab.sender(stream).sync(t.token, closed=True)
    assert api.reserve(t.token, retry, "call", units())
    api.book.settle(retry.attempt, "call", Receipt("provider", D(".07"), units(1, 3)))
    bind(t, stream, 1, "call")
    assert api.report(t.token, retry, worker.Evidence("completed", {"reward": 0})) == "unsuccessful"
    assert api.report(t.token, lease, worker.Evidence("completed", {"reward": 1})) == "late"
    assert client.strategy("submit", **spec) == reply
    assert counts(t.store)[:3] == before[:3]
    query = dict(search="base", key="batch")
    (item,) = client.strategy("poll", **query, result=retry.attempt)
    assert item["result"] == retry.attempt and payload(item)["outcome"]["reward"] == 0
    assert payload(item)["calls"][0]["units"] == units(1, 3)
    d7.worker(sink, {"item": item, "choice": d7.KEEP})
    assert client.strategy("poll", cursor=item["cursor"], **query) == [item]
    with pytest.raises(httpx.HTTPStatusError) as denied:
        t.clients[t.a].strategy("ack", search=t.a, key="batch", delivery=item["delivery"])
    assert denied.value.response.status_code == 403
    for _ in range(2):
        assert client.strategy("ack", delivery=item["delivery"], **query) == {"ack": True}
    assert client.strategy("poll", **query) == []
    print(
        "retry=2 late=archive new_tasks=0 decisions=0 reward=0 present=true replay=same cross_ack=403 ack=2"
    )


def test_m3c_live_external(sink, tmp_path):
    from tests.extension import hosts

    with hosts.recovery("external") as gate:
        gate.external(sink, tmp_path)


def consumer(pipe, endpoint, cert, secret, sink):
    """External process. Only its own database and one strategy capability are provided."""
    import ssl

    import httpx

    from sprout_ext.coord.client import Client
    from tests.extension.d7_consumer import accept, operate

    with httpx.Client(
        base_url=endpoint, verify=ssl.create_default_context(cafile=cert), trust_env=False
    ) as http:
        client = Client(http, secret)
        while command := pipe.recv():
            action, fields = command
            lose_reply = action == "lose_ack"
            if lose_reply:
                action = "ack"
            try:
                response = client.strategy(action, **fields)
            except httpx.HTTPStatusError as error:
                pipe.send(error.response.status_code)
                continue
            if lose_reply:
                assert response == {"ack": True}
                pipe.send("discarded")
                continue
            if action == "poll":
                for item in response:
                    with d7.connect(sink) as db:
                        assert accept(db, item, d7.KEEP)
            if action == "ack":
                with d7.connect(sink) as db:
                    operate(db, {"receipt": {"delivery": fields["delivery"], "decision": d7.KEEP}})
            pipe.send(response)


def strategy_server(app, tmp):
    import ssl
    import subprocess
    from wsgiref.simple_server import WSGIRequestHandler, make_server

    class Quiet(WSGIRequestHandler):
        def log_message(self, *args):
            pass

        def get_environ(self):
            return super().get_environ() | {"HTTPS": "on"}

    key = tmp / "key"
    cert = tmp / "cert"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=localhost",
            "-addext",
            "subjectAltName=IP:127.0.0.1",
            "-keyout",
            key,
            "-out",
            cert,
        ],
        check=True,
        capture_output=True,
    )
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert, key)
    server = make_server("127.0.0.1", 0, app, handler_class=Quiet)
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    return server, cert


def external_run(g, sink, tmp):
    import asyncio
    import multiprocessing
    from contextlib import contextmanager
    from threading import Thread

    from sprout_ext.host import worker
    from sprout_ext.rl import sampling
    from sprout_ext.rl.search import Searches, initialize_searches

    initialize_searches(g.db)
    sampling.initialize_sampling(g.db)
    api = Searches(g.service, g.exp)
    api.create(g.write, g.exp, (g.task,))

    def use(owner):
        g.api = api.recovery(owner, lambda db, s, t: t.digest == g.bundle.digest, lambda _: g.bound)
        g.book = g.api.book
        g.calls = []

    use(g.exp)
    app, keys = boundary(g.service, g.exp, g.write, g.read, [g.exp])
    server, cert = strategy_server(app, tmp)
    endpoint = f"https://127.0.0.1:{server.server_port}"
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()

    @contextmanager
    def connect(owner):
        ctx = multiprocessing.get_context("spawn")
        local, remote = ctx.Pipe()
        process = ctx.Process(target=consumer, args=(remote, endpoint, cert, keys[owner], sink))
        process.start()
        remote.close()

        def send(action, **fields):
            if action == "disconnect":
                local.send(None)
                process.join(15)
                assert process.exitcode == 0
                print("C10 consumer_exit=0 first_forward=1 work=active")
                return None
            local.send((action, fields))
            assert local.poll(30)
            answer = local.recv()
            if action == "submit" and isinstance(answer, dict):
                print("request", fields["key"], fields["search"][:12], "handles", answer["handles"][0][:12])
            return answer

        try:
            yield send
        finally:
            if process.is_alive():
                local.send(None)
            process.join(15)
            local.close()
            assert process.exitcode == 0

    def selected(owner, key, parent=None):
        return batch(owner, g.bundle.digest, parent) | {"key": key}

    def consume(owner, key, stream):
        query = dict(search=owner, key=key)
        with connect(owner) as send:
            (item,) = send("poll", **query)
            assert (item["result"], item["run"]) == (stream.attempt, stream.run)
            data = payload(item)
            assert data["outcome"]["rewards"] == g.verified[stream]
            assert len(data["trajectory"]) == len(data["calls"]) == 3
            assert send("ack", **query, delivery=item["delivery"]) == {"ack": True}
            assert not send("poll", **query)
            print(
                "C10 accepted",
                key,
                stream.attempt[:12],
                stream.run[:12],
                "delivery",
                item["delivery"],
                "ack=1",
            )

    async def resume(branch, grant, handback=False):
        async with g.parents.pinned(g.token, branch, g.status(branch).version, g.local) as target:
            assert target.step == 1 and target.trial == baseline[1]
            return await g.trial(target, baseline, grant=grant, handback=handback)

    try:
        with connect(g.exp) as send:
            (g.task,) = send("submit", **selected(g.exp, "root"))["handles"]
        baseline = g.baseline()
        root = baseline[0]
        consume(g.exp, "root", root)
        fork = api.parent(g.read, g.exp, root.attempt, 1)
        with connect(g.exp) as send:
            state = send("read", search=g.exp)
            assert state["results"] == [root.attempt] and D(state["available"]) == D(".97")
            (task,) = send("submit", **selected(g.exp, "continue", root.attempt))["handles"]
        branch = g.queue()
        assert g.proof(branch)
        continued = asyncio.run(resume(branch, g.pull(task)))[0]
        consume(g.exp, "continue", continued)
        assert api.lookup(g.read, g.exp, continued.attempt).fork == fork
        assert api.reopen(g.read, g.exp).available == D(".95")
        print(
            "C9 continue", root.attempt[:12], "step=1 child", continued.attempt[:12], "available=0.97->0.95"
        )
        a, b = api.compare(g.write, g.exp, fork, D(".80"))
        left, right = [api.reopen(g.read, owner) for owner in (a, b)]
        assert left == right and set(left.results) == {root.attempt, continued.attempt}
        app, keys = boundary(g.service, g.exp, g.write, g.read, [a, b])
        server.set_app(app)
        for owner in (a, b):
            use(owner)
            spec = selected(owner, "compare", root.attempt)
            branch = g.queue()
            assert g.proof(branch)
            with connect(owner) as send:
                reply = send("submit", **spec)
                (task,) = reply["handles"]
                grant = g.pull(task)
                assert grant.lease.task == task
                print(
                    "C10 submit", owner[:12], "compare parent", root.attempt[:12], "step=1 handle", task[:12]
                )
                before = counts(g.db)
                if owner == b:
                    g.disconnect_consumer = lambda: send("disconnect")
                    old = asyncio.run(resume(branch, grant, True))[0]
                    assert g.disconnect_consumer is None
            if owner == a:
                sibling = asyncio.run(resume(branch, grant))[0]
                consume(a, "compare", sibling)
                continue
            new = g.pull(task, retry=True)
            assert new.lease.generation == 2
            winner = asyncio.run(resume(branch, new))[0]
            assert g.api.report(g.token, grant.lease, worker.Evidence("completed", g.verified[old])) == "late"
            with g.db.transaction() as db:
                assert db.execute(
                    "SELECT count(*) FROM late_outputs WHERE attempt=%s", (old.attempt,)
                ).fetchone() == (1,)
            assert counts(g.db)[:3] == before[:3]
            assert set(api.reopen(g.read, b).results) == {root.attempt, continued.attempt, winner.attempt}
            print("C10 disconnected counts", before[:3], counts(g.db)[:3], "new_tasks=0 new_decisions=0")
            print("C6 late", old.attempt[:12], "archived=1 winner", winner.attempt[:12], "generation=2")
        query = dict(search=b, key="compare")
        with connect(b) as send:
            assert send("submit", **spec) == reply
            assert send("read", search=b, result=sibling.attempt) == 403
            assert send("poll", **query, result=sibling.attempt) == 403
            final = g.central.read(g.read, winner).manifest.final
            for seq in (final // 2, final):
                with g.db.transaction() as db:
                    saved = db.execute(
                        "DELETE FROM history_chunks WHERE attempt=%s AND seq=%s RETURNING *",
                        (winner.attempt, seq),
                    ).fetchone()
                assert saved and send("poll", **query) == []
                with g.db.transaction() as db:
                    db.execute("INSERT INTO history_chunks VALUES (%s,%s,%s,%s,%s)", saved)
                print("C8 missing", seq, "of", final, "deliveries=0")
            (item,) = send("poll", **query)
        assert (item["result"], item["run"]) == (winner.attempt, winner.run)
        body = payload(item)
        assert body["outcome"]["rewards"] == g.verified[winner] and body["outcome"]["reward"] == 1
        assert body["outcome"]["present"] and body["edges"] == [
            dict(parent=asdict(root), child=asdict(winner), step=1)
        ]
        assert len(body["trajectory"]) == len(body["calls"]) == 3
        assert all(
            c["units"] == {"input": 11, "output": 7} and D(c["cost"]) == D(".01") for c in body["calls"]
        )
        assert [c["account"] for c in body["calls"]] == [g.exp, b, b]
        with connect(a) as send:
            assert send("read", search=a, result=winner.attempt) == 403
            assert send("poll", search=a, key="compare", result=winner.attempt) == 403
            assert send("ack", search=a, key="compare", delivery=item["delivery"]) == 403
        with connect(b) as send:
            assert send("submit", **spec) == reply
            assert send("poll", **query, cursor=item["cursor"]) == [item]
            assert send("lose_ack", **query, delivery=item["delivery"]) == "discarded"
        with connect(b) as send:
            assert send("ack", **query, delivery=item["delivery"]) == {"ack": True}
            assert send("poll", **query) == []
        with d7.connect(sink) as db:
            rows = db.execute("SELECT envelope,pending FROM decisions JOIN queue USING(delivery)").fetchall()
            assert len(rows) == 4 and (item, False) in rows
            assert {r["result"] for r, _ in rows} == {
                root.attempt,
                continued.attempt,
                sibling.attempt,
                winner.attempt,
            }
            assert not any(pending for _, pending in rows)
        print("C10 requested=4 delivered=4 applied=4 late=0 lost_ack_reply=1")
        assert counts(g.db)[:3] == before[:3]
        print(
            "C10 consumer",
            item["consumer"],
            "run",
            winner.run[:12],
            "delivery",
            item["delivery"],
            "verifier=1 received=1 present=true calls=3 replay=same applied=1 ack=2 pending=0",
        )
        report = api.costs(g.read)
        with g.db.transaction() as db:
            rows = db.execute("""SELECT account,sum(actual),count(*) FROM ledger_attempts
                JOIN ledger_calls USING(attempt) GROUP BY account""").fetchall()
        assert {s: (x, n) for s, x, n in rows} == {g.exp: (D(".05"), 5), a: (D(".02"), 2), b: (D(".04"), 4)}
        assert report.total == D(".11")
        for s, x, n in rows:
            cost = report.accounts[s]
            assert (cost.confirmed, cost.calls, cost.pending) == (x, n, 0)
        print("C9 frozen=2 allowance=0.80 each sibling read,poll,ack=403 shared=0.05 A=0.02 B=0.04 SQL=0.11")
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
