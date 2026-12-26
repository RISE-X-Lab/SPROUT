"""UC-1 and UC-8. Private PostgreSQL ownership, atomicity and restart."""

import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import psycopg
import pytest

from sprout_ext.coord.store import Store


def test_independent_connections_and_disconnect(store, socket_dir):
    with store.transaction() as db:
        db.execute("CREATE TABLE example (value INTEGER PRIMARY KEY)")
        db.execute("INSERT INTO example VALUES (1)")
    with pytest.raises(psycopg.OperationalError), store.transaction() as db:
        db.execute("INSERT INTO example VALUES (2)")
        with psycopg.connect(host=str(socket_dir), user="sprout", dbname="sprout") as other:
            assert other.execute("SELECT value FROM example").fetchall() == [(1,)]
            assert other.execute("SELECT pg_terminate_backend(%s)", (db.info.backend_pid,)).fetchone() == (
                True,
            )
        db.execute("SELECT 1")
    with store.transaction() as db:
        assert db.execute("SELECT value FROM example").fetchall() == [(1,)]


def test_failed_commit_rolls_back(store):
    with store.transaction() as db:
        db.execute("CREATE TABLE parent (id INTEGER PRIMARY KEY)")
        db.execute("CREATE TABLE child (p INTEGER REFERENCES parent(id) DEFERRABLE INITIALLY DEFERRED)")
    with pytest.raises(psycopg.IntegrityError), store.transaction() as db:
        db.execute("INSERT INTO child VALUES (1)")
    with store.transaction() as db:
        assert db.execute("SELECT * FROM child").fetchall() == []


def test_nested_scope_cannot_commit_outer_work(store):
    with pytest.raises(RuntimeError, match="nested"), store.transaction() as db:
        db.execute("CREATE TABLE scratch (value INTEGER)")
        with store.transaction():
            pytest.fail("unexpected nested transaction")
    with store.transaction() as db:
        assert db.execute("SELECT to_regclass('scratch')").fetchone() == (None,)
        with pytest.raises(RuntimeError, match="during"):
            store.close()
    store.close()
    with pytest.raises(RuntimeError, match="closed"), store.transaction():
        pytest.fail("closed store admitted work")


def test_threaded_increments(store):
    with store.transaction() as db:
        db.execute("CREATE TABLE counter (n INTEGER)")
        db.execute("INSERT INTO counter VALUES (0)")

    def increment():
        with store.transaction() as db:
            db.execute("UPDATE counter SET n = n + 1")

    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [pool.submit(increment) for _ in range(32)]
        for job in jobs:
            job.result(timeout=10)
    with store.transaction() as db:
        assert db.execute("SELECT n FROM counter").fetchone() == (32,)


def test_reject_unrelated_database(socket_dir):
    with psycopg.connect(host=str(socket_dir), user="sprout", dbname="sprout") as db:
        db.execute("CREATE TABLE unrelated (value INTEGER)")
    with pytest.raises(ValueError, match="unrecognized"):
        Store(socket_dir)


def test_reject_public_socket_directory(tmp_path):
    os.chmod(tmp_path, 0o755)
    with pytest.raises(ValueError, match="private"):
        Store(tmp_path)


def test_process_exit_preserves_only_committed_data(socket_dir: Path):
    writer = """
import os, sys
from pathlib import Path
from sprout_ext.coord.store import Store

owner = Store(Path(sys.argv[1]))
with owner.transaction() as db:
    db.execute("CREATE TABLE example (value INTEGER)")
    db.execute("INSERT INTO example VALUES (1)")
with owner.transaction() as db:
    db.execute("INSERT INTO example VALUES (2)")
    os._exit(23)
"""
    child = subprocess.run([sys.executable, "-c", writer, str(socket_dir)], timeout=10)
    assert child.returncode == 23
    recovered = Store(socket_dir)
    try:
        with recovered.transaction() as db:
            assert db.execute("SELECT value FROM example").fetchall() == [(1,)]
    finally:
        recovered.close()
