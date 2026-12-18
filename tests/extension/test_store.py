"""Local process ownership and atomicity checks for ADR-0019 M1a."""

import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from sprout_ext.store import Store


def test_owner_excludes_second_store_and_external_reader(store: Store, db_path: Path) -> None:
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        Store(db_path)
    probe = """
import sqlite3, sys
db = sqlite3.connect(sys.argv[1], timeout=0)
try:
    db.execute("SELECT count(*) FROM sqlite_schema")
except sqlite3.OperationalError as exc:
    if exc.sqlite_errorcode == sqlite3.SQLITE_BUSY:
        sys.exit(0)
    raise
sys.exit("unexpected external access")
"""
    subprocess.run([sys.executable, "-c", probe, str(db_path)], check=True, timeout=10)
    assert db_path.stat().st_mode & 0o077 == 0


def test_commit_and_rollback_survive_restart(store: Store, db_path: Path) -> None:
    with store.transaction() as db:
        db.execute("CREATE TABLE example (value INTEGER PRIMARY KEY)")
        db.execute("INSERT INTO example VALUES (1)")
    with pytest.raises(sqlite3.IntegrityError):
        with store.transaction() as db:
            db.execute("INSERT INTO example VALUES (2)")
            db.execute("INSERT INTO example VALUES (1)")
    store.close()
    with pytest.raises(RuntimeError, match="closed"), store.transaction():
        pytest.fail("closed store admitted work")
    reopened = Store(db_path)
    try:
        with reopened.transaction() as db:
            assert db.execute("SELECT value FROM example").fetchall() == [(1,)]
    finally:
        reopened.close()


def test_failed_commit_rolls_back(store: Store) -> None:
    with store.transaction() as db:
        db.execute("CREATE TABLE parent (id INTEGER PRIMARY KEY)")
        db.execute("CREATE TABLE child (p REFERENCES parent(id) DEFERRABLE INITIALLY DEFERRED)")
    with pytest.raises(sqlite3.IntegrityError), store.transaction() as db:
        db.execute("INSERT INTO child VALUES (1)")
    with store.transaction() as db:
        assert db.execute("SELECT * FROM child").fetchall() == []


def test_nested_scope_cannot_commit_outer_work(store: Store) -> None:
    with pytest.raises(RuntimeError, match="nested"), store.transaction() as db:
        db.execute("CREATE TABLE scratch (value INTEGER)")
        with store.transaction():
            pytest.fail("unexpected nested transaction")
    with store.transaction() as db:
        assert db.execute("SELECT name FROM sqlite_schema WHERE name='scratch'").fetchall() == []


def test_threaded_transactions_are_serialized(store: Store) -> None:
    with store.transaction() as db:
        db.execute("CREATE TABLE counter (n INTEGER)")
        db.execute("INSERT INTO counter VALUES (0)")

    def increment() -> None:
        with store.transaction() as db:
            value = db.execute("SELECT n FROM counter").fetchone()[0]
            db.execute("UPDATE counter SET n = ?", (value + 1,))

    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [pool.submit(increment) for _ in range(32)]
        for job in jobs:
            job.result(timeout=10)
    with store.transaction() as db:
        assert db.execute("SELECT n FROM counter").fetchone() == (32,)


def test_reject_unrelated_database(db_path: Path) -> None:
    db = sqlite3.connect(db_path)
    db.execute("CREATE TABLE unrelated (value)")
    db.close()
    with pytest.raises(ValueError, match="unrecognized"):
        Store(db_path)
    db = sqlite3.connect(db_path)
    assert db.execute("PRAGMA application_id").fetchone() == (0,)
    db.close()


def test_process_exit_preserves_only_committed_data(db_path: Path) -> None:
    writer = """
import os, sys
from pathlib import Path
from sprout_ext.store import Store

owner = Store(Path(sys.argv[1]))
with owner.transaction() as db:
    db.execute("CREATE TABLE example (value INTEGER)")
    db.execute("INSERT INTO example VALUES (1)")
with owner.transaction() as db:
    db.execute("INSERT INTO example VALUES (2)")
    os._exit(23)
"""
    child = subprocess.run([sys.executable, "-c", writer, str(db_path)], timeout=10)
    assert child.returncode == 23
    recovered = Store(db_path)
    try:
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            Store(db_path)
        with recovered.transaction() as db:
            assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
            assert db.execute("SELECT value FROM example").fetchall() == [(1,)]
    finally:
        recovered.close()
