"""One worker, private PostgreSQL, temporary trial files and scripted volume observations."""

import asyncio
import json
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from sprout._run.journal import JournalWriter
from sprout_ext.coord.client import submit
from sprout_ext.coord.leases import LEASE_SECONDS
from sprout_ext.coord.service import Forbidden, Principal, Service, Unauthorized
from sprout_ext.host.inputs import pack_task
from sprout_ext.host.parents import Local, Parents, Rejected, install
from sprout_ext.host.worker import Result, WorkerLeases, _digest, initialize_worker, stage
from sprout_sandbox.btrfs_store import config_path

WAIT = "waiting_for_parent"


@pytest.fixture
def case(store, tmp_path):
    initialize_worker(store)
    install(store)
    experiment = uuid4().hex
    now = [time.time()]
    worker, writer, reader, impostor = [
        Principal(uuid4().hex, role, experiment) for role in ("worker", "submitter", "reader", "worker")
    ]
    keys = {p: secrets.token_urlsafe(32) for p in (worker, writer, reader, impostor)}
    service = Service(store, keys, ttl_seconds=LEASE_SECONDS + 60, clock=lambda: now[0])

    def login():
        return service.login(keys[worker])[1]

    token = login()
    write = service.login(keys[writer])[1]

    def read():
        return service.login(keys[reader])[1]

    bundle = pack_task(
        Path(__file__).parents[1] / "fixtures/harbor/shell-task",
        model="openai/scripted",
        platform="linux/amd64",
        resolve=lambda *_: "docker.io/library/python@sha256:" + "a" * 64,
    )
    root = submit(service, write, experiment, "root", bundle)
    leases = WorkerLeases(service, lambda *_: True)
    grant = leases.claim(token, experiment, root.task_id, "baseline")
    lease = grant.lease
    name = "root-" + lease.attempt
    payload = json.dumps(
        asdict(Result(root.task_id, lease.attempt, name, {"score": 1}, None)), sort_keys=True
    ).encode()
    leases.record(token, lease, payload)
    leases.finish(token, lease, _digest(payload))
    trial = tmp_path / "trials" / name
    trial.mkdir(parents=True)
    task = stage(tmp_path / "inputs", bundle, bundle.digest)
    config = trial / "config.json"
    config.write_text(json.dumps({"task": {"path": str(task)}, "trial_name": name}))
    journal = trial / "agent" / "trajectory.jsonl"
    volume = tmp_path / "store"
    snap = volume / "snapshots" / "checkpoint"
    snap.mkdir(parents=True)
    side = config_path(snap)
    side.write_text('{"config":{}}')
    marker = volume / ".sprout-store-id"
    marker.write_text(str(uuid4()))
    fs = str(uuid4())
    meta = [str(uuid4()), True]
    local = Local(tmp_path, volume, lambda _: fs, lambda _: tuple(meta))
    with JournalWriter(journal) as log:
        log.emit("sandbox.created", store=str(volume))
        log.emit("run.started")
        log.emit("checkpoint.captured", step=2, captured=True, snapshot_id=snap.name)
        log.emit("run.finished")
    parents = Parents(service, worker, marker.read_text(), fs)
    parent = asyncio.run(parents.record(token, root.task_id, 2, local))
    branch = parents.queue(write, parent)

    def status():
        return parents.status(read(), branch)

    def proof(t, v=1):
        return asyncio.run(parents.prove(t, branch, v, local))

    return SimpleNamespace(**locals())


def test_return(case):
    c = case
    assert c.status().state == WAIT
    assert c.proof(c.token)
    assert not c.proof(c.token)
    c.now[0] += LEASE_SECONDS + 61
    assert c.status().state == WAIT and c.status().version == 2
    with pytest.raises(Unauthorized):
        c.proof(c.token, 2)
    token = c.login()
    assert c.status().state == WAIT
    assert not c.proof(token, 1)
    assert c.leases.claim(token, c.experiment, c.branch, "blocked") is None
    with c.store.transaction() as db:
        assert db.execute("SELECT count(*) FROM task_leases WHERE task_id=%s", (c.branch,)).fetchone() == (0,)
    other = submit(c.service, c.service.login(c.keys[c.writer])[1], c.experiment, "other", c.bundle)
    assert c.leases.claim(token, c.experiment, other.task_id, "independent")
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: c.proof(token, 2), range(2)))
    assert sorted(results) == [False, True] and not c.proof(token, 2)
    assert c.status().state == "released"

    async def use():
        async with c.parents.pinned(token, c.branch, 2, c.local) as target:
            assert target.trial == c.trial and target.step == 2 and target.store == c.volume
            with pytest.raises(BlockingIOError), c.local.pin(exclusive=True):
                pytest.fail("deletion bypassed pin")

    asyncio.run(use())
    c.login()
    assert c.status().state == WAIT and c.status().version == 3
    print("expired past lease, waiting leases=0 independent=claimed")
    print("version=2 concurrent releases=1 replay=0 pinned step=2 next=waiting version=3")


def test_enrollment(case):
    c = case
    foreign = c.service.login(c.keys[c.impostor])[1]
    with pytest.raises(Forbidden):
        c.proof(foreign)
    with pytest.raises(Forbidden):
        c.proof(c.write)
    assert c.status().state == WAIT
    print("same paths and display label, different enrollment denied, submitter denied")


def test_sealed(case):
    c = case
    assert asyncio.run(c.parents.record(c.token, c.root.task_id, 2, c.local)) == c.parent
    c.config.write_text(c.config.read_text() + " ")
    with pytest.raises(Rejected, match="immutable"):
        asyncio.run(c.parents.record(c.token, c.root.task_id, 2, c.local))
    unsealed = submit(c.service, c.write, c.experiment, "other", c.bundle)
    with pytest.raises(Rejected, match="sealed"):
        asyncio.run(c.parents.record(c.token, unsealed.task_id, 2, c.local))
    assert c.status().state == WAIT
    print("sealed input replay stable, overwrite and unsealed task rejected")


@pytest.mark.parametrize(
    "fault",
    [
        "marker",
        "filesystem",
        "config",
        "journal",
        "task content",
        "task path",
        "run",
        "step",
        "swept",
        "snapshot id",
        "snapshot uuid",
        "sidecar",
        "read-only",
        "missing snapshot",
        "trial path",
        "missing inputs",
    ],
)
def test_reject(case, fault):
    c = case
    if fault == "marker":
        c.marker.write_text(str(uuid4()))
    elif fault == "filesystem":
        c.local = replace(c.local, filesystem=lambda _: str(uuid4()))
    elif fault == "config":
        c.config.write_text(c.config.read_text() + " ")
    elif fault == "journal":
        c.journal.write_text(c.journal.read_text() + "\n")
    elif fault == "task content":
        (c.task / "task.toml").write_text("changed")
    elif fault == "task path":
        c.config.write_text(json.dumps({"task": {"path": str(c.trial)}}))
    elif fault in ("run", "step", "snapshot id", "swept"):
        records = list(map(json.loads, c.journal.read_text().splitlines()))
        if fault == "swept":
            records.append({"type": "snapshots.swept"})
        else:
            key = {"step": "step", "run": "run_id", "snapshot id": "snapshot_id"}[fault]
            records[2][key] = 3 if fault == "step" else "changed"
        c.journal.write_text("".join(json.dumps(r) + "\n" for r in records))
    elif fault == "snapshot uuid":
        c.meta[0] = str(uuid4())
    elif fault == "sidecar":
        c.side.write_text('{"config":{"User":"changed"}}')
    elif fault == "read-only":
        c.meta[1] = False
    elif fault == "missing snapshot":
        c.snap.rename(c.volume / "other")
    elif fault == "trial path":
        moved = c.trial.rename(c.trial.parent / "moved")
        c.trial.symlink_to(moved)
    elif fault == "missing inputs":
        c.config.unlink()
        c.journal.unlink()
        c.side.unlink()
    with pytest.raises(Rejected) as exc:
        asyncio.run(c.parents.prove(c.login(), c.branch, 1, c.local))
    reasons = str(exc.value)
    for expected in ["config", "journal", "sidecar"] if fault == "missing inputs" else [fault]:
        assert expected in reasons
    assert c.status().state == WAIT
    print(fault, "blocked", reasons)


def test_race(case):
    c = case
    assert c.proof(c.token)
    c.side.unlink()
    started = []

    async def resume():
        async with c.parents.pinned(c.token, c.branch, 1, c.local):
            started.append(True)

    with pytest.raises(Rejected, match="sidecar"):
        asyncio.run(resume())
    assert not started and c.status().state == WAIT and c.status().version == 2
    assert c.parents.confirm_loss(c.write, c.branch, 2)
    assert not c.parents.confirm_loss(c.write, c.branch, 2)
    c.side.write_text('{"config":{}}')
    assert not c.proof(c.login(), 2) and c.status().state == "needs_choice"
    print("deleted after proof, starts=0 waiting version=2 confirmed loss=needs_choice")


def test_waiting_poll(case):
    from sprout_ext.host.worker import Worker

    c = case
    assert c.proof(c.token)
    c.now[0] += LEASE_SECONDS + 61
    attempts = []

    def blocked(*_):
        attempts.append("stage or reserve")
        pytest.fail("branch reached root preparation")

    worker = Worker(
        c.service,
        c.worker,
        c.keys[c.worker],
        root=c.local.root,
        cache=None,
        platform=c.bundle.manifest["run"]["platform"],
        scripted_url="http://127.0.0.1:1/v1",
        reserve=blocked,
        can_stage=blocked,
        guard=blocked,
    )
    assert c.status().state == WAIT
    for _ in range(2):
        assert asyncio.run(worker.run_once(c.branch)) is None

    async def dispatch():
        async with c.parents.pinned(c.login(), c.branch, 2, c.local):
            attempts.append("scripted model call")

    with pytest.raises(Rejected, match="no current proof"):
        asyncio.run(dispatch())
    assert not attempts and c.status().version == 2
    print("waiting polls=2 staging=0 reservations=0 starts=0 scripted calls=0 cost=0")


def test_rotation_during_proof(case):
    c = case
    tokens = []

    def rotate(_):
        tokens.append(c.login())
        return tuple(c.meta)

    with pytest.raises(Unauthorized):
        asyncio.run(c.parents.prove(c.token, c.branch, 1, replace(c.local, subvolume=rotate)))
    assert c.status().state == WAIT
    assert c.proof(tokens[0])
    c.service._request("DELETE", "Bearer " + tokens[0])
    assert c.status().state == WAIT and c.status().version == 2
    print("rotated during inspection, old report denied, fresh proof accepted, revoked version=2")


def test_store_disappears(case):
    c = case
    assert c.proof(c.token)
    c.volume.rename(c.local.root / "unmounted")

    async def dispatch():
        async with c.parents.pinned(c.token, c.branch, 1, c.local):
            pytest.fail("missing store reached resume")

    with pytest.raises(Rejected, match="store path"):
        asyncio.run(dispatch())
    assert c.status().state == WAIT and c.status().version == 2
    print("store unavailable before pin, waiting version=2")


async def _use(parents, token, branch, version, local):
    async with parents.pinned(token, branch, version, local) as target:
        return target.step


@pytest.mark.parametrize("mode", ["same", "rotated", "removed", "verifier", "missing_verifier"])
def test_restart(case, socket_dir, mode):
    from contextlib import closing

    from sprout_ext.coord.store import Store

    c = case
    assert c.proof(c.token)
    reader = c.read()
    keys = c.keys.copy()
    if mode == "rotated":
        keys[c.worker] = secrets.token_urlsafe(32)
    elif mode == "removed":
        del keys[c.worker]
    elif mode in ("verifier", "missing_verifier"):
        with c.store.transaction() as db:
            db.execute(
                "UPDATE sessions SET verifier=%s WHERE role='worker' AND subject=%s",
                (b"changed" if mode == "verifier" else None, c.worker.subject),
            )
    c.store.close()
    with closing(Store(socket_dir)) as reopened:
        api = Service(reopened, keys, clock=lambda: c.now[0])
        parents = replace(c.parents, service=api)
        start = c.now[0]
        observations = []
        for offset in (0, 300, 600):
            c.now[0] = start + offset
            if mode == "same":
                assert asyncio.run(_use(parents, c.token, c.branch, 1, c.local)) == 2
            else:
                with pytest.raises(Unauthorized):
                    asyncio.run(_use(parents, c.token, c.branch, 1, c.local))
            state = parents.status(reader, c.branch)
            observations.append((state.state, state.version))
            print(mode, offset, state.state, state.version)
        expected = ("released", 1) if mode == "same" else (WAIT, 2)
        assert observations == [expected] * 3
        if mode != "same":
            restored = replace(c.parents, service=Service(reopened, c.keys, clock=lambda: c.now[0]))
            token = restored.service.login(c.keys[c.worker])[1]
            assert not asyncio.run(restored.prove(token, c.branch, 1, c.local))
            assert asyncio.run(restored.prove(token, c.branch, 2, c.local))
            assert asyncio.run(_use(restored, token, c.branch, 2, c.local)) == 2
            print("new session and proof required, step=2")


def _write_bundle(c, data):
    with c.store.transaction() as db:
        db.execute("UPDATE input_bundles SET payload=%s WHERE digest=%s", (data, c.bundle.digest))


@pytest.mark.parametrize("mode", ["stored", "local", "missing"])
def test_repair(case, mode):
    c = case
    assert c.proof(c.token)
    file = c.task / "task.toml"
    original = file.read_bytes()
    if mode == "stored":
        _write_bundle(c, b"!" + c.bundle.payload[1:])
    elif mode == "missing":
        with c.store.transaction() as db:
            db.execute(
                "UPDATE submitted_tasks SET experiment=%s WHERE task_id=%s", (uuid4().hex, c.root.task_id)
            )
    else:
        file.write_bytes(b"changed")
    for _ in range(2):
        with pytest.raises((Rejected, ValueError)):
            asyncio.run(_use(c.parents, c.token, c.branch, 1, c.local))
    state = c.status()
    if mode == "stored":
        _write_bundle(c, c.bundle.payload)
    elif mode == "missing":
        with c.store.transaction() as db:
            db.execute(
                "UPDATE submitted_tasks SET experiment=%s WHERE task_id=%s", (c.experiment, c.root.task_id)
            )
    else:
        file.write_bytes(original)
    try:
        old = asyncio.run(_use(c.parents, c.token, c.branch, 1, c.local))
    except Rejected:
        old = None
    print(mode, "refusals=2", state.state, state.version, "old step", old)
    assert (state.state, state.version, old) == (WAIT, 2, None)
    assert c.proof(c.token, 2)
    assert asyncio.run(_use(c.parents, c.token, c.branch, 2, c.local)) == 2
    print("fresh proof step=2")


@pytest.mark.parametrize("field", ["store_id", "filesystem"])
def test_changed_store_registration(case, field):
    c = case
    assert c.proof(c.token)
    changed = replace(c.parents, **{field: str(uuid4())})
    with pytest.raises(Rejected):
        asyncio.run(_use(changed, c.token, c.branch, 1, c.local))
    state = c.status()
    assert (state.state, state.version) == (WAIT, 2)
    with pytest.raises(Rejected, match="enrollment mismatch"):
        asyncio.run(changed.prove(c.token, c.branch, 2, c.local))
    assert c.proof(c.token, 2)
    print(field, "changed, old proof invalid, reverified version=2")


@pytest.mark.parametrize("stage", ["proof", "use"])
def test_bundle_race(case, stage):
    c = case
    if stage == "use":
        assert c.proof(c.token)

    def mutate(_):
        _write_bundle(c, b"!" + c.bundle.payload[1:])
        return tuple(c.meta)

    watched = replace(c.local, subvolume=mutate)
    with pytest.raises(Rejected, match="digest"):
        if stage == "proof":
            asyncio.run(c.parents.prove(c.token, c.branch, 1, watched))
        else:
            asyncio.run(_use(c.parents, c.token, c.branch, 1, watched))
    state = c.status()
    assert (state.state, state.version) == (WAIT, 1 if stage == "proof" else 2)
    print(stage, "changed during inspection, starts=0", state.state, state.version)


def test_stale_refusal(case):
    c = case
    assert c.proof(c.token)
    token = c.login()
    assert c.status().version == 2 and c.proof(token, 2)
    _write_bundle(c, b"!" + c.bundle.payload[1:])
    with pytest.raises(Rejected, match="no current proof"):
        asyncio.run(_use(c.parents, token, c.branch, 1, c.local))
    _write_bundle(c, c.bundle.payload)
    assert asyncio.run(_use(c.parents, token, c.branch, 2, c.local)) == 2
    print("stale version denied, current proof intact, step=2")


@pytest.mark.parametrize("readonly", [False, True])
def test_default_snapshot_identity(tmp_path, monkeypatch, readonly):
    import fcntl
    import os
    import struct

    identity = uuid4()
    info = struct.pack("=288xQ16s192x", int(readonly), identity.bytes)
    local = Local(tmp_path, tmp_path)

    def snapshot(fd, request, buffer):
        assert request == 0x81F8943C and len(buffer) == len(info)
        return info

    with monkeypatch.context() as patch:
        patch.setattr(os, "fstat", lambda fd: SimpleNamespace(st_ino=256))
        patch.setattr(fcntl, "ioctl", snapshot)
        assert local.subvolume(tmp_path) == (str(identity), readonly)
        with pytest.raises(ValueError, match="missing snapshot uuid"):
            info = bytes(len(info))
            local.subvolume(tmp_path)


def test_default_snapshot_rejects_nonroot(tmp_path):
    local = Local(tmp_path, tmp_path)
    with pytest.raises(ValueError, match="subvolume root"):
        local.subvolume(tmp_path)
    link = tmp_path / "alias"
    link.symlink_to(tmp_path)
    with pytest.raises(OSError):
        local.subvolume(link)


def test_m2g_live_disconnect():
    from tests.extension import hosts

    hosts.configuration()
    with hosts.recovery("return") as gate:
        baseline = gate.baseline()
        before = gate.balance()
        branch = gate.queue()
        gap = gate.disconnect(branch, baseline)
        assert gap > LEASE_SECONDS
        assert gate.balance() == before
        gate.reject_mismatches(branch)
        assert gate.proof(branch) and not gate.proof(branch)
        child = gate.resume(branch, baseline)
        gate.compare(baseline, child)
        assert gate.balance() > before
        print("C4 releases=1 replay=0 cost_delta=", gate.balance() - before)


def test_m2g_live_loss():
    from tests.extension import hosts

    hosts.configuration()
    with hosts.recovery("loss") as gate:
        baseline = gate.baseline()
        before = gate.balance()
        branches = [gate.queue() for _ in range(3)]
        local = Local(gate.local.root, gate.local.store)
        parent = gate.control.describe(gate.read, branches[0]).parent
        snapshot = local.store / "snapshots" / parent.snapshot
        assert local.subvolume(snapshot) == (parent.subvolume, True)
        with pytest.raises(ValueError, match="subvolume root"):
            local.subvolume(snapshot / "app")
        print("C5 default Local uuid=matched readonly=true nested=refused")
        gate.remove_snapshot(branches[0])
        for branch, action in zip(branches, ("cancel", "replace", "root"), strict=True):
            assert gate.status(branch).state == "needs_choice"
            gate.choose(branch, action)
            assert gate.balance() == before
        gate.check_export(baseline)
