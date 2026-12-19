"""Server-only PostgreSQL transactions for a private local Run Store."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import Condition, local

from psycopg import Connection
from psycopg_pool import ConnectionPool


class Store:
    """Use a dedicated sprout database owned by the sprout role on a private Unix socket."""

    def __init__(self, socket_dir: Path, *, max_size: int = 4, timeout: float = 5) -> None:
        if (
            not socket_dir.is_absolute()
            or not socket_dir.is_dir()
            or socket_dir.is_symlink()
            or socket_dir.stat().st_uid != os.getuid()
            or socket_dir.stat().st_mode & 0o077
            or "," in str(socket_dir)
            or os.getenv("PGHOSTADDR")
            or os.getenv("PGSERVICE")
        ):
            raise ValueError("expected a private socket directory without connection overrides")
        self._pid = os.getpid()
        self._local = local()
        self._state = Condition()
        self._active = 0
        self._closed = False
        self._pool = ConnectionPool(
            kwargs={
                "host": str(socket_dir),
                "port": 5432,
                "dbname": "sprout",
                "user": "sprout",
                "autocommit": True,
                "connect_timeout": 3,
                "options": "-c search_path=public -c lock_timeout=5s -c statement_timeout=10s",
            },
            min_size=0,
            max_size=max_size,
            max_waiting=max_size,
            timeout=timeout,
            open=True,
        )
        try:
            with self.transaction() as db:
                db.execute("SELECT pg_advisory_xact_lock(1397772884)")
                if db.execute("SELECT to_regclass('sprout_store')").fetchone() == (None,):
                    if db.execute("SELECT 1 FROM pg_tables WHERE schemaname='public' LIMIT 1").fetchone():
                        raise ValueError("unrecognized database")
                    db.execute("CREATE TABLE sprout_store (version INTEGER PRIMARY KEY)")
                    db.execute("INSERT INTO sprout_store VALUES (1)")
                    db.execute("""
                        CREATE TABLE sessions (
                            subject TEXT NOT NULL, role TEXT NOT NULL, experiment TEXT NOT NULL,
                            epoch BIGINT NOT NULL, expires_at BIGINT NOT NULL,
                            token_hash BYTEA UNIQUE, verifier BYTEA,
                            PRIMARY KEY (subject, role, experiment)
                        )
                    """)
                elif db.execute("SELECT version FROM sprout_store").fetchall() != [(1,)]:
                    raise ValueError("unrecognized store version")
        except BaseException:
            self.close()
            raise

    def _check_owner(self) -> None:
        if self._pid != os.getpid():
            raise RuntimeError("store cannot be shared across processes")

    @contextmanager
    def transaction(self) -> Iterator[Connection]:
        """Use the connection only in this scope. Leave commit and rollback to the store."""
        self._check_owner()
        if getattr(self._local, "active", False):
            raise RuntimeError("nested store transaction")
        with self._state:
            if self._closed:
                raise RuntimeError("store is closed")
            self._active += 1
        self._local.active = True
        try:
            with self._pool.connection() as db, db.transaction():
                yield db
        finally:
            self._local.active = False
            with self._state:
                self._active -= 1
                self._state.notify_all()

    def close(self) -> None:
        """Stop admission and wait for existing transactions to finish."""
        self._check_owner()
        if getattr(self._local, "active", False):
            raise RuntimeError("cannot close during a transaction")
        with self._state:
            self._closed = True
            self._state.wait_for(lambda: self._active == 0)
        self._pool.close()
