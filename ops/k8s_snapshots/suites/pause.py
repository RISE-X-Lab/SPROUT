"""How long a snapshot stops writes: with a busy database, and with many sandboxes at once.

``kind=database`` runs PostgreSQL and SQLite writers, and takes 50 snapshots on the XFS path
and on a btrfs subvolume. A probe writes 4 KiB without a flush all the time, so its longest
write during a snapshot is the pause that a program sees.

``kind=concurrent`` takes one snapshot in each of 1 to 32 sandboxes at the same moment, while
the uploads of the earlier rounds run in the background.
"""

from __future__ import annotations

import multiprocessing
import os
import random
import sqlite3
import subprocess
import threading
import time
from collections.abc import Callable
from multiprocessing.sharedctypes import Synchronized
from pathlib import Path

from ..blockdev import run
from ..publisher import Publisher
from ..sandbox import SandboxDisk, StepResult
from ..store import Store
from . import common

SNAPSHOTS = 50
ACCOUNTS = 2000
FLEETS = (1, 4, 8, 16, 32)
ROUNDS = 12
#: The probe reports each write that takes longer than this, in seconds.
STALL = 0.002


def partition() -> tuple[str, str]:
    """Split the data disk in two equal parts. XFS and btrfs then use the same device."""
    subprocess.run(
        ["sfdisk", "-q", "/dev/vda"], input=",30G\n,\n", text=True, check=True, capture_output=True
    )
    run("mdev", "-s")
    return "/dev/vda1", "/dev/vda2"


def snapshot_btrfs(source: Path, target: Path) -> float:
    """Snapshot a subvolume with the command that the single-host pool uses. Return milliseconds."""
    started = time.perf_counter()
    run("btrfs", "subvolume", "snapshot", "-r", str(source), str(target))
    return (time.perf_counter() - started) * 1e3


def probe(path: str, stop: Synchronized, stalls: multiprocessing.Queue) -> None:
    fd = os.open(path, os.O_CREAT | os.O_WRONLY)
    data, found = os.urandom(4096), []
    while not stop.value:
        started = time.monotonic()
        os.pwrite(fd, data, 4096 * random.randrange(256))
        ended = time.monotonic()
        if ended - started > STALL:
            found.append((started, ended))
        time.sleep(0.001)
    stalls.put(found)


def postgres_writer(port: int, stop: Synchronized, results: multiprocessing.Queue) -> None:
    import psycopg2

    connection = psycopg2.connect(host="/tmp", port=port, user="postgres", dbname="postgres")
    cursor, latencies, random_ = connection.cursor(), [], random.Random(os.getpid())
    while not stop.value:
        started = time.monotonic()
        for change, row in zip((-1, 1), sorted(random_.sample(range(1, ACCOUNTS + 1), 2)), strict=True):
            cursor.execute("update a set b = b + %s where id = %s", (change, row))
        cursor.execute("insert into l(pad) values (repeat('x', 500))")
        connection.commit()
        latencies.append((started, time.monotonic()))
        time.sleep(0.001)
    results.put(latencies)


def sqlite_writer(path: str, stop: Synchronized) -> None:
    connection = sqlite3.connect(path, timeout=30)
    connection.executescript("pragma journal_mode=wal; create table l(id integer primary key, pad text)")
    while not stop.value:
        connection.execute("insert into l(pad) values (?)", ("x" * 500,))
        connection.commit()
        time.sleep(0.001)


def with_writers(root: Path, port: int, snapshot: Callable[[int], dict[str, float]]) -> dict:
    """Run the writers in ``root``, and take snapshots at random moments."""
    data = root / "pg"
    data.mkdir()
    run("chown", "postgres", str(data))
    run("su", "postgres", "-c", f"initdb -k -D {data} -A trust")
    options = f"-p {port} -k /tmp -c listen_addresses= -c max_wal_size=64MB -c min_wal_size=32MB"
    run("su", "postgres", "-c", f"pg_ctl -w -s -D {data} -l /tmp/pg{port}.log -o '{options}' start")
    setup = (
        "create table a(id int primary key, b bigint); create table l(id bigserial primary key, pad text);"
    )
    setup += f"insert into a select g, 0 from generate_series(1, {ACCOUNTS}) g"
    run("psql", "-h", "/tmp", "-p", str(port), "-U", "postgres", "-qc", setup)
    stop, stalls, commits = multiprocessing.Value("b", 0), multiprocessing.Queue(), multiprocessing.Queue()
    workers = [multiprocessing.Process(target=probe, args=(str(root / "probe"), stop, stalls))]
    workers += [multiprocessing.Process(target=postgres_writer, args=(port, stop, commits)) for _ in range(3)]
    workers.append(multiprocessing.Process(target=sqlite_writer, args=(str(root / "lite.db"), stop)))
    for worker in workers:
        worker.start()
    time.sleep(6)
    windows, rows = [], []
    for number in range(1, SNAPSHOTS + 1):
        time.sleep(random.uniform(0.05, 0.2))
        started = time.monotonic()
        rows.append(snapshot(number))
        windows.append((started, time.monotonic()))
    stop.value = 1
    found, latencies = stalls.get(), [commits.get() for _ in range(3)]
    for worker in workers:
        worker.join()
    run("su", "postgres", "-c", f"pg_ctl -s -D {data} -m fast stop")

    def longest(spans: list[tuple[float, float]], window: tuple[float, float]) -> float:
        hits = [end - start for start, end in spans if start < window[1] and end > window[0]]
        return max(hits, default=0) * 1e3

    quiet_until = windows[0][0]
    everything = [span for each in latencies for span in each]
    before = [(end - start) * 1e3 for start, end in everything if end < quiet_until]
    result = {name: common.summary([row[name] for row in rows]) for name in rows[0]}
    result["probe_stall_ms"] = common.summary([longest(found, window) for window in windows])
    result["probe_stall_without_snapshots_ms"] = round(
        max((e - s for s, e in found if e < quiet_until), default=0) * 1e3, 1
    )
    result["longest_commit_ms"] = common.summary([longest(everything, window) for window in windows])
    result["commit_without_snapshots_ms"] = common.summary(before)
    return result


def database(settings: dict[str, str]) -> None:
    xfs, btrfs = partition()
    common.make_volume(xfs)
    disk = SandboxDisk.create(
        common.VOLUME / "one", common.make_template(), Publisher(Store(common.STORE_URL))
    )
    common.control(**common.MODELLED_S3)
    root = disk.mount_point / "upper"
    root.mkdir()

    def on_xfs(step: int) -> dict[str, float]:
        result = disk.snapshot(step)
        return {"call_ms": result.total, "sync_ms": result.timing.sync, "frozen_ms": result.timing.frozen}

    results = {"xfs": with_writers(root, 5501, on_xfs)}
    common.say("xfs", results["xfs"])
    disk.wait_durable(SNAPSHOTS, 300)
    disk.close()
    pool = common.make_volume(btrfs, Path("/pool"), "btrfs")
    run("btrfs", "subvolume", "create", str(pool / "live"))

    def on_btrfs(step: int) -> dict[str, float]:
        return {"call_ms": snapshot_btrfs(pool / "live", pool / f"step-{step}")}

    results["btrfs"] = with_writers(pool / "live", 5502, on_btrfs)
    common.say("btrfs", results["btrfs"])
    common.save("pause-database", results)


def small_step(root: Path, number: int) -> None:
    """Write what a small edit writes: a few new files, and a line at the end of a log."""
    folder = root / f"step-{number}"
    folder.mkdir()
    for i in range(10):
        (folder / str(i)).write_bytes(os.urandom(4096))
    with (root / "log").open("a") as log:
        log.write("one line\n" * 20)


def together(calls: list[Callable[[], None]]) -> None:
    """Start every call at the same moment, and wait for all of them."""
    barrier = threading.Barrier(len(calls))

    def go(call: Callable[[], None]) -> None:
        barrier.wait()
        call()

    threads = [threading.Thread(target=go, args=(call,)) for call in calls]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()


def concurrent(settings: dict[str, str]) -> None:
    xfs, btrfs = partition()
    common.make_volume(xfs)
    template = common.make_template()
    pool = common.make_volume(btrfs, Path("/pool"), "btrfs")
    common.control(**common.MODELLED_S3)
    publisher, results = Publisher(Store(common.STORE_URL)), []
    for fleet in FLEETS:
        disks = [
            SandboxDisk.create(common.VOLUME / f"fleet-{fleet}" / str(i), template, publisher)
            for i in range(fleet)
        ]
        subvolumes = [pool / f"fleet-{fleet}-{i}" for i in range(fleet)]
        for subvolume in subvolumes:
            run("btrfs", "subvolume", "create", str(subvolume))
        roots = [disk.mount_point / "upper" for disk in disks]
        for root in (*roots, *subvolumes):
            root.mkdir(exist_ok=True)
        steps: list[StepResult] = []
        others: list[float] = []
        for number in range(1, ROUNDS + 1):
            for root in roots:
                small_step(root, number)
            together([lambda disk=disk: steps.append(disk.snapshot(number)) for disk in disks])  # noqa: B023
            for subvolume in subvolumes:
                small_step(subvolume, number)
            together(
                [
                    lambda source=source: others.append(  # noqa: B023
                        snapshot_btrfs(source, pool / f"{source.name}-step-{number}")  # noqa: B023
                    )
                    for source in subvolumes
                ]
            )
        for disk in disks:
            disk.wait_durable(ROUNDS, 300)
        lags = [durable.lag * 1e3 for disk in disks for durable in disk.durable.values()]
        results.append(
            {
                "sandboxes": fleet,
                "xfs_total_ms": common.summary([step.total for step in steps]),
                "xfs_frozen_ms": common.summary([step.timing.frozen for step in steps]),
                "xfs_sync_ms": common.summary([step.timing.sync for step in steps]),
                "btrfs_ms": common.summary(others),
                "durable_lag_ms": common.summary(lags),
            }
        )
        common.say(results[-1])
        for disk in disks:
            disk.close()
    common.save("pause-concurrent", results)


def main(settings: dict[str, str]) -> None:
    common.choose_variant(settings)
    {"database": database, "concurrent": concurrent}[settings["kind"]](settings)
