"""Local UC-2 fixtures. All images, worker ids and registry responses are synthetic."""

import asyncio
import fcntl
import json
import multiprocessing
import os
import secrets
import shutil
from contextlib import asynccontextmanager, contextmanager, nullcontext
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest

from sprout.harbor.overlay import overlay_for
from sprout_ext.cache import Cache, CacheError, Image, Observation, Poll, choose_worker, required_images
from sprout_ext.client import initialize_submissions, reopen, submit
from sprout_ext.inputs import pack_task, stage_task
from sprout_ext.leases import LeaseLost, Leases, install
from sprout_ext.service import Forbidden, Principal, Service, Unauthorized
from sprout_sandbox.btrfs_store import config_path
from sprout_sandbox.podman_pool import PodmanPool

PIN = "docker.io/library/python@sha256:" + "a" * 64
IMAGE = Image(PIN, "linux/amd64")
ID = "b" * 64


@pytest.mark.parametrize("kind", ["declared", "matching", "different", "dockerfile"])
def test_selected_bases_and_replay(tmp_path, kind, cache):
    task = shutil.copytree(Path(__file__).parents[1] / "fixtures/harbor/shell-task", tmp_path / "source")
    config = task / "task.toml"
    dockerfile = task / "environment/Dockerfile"
    if kind == "declared":
        dockerfile.unlink()
    elif kind == "different":
        dockerfile.write_text("FROM builder\nWORKDIR /build\n")
    else:
        if kind == "dockerfile":
            config.write_text(config.read_text().replace('docker_image = "python:3.11-slim"', ""))
        (dockerfile.parent / "data").write_text("local")
        dockerfile.write_text("FROM python:3.11-slim\nCOPY data /data\nRUN cat /data\n")
    with config.open("a") as f:
        f.write('\n[verifier.environment]\ndocker_image = "python:3.11-slim"\n')
    bundle = pack_task(task, model="scripted", platform=IMAGE.platform, resolve=lambda *_: PIN)
    root = tmp_path / "execution"
    manifest = stage_task(bundle.payload, bundle.digest, root)
    assert len(manifest["bases"]) == 2
    assert required_images(manifest) == (IMAGE,)
    for image in required_images(manifest):
        assert asyncio.run(cache.inspect(image)).state == "absent"
        assert asyncio.run(cache.prepare(image, policy=Slots())).image_id == ID
        assert asyncio.run(cache.inspect(image)).state == "ready"
    overlay = overlay_for(root / "environment", None if kind == "dockerfile" else PIN)
    if kind in {"matching", "dockerfile"}:
        assert overlay.base == PIN
        assert overlay.copies == ((root / "environment/data", "/data"),)
        assert overlay.runs == ("cat /data",)
    else:
        assert overlay is None
    print(kind, bundle.digest, "ready, replay", bool(overlay))


def test_warm_then_oldest_and_lone_cold():
    cold = Poll("A", 11, True, True, None, (Observation(IMAGE, 11, "absent"),))
    warm = Poll("B", 12, True, True, None, (Observation(IMAGE, 11, "ready", ID),))
    polls = [cold, warm, replace(warm, worker="C", polled_at=13)]
    placement = choose_worker((IMAGE,), polls, now=14, ttl=5)
    assert placement.worker == "B"
    assert [c.coverage for c in placement.candidates] == [("absent",), ("ready",), ("ready",)]
    assert choose_worker((IMAGE,), [cold], now=14, ttl=5).worker == "A"
    second = Image(PIN.replace("python", "other"), IMAGE.platform)
    assert choose_worker((IMAGE, second), polls, now=14, ttl=5).worker == "A"
    print([(c.poll.worker, c.poll.polled_at, c.coverage) for c in placement.candidates])
    print("selected", placement.worker, "cold alone", cold.worker)


def test_hard_constraints_and_stale_success():
    ready = Observation(IMAGE, 11, "ready", ID)
    warm = Poll("B", 12, True, True, None, (ready,))
    polls = [
        replace(warm, connected=False),
        replace(warm, worker="C", idle=False),
        replace(warm, worker="D", polled_at=9),
        replace(warm, worker="E", exclusion="wrong platform"),
    ]
    result = choose_worker((IMAGE,), polls, now=14, ttl=5)
    assert result.worker is None
    assert [c.exclusion for c in result.candidates] == [
        "disconnected",
        "busy",
        "stale poll",
        "wrong platform",
    ]
    assert result.candidates[0].coverage == ("unknown",)
    cold = Poll("A", 10, True, True, None, ())
    for stale in (replace(ready, observed_at=9), replace(ready, image=Image(PIN, "linux/arm64"))):
        result = choose_worker((IMAGE,), [replace(warm, inventory=(stale,)), cold], now=14, ttl=5)
        assert result.worker == "A"
        assert result.candidates[0].coverage == ("unknown",)
    print("UC2-exclusions", [c.exclusion for c in choose_worker((IMAGE,), polls, now=14, ttl=5).candidates])


_WRAPPER = r"""#!/bin/sh
set -eu
g=$(dirname "$0")
echo "$*" >> "$g/commands"
case "$1" in
    info) echo "true $g" ;;
    image)
        if test -e "$g/broken"; then echo 'storage error' >&2; exit 125; fi
        if ! test -e "$g/local"; then echo 'image not known' >&2; exit 125; fi
        cat "$g/local" ;;
    pull)
        if test -e "$g/deny"; then echo 'denied: private-test-detail' >&2; exit 125; fi
        sleep 0.05
        cp "$g/registry" "$g/local" ;;
    create) echo container ;;
    export) basename "$PWD" >> "$g/exports"; sleep 0.05; echo rootfs ;;
    unshare) cat >/dev/null ;;
    rm) ;;
    *) exit 2 ;;
esac
"""

_BTRFS = r"""#!/bin/sh
set -eu
case "$1 $2" in
    "subvolume create") mkdir "$3" ;;
    "property set") echo "ro=$5" > "$3/property" ;;
    "property get") test "$3" = -ts; test "$5" = ro; cat "$4/property" ;;
    *) exit 2 ;;
esac
"""


def _cache(root, store):
    path = root / store
    path.mkdir(exist_ok=True)
    pool = PodmanPool(path, podman_bin=str(root / "mirror-wrapper"))
    return Cache(pool, os.geteuid(), root, root / "locks")


@pytest.fixture
def cache(tmp_path, monkeypatch):
    for name, script in (("mirror-wrapper", _WRAPPER), ("btrfs", _BTRFS)):
        command = tmp_path / name
        command.write_text(script)
        command.chmod(0o700)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setattr("sprout_sandbox.btrfs_store.store_problem", lambda _: None)
    record = {"Id": ID, "Os": "linux", "Architecture": "amd64", "RepoDigests": [PIN], "Config": {}}
    (tmp_path / "registry").write_text(json.dumps([record]))
    return _cache(tmp_path, "store")


def test_reinspect_after_eviction(cache, tmp_path):
    def inspect():
        return asyncio.run(cache.inspect(IMAGE))

    observations = [inspect()]
    local = tmp_path / "local"
    shutil.copyfile(tmp_path / "registry", local)
    observations.append(inspect())
    base = asyncio.run(cache.pool.prepare(PIN))
    observations.append(inspect())
    shutil.rmtree(base)
    observations.append(inspect())
    local.unlink()
    observations.append(inspect())
    assert [o.state for o in observations] == ["absent", "image-only", "ready", "image-only", "absent"]
    assert observations[2].image_id == ID
    assert observations[0].observed_at <= observations[-1].observed_at
    assert "pull" not in (tmp_path / "commands").read_text()
    print("UC2-evict mirror-wrapper", [(o.state, o.image_id) for o in observations])


@pytest.mark.parametrize("change", ["config", "digest", "extract", "repo_digests", "malformed", "ro"])
def test_untrusted_base(cache, tmp_path, change):
    shutil.copyfile(tmp_path / "registry", tmp_path / "local")
    base = asyncio.run(cache.pool.prepare(PIN))
    sidecar = config_path(base)
    if change == "ro":
        (base / "property").write_text("ro=false")
    elif change == "malformed":
        sidecar.write_text("!")
    else:
        data = json.loads(sidecar.read_text())
        data[change] = None
        sidecar.write_text(json.dumps(data))
    item = asyncio.run(cache.inspect(IMAGE))
    assert item.state == "image-only" and item.reason
    print(change, item.state, item.reason)


def test_account_graph_and_inspect_failure(cache, tmp_path):
    for wrong in [replace(cache, uid=cache.uid + 1), replace(cache, graph_root=tmp_path / "wrong")]:
        with pytest.raises(CacheError, match="worker account or graph root"):
            asyncio.run(wrong.inspect(IMAGE))
    (tmp_path / "broken").touch()
    with pytest.raises(CacheError, match="cannot verify"):
        asyncio.run(cache.inspect(IMAGE))
    assert "pull" not in (tmp_path / "commands").read_text()


class Slots:
    """Fixture approval for a single private cache. M1f owns real reservations and pin release."""

    def __init__(self):
        self.pins = []

    def pull_slot(self):
        return nullcontext()

    async def before_extract(self, image, image_id):
        assert image_id == ID

    async def pin(self, ready):
        self.pins.append(ready)


def test_denial_and_retry(cache, tmp_path):
    denied = tmp_path / "deny"
    denied.touch()
    slots = Slots()
    with pytest.raises(CacheError) as failure:
        asyncio.run(cache.prepare(IMAGE, policy=slots))
    message = str(failure.value)
    assert PIN in message and "registry access denied" in message
    assert "private-test-detail" not in message and "Restore pull access" in message and "retry" in message
    assert not slots.pins and asyncio.run(cache.inspect(IMAGE)).state == "absent"
    print("mirror-wrapper absent", message)
    denied.unlink()
    item = asyncio.run(cache.prepare(IMAGE, policy=slots))
    assert slots.pins == [item] and item.state == "ready" and item.image_id == ID
    assert item.image == IMAGE and (cache.pool.store.bases / ID / "property").read_text().strip() == "ro=true"
    assert (tmp_path / "commands").read_text().splitlines().count(f"pull --platform linux/amd64 {PIN}") == 2
    print("retry", item.state, item.image.platform, item.image_id, "ro=true")


@pytest.mark.parametrize(
    "field,value,reason",
    [
        ("RepoDigests", [PIN[:-1] + "c"], "repository digest mismatch"),
        ("Architecture", "arm64", "image platform mismatch"),
        ("Variant", "v8", "image platform mismatch"),
        ("Id", "../bad", "invalid image ID"),
    ],
)
def test_mirror(cache, tmp_path, field, value, reason):
    registry = tmp_path / "registry"
    record = json.loads(registry.read_text())
    record[0][field] = value
    registry.write_text(json.dumps(record))
    slots = Slots()
    with pytest.raises(CacheError, match=reason):
        asyncio.run(cache.prepare(IMAGE, policy=slots))
    assert not slots.pins and not (tmp_path / "exports").exists()
    print("mirror-wrapper", field, reason, "exports=0 pins=0")


def _race(root, store, image, barrier):
    with patch("sprout_sandbox.btrfs_store.store_problem", return_value=None):
        worker = _cache(root, store)
        barrier.wait(timeout=30)
        slots = Slots()
        item = asyncio.run(worker.prepare(image, policy=slots))
        assert item.state == "ready" and item.image_id == ID and slots.pins == [item]


@pytest.mark.parametrize("aliases", [False, True])
def test_prepare_race(cache, tmp_path, aliases):
    alias = Image(PIN.replace("a" * 64, "c" * 64), IMAGE.platform)
    if aliases:
        record = json.loads((tmp_path / "registry").read_text())
        record[0]["RepoDigests"].append(alias.reference)
        (tmp_path / "local").write_text(json.dumps(record))
    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(4)
    children = [
        ctx.Process(target=_race, args=(tmp_path, store, image, barrier))
        for store in ("one", "two")
        for image in (IMAGE, alias if aliases else IMAGE)
    ]
    for child in children:
        child.start()
    try:
        for child in children:
            child.join(45)
            assert child.exitcode == 0
    finally:
        for child in children:
            if child.is_alive():
                child.kill()
                child.join()
    pulls = [line for line in (tmp_path / "commands").read_text().splitlines() if line.startswith("pull ")]
    exports = sorted((tmp_path / "exports").read_text().splitlines())
    assert pulls == ([] if aliases else [f"pull --platform linux/amd64 {PIN}"])
    assert exports == ["one", "two"]
    print("processes=4 aliases=%s pulls=%d exports=%s" % (aliases, len(pulls), exports))


def test_reservation_required(cache, tmp_path):
    with pytest.raises(TypeError):
        asyncio.run(cache.prepare(IMAGE))
    assert not (tmp_path / "commands").exists()


@pytest.fixture
def root_task(store, tmp_path):
    initialize_submissions(store)
    with store.transaction() as db:
        install(db)
    keys = {
        Principal(name, role, "study"): secrets.token_urlsafe(32)
        for name, role in (("A", "worker"), ("B", "worker"), ("writer", "submitter"), ("reader", "reader"))
    }
    commands = tmp_path / "commands"

    class TracedService(Service):
        @contextmanager
        def authorized(self, *args, **kwargs):
            before = commands.read_bytes() if commands.exists() else b""
            with super().authorized(*args, **kwargs) as auth:
                yield auth
                assert (commands.read_bytes() if commands.exists() else b"") == before

    service = TracedService(store, keys)
    sessions = {p.subject: service.login(secret) for p, secret in keys.items()}
    source = Path(__file__).parents[1] / "fixtures/harbor/shell-task"
    bundle = pack_task(source, model="openai/scripted", platform=IMAGE.platform, resolve=lambda *_: PIN)
    task = submit(service, sessions["writer"][1], "study", "root", bundle)
    return service, sessions, task, bundle


def test_postgres_pickup(cache, root_task, tmp_path):
    service, sessions, task, bundle = root_task
    session, token = sessions["A"]
    slots = Slots()
    allowed = {"capacity": True, "budget": True, "placement": True}

    def guard(db, worker, current):
        return all(allowed.values()) and bool(slots.pins)

    def state():
        return reopen(service, sessions["reader"][1], "study")[0].state

    async def scenario():
        images = required_images(bundle.manifest)
        cold = await cache.inspect(IMAGE)
        assert cold.state == "absent"
        poll = Poll("A", cold.observed_at, True, True, None, (cold,))
        assert choose_worker(images, [poll], now=cold.observed_at, ttl=30).worker == "A"
        ready = await cache.prepare(IMAGE, policy=slots)
        assert ready.state == "ready"
        local = tmp_path / "local"
        local.unlink()
        async with cache.admission(session, task, bundle, slots.pins, guard, ttl=30) as admit:
            assert Leases(service, admit).claim(token, "study", task.task_id, "cold") is None
        assert state() == "queued"
        print(
            "study/root",
            task.task_id[:8],
            bundle.digest[:15],
            "A cold selected, evicted before claim, queued",
        )
        slots.pins.clear()
        await cache.prepare(IMAGE, policy=slots)
        async with cache.admission(session, task, bundle, slots.pins, guard, ttl=30) as admit:
            server = Leases(service, admit)
            grant = server.claim(token, "study", task.task_id, "retry")
            assert grant.lease.generation == 1 and state() == "leased"
            replay = server.claim(token, "study", task.task_id, "retry")
            assert replay.lease == grant.lease and replay.expires_at == grant.expires_at
            assert replay.server_time >= grant.server_time and replay.sequence == grant.sequence
            allowed["capacity"] = False
            with pytest.raises(LeaseLost):
                server.renew(token, grant.lease, 1)
            allowed["capacity"] = True
        assert server.claim(token, "study", task.task_id, "retry") is None
        print("retry ready, leased generation=1, replay=same, capacity lost, renewal refused")

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "fault",
    [
        "capacity",
        "budget",
        "placement",
        "cancelled",
        "auth",
        "worker",
        "epoch",
        "digest",
        "task",
        "experiment",
        "expired",
        "unpinned",
        "changed",
    ],
)
def test_postgres_refusal(cache, root_task, store, tmp_path, fault):
    service, sessions, task, bundle = root_task
    session, token = sessions["A"]
    slots = Slots()
    asyncio.run(cache.prepare(IMAGE, policy=slots))
    expected = task
    if fault == "cancelled":
        with store.transaction() as db:
            db.execute("UPDATE submitted_tasks SET state='cancelled' WHERE task_id=%s", (task.task_id,))
    elif fault == "epoch":
        session = replace(session, epoch=session.epoch + 1)
    elif fault == "worker":
        token = sessions["B"][1]
    elif fault == "digest":
        expected = replace(task, digest="different")
    elif fault == "task":
        expected = replace(task, task_id="other")
    elif fault == "experiment":
        expected = replace(task, experiment="other")
    elif fault == "unpinned":
        slots.pins.clear()
    elif fault == "changed":
        path = tmp_path / "local"
        path.write_text(path.read_text().replace(ID, "c" * 64))

    def guard(db, worker, current):
        return fault not in {"capacity", "budget", "placement"}

    async def attempt():
        ttl = 0 if fault == "expired" else 30
        async with cache.admission(session, expected, bundle, slots.pins, guard, ttl=ttl) as admit:
            server = Leases(service, admit)
            if fault == "auth":
                with pytest.raises(Unauthorized):
                    server.claim("invalid", "study", task.task_id, "claim")
                with pytest.raises(Forbidden):
                    server.claim(sessions["reader"][1], "study", task.task_id, "claim")
            else:
                assert server.claim(token, "study", task.task_id, "claim") is None

    asyncio.run(attempt())
    with store.transaction() as db:
        assert db.execute("SELECT count(*) FROM task_leases").fetchone() == (0,)
    print("study/root", task.task_id[:8], fault, "leases=0")


_GATED_PULL = r"""
        store=$(basename "$PWD")
        echo "$$" > "$g/$store.pid"
        while ! test -e "$g/release"; do sleep 0.01; done
        if test "$store" = store && test -e "$g/fail-first"; then
            echo denied >&2
            exit 125
        fi
"""


def _live_pulls(root, store="*"):
    return sum(
        Path("/proc", pid).exists()
        for path in root.glob(f"{store}.pid")
        for pid in path.read_text().splitlines()
    )


class TrackedSlots(Slots):
    def __init__(self, root, store):
        super().__init__()
        self.root = root
        self.store = store
        self.active = 0
        self.live_at_release = []

    @asynccontextmanager
    async def pull_slot(self):
        self.active += 1
        try:
            yield
        finally:
            self.live_at_release.append(_live_pulls(self.root, self.store))
            self.active -= 1


def _pickup_after_warmup(root):
    flock = fcntl.flock

    def observe_contention(fd, operation):
        try:
            flock(fd, operation)
        except BlockingIOError:
            (root / "blocked").touch()
            raise

    with (
        patch("sprout_sandbox.btrfs_store.store_problem", return_value=None),
        patch.object(fcntl, "flock", observe_contention),
    ):
        other = _cache(root, "two")
        slots = TrackedSlots(root, "two")
        item = asyncio.run(other.prepare(IMAGE, policy=slots))
        assert item.state == "ready" and slots.pins == [item]
        assert slots.active == 0 and not any(slots.live_at_release)


async def _until(condition):
    async with asyncio.timeout(15):
        while not condition():
            await asyncio.sleep(0.005)


@pytest.mark.parametrize("mode", ["cancel", "control", "repeat", "cancel-denied"])
def test_pull_lifetime(cache, tmp_path, mode):
    wrapper = tmp_path / "mirror-wrapper"
    script = _WRAPPER.replace("    pull)\n", "    pull)\n" + _GATED_PULL)
    wrapper.write_text(
        script.replace(
            "    image)",
            """    image)
        if test "$(basename "$PWD")" = two; then
            if test -e "$g/local"; then echo present; else echo absent; fi >> "$g/inspects"
        fi""",
        )
    )
    if mode == "cancel-denied":
        (tmp_path / "fail-first").touch()
    slots = TrackedSlots(tmp_path, "store")
    waiter = multiprocessing.get_context("spawn").Process(target=_pickup_after_warmup, args=(tmp_path,))

    async def race():
        warm = asyncio.create_task(cache.prepare(IMAGE, policy=slots))
        try:
            await _until(lambda: _live_pulls(tmp_path) == 1)
            if mode != "control":
                warm.cancel()
                await asyncio.sleep(0)
            if mode == "repeat":
                warm.cancel()
                await asyncio.sleep(0)
            waiter.start()
            blocked = tmp_path / "blocked"
            await _until(lambda: blocked.exists() or _live_pulls(tmp_path) == 2)
            held = blocked.exists() and slots.active == 1 and not warm.done()
            peak = _live_pulls(tmp_path)
        finally:
            (tmp_path / "release").touch()
        if mode == "control":
            assert (await warm).state == "ready"
        else:
            with pytest.raises(asyncio.CancelledError):
                await warm
            assert not slots.pins
        await _until(lambda: not waiter.is_alive() and not _live_pulls(tmp_path))
        waiter.join()
        async with asyncio.timeout(5):
            async with cache.image_lock(IMAGE), slots.pull_slot():
                assert slots.active == 1
        return peak, held

    try:
        peak, held = asyncio.run(race())
    finally:
        if waiter.is_alive():
            waiter.kill()
            waiter.join()
    commands = (tmp_path / "commands").read_text()
    pulls = commands.count("pull --platform")
    exports = (tmp_path / "exports").read_text().splitlines()
    first_inspect = (tmp_path / "inspects").read_text().splitlines()[0]
    print(f"{mode} exit={waiter.exitcode} pulls={pulls} peak={peak} held={held} exports={exports}")
    print(
        f"waiter={first_inspect} live_at_release={slots.live_at_release} "
        f"slots={slots.active} live={_live_pulls(tmp_path)}"
    )
    assert waiter.exitcode == 0 and peak == 1 and held
    assert slots.live_at_release == [0, 0] and slots.active == 0
    assert first_inspect == ("absent" if mode == "cancel-denied" else "present")
    assert pulls == (2 if mode == "cancel-denied" else 1)
    assert exports == (["store", "two"] if mode == "control" else ["two"])


@pytest.mark.parametrize("kind", ["declared", "dockerfile"])
@pytest.mark.parametrize("warm", ["A", "B"])
def test_m1h_live_placement(kind, warm):
    from time import time

    from tests.extension.hosts import pair

    with pair(f"{kind}-{warm}", dockerfile=kind == "dockerfile") as hosts:
        hosts.submit()
        cold = "A" if warm == "B" else "B"
        first = hosts.call(warm, "warm")
        assert first["inventory"]["state"] == "ready"
        miss, hit = hosts.inspect(cold), hosts.inspect(warm)
        assert hit.state == "ready" and miss.state == "absent"
        now = time()
        polls = [
            Poll(cold, miss.observed_at, True, True, None, (miss,)),
            Poll(warm, hit.observed_at, True, True, None, (hit,)),
        ]
        choice = choose_worker((hit.image,), polls, now=now, ttl=60)
        print("placement", choice)
        assert choice.worker == warm
        result = hosts.call(choice.worker, "run")
        assert result["overlay"] == hosts.experiment
        assert hosts.call(cold, "warm")["inventory"]["image_id"] == hit.image_id
        for name in "AB":
            assert hosts.call(name, "evict")["inventory"]["state"] != "ready"
            assert hosts.inspect(name).state != "ready"
        stale = replace(hit, observed_at=now - 61)
        trace = choose_worker((hit.image,), [replace(polls[1], inventory=(stale,))], now=now, ttl=60)
        print("stale", trace)
        assert trace.candidates[0].coverage == ("unknown",)
        hosts.finished(result)


@pytest.mark.parametrize("name", ["A", "B"])
def test_m1h_live_denial(name):
    from time import time

    from tests.extension.hosts import pair

    with pair(f"denial-{name}") as hosts:
        hosts.submit()
        refusal = hosts.call(name, "deny")
        assert hosts.cfg["image"] in refusal["diagnostic"]
        assert refusal["inventory"]["state"] == "absent"
        hosts.queued()
        miss = hosts.inspect(name)
        assert miss.state == "absent"
        now = time()
        cold = choose_worker((miss.image,), [Poll(name, now, True, True, None, (miss,))], now=now, ttl=60)
        print("cold only", cold)
        assert cold.worker == name
        result = hosts.call(cold.worker, "run")
        ready = hosts.inspect(name)
        assert ready.image == miss.image and ready.state == "ready" and ready.image_id
        hosts.finished(result)
