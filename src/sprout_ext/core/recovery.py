"""Funded lease recovery, reclamation, and terminal evidence reporting."""

from __future__ import annotations

import hmac
import json
from collections.abc import Callable
from dataclasses import asdict
from typing import Any

from psycopg import Connection
from psycopg.types.json import Jsonb

import sprout_ext.coord.leases as authority
from sprout_ext.coord.leases import Admission, Grant, Lease, LeaseLost
from sprout_ext.coord.ledger import Denied, FundedLeases, Ledger, Units
from sprout_ext.coord.service import Service, Session
from sprout_ext.core.contracts import Evidence, Result, Task, read_input, sha256_digest


def _state(db: Connection, task: str, state: str) -> None:
    db.execute("UPDATE submitted_tasks SET state=%s WHERE task_id=%s", (state, task))


def _frozen(db: Connection, task: Task) -> str | None:
    row = db.execute("SELECT request_body FROM submitted_tasks WHERE task_id=%s", (task.task_id,)).fetchone()
    if not row or sha256_digest(row[0]) != task.request_digest:
        return None
    try:
        bundle = read_input(db, task.experiment, task.task_id)
    except (KeyError, ValueError):
        return None
    if json.loads(row[0])["digest"] != bundle.digest:
        return None
    return task.request_digest


class Recovery(FundedLeases):
    """Opt-in funded worker. The trusted admission predicate holds any required local input proof."""

    def __init__(
        self,
        service: Service,
        admit: Admission,
        ledger: Ledger,
        ceiling: Callable[[Lease], Units],
        *,
        parent: Callable[[Connection, Session, Task], str | None],
    ):
        super().__init__(service, admit, ledger, ceiling)
        self._parent = parent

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
        frozen = _frozen(db, current)
        if frozen is None:
            return None
        parent = self._parent(db, session, current)
        if generation > 1 or replay:
            previous = db.execute(
                """SELECT frozen,parent FROM task_leases WHERE task_id=%s
                                   ORDER BY generation DESC LIMIT 1""",
                (current.task_id,),
            ).fetchone()
            if previous != (frozen, parent):
                return None
        grant = super()._pull(db, session, bearer, current, request_id, generation, replay=replay)
        if grant and not replay:
            db.execute(
                "UPDATE task_leases SET frozen=%s,parent=%s WHERE attempt=%s",
                (frozen, parent, grant.lease.attempt),
            )
        return grant

    def _close_hold(self, db: Connection, attempt: str) -> None:
        self.book._lock(db)
        db.execute(
            """UPDATE ledger_attempts SET closed=TRUE,hold=NULL
                      WHERE attempt=%s AND account=%s""",
            (attempt, self.book.account),
        )

    def reclaim(self, bearer: str, experiment: str, task: str, request_id: str) -> Grant | None:
        """One pull after expiry or acknowledged shutdown. Never advance on a worker timestamp."""
        if not request_id.strip():
            raise ValueError("missing pull identity")
        with self._service.authorized(bearer, role="worker", experiment=experiment) as (db, session):
            current = authority._lock(db, experiment, task)
            if not current or current.state not in ("leased", "held", "cancelling"):
                return None
            row = db.execute(
                """
                SELECT l.generation,l.attempt,l.expires_at,l.cause,a.account
                FROM task_leases l LEFT JOIN ledger_attempts a USING(attempt)
                WHERE l.task_id=%s ORDER BY generation DESC LIMIT 1
                """,
                (task,),
            ).fetchone()
            if not row or row[4] != self.book.account:
                return None
            generation, attempt, expiry, cause, _ = row
            if cause not in (None, "infrastructure", "expired"):
                return None
            if authority._now(db) < expiry:
                if cause is None and current.state == "leased":
                    return self._pull(db, session, bearer, current, request_id, generation, replay=True)
                return None
            if current.state == "cancelling":
                authority._finish_cancel(db, task)
                return None
            db.execute("UPDATE task_leases SET cause=coalesce(cause,'expired') WHERE attempt=%s", (attempt,))
            self._close_hold(db, attempt)
            if generation >= 3:
                _state(db, task, "exhausted")
                return None
            _state(db, task, "held")
            if db.execute(
                """SELECT 1 FROM task_leases WHERE experiment=%s AND subject=%s
                AND epoch=%s AND request_id=%s""",
                (experiment, session.principal.subject, session.epoch, request_id),
            ).fetchone():
                return None
            try:
                with db.transaction():
                    return self._pull(db, session, bearer, current, request_id, generation + 1, replay=False)
            except Denied:
                _state(db, task, "budget_exhausted")
                return None

    def report(
        self,
        bearer: str,
        lease: Lease,
        evidence: Evidence,
        *,
        handback: bool = False,
        archive_only: bool = False,
        stop: dict[str, Any] | None = None,
    ) -> str:
        """Trusted stop reports and terminal output share the same serialization point as renewal."""
        data = asdict(evidence)
        digest = sha256_digest(json.dumps(data, sort_keys=True, allow_nan=False).encode())
        with self._service.authorized(bearer, role="worker", experiment=lease.experiment) as (db, session):
            task = authority._lock(db, lease.experiment, lease.task)
            row = db.execute(
                """
                SELECT l.token_hash,l.epoch,l.expires_at,l.cause,l.evidence,l.result_digest
                FROM task_leases l JOIN ledger_attempts a USING(attempt)
                WHERE l.task_id=%s AND l.generation=%s AND l.attempt=%s AND l.subject=%s AND a.account=%s
                """,
                (lease.task, lease.generation, lease.attempt, session.principal.subject, self.book.account),
            ).fetchone()
            if not task or not row or not hmac.compare_digest(row[0], authority._hash(lease.token)):
                raise LeaseLost
            _, epoch, expiry, cause, original, result = row
            if cause and original == data:
                return str(cause)
            if (
                archive_only
                or cause
                or result
                or task.state != "leased"
                or epoch != session.epoch
                or self._admit(db, session, task) is not True
                or authority._now(db) >= expiry
            ):
                db.execute(
                    """INSERT INTO late_outputs VALUES (%s,%s,%s) ON CONFLICT DO NOTHING""",
                    (lease.attempt, digest, Jsonb(data)),
                )
                if archive_only and not cause and not result and epoch == session.epoch and stop is not None:
                    db.execute(
                        "UPDATE task_leases SET stop=%s WHERE attempt=%s", (Jsonb(stop), lease.attempt)
                    )
                    if task.state == "leased":
                        _state(db, lease.task, "held" if stop.get("confirmed") else "blocked")
                return "late"
            cause = evidence.classify()
            if stop is not None and stop.get("confirmed") is not True:
                cause = "cleanup_uncertain"
            if cause in ("success", "unsuccessful"):
                output = Result(lease.task, lease.attempt, "root-" + lease.attempt, evidence.rewards, None)
                payload = json.dumps(asdict(output), sort_keys=True, allow_nan=False).encode()
                result = sha256_digest(payload)
                db.execute("INSERT INTO scripted_results VALUES (%s,%s,%s)", (lease.attempt, result, payload))
                state = "finished"
            elif cause == "infrastructure":
                state = "held" if lease.generation < 3 else "exhausted"
            elif cause == "budget":
                state = "budget_exhausted"
            else:
                state = "blocked"
            self._close_hold(db, lease.attempt)
            now = authority._now(db)
            if now >= expiry:
                raise LeaseLost
            db.execute(
                """UPDATE task_leases SET cause=%s,evidence=%s,stop=%s,result_digest=%s,
                       expires_at=%s WHERE attempt=%s""",
                (cause, Jsonb(data), Jsonb(stop), result, now if handback else expiry, lease.attempt),
            )
            _state(db, lease.task, state)
            return str(cause)

    def counts(self, bearer: str, experiment: str) -> dict[str, int]:
        """Count closed attempts by cause across the experiment, excluding archived duplicates."""
        with self._service.authorized(bearer, role="reader", experiment=experiment) as (db, _):
            return dict(
                db.execute(
                    """SELECT cause,count(*) FROM task_leases
                WHERE experiment=%s AND cause IS NOT NULL GROUP BY cause""",
                    (experiment,),
                ).fetchall()
            )

    def attempts(self, bearer: str, experiment: str, task: str) -> list[dict[str, Any]]:
        """Reader view, without lease credentials."""
        with self._service.authorized(bearer, role="reader", experiment=experiment) as (db, _):
            rows = db.execute(
                """SELECT generation,attempt,parent,cause,evidence,stop,
                ARRAY(SELECT payload FROM late_outputs o WHERE o.attempt=l.attempt ORDER BY digest)
                FROM task_leases l WHERE task_id=%s AND experiment=%s ORDER BY generation""",
                (task, experiment),
            )
            fields = ("generation", "attempt", "parent", "cause", "evidence", "stop", "late")
            return [dict(zip(fields, row, strict=True)) for row in rows]
