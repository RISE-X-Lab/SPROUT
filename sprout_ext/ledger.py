"""Server-only per-forward accounting in USD. Never infer charges from trial totals."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass
from decimal import Decimal
from typing import Any

from psycopg import Connection
from psycopg.types.json import Jsonb

from sprout_ext.leases import Admission, Lease, Leases
from sprout_ext.service import Service
from sprout_ext.store import Store

Units = dict[str, int]


class Denied(Exception):
    """Stop dispatch. A funding or evidence refusal is not an infrastructure failure."""

    retryable = False


@dataclass(frozen=True)
class Receipt:
    """Only a trusted meter may attribute a provider charge or disjoint units to a forward."""

    source: str
    amount: Decimal | None = None
    units: Units | None = None
    request_id: str | None = None

    def encode(self) -> dict[str, Any]:
        data = asdict(self)
        if self.amount is not None:
            data["amount"] = str(_money(self.amount))
        return data

    @classmethod
    def decode(cls, data: dict[str, Any]) -> Receipt:
        amount = data["amount"]
        return cls(
            data["source"], Decimal(amount) if amount is not None else None, data["units"], data["request_id"]
        )


@dataclass(frozen=True)
class Entry:
    call_id: str
    bounds: Units | None
    reserved: Decimal
    actual: Decimal | None
    pending: Decimal
    receipt: Receipt | None
    evidence: tuple[Receipt, ...]
    conflict: bool

    @property
    def revision(self) -> int:
        """Distinct observations only append. A revision identifies the entire prefix."""
        return len(self.evidence)


@dataclass(frozen=True)
class Balance:
    confirmed: Decimal
    pending: Decimal
    available: Decimal
    frozen: bool
    calls: dict[str, int]


def _money(value: Decimal) -> Decimal:
    if not isinstance(value, Decimal) or not value.is_finite() or value < 0:
        raise Denied("expected nonnegative decimal USD")
    return value


def _price(db: Connection, rates: dict[str, str], units: Units | None, *, ceiling: bool = False) -> Decimal:
    if (
        not isinstance(units, dict)
        or units.keys() != rates.keys()
        or any(type(n) is not int or n < 0 for n in units.values())
    ):
        raise Denied("expected all tariff dimensions in integer units")
    if ceiling and (not units["input"] or not units["output"]):
        raise Denied("missing input or maximum output bound")
    # NUMERIC also avoids rounding under the caller's Decimal context.
    row = db.execute(
        """
        SELECT sum(price::numeric * quantity::numeric)
        FROM jsonb_each_text(%s) AS r(key,price)
        JOIN jsonb_each_text(%s) AS u(key,quantity) USING(key)
    """,
        (Jsonb(rates), Jsonb(units)),
    ).fetchone()
    assert row
    return Decimal(row[0])


def _charge(db: Connection, rates: dict[str, str], receipt: Receipt) -> Decimal | None:
    if receipt.request_id is not None and not receipt.request_id.strip():
        raise Denied("invalid request ID")
    if receipt.source == "provider" and receipt.amount is not None:
        if receipt.units is not None:
            _price(db, rates, receipt.units)
        return _money(receipt.amount)
    if receipt.source == "usage" and receipt.amount is None:
        return _price(db, rates, receipt.units)
    if receipt.source == "unknown" and receipt.amount is None and receipt.units is None:
        return None
    raise Denied("expected a single attributed receipt")


@dataclass(frozen=True)
class Ledger:
    """One immutable tariff and spending limit per account. All writers lock the account first."""

    store: Store
    account: str

    def open(self, experiment: str, limit: Decimal, rates: dict[str, Decimal]) -> None:
        """Provision once. Prices are USD per unit for disjoint, independently bounded dimensions."""
        if (
            not self.account.strip()
            or not experiment.strip()
            or not {"input", "output"} <= rates.keys()
            or not all(k.strip() for k in rates)
        ):
            raise Denied("account, experiment and complete tariff required")
        prices = {k: str(_money(v)) for k, v in rates.items()}
        with self.store.transaction() as db:
            db.execute("SELECT pg_advisory_xact_lock(1397772884)")
            db.execute("""
                CREATE TABLE IF NOT EXISTS ledger_accounts (
                    id TEXT PRIMARY KEY, experiment TEXT NOT NULL, spending_limit NUMERIC NOT NULL,
                    rates JSONB NOT NULL, frozen BOOLEAN NOT NULL DEFAULT FALSE
                );
                CREATE TABLE IF NOT EXISTS ledger_attempts (
                    attempt TEXT PRIMARY KEY, account TEXT NOT NULL REFERENCES ledger_accounts,
                    bounds JSONB NOT NULL, initial NUMERIC NOT NULL, hold NUMERIC,
                    closed BOOLEAN NOT NULL DEFAULT FALSE
                );
                CREATE TABLE IF NOT EXISTS ledger_calls (
                    attempt TEXT REFERENCES ledger_attempts, call_id TEXT,
                    bounds JSONB, reserved NUMERIC NOT NULL, actual NUMERIC, pending NUMERIC NOT NULL,
                    receipt JSONB, evidence JSONB NOT NULL DEFAULT '[]',
                    conflict BOOLEAN NOT NULL DEFAULT FALSE,
                    PRIMARY KEY(attempt,call_id)
                );
                CREATE TABLE IF NOT EXISTS ledger_decisions (
                    attempt TEXT, call_id TEXT, revision INTEGER, selection INTEGER NOT NULL,
                    PRIMARY KEY(attempt,call_id,revision),
                    FOREIGN KEY(attempt,call_id) REFERENCES ledger_calls,
                    CHECK (selection BETWEEN 1 AND revision)
                )
            """)
            db.execute(
                """INSERT INTO ledger_accounts(id,experiment,spending_limit,rates)
                VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                (self.account, experiment, _money(limit), Jsonb(prices)),
            )
            if db.execute(
                "SELECT experiment,spending_limit,rates FROM ledger_accounts WHERE id=%s", (self.account,)
            ).fetchone() != (experiment, limit, prices):
                raise Denied("frozen account configuration")

    def _lock(self, db: Connection, lease: Lease | None = None) -> dict[str, str]:
        row = db.execute(
            "SELECT experiment,rates FROM ledger_accounts WHERE id=%s FOR UPDATE", (self.account,)
        ).fetchone()
        if not row or (lease and row[0] != lease.experiment):
            raise Denied("unavailable account")
        return dict(row[1])

    def _totals(self, db: Connection, credit: Decimal = Decimal(0)) -> tuple[Decimal, Decimal, Decimal, bool]:
        row = db.execute(
            """
            WITH attempts AS (SELECT * FROM ledger_attempts WHERE account=%s),
            totals AS (
                SELECT coalesce(sum(actual),0) AS confirmed,
                    coalesce(sum(pending),0) + coalesce((SELECT sum(hold) FROM attempts),0) AS pending
                FROM ledger_calls JOIN attempts USING(attempt)
            )
            SELECT confirmed,pending,spending_limit-confirmed-pending+%s,frozen
            FROM totals,ledger_accounts WHERE id=%s
        """,
            (self.account, credit, self.account),
        ).fetchone()
        assert row
        return row[0], row[1], row[2], row[3]

    def _fund(self, db: Connection, cost: Decimal, credit: Decimal = Decimal(0)) -> None:
        _, _, available, frozen = self._totals(db, credit)
        if frozen or available < cost:
            raise Denied("budget exhausted or frozen")

    def balance(self) -> Balance:
        with self.store.transaction() as db:
            self._lock(db)
            actual, pending, available, frozen = self._totals(db)
            calls = db.execute(
                """
                SELECT attempt,count(c.bounds) FROM ledger_attempts a
                LEFT JOIN ledger_calls c USING(attempt) WHERE a.account=%s GROUP BY attempt
            """,
                (self.account,),
            ).fetchall()
            return Balance(
                actual, pending, Decimal(0) if frozen else max(Decimal(0), available), frozen, dict(calls)
            )

    def entries(self, attempt: str) -> list[Entry]:
        with self.store.transaction() as db:
            rows = db.execute(
                """
                SELECT call_id,c.bounds,reserved,actual,pending,receipt,evidence,conflict
                FROM ledger_calls c JOIN ledger_attempts a USING(attempt)
                WHERE account=%s AND attempt=%s ORDER BY call_id
            """,
                (self.account, attempt),
            )
            return [
                Entry(
                    key,
                    bounds,
                    reserved,
                    actual,
                    pending,
                    Receipt.decode(receipt) if receipt else None,
                    tuple(map(Receipt.decode, evidence)),
                    conflict,
                )
                for key, bounds, reserved, actual, pending, receipt, evidence, conflict in rows
            ]

    def reconcile_unused(self, attempt: str) -> bool:
        """Release an unused hold, or acknowledge one already released by cancellation."""
        with self.store.transaction() as db:
            # Take the same task lock as renew before checking expiry in a fresh statement.
            db.execute(
                """SELECT t.task_id FROM submitted_tasks t JOIN task_leases l USING(task_id)
                        WHERE l.attempt=%s FOR UPDATE OF t""",
                (attempt,),
            )
            self._lock(db)
            if db.execute(
                """UPDATE ledger_attempts a SET hold=NULL,closed=TRUE
                   FROM task_leases l WHERE a.attempt=l.attempt AND a.account=%s AND a.attempt=%s
                   AND a.hold IS NOT NULL AND (l.result_digest IS NOT NULL
                   OR l.expires_at<=extract(epoch FROM clock_timestamp()))""",
                (self.account, attempt),
            ).rowcount:
                return True
            # Cancellation may have closed the attempt before the client reconciled.
            # An inserted reply has no bounds and never consumes the hold.
            return bool(
                db.execute(
                    """SELECT 1 FROM ledger_attempts a JOIN task_leases l USING(attempt)
                       WHERE a.account=%s AND a.attempt=%s AND a.closed AND l.cause='cancelled'
                       AND NOT EXISTS (SELECT FROM ledger_calls c
                                       WHERE c.attempt=a.attempt AND c.bounds IS NOT NULL)""",
                    (self.account, attempt),
                ).fetchone()
            )

    def settle(self, attempt: str, call_id: str, receipt: Receipt) -> str:
        """Trusted meter ingestion. The original attempt survives lease expiry and replacement."""
        return self._apply(attempt, call_id, receipt, resolve=False)

    def reconcile(self, attempt: str, call_id: str, receipt: Receipt, *, revision: int | None = None) -> bool:
        """Acknowledge the reviewed decision, including retries after a lost response.

        Without a revision, only an observation that is still last can resolve a dispute.
        This original form reports a new write, never an acknowledgement of an earlier one.
        """
        if revision is not None and (type(revision) is not int or revision < 1):
            raise Denied("invalid evidence revision")
        result = self._apply(attempt, call_id, receipt, resolve=True, revision=revision)
        return result == "settled" or (revision is not None and result == "acknowledged")

    def _apply(
        self, attempt: str, call_id: str, receipt: Receipt, *, resolve: bool, revision: int | None = None
    ) -> str:
        with self.store.transaction() as db:
            rates = self._lock(db)
            key = (attempt, call_id)
            row = db.execute(
                """
                SELECT reserved,actual,evidence,conflict FROM ledger_calls c
                JOIN ledger_attempts a USING(attempt)
                WHERE account=%s AND attempt=%s AND call_id=%s AND c.bounds IS NOT NULL
            """,
                (self.account, *key),
            ).fetchone()
            if not row:
                raise Denied("unknown forward")
            reserved, actual, raw, conflict = row
            seen = list(map(Receipt.decode, raw))
            charge = _charge(db, rates, receipt)
            if resolve:
                if receipt not in seen or charge is None:
                    raise Denied("unobserved or unpriced resolution")
                selection = seen.index(receipt) + 1
                reviewed = selection if revision is None else revision
                if reviewed > len(seen):
                    raise Denied("unknown evidence revision")
                decision = db.execute(
                    """SELECT selection FROM ledger_decisions
                       WHERE attempt=%s AND call_id=%s AND revision=%s""",
                    (*key, reviewed),
                ).fetchone()
                if decision:
                    return "acknowledged" if decision[0] == selection else "superseded"
                if not conflict or reviewed != len(seen):
                    return "stale"
                db.execute(
                    """INSERT INTO ledger_decisions(attempt,call_id,revision,selection)
                       VALUES (%s,%s,%s,%s)""",
                    (*key, reviewed, selection),
                )
            elif receipt in seen:
                return "duplicate"
            else:
                raw.append(receipt.encode())
                db.execute(
                    "UPDATE ledger_calls SET evidence=%s WHERE attempt=%s AND call_id=%s", (Jsonb(raw), *key)
                )
                different_request = receipt.request_id is not None and any(
                    item.request_id and item.request_id != receipt.request_id for item in seen
                )
                if conflict or different_request or (actual is not None and charge is not None):
                    db.execute(
                        """
                        UPDATE ledger_calls SET conflict=TRUE,
                            pending=greatest(pending,greatest(reserved,%s)-coalesce(actual,0))
                        WHERE attempt=%s AND call_id=%s
                    """,
                        (charge, *key),
                    )
                    return "conflict"
                if charge is None:
                    return "pending" if actual is None else "unpriced"
            db.execute(
                """
                UPDATE ledger_calls SET receipt=%s,actual=%s,pending=0,conflict=FALSE
                WHERE attempt=%s AND call_id=%s
            """,
                (Jsonb(receipt.encode()), charge, *key),
            )
            if charge > reserved:
                db.execute("UPDATE ledger_accounts SET frozen=TRUE WHERE id=%s", (self.account,))
            return "settled"


class FundedLeases(Leases):
    """Reserve inside authenticated lease operations. Only a new committed reservation permits sending."""

    def __init__(self, service: Service, admit: Admission, ledger: Ledger, ceiling: Callable[[Lease], Units]):
        if ledger.store is not service._store:
            raise Denied("different store")
        super().__init__(service, admit)
        self.book = ledger
        self.ceiling = ceiling

    def _on_claim(self, db: Connection, lease: Lease) -> None:
        rates = self.book._lock(db, lease)
        ceiling = self.ceiling(lease)
        if not isinstance(ceiling, dict):
            raise Denied("missing initial ceiling")
        bounds = ceiling.copy()
        cost = _price(db, rates, bounds, ceiling=True)
        self.book._fund(db, cost)
        db.execute(
            """INSERT INTO ledger_attempts(attempt,account,bounds,initial,hold)
                      VALUES (%s,%s,%s,%s,%s)""",
            (lease.attempt, self.book.account, Jsonb(bounds), cost, cost),
        )

    def reserve(self, bearer: str, lease: Lease, call_id: str, bounds: Units) -> bool:
        if not isinstance(bounds, dict):
            raise Denied("missing bounds")
        return self._record(bearer, lease, call_id, bounds.copy())

    def inserted(self, bearer: str, lease: Lease, call_id: str) -> bool:
        """A local reply cannot authorize a forward or consume the next-call hold."""
        return self._record(bearer, lease, call_id, None)

    def _record(self, bearer: str, lease: Lease, call_id: str, bounds: Units | None) -> bool:
        if not call_id.strip():
            raise Denied("missing call ID")
        with self.writing(bearer, lease) as db:
            rates = self.book._lock(db, lease)
            row = db.execute(
                """SELECT hold FROM ledger_attempts
                            WHERE account=%s AND attempt=%s AND NOT closed""",
                (self.book.account, lease.attempt),
            ).fetchone()
            if not row:
                raise Denied("missing or closed attempt")
            key = (lease.attempt, call_id)
            existing = db.execute(
                "SELECT bounds FROM ledger_calls WHERE attempt=%s AND call_id=%s", key
            ).fetchone()
            if existing:
                if existing[0] != bounds:
                    raise Denied("call ID reused with different bounds")
                return False
            cost = Decimal(0)
            if bounds is not None:
                cost = _price(db, rates, bounds, ceiling=True)
                self.book._fund(db, cost, row[0] or Decimal(0))
                db.execute("UPDATE ledger_attempts SET hold=NULL WHERE attempt=%s", (lease.attempt,))
            db.execute(
                """INSERT INTO ledger_calls(attempt,call_id,bounds,reserved,actual,pending,receipt)
                        VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                (
                    *key,
                    Jsonb(bounds) if bounds is not None else None,
                    cost,
                    None if bounds is not None else 0,
                    cost,
                    None if bounds is not None else Jsonb(Receipt("inserted", cost).encode()),
                ),
            )
        return True

    def release_unused(self, bearer: str, lease: Lease) -> bool:
        """Close a live attempt to forwards only if its initial hold was never converted."""
        with self.writing(bearer, lease) as db:
            self.book._lock(db, lease)
            return (
                db.execute(
                    """UPDATE ledger_attempts SET hold=NULL,closed=TRUE
                              WHERE account=%s AND attempt=%s AND hold IS NOT NULL""",
                    (self.book.account, lease.attempt),
                ).rowcount
                == 1
            )
