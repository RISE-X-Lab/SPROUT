"""Restore a database from each of 50 snapshots that were taken while it was written.

PostgreSQL and SQLite each run with their safe setting and with flushes off. Before each
snapshot, the suite notes the last commit that each writer finished. After the restore, the
database must start, pass its own checks, keep its invariant, and hold those commits.
"""

from __future__ import annotations

import collections
import multiprocessing
import random
import sqlite3
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from multiprocessing.sharedctypes import Synchronized
from pathlib import Path

from ..blockdev import attach_loop, detach_loop, mount, run, unmount
from ..publisher import Publisher
from ..sandbox import SandboxDisk
from . import common
from .e2e import NullStore

SNAPSHOTS, ACCOUNTS, WRITERS = 50, 2000, 3
#: Database name, port or None for SQLite, and its flush setting.
DATABASES = (
    ("pg-safe", 5501, "on"),
    ("pg-fast", 5502, "off"),
    ("lite-safe", None, "FULL"),
    ("lite-fast", None, "OFF"),
)
TABLES = "create table a(id integer primary key, b bigint);"
TABLES += "create table l(w int, n bigint, pad text, primary key(w, n));"
Acknowledged = dict[tuple[str, int], int]


def start(data: Path, port: int, flush: str) -> None:
    options = (
        f"-p {port} -k /tmp -c listen_addresses= -c fsync={flush} -c max_wal_size=64MB -c shared_buffers=32MB"
    )
    options += " -c min_wal_size=32MB"
    log = f"/tmp/pg-{port}.log"
    run("su", "postgres", "-c", f"pg_ctl -w -s -t 30 -D {data} -l {log} -o '{options}' start")


def stop(data: Path) -> None:
    subprocess.run(["su", "postgres", "-c", f"pg_ctl -s -D {data} -m immediate stop"], capture_output=True)


def connect(port: int):  # noqa: ANN201
    import psycopg2

    return psycopg2.connect(host="/tmp", port=port, user="postgres", dbname="postgres")


def create(root: Path) -> None:
    fill = f"insert into a select g, 0 from generate_series(1, {ACCOUNTS}) g; create extension amcheck;"
    for name, port, flush in DATABASES:
        path = root / name
        if port is None:
            connection = sqlite3.connect(path)
            connection.executescript("pragma journal_mode=wal;" + TABLES)
            connection.executemany("insert into a values(?, 0)", [(i,) for i in range(1, ACCOUNTS + 1)])
            connection.commit()
            connection.close()
            continue
        path.mkdir()
        run("chown", "postgres", str(path))
        run("su", "postgres", "-c", f"initdb -k -D {path} -A trust")
        start(path, port, flush)
        run("psql", "-h", "/tmp", "-p", str(port), "-U", "postgres", "-qc", TABLES + fill)


def write(
    path: str, port: int | None, flush: str, writer: int, done: Synchronized, ended: Synchronized
) -> None:
    """Move one unit between two accounts and log the commit number, again and again."""
    if port is None:
        connection = sqlite3.connect(path, timeout=30)
        connection.execute(f"pragma synchronous={flush}")
        mark = "?"
    else:
        connection, mark = connect(port), "%s"
    cursor, choose, number = connection.cursor(), random.Random(writer), 0
    while not ended.value:
        number += 1
        low, high = sorted(choose.sample(range(1, ACCOUNTS + 1), 2))
        cursor.execute(f"update a set b = b - 1 where id = {mark}", (low,))
        cursor.execute(f"update a set b = b + 1 where id = {mark}", (high,))
        cursor.execute(f"insert into l values({mark}, {mark}, {mark})", (writer, number, "x" * 500))
        connection.commit()
        done.value = number
        time.sleep(0.001)


def check(
    name: str, port: int | None, flush: str, root: Path, acknowledged: Acknowledged, offset: int
) -> str:
    """Start one restored database and return "ok" or what is wrong with it."""
    path = root / name
    try:
        if port is None:
            connection = sqlite3.connect(path)
            if connection.execute("pragma integrity_check").fetchone()[0] != "ok":
                return "damaged"
        else:
            (path / "postmaster.pid").unlink(missing_ok=True)
            start(path, port + offset, flush)
            connection = connect(port + offset)
        cursor = connection.cursor()
        if port is not None:
            cursor.execute("select bt_index_check('a_pkey', true), bt_index_check('l_pkey', true)")
        cursor.execute("select sum(b) from a")
        if cursor.fetchone()[0] != 0:
            return "half a transaction"
        cursor.execute("select w, count(*), max(n) from l group by w")
        found = {writer: (count, last) for writer, count, last in cursor.fetchall()}
        connection.close()
    except Exception as error:  # A database that cannot start is a result of this test.
        return f"unusable: {type(error).__name__}: {str(error)[-200:]}"
    finally:
        if port is not None:
            stop(path)
    for (owner, writer), number in acknowledged.items():
        count, last = found.get(writer, (0, 0)) if owner == name else (0, 0)
        if owner == name and count != last:
            return "a hole in the commits"
        if owner == name and last < number:
            return "lost a finished commit"
    return "ok"


def verify(disk: SandboxDisk, step: int, acknowledged: Acknowledged) -> list[tuple[str, str]]:
    """Clone one snapshot, mount the clone writable, and check every database in it."""
    copy, target = disk.directory / f"check-{step}.img", disk.directory / f"check-{step}"
    run("cp", "--reflink=always", str(disk.steps / f"{step}.img"), str(copy))
    device = attach_loop(copy)
    mount(device, target, "ext4", "noatime,barrier=0")
    detach_loop(device)
    results = [
        (name, check(name, port, flush, target / "upper", acknowledged, step * 10))
        for name, port, flush in DATABASES
    ]
    unmount(target)
    copy.unlink()
    return results


def main(settings: dict[str, str]) -> None:
    common.choose_variant(settings)
    common.make_volume()
    disk = SandboxDisk.create(
        common.VOLUME / "one", common.make_template(), Publisher(NullStore()), keep_local=True
    )
    root = disk.mount_point / "upper"
    root.mkdir()
    create(root)
    ended, counters, writers = multiprocessing.Value("b", 0), {}, []
    for name, port, flush in DATABASES:
        for writer in range(1 if port is None else WRITERS):
            done = counters[name, writer] = multiprocessing.Value("q", 0)
            arguments = (str(root / name), port, flush, writer, done, ended)
            writers.append(multiprocessing.Process(target=write, args=arguments))
    for process in writers:
        process.start()
    time.sleep(2)
    noted: dict[int, Acknowledged] = {}
    for step in range(1, SNAPSHOTS + 1):
        time.sleep(random.uniform(0.05, 0.25))
        noted[step] = {key: counter.value for key, counter in counters.items()}
        disk.snapshot(step)
    ended.value = 1
    for process in writers:
        process.join()
    common.say("commits", {f"{name}-{writer}": counter.value for (name, writer), counter in counters.items()})
    for name, port, _ in DATABASES:
        if port is not None:
            stop(root / name)
    with ThreadPoolExecutor(6) as pool:
        checked = pool.map(lambda step: verify(disk, step, noted[step]), noted)
        results = collections.Counter(result for each in checked for result in each)
    summary = [
        {"database": name, "result": result, "snapshots": n} for (name, result), n in sorted(results.items())
    ]
    for line in summary:
        common.say(line)
    common.save("databases", summary)
    if any(line["result"] != "ok" for line in summary):
        raise SystemExit("a restored database is wrong")
