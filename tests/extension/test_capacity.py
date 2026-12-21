"""C3. Real Linux processes and file locks, private fake Podman graph and btrfs commands."""

import asyncio
import multiprocessing
import time
from unittest.mock import patch

import pytest

from sprout_ext.cache import CacheError, Image
from sprout_ext.capacity import Capacity, Growth, Paused, Space, Volume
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


def test_linux_probe(tmp_path):
    from sprout_ext.capacity import measure_linux

    def sample(df):
        with patch("subprocess.check_output", side_effect=["btrfs fs1", df]):
            return measure_linux(tmp_path)

    pools = "Data, single: total=120, used=20\nMetadata, DUP: total=50, used=30\n"
    assert sample(pools) == Volume("btrfs:fs1", 100, 20)
    assert sample(pools.splitlines()[0]) is None
    assert sample(pools * 2) is None
    assert sample("Data+Metadata, single: total=120, used=20") is None
    print("df data=100 metadata=20 missing/duplicate/mixed=unknown")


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
                assert ready.state == "ready" and hold.pins == [ready]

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
