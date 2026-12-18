"""The Run Store's single, process-local SQLite owner. Use a private directory on local disk."""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import RLock

_APPLICATION_ID = 0x53505254  # SPRT


class Store:
    """Serialize server operations on one connection. Never pass the database path to clients."""

    def __init__(self, path: Path) -> None:
        self._lock = RLock()
        self._pid = os.getpid()
        self._closed = False
        if path.is_symlink() or path.name == ":memory:":
            raise ValueError("expected a local database file")
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
        except FileExistsError:
            if not path.is_file():
                raise ValueError("expected a regular database file") from None
        else:
            os.close(fd)
        self._db = sqlite3.connect(path.absolute(), isolation_level=None, timeout=0, check_same_thread=False)
        try:
            self._db.execute("PRAGMA locking_mode = EXCLUSIVE")
            self._db.execute("PRAGMA foreign_keys = ON")
            self._db.execute("PRAGMA synchronous = FULL")
            with self._db as db:
                db.execute("BEGIN EXCLUSIVE")
                app_id = db.execute("PRAGMA application_id").fetchone()[0]
                if app_id == 0 and db.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone() is None:
                    db.execute(f"PRAGMA application_id = {_APPLICATION_ID}")
                elif app_id != _APPLICATION_ID:
                    raise ValueError("unrecognized database")
        except BaseException:
            self._db.close()
            raise

    def _check_owner(self) -> None:
        if self._pid != os.getpid():
            raise RuntimeError("store cannot be shared across processes")

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Server-only SQL scope. Do not retain the connection or manage commits inside it."""
        self._check_owner()
        with self._lock:
            if self._closed:
                raise RuntimeError("store is closed")
            if self._db.in_transaction:
                raise RuntimeError("nested store transaction")
            self._db.execute("BEGIN IMMEDIATE")
            with self._db:
                yield self._db

    def close(self) -> None:
        """Release ownership after outstanding transactions finish."""
        self._check_owner()
        with self._lock:
            if not self._closed:
                if self._db.in_transaction:
                    raise RuntimeError("cannot close during a transaction")
                self._db.close()
                self._closed = True
