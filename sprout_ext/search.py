"""Run Store search views. Strategies select a search explicitly on every read and submission."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from uuid import uuid4

from psycopg import Connection

from sprout._run.events import FORK_ORIGIN
from sprout_ext.client import Task, read_input
from sprout_ext.history import History, Sample, Stream, Withheld, _records, _view
from sprout_ext.history import _parent as history_parent
from sprout_ext.leases import Admission, Lease
from sprout_ext.ledger import Ledger, Units
from sprout_ext.service import Forbidden, Service, Session
from sprout_ext.store import Store
from sprout_ext.worker import Recovery


@dataclass(frozen=True)
class Fork:
    result: str
    step: int


@dataclass(frozen=True)
class Node:
    result: str
    task: str
    fork: Fork | None
    run: str | None


@dataclass(frozen=True)
class State:
    inputs: tuple[str, ...]
    model: str
    revision: str | None
    fork: Fork | None
    results: tuple[str, ...]
    available: Decimal


@dataclass(frozen=True)
class Cost:
    confirmed: Decimal
    pending: Decimal
    calls: int


@dataclass(frozen=True)
class Report:
    accounts: dict[str, Cost]
    total: Decimal


def initialize_searches(store: Store) -> None:
    """Install after submissions, leases, history and the first ledger."""
    with store.transaction() as db:
        db.execute("SELECT pg_advisory_xact_lock(1397772884)")
        db.execute("""
            CREATE TABLE IF NOT EXISTS searches (
                id TEXT PRIMARY KEY REFERENCES ledger_accounts,
                inputs TEXT[] NOT NULL, model TEXT NOT NULL,
                revision TEXT, fork TEXT REFERENCES task_leases(attempt), step BIGINT
            );
            CREATE TABLE IF NOT EXISTS search_tasks (
                task_id TEXT PRIMARY KEY REFERENCES submitted_tasks,
                owner TEXT NOT NULL REFERENCES searches,
                parent TEXT REFERENCES task_leases(attempt), step BIGINT
            );
            CREATE TABLE IF NOT EXISTS search_prefix (
                revision TEXT, attempt TEXT REFERENCES task_leases(attempt),
                PRIMARY KEY (revision,attempt)
            );
            CREATE OR REPLACE VIEW search_visible AS
                SELECT t.owner AS search,l.attempt
                FROM search_tasks t JOIN task_leases l USING(task_id)
                JOIN submitted_tasks q USING(task_id) JOIN ledger_attempts a USING(attempt)
                WHERE a.account=t.owner AND q.state='finished' AND l.result_digest IS NOT NULL
                UNION ALL
                SELECT s.id,p.attempt FROM searches s JOIN search_prefix p USING(revision)
        """)


@dataclass(frozen=True)
class Searches:
    service: Service
    experiment: str

    def create(self, token: str, account: str, templates: tuple[str, ...]) -> None:
        """Attach a provisioned account to submitted templates. Digests include run options and limits."""
        with self.service.authorized(token, role="submitter", experiment=self.experiment) as (db, _):
            bundles = [read_input(db, self.experiment, task) for task in templates]
            models = {b.manifest["run"]["model"] for b in bundles}
            if len(models) != 1:
                raise ValueError("expected a nonempty task set with one model")
            if not db.execute(
                """INSERT INTO searches(id,inputs,model)
                SELECT id,%s,%s FROM ledger_accounts WHERE id=%s AND experiment=%s""",
                ([b.digest for b in bundles], models.pop(), account, self.experiment),
            ).rowcount:
                raise Forbidden("unknown account")

    def _lookup(self, db: Connection, search: str, result: str) -> Node:
        row = db.execute(
            """SELECT t.task_id,t.parent,t.step,h.run FROM search_visible v
               JOIN task_leases l USING(attempt) JOIN search_tasks t USING(task_id)
               LEFT JOIN history_streams h USING(attempt)
               WHERE l.experiment=%s AND v.search=%s AND v.attempt=%s""",
            (self.experiment, search, result),
        ).fetchone()
        if not row:
            raise Forbidden("result outside search")
        task, parent, step, run = row
        return Node(result, task, Fork(parent, step) if parent else None, run)

    def lookup(self, token: str, search: str, result: str) -> Node:
        with self.service.authorized(token, role="reader", experiment=self.experiment) as (db, _):
            return self._lookup(db, search, result)

    def _chain(self, db: Connection, search: str, result: str) -> tuple[Node, tuple[Stream, ...], set[int]]:
        """Walk only bound edges. Never follow a journal pointer into another strategy."""
        tip = node = self._lookup(db, search, result)
        chain = []
        checkpoints = set()
        while True:
            if not node.run:
                raise Withheld("missing history")
            stream = Stream(node.result, node.run)
            view = _view(db, self.experiment, stream)
            if view.issues:
                raise Withheld(", ".join(view.issues))
            origins = [e for e in view.events if e["type"] == FORK_ORIGIN]
            if node == tip:
                source = node.fork.step if node.fork else 0
                checkpoints = {e["step"] for e, snapshot in _records(view.events, source) if snapshot}
            chain.append(stream)
            if not node.fork:
                if origins:
                    raise Withheld("unexpected lineage")
                return tip, tuple(reversed(chain)), checkpoints
            parent = self._lookup(db, search, node.fork.result)
            if (
                len(origins) != 1
                or origins[0]["seq"] != 1
                or history_parent(origins[0]) != Stream(parent.result, parent.run)
                or origins[0]["source_step"] != node.fork.step
            ):
                raise Withheld("unexpected lineage")
            node = parent

    def _parent(self, db: Connection, search: str, fork: Fork) -> Node:
        node, _, steps = self._chain(db, search, fork.result)
        if type(fork.step) is not int or fork.step not in steps:
            raise ValueError("missing fork step")
        return node

    def parent(self, token: str, search: str, result: str, step: int) -> Fork:
        fork = Fork(result, step)
        with self.service.authorized(token, role="reader", experiment=self.experiment) as (db, _):
            self._parent(db, search, fork)
        return fork

    def compare(self, token: str, baseline: str, fork: Fork, allowance: Decimal) -> tuple[str, str]:
        """One statement snapshots accepted IDs. Their task edges are insert-only."""
        if not allowance.is_finite() or allowance <= 0:
            raise ValueError("expected positive incremental allowance")
        revision, left, right = (uuid4().hex for _ in range(3))
        with self.service.authorized(token, role="submitter", experiment=self.experiment) as (db, _):
            self._parent(db, baseline, fork)
            db.execute(
                """INSERT INTO search_prefix SELECT %s,attempt FROM search_visible WHERE search=%s""",
                (revision, baseline),
            )
            for child in (left, right):
                db.execute(
                    """INSERT INTO ledger_accounts(id,experiment,spending_limit,rates)
                    SELECT %s,experiment,%s,rates FROM ledger_accounts WHERE id=%s""",
                    (child, allowance, baseline),
                )
                db.execute(
                    """INSERT INTO searches SELECT %s,inputs,model,%s,%s,%s FROM searches WHERE id=%s""",
                    (child, revision, fork.result, fork.step, baseline),
                )
        return left, right

    def reopen(self, token: str, search: str) -> State:
        with self.service.authorized(token, role="reader", experiment=self.experiment) as (db, _):
            row = db.execute(
                """SELECT inputs,model,revision,fork,step FROM searches
                JOIN ledger_accounts USING(id) WHERE id=%s AND experiment=%s""",
                (search, self.experiment),
            ).fetchone()
            if not row:
                raise Forbidden("unknown search")
            inputs, model, revision, fork, step = row
            results = db.execute(
                "SELECT attempt FROM search_visible WHERE search=%s ORDER BY attempt", (search,)
            ).fetchall()
            _, _, available, frozen = Ledger(self.service._store, search)._totals(db)
            return State(
                tuple(inputs),
                model,
                revision,
                Fork(fork, step) if fork else None,
                tuple(r[0] for r in results),
                Decimal(0) if frozen else max(Decimal(0), available),
            )

    def bind(self, token: str, search: str, task: str, fork: Fork | None) -> None:
        """Bind an explicit submission once before dispatch. The client search label alone grants nothing."""
        with self.service.authorized(token, role="submitter", experiment=self.experiment) as (db, session):
            row = db.execute(
                """SELECT q.digest,q.request_body,s.inputs,s.fork,s.step
                FROM submitted_tasks q JOIN ledger_accounts a ON q.experiment=a.experiment
                JOIN searches s ON a.id=s.id WHERE q.task_id=%s AND q.subject=%s
                AND q.experiment=%s AND q.state='queued' AND s.id=%s FOR UPDATE OF q,s""",
                (task, session.principal.subject, self.experiment, search),
            ).fetchone()
            if not row or json.loads(row[1])["search"] != search:
                raise ValueError("wrong search or submission")
            if row[0] not in row[2]:
                raise ValueError("input outside frozen task set")
            if fork:
                node = self._parent(db, search, fork)
                if read_input(db, self.experiment, node.task).digest != row[0]:
                    raise ValueError("different parent input")
                if (
                    row[3]
                    and fork != Fork(row[3], row[4])
                    and not db.execute(
                        "SELECT 1 FROM search_tasks WHERE owner=%s LIMIT 1", (search,)
                    ).fetchone()
                ):
                    raise ValueError("different initial fork")
            elif row[3]:
                raise ValueError("comparison requires a fork")
            db.execute(
                "INSERT INTO search_tasks VALUES (%s,%s,%s,%s)",
                (task, search, fork.result if fork else None, fork.step if fork else None),
            )

    def recovery(self, search: str, admit: Admission, ceiling: Callable[[Lease], Units]) -> Recovery:
        """Keep the worker's local proof checks and charge the bound account across generations."""

        def allowed(db: Connection, session: Session, task: Task) -> bool:
            return (
                task.experiment == self.experiment
                and bool(
                    db.execute(
                        "SELECT 1 FROM search_tasks WHERE task_id=%s AND owner=%s", (task.task_id, search)
                    ).fetchone()
                )
                and admit(db, session, task)
            )

        def edge(db: Connection, session: Session, task: Task) -> str | None:
            row = db.execute(
                "SELECT parent,step FROM search_tasks WHERE task_id=%s AND owner=%s", (task.task_id, search)
            ).fetchone()
            return json.dumps(row) if row and row[0] else None

        return Recovery(self.service, allowed, Ledger(self.service._store, search), ceiling, parent=edge)

    def sample(self, token: str, search: str, result: str) -> Sample:
        """Check the uploaded chain against every selected edge before returning any record."""
        with self.service.authorized(token, role="reader", experiment=self.experiment) as (db, _):
            _, chain, _ = self._chain(db, search, result)
        sample = History(self.service, self.experiment).export(token, chain[-1])
        if sample.lineage != chain:
            raise Withheld("unexpected lineage")
        return sample

    def costs(self, token: str) -> Report:
        """Aggregate each originating account once, independently of prefix membership and winners."""
        with self.service.authorized(token, role="reader", experiment=self.experiment) as (db, _):
            rows = db.execute(
                """
                WITH calls AS (
                    SELECT attempt,sum(actual) AS spent,sum(pending) AS pending,count(bounds) AS n
                    FROM ledger_calls GROUP BY attempt
                )
                SELECT id,coalesce(sum(spent),0),coalesce(sum(pending),0)+coalesce(sum(hold),0),
                       coalesce(sum(n),0)::bigint,coalesce(sum(sum(spent)) OVER (),0)
                FROM searches JOIN ledger_accounts USING(id)
                LEFT JOIN ledger_attempts a ON a.account=id LEFT JOIN calls USING(attempt)
                WHERE experiment=%s GROUP BY id
            """,
                (self.experiment,),
            ).fetchall()
        accounts = {s: Cost(x, p, n) for s, x, p, n, _ in rows}
        return Report(accounts, rows[0][-1] if rows else Decimal(0))
