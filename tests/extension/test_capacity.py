"""C3. Real Linux processes and file locks, private fake Podman graph and btrfs commands."""

import asyncio
import multiprocessing
from unittest.mock import patch

import pytest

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
