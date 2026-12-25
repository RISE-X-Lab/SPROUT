"""Run Store authority. Keep every generation but admit only one writer per task."""

from __future__ import annotations

import hashlib
import hmac
import math
import secrets
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass, field
from threading import Lock, Timer

from psycopg import Connection

from sprout_ext.client import Task
from sprout_ext.service import Service, Session

LEASE_SECONDS = 600
HEARTBEAT_SECONDS = 30
ISOLATION_SECONDS = 540

Admission = Callable[[Connection, Session, Task], bool]


class LeaseLost(Exception):
    """Another owner, expired authority or a sealed result. Stop work."""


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
    sequence: int = 0


def install(db: Connection) -> None:
    """Run at startup after initialize_submissions."""
    db.execute("SELECT pg_advisory_xact_lock(1397772884)")
    db.execute("""
        CREATE TABLE IF NOT EXISTS task_leases (
            task_id TEXT NOT NULL REFERENCES submitted_tasks, experiment TEXT NOT NULL,
            generation BIGINT NOT NULL, attempt TEXT UNIQUE NOT NULL,
            subject TEXT NOT NULL, epoch BIGINT NOT NULL, request_id TEXT NOT NULL,
            token_hash BYTEA NOT NULL, claimed_at DOUBLE PRECISION NOT NULL,
            expires_at DOUBLE PRECISION NOT NULL, sequence BIGINT NOT NULL DEFAULT 0,
            result_digest TEXT, UNIQUE (experiment, subject, epoch, request_id)
        )
    """)
    # Existing attempts already have a unique key referenced by scripted_results.
    db.execute("""
        ALTER TABLE task_leases DROP CONSTRAINT IF EXISTS task_leases_pkey,
            ADD COLUMN IF NOT EXISTS cause TEXT,
            ADD COLUMN IF NOT EXISTS evidence JSONB,
            ADD COLUMN IF NOT EXISTS stop JSONB,
            ADD COLUMN IF NOT EXISTS parent TEXT,
            ADD COLUMN IF NOT EXISTS frozen TEXT;
        CREATE UNIQUE INDEX IF NOT EXISTS task_generation ON task_leases(task_id,generation);
        CREATE UNIQUE INDEX IF NOT EXISTS task_writer ON task_leases(task_id)
            WHERE cause IS NULL AND result_digest IS NULL;
        CREATE UNIQUE INDEX IF NOT EXISTS task_winner ON task_leases(task_id)
            WHERE result_digest IS NOT NULL;
        CREATE TABLE IF NOT EXISTS late_outputs (
            attempt TEXT REFERENCES task_leases(attempt), digest TEXT, payload JSONB NOT NULL,
            PRIMARY KEY(attempt,digest)
        )
    """)


def _now(db: Connection) -> float:
    row = db.execute("SELECT EXTRACT(EPOCH FROM clock_timestamp())").fetchone()
    assert row is not None
    return float(row[0])


def _lock(db: Connection, experiment: str, task: str) -> Task | None:
    row = db.execute(
        """SELECT task_id, digest, state, request_digest FROM submitted_tasks
           WHERE experiment=%s AND task_id=%s FOR UPDATE""",
        (experiment, task),
    ).fetchone()
    return Task(experiment, *row) if row else None


def _finish_cancel(db: Connection, task: str) -> None:
    """Caller holds the task lock and has observed shutdown or fenced the writer."""
    row = db.execute(
        """UPDATE task_leases SET cause='cancelled'
           WHERE task_id=%s AND cause IS NULL AND result_digest IS NULL RETURNING attempt""",
        (task,),
    ).fetchone()
    # Scripted workers can run without a ledger. Release only an unused hold,
    # never a reservation for a call that may already have reached the provider.
    if row and db.execute("SELECT to_regclass('ledger_attempts')").fetchone() != (None,):
        db.execute(
            """SELECT id FROM ledger_accounts WHERE id=(
                   SELECT account FROM ledger_attempts WHERE attempt=%s) FOR UPDATE""",
            row,
        )
        db.execute("UPDATE ledger_attempts SET closed=TRUE,hold=NULL WHERE attempt=%s", row)
    db.execute("UPDATE submitted_tasks SET state='cancelled' WHERE task_id=%s", (task,))


def hold_expired(db: Connection, experiment: str, task: str) -> bool:
    """Fence a timed-out writer. Cancellation takes precedence over recovery."""
    current = _lock(db, experiment, task)
    if current is None or current.state not in ("leased", "cancelling"):
        return False
    if not db.execute(
        """SELECT 1 FROM task_leases WHERE task_id=%s
           AND cause IS NULL AND expires_at<=%s AND result_digest IS NULL""",
        (task, _now(db)),
    ).fetchone():
        return False
    if current.state == "cancelling":
        _finish_cancel(db, task)
    else:
        db.execute("UPDATE submitted_tasks SET state='held' WHERE task_id=%s", (task,))
    return True


def _token(bearer: str, attempt: str) -> str:
    # Only the original bearer can recover the same secret after a lost response.
    return hmac.digest(bearer.encode(), b"lease-v1/" + attempt.encode(), "sha256").hex()


def _hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


class Leases:
    """Require a trusted server predicate for scripted eligibility and budget on every live operation."""

    def __init__(self, service: Service, admit: Admission):
        self._service = service
        self._admit = admit
        self._handoff: Callable[[], AbstractContextManager[None]] = nullcontext

    def _on_claim(self, db: Connection, lease: Lease) -> None:
        """Attach new-attempt state before commit. Raising rolls back the entire claim."""

    def claim(self, bearer: str, experiment: str, task: str, request_id: str) -> Grant | None:
        """A retry can recover the current grant, never extend it. Use a new ID per pull."""
        if not task.strip() or not request_id.strip():
            raise ValueError("missing claim identity")
        with self._service.authorized(bearer, role="worker", experiment=experiment) as (db, session):
            current = _lock(db, experiment, task)
            if not current or current.state not in ("queued", "leased"):
                return None
            return self._pull(db, session, bearer, current, request_id, 1, replay=current.state == "leased")

    def _pull(
        self,
        db: Connection,
        session: Session,
        bearer: str,
        current: Task,
        request_id: str,
        generation: int,
        *,
        replay: bool,
    ) -> Grant | None:
        task, experiment = current.task_id, current.experiment
        owner = (session.principal.subject, session.epoch)
        if self._admit(db, session, current) is not True:
            return None
        if replay:
            row = db.execute(
                """SELECT generation, attempt, expires_at, sequence FROM task_leases
                   WHERE task_id=%s AND subject=%s AND epoch=%s AND request_id=%s
                   AND cause IS NULL AND result_digest IS NULL""",
                (task, *owner, request_id),
            ).fetchone()
            if not row:
                return None
            generation, attempt, expiry, sequence = row
            now = _now(db)
            if now >= expiry:
                raise LeaseLost
            lease = Lease(experiment, task, generation, attempt, _token(bearer, attempt))
            return Grant(lease, now, expiry, sequence)
        now = _now(db)
        expiry = min(now + LEASE_SECONDS, session.expires_at)
        if expiry - now <= LEASE_SECONDS - ISOLATION_SECONDS:
            return None
        attempt = secrets.token_hex(32)
        lease = Lease(experiment, task, generation, attempt, _token(bearer, attempt))
        inserted = db.execute(
            """INSERT INTO task_leases
               (task_id, experiment, generation, attempt, subject, epoch, request_id,
                token_hash, claimed_at, expires_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (experiment,subject,epoch,request_id) DO NOTHING""",
            (task, experiment, generation, attempt, *owner, request_id, _hash(lease.token), now, expiry),
        )
        if not inserted.rowcount:
            raise ValueError("claim request changed task")
        db.execute("UPDATE submitted_tasks SET state='leased' WHERE task_id=%s", (task,))
        self._on_claim(db, lease)
        return Grant(lease, now, expiry)

    @contextmanager
    def _owner(
        self, bearer: str, lease: Lease, *, digest: str | None = None
    ) -> Iterator[tuple[Connection, Grant, int]]:
        with self._service.authorized(bearer, role="worker", experiment=lease.experiment) as (db, session):
            task = _lock(db, lease.experiment, lease.task)
            if task is None:
                raise LeaseLost
            row = db.execute(
                """SELECT token_hash, expires_at, result_digest, sequence FROM task_leases
                   WHERE cause IS NULL AND task_id=%s AND generation=%s AND attempt=%s
                   AND subject=%s AND epoch=%s""",
                (lease.task, lease.generation, lease.attempt, session.principal.subject, session.epoch),
            ).fetchone()
            if row is None or not hmac.compare_digest(row[0], _hash(lease.token)):
                raise LeaseLost
            _, expiry, result, sequence = row
            replay = task.state == "finished" and result is not None and result == digest
            if not replay and (
                task.state != "leased" or result is not None or self._admit(db, session, task) is not True
            ):
                raise LeaseLost
            now = _now(db)
            if not replay and now >= expiry:
                raise LeaseLost
            yield db, Grant(lease, now, expiry, sequence), session.expires_at
            if not replay and _now(db) >= expiry:
                raise LeaseLost

    @contextmanager
    def writing(self, bearer: str, lease: Lease) -> Iterator[Connection]:
        """Guard short server SQL mutations. Roll back work that spans the deadline."""
        with self._owner(bearer, lease) as (db, _, _):
            yield db

    def renew(self, bearer: str, lease: Lease, sequence: int) -> Grant:
        """Repeat the same positive heartbeat number after a lost reply."""
        with self._owner(bearer, lease) as (db, grant, session_end):
            if (
                type(sequence) is not int
                or sequence < 1
                or sequence not in (grant.sequence, grant.sequence + 1)
            ):
                raise ValueError("unexpected heartbeat sequence")
            if sequence == grant.sequence:
                return grant
            expiry = min(grant.server_time + LEASE_SECONDS, session_end)
            db.execute(
                "UPDATE task_leases SET expires_at=%s, sequence=%s WHERE attempt=%s",
                (expiry, sequence, lease.attempt),
            )
            return Grant(lease, grant.server_time, expiry, sequence)

    def finish(self, bearer: str, lease: Lease, digest: str) -> str:
        """Seal a staged result once. Identical repeats return the same attempt receipt."""
        if not digest.strip():
            raise ValueError("missing digest")
        with self._owner(bearer, lease, digest=digest) as (db, _, _):
            changed = db.execute(
                "UPDATE task_leases SET result_digest=%s WHERE attempt=%s AND result_digest IS NULL",
                (digest, lease.attempt),
            )
            if changed.rowcount:
                db.execute("UPDATE submitted_tasks SET state='finished' WHERE task_id=%s", (lease.task,))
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
        self._sequence = -1
        self._sent = -math.inf
        self._server_time = -math.inf
        self._deadline = math.inf
        self._closed = False
        self._timer: Timer | None = None
        if not self.acknowledge(grant, sent):
            self.lost()
            raise LeaseLost

    @property
    def deadline(self) -> float:
        with self._lock:
            return self._deadline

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

    @contextmanager
    def _handoff(self) -> Iterator[None]:
        """Order local closure against transport acceptance only. Never hold this over provider I/O."""
        with self._lock:
            if self._closed or self._clock() >= self._deadline:
                raise LeaseLost
            yield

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
                    or grant.sequence <= self._sequence
                    or not self._sent < sent <= now
                    or not self._server_time < grant.server_time
                    or not 0 < remaining <= LEASE_SECONDS
                    or deadline <= now
                ):
                    return False
                self._sequence = grant.sequence
                self._sent = sent
                self._server_time = grant.server_time
                self._deadline = deadline
                if self._timer is not None:
                    self._timer.cancel()
                self._timer = Timer(deadline - now, self.running)
                self._timer.daemon = True
                try:
                    self._timer.start()
                except RuntimeError:
                    pass  # Close below if the worker cannot schedule its stop signal.
                else:
                    return True
            self._close()
        self._stop()
        return False
