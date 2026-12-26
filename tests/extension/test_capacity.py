"""C3. Real Linux processes and file locks, private fake Podman graph and btrfs commands."""

import asyncio
import multiprocessing
import time
from unittest.mock import patch

import pytest

from sprout_ext.host.cache import CacheError, Image
from sprout_ext.host.capacity import Capacity, Growth, Paused, Space, Volume
from tests.extension import test_cache as fixtures

cache = fixtures.cache
root_task = fixtures.root_task
IMAGE = fixtures.IMAGE
PLAN = Growth(Space(20, 1), Space(30, 2), Space(10, 2), Space(10, 1))
FLOOR = Space(10, 2)


class Meter:
    def __init__(self, root):
        self.root = root
        self.graph = Volume("graph", 100, None)
        self.store = Volume("store", 100, 20)

    def __call__(self, path):
        return self.graph if path == self.root else self.store


def capacity(worker, meter, pulls=2, interval=30):
    return Capacity(worker, worker.pool.store.path, FLOOR, pulls=pulls, measure=meter, interval=interval)


@pytest.mark.parametrize("fault", ["graph", "data", "metadata", "unknown", "shared", "moved"])
def test_headroom(cache, tmp_path, fault):
    meter = Meter(tmp_path)
    manager = capacity(cache, meter)

    async def scenario():
        if fault == "shared":
            meter.graph = meter.store = Volume("same", 79, 20)
        elif fault == "graph":
            meter.graph = Volume("graph", 29, None)
        elif fault == "metadata":
            meter.store = Volume("store", 100, 6)
        elif fault == "unknown":
            meter.store = None
        elif fault == "data":
            meter.store = Volume("store", 59, 20)
        with pytest.raises(Paused) as error:
            async with manager.reserve(PLAN) as hold:
                if fault == "moved":
                    meter.store = Volume("replaced", 200, 100)
                    await hold.check()
                pytest.fail("unsafe admission")
        assert not (tmp_path / "commands").exists()
        meter.graph = meter.store = Volume("same", 80, 8)
        async with manager.reserve(PLAN) as hold:
            assert hold.eligible
            assert hold.reserved == {"same": Space(70, 6)}
            print(fault, str(error.value), "restored=80/8 reserved=70/6 floor=10/2 admitted")

    asyncio.run(scenario())


def _compete(root):
    with patch("sprout_sandbox.btrfs_store.store_problem", return_value=None):
        worker = fixtures._cache(root, "two")
        meter = Meter(root)
        meter.store = Volume("store", 1000, 100)
        meter.graph = Volume("graph", 49, None)

        async def attempt():
            with pytest.raises(Paused, match="data"):
                async with capacity(worker, meter).reserve(PLAN):
                    pytest.fail("double booking")

        asyncio.run(attempt())


def test_process_reservations(cache, tmp_path):
    async def scenario():
        manager = capacity(cache, Meter(tmp_path))
        async with manager.reserve(PLAN):
            child = multiprocessing.get_context("spawn").Process(target=_compete, args=(tmp_path,))
            child.start()
            child.join(20)
            assert child.exitcode == 0
        assert not list(cache.locks.glob("*.hold"))
        print("graph free=49 floor=10 held=20 incoming=20 second=paused released=20")

    asyncio.run(scenario())


def test_periodic_recheck(cache, tmp_path):
    meter = Meter(tmp_path)

    async def scenario():
        async with capacity(cache, meter, interval=0.05).reserve(PLAN) as hold:
            meter.store = None
            await asyncio.wait_for(hold.paused.wait(), 3)
            assert not hold.eligible and list(cache.locks.glob("*.hold"))
            print("monitor=paused hold=retained")
        assert not hold.eligible and not list(cache.locks.glob("*.hold"))

    asyncio.run(scenario())


def test_before_extract(cache, tmp_path):
    meter = Meter(tmp_path)

    def measure(path):
        if (tmp_path / "local").exists() and path != tmp_path:
            return Volume("store", 59, 20)
        return meter(path)

    async def scenario():
        with pytest.raises(Paused, match="data"):
            async with capacity(cache, measure).reserve(PLAN) as hold:
                await cache.prepare(IMAGE, policy=hold)
        assert (tmp_path / "local").exists() and not (tmp_path / "exports").exists()
        assert not list(cache.locks.glob("*.hold"))
        print("pull=1 store free=59 required=60 exports=0 holds=0")

    asyncio.run(scenario())


def test_m1h_unallocated(cache, tmp_path):
    """Replay the two outstanding holds and the last warm-up on the same store."""
    from dataclasses import replace
    from types import SimpleNamespace

    from tests.extension import hosts

    def probe(command, **kwargs):
        if command[0] == "findmnt":
            return "btrfs fs1"
        if command[2] == "df":
            return (
                "Data, single: total=5377097728, used=2984124416\n"
                "Metadata, DUP: total=1073741824, used=240926720\n"
            )
        return (
            "Device unallocated: 314581188608\nDevice missing: 0\nMultiple profiles: no\n"
            "Data,single: Size:5377097728, Used:2984124416 (55.50%)\n"
            "Metadata,DUP: Size:1073741824, Used:240926720 (22.44%)\n"
        )

    def measure(path):
        if path == tmp_path:
            return Volume("graph", 2**36, None)
        return hosts.measure_linux(path)

    async def scenario():
        manager = Capacity(cache, tmp_path, hosts.FLOOR, 1, measure=measure)
        warm = replace(hosts.PLAN, sandbox=Space(0, 0), upload=Space(0, 0))
        async with manager.reserve(hosts.PLAN), manager.reserve(warm):
            async with manager.reserve(warm) as last:
                await last.check()
                assert last.eligible
                print("pool_free=2392973312 required=2415919104 holds=3 admitted")

    stat = SimpleNamespace(f_bavail=316973113344, f_frsize=1)
    with patch("subprocess.check_output", side_effect=probe), patch("os.statvfs", return_value=stat):
        asyncio.run(scenario())


def test_linux_probe(tmp_path):
    from sprout_ext.host.capacity import measure_linux

    def sample(rows, spare=0, missing=0, multiple="no"):
        output = (
            f"Device unallocated: {spare}\nDevice missing: {missing}\nMultiple profiles: {multiple}\n{rows}"
        )
        with patch("subprocess.check_output", side_effect=["btrfs fs1", output]):
            return measure_linux(tmp_path)

    pools = "Data,single: Size:120, Used:20\nMetadata,DUP: Size:50, Used:30\n"
    assert sample(pools) == Volume("btrfs:fs1", 100, 20)
    assert sample(pools.splitlines()[0]) is None
    assert sample(pools * 2) is None
    assert sample("Data+Metadata,single: Size:120, Used:20") is None
    assert sample(pools, 401) == Volume("btrfs:fs1", 300, 120)
    assert sample(pools.replace("single", "DUP"), 400) == Volume("btrfs:fs1", 200, 120)
    assert sample(pools.replace("DUP", "single"), 400) == Volume("btrfs:fs1", 300, 220)
    assert sample(pools.replace("single", "RAID1"), 400) is None
    assert sample(pools.replace("DUP", "unknown"), 400) is None
    assert sample(pools.replace("Used:30", "Used:51"), 400) is None
    assert sample(pools, "unknown") is None
    assert sample(pools, 400, missing=1) is None
    assert sample(pools, 400, multiple="yes") is None
    with patch("os.statvfs") as stat:
        stat.return_value.f_bavail, stat.return_value.f_frsize = 12, 4
        assert sample(pools, 400) == Volume("btrfs:fs1", 48, 120)
    print("usage data=100 metadata=20 spare=401 split=300/120 statfs_cap=48 ambiguous=unknown")


def image(key):
    return Image(f"example.org/fixture/{key}@sha256:" + key * 64, "linux/amd64")


_MULTI = r"""#!/bin/sh
set -eu
g=$(dirname "$0")
store=$(basename "$PWD")
echo "$*" >> "$g/commands"
key=$(for arg do last=$arg; done; printf %.1s "${last##*:}")
event() { echo "$(date +%s%N) $1 $key $store $$" >> "$g/events"; }
case "$1 $2" in
    "info --format") echo "true $g" ;;
    "image inspect")
        if ! test -e "$g/local-$key"; then echo 'image not known' >&2; exit 125; fi
        cat "$g/local-$key" ;;
    "pull --platform")
        event start
        while test -e "$g/block"; do sleep 0.01; done
        if test -e "$g/deny"; then event denied; echo denied >&2; exit 125; fi
        cp "$g/registry-$key" "$g/local-$key"
        event end ;;
    "create --entrypoint") echo "$key" ;;
    export*) event export; echo rootfs ;;
    unshare*) cat >/dev/null ;;
    rm*) ;;
    ps*) if test -e "$g/in-use-$key"; then echo container; fi ;;
    "image rm") event remove; rm "$g/local-$key" ;;
    *) exit 2 ;;
esac
"""


@pytest.fixture
def graph(cache, tmp_path):
    import json

    (tmp_path / "mirror-wrapper").write_text(_MULTI)
    script = fixtures._BTRFS.replace(
        "    *) exit 2",
        """    "subvolume delete") rm "$3/property"; rmdir "$3" ;;
    *) exit 2""",
    )
    (tmp_path / "btrfs").write_text(script)
    for key in "abcdef":
        record = {
            "Id": key * 64,
            "Os": "linux",
            "Architecture": "amd64",
            "RepoDigests": [image(key).reference],
            "RepoTags": [],
            "Config": {},
        }
        (tmp_path / f"registry-{key}").write_text(json.dumps([record]))
    return cache


def roomy(path):
    return Volume("shared", 10000, 1000)


def _worker(root, store, key, barrier):
    with patch("sprout_sandbox.btrfs_store.store_problem", return_value=None):
        cache = fixtures._cache(root, store)

        async def prepare():
            async with capacity(cache, roomy).reserve(PLAN) as hold:
                barrier.wait(timeout=25)
                ready = await cache.prepare(image(key), policy=hold)
                assert ready.state == "ready" and hold.pins == (ready,)

        asyncio.run(prepare())


def events(root):
    log = root / "events"
    return [line.split() for line in log.read_text().splitlines()] if log.exists() else []


def trace(root):
    live = set()
    peak = 0
    pulls, exports = [], []
    records = events(root)
    for stamp, action, key, store, pid in records:
        if action == "start":
            pulls.append(key)
            live.add(pid)
        elif action in {"end", "denied"}:
            live.remove(pid)
        elif action == "export":
            exports.append((key, store))
        peak = max(peak, len(live))
        print(
            f"+{(int(stamp) - int(records[0][0])) // 1000000}ms {action} "
            f"image={key} store={store} live={len(live)}"
        )
    assert not live and not list((root / "locks").glob("*.hold"))
    print(f"peak={peak} pulls={len(pulls)} exports={len(exports)} holds=0")
    return peak, sorted(pulls), sorted(exports)


def test_shared_slots(graph, tmp_path):
    work = [("one", "a"), ("one", "a"), ("two", "a"), ("two", "b"), ("three", "c"), ("one", "d")]
    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(len(work))
    children = [ctx.Process(target=_worker, args=(tmp_path, store, key, barrier)) for store, key in work]
    block = tmp_path / "block"
    block.touch()
    for child in children:
        child.start()
    try:
        deadline = time.monotonic() + 30
        while len(events(tmp_path)) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert len(events(tmp_path)) == 2
        block.unlink()
        for child in children:
            child.join(30)
            assert child.exitcode == 0
    finally:
        block.unlink(missing_ok=True)
        for child in children:
            if child.is_alive():
                child.kill()
                child.join()
    assert trace(tmp_path) == (2, list("abcd"), sorted({(k, s) for s, k in work}))


@pytest.mark.parametrize("mode", ["cancel", "deny"])
def test_release(graph, tmp_path, mode):
    async def scenario():
        manager = capacity(graph, roomy, pulls=1)

        async def run(key):
            async with manager.reserve(PLAN) as hold:
                return await graph.prepare(image(key), policy=hold)

        if mode == "cancel":
            block = tmp_path / "block"
            block.touch()
            first = asyncio.create_task(run("a"))
            try:
                await fixtures._until(lambda: bool(events(tmp_path)))
                first.cancel()
                second = asyncio.create_task(run("b"))
                await fixtures._until(lambda: len(list(graph.locks.glob("*.hold"))) == 2)
                first.cancel()
                await asyncio.sleep(0)
                assert len(events(tmp_path)) == 1 and not first.done()
            finally:
                block.unlink()
            with pytest.raises(asyncio.CancelledError):
                await first
            assert (await second).state == "ready"
        else:
            (tmp_path / "deny").touch()
            with pytest.raises(CacheError, match="denied"):
                await run("a")
            assert not list(graph.locks.glob("*.hold"))
            (tmp_path / "deny").unlink()
        assert (await run("a")).state == "ready"

    asyncio.run(asyncio.wait_for(scenario(), 15))
    peak, pulls, exports = trace(tmp_path)
    assert peak == 1 and pulls == (["a", "b"] if mode == "cancel" else ["a", "a"])
    assert len(exports) == (2 if mode == "cancel" else 1)


@pytest.mark.parametrize("fault", ["unknown", "low", "monitor", "guard"])
def test_postgres_capacity(store, cache, tmp_path, root_task, fault):
    service, sessions, task, bundle = root_task
    session, token = sessions["A"]
    meter = Meter(tmp_path)
    locked = False

    def measure(path):
        assert not locked
        return meter(path)

    def count():
        with store.transaction() as db:
            return db.execute("SELECT count(*) FROM task_leases").fetchone()[0]

    async def claim(hold, allow):
        nonlocal locked
        async with hold.admission(session, task, bundle, lambda *_: allow, ttl=30) as admit:
            if fault == "monitor" and not allow:
                meter.store = None
                await asyncio.wait_for(hold.paused.wait(), 3)
                allow = True
            locked = True
            try:
                return fixtures.Leases(service, admit).claim(token, "study", task.task_id, "first")
            finally:
                locked = False

    async def scenario():
        manager = capacity(cache, measure, interval=0.2)
        if fault == "unknown":
            meter.graph = None
        if fault in ("unknown", "low"):
            with pytest.raises(Paused):
                async with manager.reserve(PLAN) as hold:
                    await cache.prepare(IMAGE, policy=hold)
                    meter.store = Volume("store", 59, 20)
                    await claim(hold, True)
        else:
            async with manager.reserve(PLAN) as hold:
                await cache.prepare(IMAGE, policy=hold)
                assert await claim(hold, False) is None
        assert count() == 0 and not list(cache.locks.glob("*.hold"))
        assert fixtures.reopen(service, sessions["reader"][1], "study")[0].state == "queued"
        meter.graph = Volume("graph", 100, None)
        meter.store = Volume("store", 100, 20)
        async with manager.reserve(PLAN) as hold:
            await cache.prepare(IMAGE, policy=hold)
            grant = await claim(hold, True)
            assert grant.lease.generation == 1 and count() == 1
            assert hold.eligible and hold.pins
        print("study/root", task.task_id[:8], fault, "queued leases=0 retry=leased generation=1 leases=1")

    asyncio.run(scenario())


def test_lru(graph, tmp_path):
    from sprout_ext.host.reclaim import reclaim

    store = graph.pool.store
    protected = [
        store.sandboxes / "live",
        store.snapshots / "retained",
        tmp_path / "input",
        tmp_path / "trial",
        tmp_path / "upload",
    ]
    for path in protected:
        path.mkdir()
        (path / "data").write_text(path.name)
    for path in protected[:2]:
        fixtures.config_path(path).write_text('{"digest":"' + "b" * 64 + '"}')

    def inventory():
        return {p.name: (p / "data").read_bytes() for p in protected}

    def present():
        return "".join(k for k in "abcdef" if (store.bases / (k * 64)).is_dir())

    def measure(path):
        if (store.bases / ("f" * 64)).exists():
            return Volume("shared", 69, 100)
        if (tmp_path / "local-f").exists():
            return Volume("shared", 79, 100)
        return roomy(path)

    async def scenario():
        before = inventory()
        warm = capacity(graph, roomy)
        manager = capacity(graph, measure)
        async with warm.reserve(PLAN) as active:
            await graph.prepare(image("a"), policy=active)
            for key in "bcdefe":
                async with warm.reserve(PLAN) as hold:
                    await graph.prepare(image(key), policy=hold)
            (tmp_path / "in-use-c").touch()
            assert present() == "abcdef"
            with pytest.raises(Paused):
                async with manager.reserve(PLAN):
                    pytest.fail("pressure")

            def unused(item):
                return item.image != image("d")

            assert await reclaim(manager, PLAN, unused=unused) == ["base:" + "f" * 64, "image:" + "f" * 64]
            assert present() == "abcde" and not fixtures.config_path(store.bases / ("f" * 64)).exists()
            assert (await graph.inspect(image("f"))).state == "absent"
            assert inventory() == before
            async with manager.reserve(PLAN) as retry:
                assert retry.eligible
            print("bases=abcdef touch=e pinned=a referenced=b container=c input=d LRU=f")
            print("free=69 after-base=79 after-image=10000 bases=abcde admitted")
            print("unchanged", " ".join(inventory()))
        assert not list(graph.locks.glob("*.hold"))

    asyncio.run(scenario())


@pytest.mark.parametrize("fault", ["identity", "alias", "unverified", "unknown", "pinned"])
def test_no_reclaim(graph, tmp_path, fault):
    from sprout_ext.host.reclaim import reclaim

    async def scenario():
        warm = capacity(graph, roomy)
        base = graph.pool.store.bases / ("a" * 64)
        meter = Meter(tmp_path)
        meter.graph = Volume("graph", 0, None)
        manager = capacity(graph, meter)
        async with warm.reserve(PLAN) as hold:
            await graph.prepare(image("a"), policy=hold)
            if fault == "pinned":
                assert await reclaim(manager, PLAN, unused=lambda _: True) == []
        if fault == "identity":
            sidecar = fixtures.config_path(base)
            sidecar.write_text(sidecar.read_text() + " ")
        if fault == "alias":
            local = tmp_path / "local-a"
            local.write_text(local.read_text().replace('"RepoTags": []', '"RepoTags": ["tag"]'))
        if fault == "unknown":
            meter.graph = None
            with pytest.raises(Paused):
                await reclaim(manager, PLAN, unused=lambda _: True)
        elif fault != "pinned":
            assert (
                await reclaim(manager, PLAN, unused=lambda _: None if fault == "unverified" else True) == []
            )
        assert (await graph.inspect(image("a"))).state == "ready"
        assert not any(e[1] == "remove" for e in events(tmp_path))
        print(fault, "kept=base,sidecar,image")

    asyncio.run(scenario())


def _pin_process(root, ready, stop):
    async def use():
        worker = fixtures._cache(root, "store")
        async with capacity(worker, roomy).reserve(PLAN) as hold:
            await worker.prepare(image("a"), policy=hold)
            ready.set()
            assert await asyncio.to_thread(stop.wait, 20)
            raise asyncio.CancelledError

    with (
        patch("sprout_sandbox.btrfs_store.store_problem", return_value=None),
        pytest.raises(asyncio.CancelledError),
    ):
        asyncio.run(use())


def test_cross_process_pin(graph, tmp_path):
    from sprout_ext.host.reclaim import reclaim

    ctx = multiprocessing.get_context("spawn")
    ready, stop = ctx.Event(), ctx.Event()
    child = ctx.Process(target=_pin_process, args=(tmp_path, ready, stop))
    base = graph.pool.store.bases / ("a" * 64)
    meter = Meter(tmp_path)
    meter.store = Volume("store", 59, 20)
    manager = capacity(graph, meter)
    child.start()
    try:
        assert ready.wait(15)
        assert asyncio.run(reclaim(manager, PLAN, unused=lambda _: True)) == []
        assert base.exists() and list(graph.locks.glob("*.hold"))
    finally:
        stop.set()
        child.join(25)
        if child.is_alive():
            child.kill()
            child.join()
    assert child.exitcode == 0 and not list(graph.locks.glob("*.hold"))
    assert asyncio.run(reclaim(manager, PLAN, unused=lambda _: True)) == ["base:" + "a" * 64]
    assert (asyncio.run(graph.inspect(image("a")))).state == "image-only"

    async def check():
        with pytest.raises(Paused):
            async with manager.reserve(PLAN):
                pytest.fail("still low")

    asyncio.run(check())
    print("other process pinned=kept cancelled=released base+sidecar=removed graph=kept free=59 still paused")


def test_extract_cancellation(graph, tmp_path):
    async def scenario():
        start, finish = asyncio.Event(), asyncio.Event()
        original = graph.pool.prepare

        async def extracting(ref):
            start.set()
            await finish.wait()
            return await original(ref)

        async def run():
            async with capacity(graph, roomy).reserve(PLAN) as hold:
                return await graph.prepare(image("a"), policy=hold)

        with patch.object(graph.pool, "prepare", extracting):
            task = asyncio.create_task(run())
            await start.wait()
            task.cancel()
            await asyncio.sleep(0)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done() and list(graph.locks.glob("*.hold"))
            finish.set()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert not list(graph.locks.glob("*.hold"))
        assert (await run()).state == "ready"

    asyncio.run(asyncio.wait_for(scenario(), 10))
    assert trace(tmp_path) == (1, ["a"], [("a", "store")])


@pytest.mark.parametrize(
    "mode", ["both", "store", "graph", "failure", "partial", "identity", "owner", "reference", "pin"]
)
def test_two_volumes(graph, tmp_path, mode):
    from sprout_ext.host.capacity import _inventory
    from sprout_ext.host.reclaim import reclaim

    store = graph.pool.store
    base = store.bases / ("a" * 64)
    sidecar = fixtures.config_path(base)
    marker = _inventory(graph) / base.name
    local = tmp_path / "local-a"
    protected = [
        store.sandboxes / "live",
        store.snapshots / "retained",
        tmp_path / "input",
        tmp_path / "trial",
        tmp_path / "upload",
    ]
    for path in protected:
        path.mkdir()
        (path / "data").write_bytes(path.name.encode())
    for path in protected[:2]:
        fixtures.config_path(path).write_text('{"digest":"' + "b" * 64 + '"}')
    before = [(p / "data").read_bytes() for p in protected]
    low = {"graph", "store"} if mode == "both" else {"store" if mode == "store" else "graph"}

    def meter(path):
        if path == tmp_path:
            return Volume("graph", 29 if "graph" in low and local.exists() else 49, None)
        return Volume("store", 59 if "store" in low and sidecar.exists() else 89, 20)

    async def scenario():
        async with capacity(graph, Meter(tmp_path)).reserve(PLAN) as hold:
            await graph.prepare(image("a"), policy=hold)
        manager = capacity(graph, meter)
        allow = True

        async def attempt(step):
            removed = await reclaim(manager, PLAN, unused=lambda item: allow and item.image_id == base.name)
            try:
                async with manager.reserve(PLAN):
                    outcome = "admitted"
            except Paused as exc:
                outcome = str(exc)
            names = [r.split(":")[0] for r in removed]
            print(
                mode,
                step,
                names,
                "base",
                base.exists(),
                "sidecar",
                sidecar.exists(),
                "marker",
                marker.exists(),
                outcome,
            )
            assert [(p / "data").read_bytes() for p in protected] == before
            return names, outcome

        first, status = await attempt(1)
        if mode == "both":
            second, status = await attempt(2)
            assert status == "admitted" and sorted(first + second) == ["base", "image"]
        else:
            assert status == "admitted"
            store_first = mode == "store"
            assert first == ["base" if store_first else "image"]
            assert base.exists() == sidecar.exists() == (not store_first)
            assert local.exists() == store_first and marker.exists()
            low.update(["store", "graph"])
            if mode in ("failure", "partial"):

                async def interrupted(path):
                    if mode == "partial":
                        await store.delete(path)
                    raise OSError("fixture delete failed")

                with patch.object(store, "discard", side_effect=interrupted):
                    with pytest.raises(OSError, match="fixture delete failed"):
                        await attempt("fault")
                assert base.exists() == (mode == "failure") and sidecar.exists() and marker.exists()
                print("delete failed, base", base.exists(), "sidecar and marker retained")
            if mode in ("identity", "owner", "reference", "pin"):
                if mode == "identity":
                    sidecar.write_text(sidecar.read_text() + " ")
                elif mode == "owner":
                    allow = False
                elif mode == "reference":
                    (tmp_path / "in-use-a").touch()
                with (graph.locks / f"{base.name}.pin").open("ab") as pin:
                    if mode == "pin":
                        fixtures.fcntl.flock(pin, fixtures.fcntl.LOCK_SH)
                    assert await attempt(2) == ([], "store data 59 < 60")
                assert marker.exists() and base.exists() and sidecar.exists()
                return
            assert await attempt(2) == (["image" if store_first else "base"], "admitted")
        assert not any(path.exists() for path in (base, sidecar, local, marker))
        print("unchanged live retained input trial upload")

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "fault", ["delete", "before", "replace", "identity", "sidecar", "pin", "reference", "owner"]
)
def test_writable_failure(graph, tmp_path, fault):
    import fcntl

    from sprout_ext.host.capacity import _inventory
    from sprout_ext.host.reclaim import reclaim
    from sprout_sandbox.podman_cli import PodmanError

    store = graph.pool.store
    base = store.bases / ("a" * 64)
    prop = base / "property"
    sidecar = fixtures.config_path(base)
    marker = _inventory(graph) / base.name
    protected = [
        store.sandboxes / "live",
        store.snapshots / "retained",
        tmp_path / "input",
        tmp_path / "trial",
        tmp_path / "upload",
    ]
    for path in protected:
        path.mkdir()
        (path / "data").write_bytes(path.name.encode())
    for path in protected[:2]:
        fixtures.config_path(path).write_text('{"digest":"' + "b" * 64 + '"}')
    before = [(path / "data").read_bytes() for path in protected]

    def meter(path):
        if path == tmp_path:
            return Volume("graph", 29 if (path / "local-a").exists() else 49, None)
        return Volume("store", 59 if base.exists() else 89, 20)

    command = store._btrfs

    async def interrupt(*args):
        if fault == "before" and args[:2] == ("property", "set") and args[-1] == "false":
            raise PodmanError("injected before write")
        if args[:2] != ("subvolume", "delete"):
            return await command(*args)
        assert prop.read_text().strip() == "ro=false"
        if fault == "replace":
            base.rename(tmp_path / "original")
            base.mkdir()
            prop.write_text("ro=false\n")
        elif fault == "identity":
            (base / "changed").touch()
        elif fault == "sidecar":
            sidecar.write_text(sidecar.read_text() + " ")
        raise PodmanError("injected after write")

    async def scenario():
        async with capacity(graph, Meter(tmp_path)).reserve(PLAN) as hold:
            await graph.prepare(image("a"), policy=hold)
        manager = capacity(graph, meter)
        assert await reclaim(manager, PLAN, unused=lambda _: True) == ["image:" + base.name]
        recorded = marker.read_bytes()
        with patch.object(store, "_btrfs", interrupt), pytest.raises(PodmanError, match="injected"):
            await reclaim(manager, PLAN, unused=lambda _: True)
        state = prop.read_text().strip()
        assert marker.read_bytes() == recorded
        if fault == "reference":
            (tmp_path / "in-use-a").touch()
        with (graph.locks / f"{base.name}.pin").open("ab") as pin:
            if fault == "pin":
                fcntl.flock(pin, fcntl.LOCK_SH)
            removed = await reclaim(manager, PLAN, unused=lambda _: fault != "owner")
        try:
            async with manager.reserve(PLAN):
                result = "admitted"
        except Paused as error:
            result = str(error)
        assert [(p / "data").read_bytes() for p in protected] == before
        print(
            fault,
            "after error",
            state,
            "retry",
            len(removed),
            "marker",
            marker.exists(),
            result,
            "protected=5",
        )
        if fault in ("delete", "before"):
            assert result == "admitted" and removed == ["base:" + base.name]
            assert not any(p.exists() for p in (base, sidecar, marker))
        else:
            assert removed == [] and result == "store data 59 < 60"
            assert base.exists() and sidecar.exists() and marker.read_bytes() == recorded
        changed = fault in ("replace", "identity", "sidecar")
        assert state == ("ro=false" if changed else "ro=true")

    asyncio.run(scenario())


def test_m1h_live_pressure():
    from tests.extension.hosts import live

    with live("pressure") as host:
        for reason in ("unknown", "low"):
            host.run(reason)
            host.queued()
        host.protect()
        host.queued()
        host.run()
        host.finished()


def test_m1h_live_overlap():
    from tests.extension.hosts import live

    with live("overlap") as host:
        events = host.overlap()
        active = peak = 0
        pulls = []
        exports = []
        for _stamp, op, actor, image_ref in events:
            if op == "pull":
                active += 1
                peak = max(peak, active)
                pulls.append(image_ref)
            elif op == "end":
                active -= 1
            elif op == "export":
                exports.append(actor)
            assert 0 <= active <= 1
        assert sorted(pulls) == sorted([host.image.reference, host.auxiliary.reference])
        assert peak == 1 and active == 0 and len(exports) == 2 and exports.count("auxiliary") == 1
        print("peak", peak, "exports", exports)
        host.finished()
