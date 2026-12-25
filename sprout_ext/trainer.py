"""Trainer-side D7 commit and replay. The trainer owns the database and the threshold."""

from __future__ import annotations

import json
from hashlib import sha256

from psycopg.types.json import Jsonb

from sprout_ext.history import Conflict
from sprout_ext.policy import Row
from sprout_ext.store import Store


def decide(
    summary: Row, sequence: str, current: int, limit: int, *, reject_unknown: bool = False
) -> Row | None:
    if not (
        isinstance(sequence, str)
        and sequence.strip()
        and type(current) is type(limit) is int
        and current >= 0
        and limit >= 0
        and type(reject_unknown) is bool
    ):
        raise ValueError("invalid trainer reference")
    if not summary["count"]:
        return None
    maximum = summary["max_policy_step"]
    if sequence == summary["sequence"] and maximum is not None and maximum > current:
        return None
    if summary["has_unknown_policy"] or sequence != summary["sequence"]:
        if not reject_unknown:
            return None
        if "conflicting" in summary["reasons"]:
            reason = "conflicting"
        elif summary["has_unknown_policy"]:
            reason = "missing"
        else:
            reason = "different_sequence"
        return dict(outcome="dropped_incomparable", reason=reason)
    lag = current - summary["min_policy_step"]
    return dict(outcome="dropped_stale", lag=lag) if lag > limit else dict(outcome="consumed")


def validate(decision: Row) -> None:
    if not isinstance(decision, dict):
        raise ValueError("expected decision")
    if decision == {"outcome": "consumed"}:
        return
    if decision.get("outcome") == "dropped_stale" and set(decision) == {"outcome", "lag"}:
        if type(decision["lag"]) is int and decision["lag"] > 0:
            return
    if decision.get("outcome") == "dropped_incomparable" and set(decision) == {"outcome", "reason"}:
        if decision["reason"] in ("missing", "conflicting", "different_sequence"):
            return
    raise ValueError("invalid disposition")


class Trainer:
    """Persist a decision and the queue effect before sending any receipt."""

    def __init__(self, store: Store):
        self.store = store
        with store.transaction() as db:
            db.execute("SELECT pg_advisory_xact_lock(1397772884)")
            db.execute("""CREATE TABLE IF NOT EXISTS trainer_decisions(
                delivery TEXT PRIMARY KEY, identity JSONB UNIQUE NOT NULL, envelope JSONB NOT NULL,
                reference JSONB NOT NULL, decision JSONB NOT NULL, pending BOOLEAN NOT NULL DEFAULT TRUE);
                CREATE TABLE IF NOT EXISTS trainer_queue(
                    delivery TEXT PRIMARY KEY REFERENCES trainer_decisions)""")

    def commit(
        self, item: Row, sequence: str, current: int, limit: int, *, reject_unknown: bool = False
    ) -> Row | None:
        key = item["delivery"]
        identity = [item[k] for k in ("experiment", "search", "consumer", "request", "result")]
        if sha256(item["payload"].encode()).hexdigest() != item["digest"]:
            raise Conflict("damaged envelope")
        with self.store.transaction() as db:
            # Same lock for all consumers of this local queue. No transport work inside.
            db.execute("SELECT pg_advisory_xact_lock(1397772885)")
            rows = db.execute(
                """SELECT envelope=%s,decision,pending FROM trainer_decisions
                 WHERE delivery=%s OR identity=%s""",
                (Jsonb(item), key, Jsonb(identity)),
            ).fetchall()
            if rows:
                if len(rows) != 1 or not rows[0][0]:
                    raise Conflict("changed delivery")
                return dict(delivery=key, decision=rows[0][1]) if rows[0][2] else None
            policy = json.loads(item["payload"])["policy"]
            decision = decide(policy["summary"], sequence, current, limit, reject_unknown=reject_unknown)
            if decision is None:
                return None
            reference = dict(sequence=sequence, current=current, limit=limit, reject_unknown=reject_unknown)
            db.execute(
                """INSERT INTO trainer_decisions(delivery,identity,envelope,reference,decision)
                 VALUES (%s,%s,%s,%s,%s)""",
                (key, Jsonb(identity), Jsonb(item), Jsonb(reference), Jsonb(decision)),
            )
            if decision["outcome"] == "consumed":
                db.execute("INSERT INTO trainer_queue VALUES (%s)", (key,))
            return dict(delivery=key, decision=decision)

    def queue(self) -> list[Row]:
        with self.store.transaction() as db:
            return [
                row[0]
                for row in db.execute(
                    "SELECT envelope FROM trainer_queue JOIN trainer_decisions USING(delivery) "
                    "ORDER BY delivery"
                )
            ]

    def pending(self) -> list[Row]:
        with self.store.transaction() as db:
            return [
                dict(delivery=k, decision=d)
                for k, d in db.execute(
                    "SELECT delivery,decision FROM trainer_decisions WHERE pending ORDER BY delivery"
                )
            ]

    def confirm(self, receipt: Row) -> None:
        validate(receipt["decision"])
        with self.store.transaction() as db:
            if not db.execute(
                """UPDATE trainer_decisions SET pending=false
                WHERE delivery=%s AND decision=%s""",
                (receipt["delivery"], Jsonb(receipt["decision"])),
            ).rowcount:
                raise Conflict("receipt mismatch")
