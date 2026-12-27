"""What the disk stack costs in daily use, before and after 100 snapshots.

Three stacks run the same work in turn, on the same device:

- ``xfs``: an overlay directly on XFS. This is what an ordinary Pod has.
- ``loop``: an overlay on ext4, in a disk file on XFS. This is the snapshot path.
- ``btrfs``: a subvolume. This is what the single-host pool has.

Each round runs every stack once, in a new order. The result is the median over the rounds.
"""

from __future__ import annotations

import json
import random
import statistics
import time
from pathlib import Path

from ..blockdev import run
from ..branch import mount_overlay
from ..publisher import Publisher
from ..sandbox import SandboxDisk
from . import common
from .e2e import NullStore
from .pause import partition, snapshot_btrfs

DENSE = 100
FIO_SIZE = "512M"
SOURCE = "/net/src/redis.tar.gz"


def drop_caches() -> None:
    run("sync")
    Path("/proc/sys/vm/drop_caches").write_text("3")


def timed(*argv: str, cwd: Path) -> float:
    started = time.perf_counter()
    run("sh", "-ec", f"cd {cwd}; {' '.join(argv)}")
    return time.perf_counter() - started


def fio(root: Path, mode: str, *options: str) -> float:
    """Run fio on the large file. Return MB/s, summed over reads and writes."""
    argv = ["fio", "--name=x", f"--filename={root}/large", f"--size={FIO_SIZE}", f"--rw={mode}", *options]
    job = json.loads(run(*argv, "--output-format=json", "--ioengine=libaio"))["jobs"][0]
    return (job["read"]["bw_bytes"] + job["write"]["bw_bytes"]) / 1e6


def everyday(root: Path) -> dict[str, float]:
    """Do the work of a coding step: unpack, search, build, delete. Return seconds."""
    seconds = {"unpack_s": timed(f"tar xf {SOURCE}; sync -f .", cwd=root)}
    drop_caches()
    seconds["search_cold_s"] = timed("grep -r serverLog . | wc -l", cwd=root)
    seconds["build_s"] = timed("cd redis-*/ && make -j8 MALLOC=libc >/dev/null 2>&1", cwd=root)
    seconds["delete_s"] = timed("rm -r redis-*; sync -f .", cwd=root)
    return seconds


def device_heavy(root: Path, *, sequential_write: bool) -> dict[str, float]:
    """Do small and large reads and writes on one large file. Return MB/s."""
    drop_caches()
    speeds = {
        "read_4k_random": fio(
            root, "randread", "--bs=4k", "--iodepth=16", "--direct=1", "--runtime=2", "--time_based"
        )
    }
    drop_caches()
    speeds["read_1m_cold"] = fio(root, "read", "--bs=1m")
    speeds["write_4k_fsync"] = fio(root, "randwrite", "--bs=4k", "--fsync=1", "--runtime=2", "--time_based")
    speeds["write_4k_random"] = fio(root, "randwrite", "--bs=4k", "--end_fsync=1", "--io_size=128M")
    if sequential_write:
        speeds["write_1m"] = fio(root, "write", "--bs=1m", "--end_fsync=1")
    return speeds


def postgres(root: Path) -> dict[str, float]:
    """Run pgbench for a few seconds. Return transactions per second."""
    data = root / "pg"
    if not data.exists():
        data.mkdir()
        run("chown", "postgres", str(data))
        run("su", "postgres", "-c", f"initdb -D {data} -A trust")
    start = f"pg_ctl -w -s -D {data} -l /tmp/pg.log -o '-k /tmp -c listen_addresses=' start"
    run("su", "postgres", "-c", start)
    run("su", "postgres", "-c", "pgbench -h /tmp -i -s 5 -q postgres")
    output = run("su", "postgres", "-c", "pgbench -h /tmp -c 4 -T 4 postgres")
    run("su", "postgres", "-c", f"pg_ctl -s -D {data} -m fast stop")
    return {"pgbench_tps": float(output.split("tps = ")[1].split()[0])}


def scatter(root: Path, choose: random.Random) -> None:
    """Rewrite 64 random blocks of the large file, and add a few small files."""
    with (root / "large").open("r+b") as file:
        for _ in range(64):
            file.seek(4096 * choose.randrange(131072))
            file.write(choose.randbytes(4096))
    folder = root / "small" / str(choose.random())
    folder.mkdir(parents=True)
    for i in range(10):
        (folder / str(i)).write_bytes(choose.randbytes(4096))


def main(settings: dict[str, str]) -> None:
    common.choose_variant(settings)
    rounds = int(settings.get("rounds", "3"))
    xfs, btrfs = partition()
    common.make_volume(xfs)
    pool = common.make_volume(btrfs, Path("/pool"), "btrfs")
    lower, plain = common.VOLUME / "lower", common.VOLUME / "plain"
    for path in (lower, plain):
        path.mkdir()
    disk = SandboxDisk.create(
        common.VOLUME / "one", common.make_template(), Publisher(NullStore()), keep_local=True
    )
    mount_overlay([lower], plain, Path("/stack/xfs"))
    mount_overlay([lower], disk.mount_point, Path("/stack/loop"))
    run("btrfs", "subvolume", "create", str(pool / "live"))
    stacks = {"xfs": Path("/stack/xfs"), "loop": Path("/stack/loop"), "btrfs": pool / "live"}
    samples: dict[str, dict[str, dict[str, list[float]]]] = {}

    def snapshot(number: int) -> None:
        disk.snapshot(number)
        snapshot_btrfs(stacks["btrfs"], pool / f"step-{number}")

    def measure(state: str) -> None:
        results = samples[state] = {name: {} for name in stacks}
        for number in range(rounds):
            if state != "fresh":
                # Every block is shared again after a step, so the next write to it makes a copy.
                snapshot(DENSE + 1 + number)
            order = list(stacks)
            for name in order[number % 3 :] + order[: number % 3]:
                values = {**everyday(stacks[name]), **postgres(stacks[name])}
                # A sequential write puts the file in order again, so it comes last.
                last = state == "fresh" or number == rounds - 1
                values |= device_heavy(stacks[name], sequential_write=last)
                for key, value in values.items():
                    results[name].setdefault(key, []).append(value)
        common.save("overhead-samples", samples)
        report(state, results)

    for root in stacks.values():
        fio(root, "write", "--bs=1m", "--end_fsync=1")
    measure("fresh")
    for number in range(1, DENSE + 1):
        for name, root in stacks.items():
            scatter(root, random.Random(f"{name}{number}"))
        snapshot(number)
        if number % 25 == 0:
            common.say("snapshots", number)
    disk.wait_durable(DENSE, 300)
    measure("after-100-snapshots")
    disk.wait_durable(DENSE + rounds, 300)


def report(state: str, results: dict[str, dict[str, list[float]]]) -> None:
    """Print each median, and its cost against ``xfs`` and ``btrfs``. More than 0 % is slower."""
    for key in results["loop"]:
        value = {name: statistics.median(results[name][key]) for name in results}

        def cost(other: str, key: str = key, value: dict[str, float] = value) -> str:
            ratio = value["loop"] / value[other]
            return f"{((ratio if key.endswith('_s') else 1 / ratio) - 1) * 100:+.0f}%"

        shown = " ".join(f"{name}={number:.2f}" for name, number in value.items())
        common.say(f"{state:20} {key:16} {shown} | loop costs {cost('xfs')} vs xfs, {cost('btrfs')} vs btrfs")
