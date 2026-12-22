"""C5 against private PostgreSQL, disposable local inputs and scripted volume identities."""

import asyncio
import json
import shutil
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from decimal import Decimal
from threading import Barrier
from uuid import uuid4

import pytest

from sprout._run.journal import JournalWriter
from sprout_ext.client import submit
from sprout_ext.history import History, Stream, Uploader, initialize_history
from sprout_ext.parents import Rejected, install
from sprout_ext.service import Forbidden, Unauthorized
from sprout_ext.worker import Result, _digest
from sprout_sandbox.btrfs_store import config_path
from tests.extension.test_history import raw
from tests.extension.test_recovery import WAIT
from tests.extension.test_recovery import case as case


@pytest.fixture
def lost(case):
    c = case
    initialize_history(c.store)
    c.history = History(c.service, c.experiment)
    task = submit(c.service, c.write, c.experiment, "original", c.bundle).task_id
    lease = c.leases.claim(c.token, c.experiment, task, "original").lease
    c.stream = c.history.register(c.leases, c.token, lease, "original")
    c.original = c.trial.parent / ("root-" + lease.attempt)
    c.original.mkdir()
    cfg = json.loads(c.config.read_bytes())
    cfg["trial_name"] = c.original.name
    (c.original / "config.json").write_text(json.dumps(cfg))
    c.snapshot = c.snap.parent / "original"
    c.snapshot.mkdir()
    config_path(c.snapshot).write_bytes(c.side.read_bytes())
    path = c.original / "agent" / "trajectory.jsonl"
    with JournalWriter(path, run_id=c.stream.run) as writer:
        writer.emit("sandbox.created", store=str(c.volume))
        writer.emit("run.started")
        raw(writer, 1)
        writer.emit("checkpoint.captured", step=1, captured=True, snapshot_id=c.snapshot.name)
        writer.emit("run.finished", status="completed")
    assert Uploader(c.history, c.stream, path, c.tmp_path / "pending").sync(c.token, closed=True) == 5
    payload = json.dumps(asdict(Result(task, lease.attempt, c.original.name, {"score": 1}, None))).encode()
    c.leases.record(c.token, lease, payload)
    c.leases.finish(c.token, lease, _digest(payload))
    c.source = asyncio.run(c.parents.record(c.token, task, 1, c.local))
    c.old = c.parents.queue(c.write, c.source)
    c.calls = []
    return c


def inspect(c):
    report = c.parents.describe(c.read(), c.old)
    parent = report.parent
    assert (parent.attempt, parent.run, parent.step) == (c.stream.attempt, c.stream.run, 1)
    view = c.history.read(c.read(), Stream(parent.attempt, parent.run))
    assert not view.issues and view.ack == 5
    assert len(c.history.export(c.read(), c.stream).records) == 1
    return report


def dispatch(c, *tasks):
    for task in tasks:
        if task and c.leases.claim(c.token, c.experiment, task, uuid4().hex):
            c.calls.append(Decimal("0.25"))


def probe(c, *tasks):
    dispatch(c, *tasks)
    with c.store.transaction() as db:
        assert db.execute(
            "SELECT count(*) FROM task_leases WHERE task_id=ANY(%s)", (list(tasks),)
        ).fetchone() == (0,)
    assert not c.calls
    return f"calls={len(c.calls)} charges={sum(c.calls)} leases=0"


def confirm(c):
    assert c.parents.confirm_loss(c.write, c.old, 1)
    assert not c.parents.confirm_loss(c.write, c.old, 1)
    assert not asyncio.run(c.parents.prove(c.token, c.old, 2, c.local))
    report = inspect(c)
    assert report.status.state == "needs_choice" and report.reason == "permanent loss confirmed"


def resolve(c, action, version=2, **kwargs):
    return asyncio.run(c.parents.resolve(c.write, c.old, version, action, **kwargs))


def alternate(c):
    return dict(parent_id=c.parent, step=2, worker_token=c.token, local=c.local)


@pytest.mark.parametrize("item", ["snapshot", "trial"])
def test_deletion(lost, item):
    c = lost

    async def remove():
        async with c.parents.witness_deletion(c.token, c.old, 1, c.local, item) as path:
            assert path == (c.snapshot if item == "snapshot" else c.original)
            with pytest.raises(BlockingIOError), c.local.pin():
                pytest.fail("pin failed")
            shutil.rmtree(path)

    asyncio.run(remove())
    report = inspect(c)
    assert report.status.state == "needs_choice" and report.reason == f"deleted {item}"
    assert not asyncio.run(c.parents.prove(c.token, c.old, 2, c.local))
    print(report.reason, report.status.state, "history=5 step=1", probe(c, c.old))


def test_absence(lost):
    c = lost
    c.snapshot.rmdir()
    (c.original / "config.json").unlink()
    config_path(c.snapshot).unlink()
    with pytest.raises(Rejected, match="missing snapshot"):
        asyncio.run(c.parents.prove(c.token, c.old, 1, c.local))
    report = inspect(c)
    assert {"config", "missing snapshot", "sidecar"} <= set(report.issues)
    assert report.status.state == WAIT and report.reason is None
    with pytest.raises(Rejected):
        resolve(c, "cancel", version=1)
    print("missing=config,snapshot,sidecar", WAIT, probe(c, c.old))
    confirm(c)
    assert inspect(c).issues == report.issues
    print("submitter confirmed permanent loss needs_choice history=5", probe(c, c.old))


def test_identity(lost):
    c = lost
    foreign = c.service.login(c.keys[c.impostor])[1]
    labels = {c.worker: "shared", c.impostor: "shared"}
    assert labels[c.worker] == labels[c.impostor] and c.worker.subject != c.impostor.subject
    for adapter in (c.parents, replace(c.parents, worker=c.impostor)):
        with pytest.raises(Forbidden, match="installation mismatch"):
            asyncio.run(adapter.prove(foreign, c.old, 1, c.local))
    changed = replace(c.parents, store_id=str(uuid4()), filesystem=str(uuid4()))
    with pytest.raises(Rejected, match="store id.*filesystem"):
        asyncio.run(changed.prove(c.token, c.old, 1, c.local))
    assert inspect(c).status.state == WAIT
    assert inspect(c).issues == ("store id", "filesystem")
    print("same display label: installation mismatch denied; store id, filesystem rejected", probe(c, c.old))


def test_unproven(lost):
    c = lost

    async def unchanged():
        async with c.parents.witness_deletion(c.token, c.old, 1, c.local, "trial"):
            pass

    with pytest.raises(Rejected):
        asyncio.run(unchanged())
    c.original.rename(c.original.parent / "moved")
    with pytest.raises(Rejected, match="trial path"):
        asyncio.run(c.parents.prove(c.token, c.old, 1, c.local))
    report = inspect(c)
    assert report.status.state == WAIT and "trial path" in report.issues
    print("unchanged=denied missing=trial path", WAIT, probe(c, c.old))


@pytest.mark.parametrize("action", ["cancel", "replace", "root"])
def test_resolve(lost, action):
    c = lost
    confirm(c)
    print("before needs_choice history=5 step=1", probe(c, c.old))
    kwargs = {"cancel": {}, "replace": alternate(c), "root": {"budget": Decimal("12.3401")}}[action]
    receipt = resolve(c, action, **kwargs)
    install(c.store)
    assert resolve(c, action, **kwargs) == receipt
    report = inspect(c)
    with c.store.transaction() as db:
        assert db.execute("SELECT needs_choice FROM parent_branches WHERE id=%s", (c.old,)).fetchone() == (
            False,
        )
    assert report.receipt == receipt and receipt.actor == c.writer.subject and receipt.branch == c.old
    assert receipt.action == action and report.status.state == (
        "cancelled" if action == "cancel" else "replaced"
    )
    assert not c.parents.confirm_loss(c.write, c.old, report.status.version)
    assert not asyncio.run(c.parents.prove(c.token, c.old, report.status.version, c.local))
    with pytest.raises(Rejected):
        resolve(c, "root", budget=Decimal("99"))
    if action == "replace":
        assert receipt.task != c.old and receipt.parent_id == c.parent and receipt.step == 2
        new = c.parents.describe(c.read(), receipt.task)
        assert new.parent.attempt == c.lease.attempt and new.status.state == WAIT
        assert asyncio.run(c.parents.prove(c.token, receipt.task, 1, c.local))
    elif action == "root":
        assert receipt.task and receipt.task != c.old and receipt.budget == Decimal("12.3401")
        assert receipt.parent_id is receipt.step is None
    else:
        assert receipt.task is receipt.budget is None
    print(
        "after",
        action,
        "step",
        receipt.step,
        "budget",
        receipt.budget,
        "actor=verified receipts=1 history=5",
        probe(c, c.old, receipt.task),
    )


def test_alternate_checks(lost):
    c = lost
    confirm(c)
    for change in [
        dict(step=True),
        dict(step=1),
        dict(parent_id=c.source, step=1),
        dict(parent_id="missing"),
    ]:
        with pytest.raises(Rejected):
            resolve(c, "replace", **(alternate(c) | change))
    c.meta[1] = False
    with pytest.raises(Rejected, match="read-only"):
        resolve(c, "replace", **alternate(c))
    c.meta[1] = True
    c.side.unlink()
    with pytest.raises(Rejected, match="sidecar"):
        resolve(c, "replace", **alternate(c))
    assert inspect(c).receipt is None
    print("invalid step, original, absent, writable, missing sidecar rejected receipts=0", probe(c, c.old))


def test_gate(lost):
    c = lost
    confirm(c)
    for budget in (None, 0, True, 0.3, "1", Decimal(-1), Decimal(0), Decimal("NaN"), Decimal("Infinity")):
        with pytest.raises(Rejected):
            resolve(c, "root", budget=budget)
    for action, kw in [("cancel", {"budget": Decimal(1)}), ("root", alternate(c)), ("other", {})]:
        with pytest.raises(Rejected):
            resolve(c, action, **kw)
    with pytest.raises(Rejected):
        resolve(c, "cancel", version=1)
    for token in (c.token, c.read()):
        with pytest.raises(Forbidden):
            asyncio.run(c.parents.resolve(token, c.old, 2, "cancel"))
    old = c.token
    c.token = c.login()
    with pytest.raises(Unauthorized):
        resolve(c, "replace", **(alternate(c) | dict(worker_token=old)))
    assert inspect(c).receipt is None
    print(
        "invalid budget, mixed choices, stale version, wrong role and stale session denied", probe(c, c.old)
    )


@pytest.mark.parametrize("mode", ["cancel", "replace", "root", "mixed"])
def test_once(lost, mode):
    c = lost
    confirm(c)
    print("before", probe(c, c.old))
    start = Barrier(3)

    def submit_choice(action):
        kwargs = {"cancel": {}, "replace": alternate(c), "root": {"budget": Decimal("8")}}[action]
        start.wait(timeout=10)
        try:
            return resolve(c, action, **kwargs)
        except Rejected:
            return None

    actions = ["cancel", "replace", "root"] if mode == "mixed" else [mode] * 3
    with ThreadPoolExecutor(3) as pool:
        receipts = list(pool.map(submit_choice, actions))
    receipt = inspect(c).receipt
    assert receipt and receipts.count(receipt) == (1 if mode == "mixed" else 3)
    assert all(r in (None, receipt) for r in receipts)
    with c.store.transaction() as db:
        assert db.execute("SELECT count(*) FROM parent_branches").fetchone() == (
            2 + (receipt.action == "replace"),
        )
    print(mode, "requests=3 receipts=1 after", probe(c, c.old, receipt.task))


def test_session_race(lost):
    c = lost
    with pytest.raises(Rejected, match="choice unavailable"):
        resolve(c, "replace", **alternate(c))
    confirm(c)

    def rotate(path):
        c.token = c.login()
        return tuple(c.meta)

    with pytest.raises(Unauthorized):
        resolve(c, "replace", **(alternate(c) | {"local": replace(c.local, subvolume=rotate)}))
    assert inspect(c).receipt is None
    print("premature choice denied session changed during proof receipts=0", probe(c, c.old))


def test_control(lost):
    c = lost
    confirm(c)
    print("blocked", probe(c, c.old))
    control = submit(c.service, c.write, c.experiment, "control", c.bundle)
    dispatch(c, control.task_id)
    assert c.calls == [Decimal("0.25")]
    print("independent control calls=1 scripted units=0.25")
