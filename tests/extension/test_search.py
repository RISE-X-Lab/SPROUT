"""UC-7 / C9. Each example owns its PostgreSQL cluster and scripted meter."""

from decimal import Decimal as D
from types import SimpleNamespace

import pytest

from sprout._run.events import CHECKPOINT_CAPTURED, FORK_ORIGIN, RUN_FINISHED
from sprout._run.journal import JournalWriter
from sprout_ext.coord.client import RootOptions, submit
from sprout_ext.coord.ledger import Ledger, Receipt
from sprout_ext.coord.service import Forbidden
from sprout_ext.host import worker
from sprout_ext.rl import search
from sprout_ext.rl.history import Parent, Withheld
from tests.extension.test_accounting import RATES, Script, units
from tests.extension.test_history import Lab, raw


class Tree:
    def __init__(self, store, root):
        self.lab = Lab(store, root)
        self.study = self.lab.study
        self.store = store
        self.writer = self.study.tokens["writer"]
        self.reader = self.lab.reader
        self.token = self.lab.worker
        worker.initialize_worker(store)
        Ledger(store, "base").open("study", D("1"), RATES)
        search.initialize_searches(store)
        self.api = search.Searches(self.study.service, "study")
        self.api.create(self.writer, "base", (self.study.task,))
        self.root = self.finish("base", "origin", None, ".10")
        self.fork = search.Fork(self.root.attempt, 1)

    def split(self):
        return self.api.compare(self.writer, "base", self.fork, D(".80"))

    def task(self, owner, key):
        return submit(
            self.study.service,
            self.writer,
            "study",
            key,
            self.study.bundle,
            options=RootOptions(search=owner),
        ).task_id

    def recovery(self, owner):
        return self.api.recovery(owner, self.study.admit, lambda _: units())

    def start(self, owner, run, fork):
        task = self.task(owner, run)
        self.api.bind(self.writer, owner, task, fork)
        api = self.recovery(owner)
        grant = api.claim(self.token, "study", task, run)
        return api, grant.lease

    def call(self, api, lease, amount):
        script = Script(
            SimpleNamespace(claim=lambda: lease, leases=api, service=self.study.service, book=api.book)
        )
        script.replies.append({"cost_usd": amount} if amount else "timeout")
        with script.client, script.meter.gateway(self.token, lease) as route:
            script.route = route
            assert script.send().status_code == (200 if amount else 502)
        (call,) = script.calls
        return call

    def finish(self, owner, run, fork, amount, *, source=None, retry=None):
        api, lease = retry or self.start(owner, run, fork)
        self.call(api, lease, amount)
        stream = self.lab.api.register(api, self.token, lease, run)
        parent = None
        step = 1
        with JournalWriter(self.lab.path(run), run_id=run) as writer:
            if fork:
                source = source or self.root
                step = fork.step + 1
                parent = Parent(self.lab.trial(source.run), source, fork.step)
                writer.emit(
                    FORK_ORIGIN,
                    source_trial=str(parent.trial),
                    source_run_id=source.run,
                    source_step=fork.step,
                    branch_step=fork.step,
                    snapshot_id=f"s{fork.step}",
                )
            raw(writer, step)
            writer.emit(CHECKPOINT_CAPTURED, step=step, captured=True, snapshot_id=f"s{step}")
            writer.emit(RUN_FINISHED, status="completed")
        self.lab.sender(stream, parent).sync(self.token, closed=True)
        api.report(self.token, lease, worker.Evidence("completed", {"reward": 1}))
        return stream


@pytest.fixture
def tree(store, tmp_path):
    return Tree(store, tmp_path)


def test_continue(tree):
    t = tree
    api = search.Searches(t.study.service, "study")
    state = api.reopen(t.reader, "base")
    assert state.results == (t.root.attempt,) and state.available == D(".90")
    fork = api.parent(t.reader, "base", t.root.attempt, 1)
    child = t.finish("base", "continued", fork, ".05")
    node = api.lookup(t.reader, "base", child.attempt)
    assert node.fork == fork
    sample = api.sample(t.reader, "base", child.attempt)
    assert sample.lineage == (t.root, child)
    row = sample.records[-1]
    assert (row["parent"], row["source_step"]) == (t.root.attempt, 1)
    assert api.reopen(t.reader, "base").available == D(".85")
    with t.store.transaction() as db:
        assert db.execute("SELECT id FROM ledger_accounts").fetchall() == [("base",)]
    print(f"search=base accounts=1 available=0.90->0.85 A={t.root.attempt} B.parent={row['parent']} fork=1")


def test_freeze(tree):
    t = tree
    child = t.finish("base", "continued", t.fork, ".05")
    active = t.start("base", "after", t.fork)
    a, b = t.split()
    assert len({"base", a, b}) == 3
    t.finish("base", "after", t.fork, ".01", retry=active)
    left, right = [t.api.reopen(t.reader, s) for s in (a, b)]
    assert left == right
    assert left.revision and left.fork == t.fork and left.available == D(".80")
    assert left.inputs == (t.study.bundle.digest,) and left.model == "openai/scripted"
    assert set(left.results) == {t.root.attempt, child.attempt}
    assert t.api.sample(t.reader, b, child.attempt).lineage == (t.root, child)
    with t.store.transaction() as db:
        assert db.execute("SELECT count(*) FROM search_prefix").fetchone() == (2,)
        assert db.execute("SELECT count(DISTINCT rates) FROM ledger_accounts").fetchone() == (1,)
    print(f"revision={left.revision} model={left.model} input={left.inputs[0]}")
    print("fork=1 frozen=2 prefix_rows=2 later_baseline_visible=0 allowances=0.80,0.80")


def test_isolation(tree):
    t = tree
    a, b = t.split()
    left = t.finish(a, "left", t.fork, ".11")
    right = t.finish(b, "right", t.fork, ".04")
    for owner, own, other in [(a, left, right), (b, right, left)]:
        ids = t.api.reopen(t.reader, owner).results
        assert set(ids) == {t.root.attempt, own.attempt}
        assert t.api.sample(t.reader, owner, own.attempt).lineage == (t.root, own)
        assert t.api.parent(t.reader, owner, own.attempt, 2) == search.Fork(own.attempt, 2)
        for method, args in [(t.api.lookup, ()), (t.api.parent, (2,)), (t.api.sample, ())]:
            with pytest.raises(Forbidden, match="outside search"):
                method(t.reader, owner, other.attempt, *args)
        with pytest.raises(Forbidden, match="outside search"):
            t.api.bind(t.writer, owner, t.task(owner, "bad-" + own.run), search.Fork(other.attempt, 2))
        print(f"{own.run} visible={','.join(sorted(ids))} denied={other.attempt}")
    print("lookup,parent,sample,bind=outside search in both directions")


def test_binding(tree):
    t = tree
    a, b = t.split()
    task = t.task(a, "new")
    with pytest.raises(ValueError, match="search"):
        t.api.bind(t.writer, b, task, t.fork)
    with pytest.raises(ValueError, match="step"):
        t.api.bind(t.writer, a, task, search.Fork(t.root.attempt, 2))
    t.api.bind(t.writer, a, task, t.fork)
    assert t.recovery(b).claim(t.token, "study", task, "wrong") is None
    assert t.recovery(a).claim(t.token, "study", task, "right")
    assert t.api.reopen(t.reader, b).available == D(".80")
    assert t.api.reopen(t.reader, a).available == D(".50")
    print("wrong label,missing step,wrong account denied; hold A=0.30 B=0")


def test_untrusted_edge(tree):
    t = tree
    a, b = t.split()
    left = t.finish(a, "left", t.fork, ".11")
    bad = t.finish(b, "wrong", search.Fork(t.root.attempt, 1), ".04", source=left)
    assert t.lab.export(bad).lineage == (t.root, left, bad)
    with pytest.raises(Withheld, match="lineage"):
        t.api.sample(t.reader, b, bad.attempt)
    print("uploaded parent differs from selected edge; sample withheld")


def test_atomic(tree):
    t = tree
    with pytest.raises(ValueError, match="step"):
        t.api.compare(t.writer, "base", search.Fork(t.root.attempt, 99), D(".80"))
    with pytest.raises(ValueError):
        t.api.compare(t.writer, "base", t.fork, D("NaN"))
    with pytest.raises(Forbidden):
        t.api.compare(t.reader, "base", t.fork, D(".80"))
    with t.store.transaction() as db:
        assert db.execute("SELECT count(*) FROM search_prefix").fetchone() == (0,)
        assert db.execute("SELECT count(*) FROM ledger_accounts").fetchone() == (1,)
    print("missing step,invalid allowance,reader write rejected; prefix_rows=0 accounts=1")


def test_costs(tree):
    t = tree
    a, b = t.split()
    t.finish(a, "left", t.fork, ".13")
    api, old = t.start(b, "right", t.fork)
    call = t.call(api, old, None)
    failure = worker.Evidence("infrastructure", None, "ConnectionError")
    assert api.report(t.token, old, failure, handback=True) == "infrastructure"
    new = api.reclaim(t.token, "study", old.task, "again").lease
    assert new.generation == 2
    t.finish(b, "right", t.fork, ".04", retry=(api, new))

    def check(b_actual, pending, total):
        report = t.api.costs(t.reader)
        with t.store.transaction() as db:
            amounts = db.execute("""
                SELECT account, sum(actual),sum(pending),count(*) FROM ledger_calls
                JOIN ledger_attempts USING(attempt) GROUP BY account
            """).fetchall()
        assert {s: (x, p, n) for s, x, p, n in amounts} == {
            "base": (D(".10"), 0, 1),
            a: (D(".13"), 0, 1),
            b: (D(b_actual), D(pending), 2),
        }
        for s, x, p, n in amounts:
            item = report.accounts[s]
            assert (item.confirmed, item.pending, item.calls) == (x, p, n)
        assert report.total == sum(row[1] for row in amounts) == D(total)
        assert t.api.reopen(t.reader, b).available == D(".80") - D(b_actual) - D(pending)
        print(f"shared=0.10 A=0.13 B={b_actual} B.pending={pending} calls=1+1+2 total=SQL={total}")

    check("0.04", "0.20", "0.27")
    late = Receipt("provider", D(".07"), request_id="req-1")
    api.book.settle(old.attempt, call, late)
    assert api.book.settle(old.attempt, call, late) == "duplicate"
    check("0.11", "0", "0.34")


def changed_bundle():
    # Same task and model, different message bytes.
    from sprout_ext.host.inputs import pack_task
    from tests.extension.test_claims import SOURCE

    return pack_task(
        SOURCE,
        model="openai/scripted",
        platform="linux/amd64",
        message=b"changed",
        resolve=lambda *_: "docker.io/library/python@sha256:" + "a" * 64,
    )


def test_wrong_input(tree):
    t = tree
    a, _ = t.split()
    task = submit(
        t.study.service, t.writer, "study", "changed", changed_bundle(), options=RootOptions(search=a)
    )
    with pytest.raises(ValueError, match="input"):
        t.api.bind(t.writer, a, task.task_id, t.fork)
    assert t.recovery(a).claim(t.token, "study", task.task_id, "changed") is None
    print("different message rejected before claim")


def test_initial_fork(tree):
    t = tree
    other = t.finish("base", "alt", t.fork, ".01")
    a, b = t.split()
    alt = t.api.parent(t.reader, a, other.attempt, 2)
    with pytest.raises(ValueError, match="initial fork"):
        t.api.bind(t.writer, a, t.task(a, "different"), alt)
    left = t.finish(a, "left", t.fork, ".03")
    fork = t.api.parent(t.reader, a, left.attempt, 2)
    tip = t.finish(a, "tip", fork, ".02", source=left)
    assert t.api.sample(t.reader, a, tip.attempt).lineage == (t.root, left, tip)
    assert tip.attempt not in t.api.reopen(t.reader, b).results
    print("different start rejected; own next fork=2 lineage=3 sibling_visible=0")


def test_task_set(tree):
    t = tree
    bundle = changed_bundle()
    template = submit(t.study.service, t.writer, "study", "second", bundle)
    Ledger(t.store, "set").open("study", D("1"), RATES)
    t.api.create(t.writer, "set", (t.study.task, template.task_id))
    origin = t.finish("set", "start", None, ".02")
    fork = search.Fork(origin.attempt, 1)
    a, b = t.api.compare(t.writer, "set", fork, D(".80"))
    for owner in (a, b):
        assert t.api.reopen(t.reader, owner).inputs == (t.study.bundle.digest, bundle.digest)
        t.finish(owner, "fork-" + owner, fork, ".02", source=origin)
        task = submit(t.study.service, t.writer, "study", owner, bundle, options=RootOptions(search=owner))
        with pytest.raises(ValueError, match="different parent input"):
            t.api.bind(t.writer, owner, task.task_id, fork)
        t.api.bind(t.writer, owner, task.task_id, None)
    print("task set=2 each; different input parent denied; second task bound independently")
