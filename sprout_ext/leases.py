"""Server-side authority for scripted roots. M1 never reassigns a task, even after expiry."""

from __future__ import annotations

import hashlib
import hmac
import math
import secrets
import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from threading import Lock, Timer

from sprout_ext.service import Service, Session

LEASE_SECONDS = 600
HEARTBEAT_SECONDS = 30
ISOLATION_SECONDS = 540

Admission = Callable[[sqlite3.Connection, Session, str], bool]


class LeaseLost(Exception):
    """Another owner, an expired attempt or a sealed result. Stop work."""


@dataclass(frozen=True)
class Lease:
    experiment: str
    task: str
    generation: int
    attempt: str
    token: str = field(repr=False)


@dataclass(frozen=True)
class Grant:
    lease: Lease
    server_time: float
    expires_at: float


def install(db: sqlite3.Connection) -> None:
    """Call once inside a server startup transaction. The sole attempt is also the task pointer in M1."""
    db.execute("""
        CREATE TABLE IF NOT EXISTS task_leases (
            experiment TEXT NOT NULL, task TEXT NOT NULL, generation INTEGER NOT NULL,
            attempt TEXT NOT NULL UNIQUE, subject TEXT NOT NULL, epoch INTEGER NOT NULL,
            request_id TEXT NOT NULL, token_hash BLOB NOT NULL,
            claimed_at REAL NOT NULL, expires_at REAL NOT NULL, result_digest TEXT,
            PRIMARY KEY (experiment, task),
            UNIQUE (experiment, subject, epoch, request_id)
        )
    """)


def status(db: sqlite3.Connection, experiment: str, task: str, *, now: float) -> str | None:
    """Read inside an authorized server transaction, with store time. Never use status for authorization."""
    row = db.execute(
        "SELECT expires_at, result_digest FROM task_leases WHERE experiment=? AND task=?", (experiment, task)
    ).fetchone()
    if row is None:
        return None
    if row[1] is not None:
        return "finished"
    return "held" if now >= row[0] else "leased"


def _token(session_token: str, attempt: str) -> str:
    # Recover a lost claim reply only with the original session secret and this random attempt ID.
    return hmac.digest(session_token.encode(), b"lease-v1/" + attempt.encode(), "sha256").hex()


def _hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


class Leases:
    """Use the same server clock as Service. Admission is a trusted, read-only server policy."""

    def __init__(self, service: Service, admit: Admission, *, clock: Callable[[], float] = time.time):
        self._service = service
        self._admit = admit
        self._clock = clock

    def claim(self, bearer: str, experiment: str, task: str, request_id: str) -> Grant | None:
        """Return None on contention or failed admission. Replaying a live request never renews it."""
        if not task.strip() or not request_id.strip():
            raise ValueError("missing claim identity")
        with self._service.authorized(bearer, role="worker", experiment=experiment) as (db, session):
            owner = (session.principal.subject, session.epoch)
            previous = db.execute(
                """SELECT task, generation, attempt, expires_at, result_digest FROM task_leases
                   WHERE experiment=? AND subject=? AND epoch=? AND request_id=?""",
                (experiment, *owner, request_id),
            ).fetchone()
            if previous:
                original, generation, attempt, expiry, result = previous
                if original != task:
                    raise ValueError("claim request changed task")
                now = self._clock()
                if result is not None or now >= expiry:
                    raise LeaseLost
                return Grant(
                    Lease(experiment, task, generation, attempt, _token(bearer, attempt)), now, expiry
                )
            if db.execute(
                "SELECT 1 FROM task_leases WHERE experiment=? AND task=?", (experiment, task)
            ).fetchone() or not self._admit(db, session, task):
                return None

            now = self._clock()
            expiry = min(now + LEASE_SECONDS, session.expires_at)
            if now >= expiry:
                raise LeaseLost
            attempt = secrets.token_hex(32)
            lease = Lease(experiment, task, 1, attempt, _token(bearer, attempt))
            db.execute(
                """INSERT INTO task_leases
                   (experiment, task, generation, attempt, subject, epoch, request_id,
                    token_hash, claimed_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    experiment,
                    task,
                    lease.generation,
                    attempt,
                    *owner,
                    request_id,
                    _hash(lease.token),
                    now,
                    expiry,
                ),
            )
            return Grant(lease, now, expiry)

    @contextmanager
    def _owner(
        self, bearer: str, lease: Lease
    ) -> Iterator[tuple[sqlite3.Connection, float, str | None, int]]:
        with self._service.authorized(bearer, role="worker", experiment=lease.experiment) as (db, session):
            row = db.execute(
                """SELECT token_hash, expires_at, result_digest FROM task_leases
                   WHERE experiment=? AND task=? AND generation=? AND attempt=? AND subject=? AND epoch=?""",
                (
                    lease.experiment,
                    lease.task,
                    lease.generation,
                    lease.attempt,
                    session.principal.subject,
                    session.epoch,
                ),
            ).fetchone()
            if row is None or not hmac.compare_digest(row[0], _hash(lease.token)):
                raise LeaseLost
            yield db, row[1], row[2], session.expires_at

    @contextmanager
    def writing(self, bearer: str, lease: Lease) -> Iterator[sqlite3.Connection]:
        """Guard short server SQL mutations. Roll back work that spans the deadline."""
        with self._owner(bearer, lease) as (db, expiry, result, _):
            if result is not None or self._clock() >= expiry:
                raise LeaseLost
            yield db
            if self._clock() >= expiry:
                raise LeaseLost

    def renew(self, bearer: str, lease: Lease) -> Grant:
        with self._owner(bearer, lease) as (db, expiry, result, session_end):
            now = self._clock()
            if result is not None or now >= expiry:
                raise LeaseLost
            expiry = min(now + LEASE_SECONDS, session_end)
            db.execute("UPDATE task_leases SET expires_at=? WHERE attempt=?", (expiry, lease.attempt))
            return Grant(lease, now, expiry)

    def finish(self, bearer: str, lease: Lease, digest: str) -> str:
        """Seal a staged result once. Its attempt ID doubles as the durable receipt."""
        if not digest.strip():
            raise ValueError("missing digest")
        with self._owner(bearer, lease) as (db, expiry, result, _):
            if result == digest:
                return lease.attempt
            if result is not None or self._clock() >= expiry:
                raise LeaseLost
            db.execute("UPDATE task_leases SET result_digest=? WHERE attempt=?", (digest, lease.attempt))
            return lease.attempt


class Watchdog:
    """One worker attempt. Pass local monotonic send times, never receipt times.

    The thread-safe stop callback must close admission and initiate cleanup, even during blocked I/O.
    Call close after clean completion. A stopped watchdog can never be rearmed.
    """

    def __init__(
        self,
        grant: Grant,
        sent: float,
        stop: Callable[[], None],
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._clock = clock
        self._stop = stop
        self._lock = Lock()
        self._lease = grant.lease
        self._sent = -math.inf
        self._server_time = -math.inf
        self._deadline = math.inf
        self._closed = False
        self._timer: Timer | None = None
        if not self.acknowledge(grant, sent):
            self.lost()
            raise LeaseLost

    def _close(self) -> None:
        self._closed = True
        if self._timer is not None:
            self._timer.cancel()

    def close(self) -> None:
        """Disarm after work has stopped."""
        with self._lock:
            self._close()

    def lost(self) -> None:
        """Invoke immediately on explicit rejection, without waiting for timeout."""
        with self._lock:
            if self._closed:
                return
            self._close()
        self._stop()

    def running(self) -> bool:
        """Check just before starting work. A late timer cannot extend authority."""
        with self._lock:
            if self._closed:
                return False
            if self._clock() < self._deadline:
                return True
            self._close()
        self._stop()
        return False

    def acknowledge(self, grant: Grant, sent: float) -> bool:
        """Only a fresh reply for this attempt can advance the isolation deadline."""
        with self._lock:
            now = self._clock()
            if self._closed:
                return False
            if now < self._deadline:
                remaining = grant.expires_at - grant.server_time
                deadline = sent + remaining - (LEASE_SECONDS - ISOLATION_SECONDS)
                if (
                    grant.lease != self._lease
                    or not self._sent < sent <= now
                    or not self._server_time < grant.server_time
                    or not 0 < remaining <= LEASE_SECONDS
                    or deadline <= now
                ):
                    return False
                self._sent = sent
                self._server_time = grant.server_time
                self._deadline = deadline
                if self._timer is not None:
                    self._timer.cancel()
                self._timer = Timer(deadline - now, self.running)
                self._timer.daemon = True
                self._timer.start()
                return True
            self._close()
        self._stop()
        return False
