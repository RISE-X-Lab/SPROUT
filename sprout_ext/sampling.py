"""Internal delivery for authorized requests. No scheduling or consumer decisions."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, astuple, dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any
from uuid import uuid4

from psycopg import Connection
from psycopg.types.json import Jsonb

from sprout._run.events import GATEWAY_RAW
from sprout._run.journal import encode_json
from sprout.api.types import TrialRun
from sprout_ext.history import Conflict, History, RecordID, Sample, Stream, Withheld, _view
from sprout_ext.policy import Policy, Row, evidence, install
from sprout_ext.service import Forbidden, Service
from sprout_ext.store import Store
from sprout_ext.trainer import validate
from sprout_ext.worker import Result


@dataclass(frozen=True)
class Request:
    experiment: str
    search: str
    consumer: str
    request: str


def initialize_sampling(store: Store) -> None:
    """Install after history, worker results and funding."""
    with store.transaction() as db:
        db.execute("SELECT pg_advisory_xact_lock(1397772884)")
        db.execute("""
            CREATE TABLE IF NOT EXISTS sample_requests (
                experiment TEXT, search TEXT, consumer TEXT, request TEXT,
                task TEXT REFERENCES submitted_tasks, position BIGINT GENERATED ALWAYS AS IDENTITY UNIQUE,
                delivery TEXT UNIQUE, result TEXT REFERENCES task_leases(attempt), run TEXT,
                payload TEXT, digest TEXT, acknowledged BOOLEAN NOT NULL DEFAULT FALSE,
                PRIMARY KEY(experiment,search,consumer,request,task),
                UNIQUE(experiment,search,consumer,request,result)
            );
            CREATE TABLE IF NOT EXISTS sample_calls (
                attempt TEXT, run TEXT NOT NULL, seq BIGINT, call_id TEXT NOT NULL,
                PRIMARY KEY(attempt,seq), UNIQUE(attempt,call_id),
                FOREIGN KEY(attempt,run) REFERENCES history_streams(attempt,run),
                FOREIGN KEY(attempt,call_id) REFERENCES ledger_calls
            )
        """)
        install(db)


def request_result(db: Connection, scope: Request, task: str, *, policy: Policy | None = None) -> None:
    """Register in the caller's scoped submission transaction, before a winner is known."""
    inserted = db.execute(
        """INSERT INTO sample_requests(experiment,search,consumer,request,task,policy)
           SELECT experiment,%s,%s,%s,task_id,%s FROM submitted_tasks
           WHERE task_id=%s AND experiment=%s ON CONFLICT DO NOTHING""",
        (
            scope.search,
            scope.consumer,
            scope.request,
            Jsonb(asdict(policy)) if policy else None,
            task,
            scope.experiment,
        ),
    )

    if not inserted.rowcount:
        row = db.execute(
            """SELECT policy FROM sample_requests WHERE
                        (experiment,search,consumer,request,task)=(%s,%s,%s,%s,%s)""",
            (*astuple(scope), task),
        ).fetchone()
        if not row or (Policy(**row[0]) if row[0] is not None else None) != policy:
            raise Conflict("request identity or policy changed")


def bind_call(db: Connection, record: RecordID, call: str) -> None:
    """Persist a trusted, explicit correlation. Never infer calls from step or arrival order."""
    key = (record.stream.attempt, record.stream.run, record.seq, call)
    db.execute("INSERT INTO sample_calls VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING", key)
    if not db.execute(
        "SELECT 1 FROM sample_calls WHERE attempt=%s AND run=%s AND seq=%s AND call_id=%s", key
    ).fetchone():
        raise Conflict("call binding changed")


def _evidence(db: Connection, experiment: str, sample: Sample) -> tuple[list[Any], list[Any]]:
    """Pin each verified stream and its receipts until the envelope commits."""
    calls = {}
    edges = []
    scores: dict[tuple[str, str], Row] = {}
    for index, stream in enumerate(sample.lineage):
        view = _view(db, experiment, stream)
        if view.issues:
            raise Withheld("history changed")
        if index:
            edges.append(
                dict(
                    parent=asdict(sample.lineage[index - 1]),
                    child=asdict(stream),
                    step=view.events[0]["source_step"],
                )
            )
        remaining = {e["seq"] for e in view.events if e["type"] == GATEWAY_RAW}
        rows = db.execute(
            """SELECT b.seq,c.call_id,a.account,c.actual,c.pending,c.conflict,c.receipt,p.chat
               FROM ledger_attempts a JOIN ledger_calls c USING(attempt)
               LEFT JOIN sample_calls b USING(attempt,call_id)
               LEFT JOIN policy_calls p ON p.attempt=c.attempt AND p.scoring=c.call_id
               WHERE a.attempt=%s AND a.hold IS NULL FOR SHARE OF a,c""",
            (stream.attempt,),
        )
        for seq, call, account, actual, pending, conflict, receipt, chat in rows:
            if chat:
                if conflict:
                    raise Withheld("conflicting prefill receipt")
                scores[stream.attempt, chat] = dict(
                    units=receipt["units"] if receipt else None,
                    cost=str(actual) if actual is not None else None,
                    pending=str(pending),
                    provider_request=receipt["request_id"] if receipt else None,
                )
                continue
            if conflict or pending or actual is None or not receipt:
                raise Withheld("unsettled call")
            source = receipt["source"]
            if source == "unsent" and seq is None:
                continue
            units = {} if source == "inserted" else receipt["units"]
            if seq not in remaining or units is None:
                raise Withheld("missing usage or call identity")
            remaining.remove(seq)
            calls[RecordID(stream, seq)] = dict(
                **asdict(stream),
                seq=seq,
                call=call,
                account=account,
                cost=str(actual),
                units=units,
                source=source,
                provider_request=receipt["request_id"],
            )
        if remaining:
            raise Withheld("unmatched history")
    for item in calls.values():
        if score := scores.get((item["attempt"], item["call"])):
            item["prefill"] = score
    return edges, [calls[key] for key in sample.ids]


def _outcome(task: str, attempt: str, digest: str, data: bytes) -> dict[str, Any]:
    if "sha256:" + sha256(data).hexdigest() != digest:
        raise Withheld("damaged result")
    result = Result(**json.loads(data))
    if (result.task_id, result.attempt) != (task, attempt):
        raise Withheld("result identity")
    # Use core's scalar projection without opening any trial directory.
    scalar = TrialRun(result.trial_name, Path(), task, result.rewards).reward
    return dict(rewards=result.rewards, reward=scalar, present=scalar is not None, error=result.error)


class Sampling:
    """One scoped inbox. The accepted lease joins a durable request even after restart."""

    def __init__(self, service: Service, scope: Request, *, scoped: bool = False):
        self.service = service
        self.scope = scope
        self.scoped = scoped
        self.history = History(service, scope.experiment)

    @contextmanager
    def _reader(self, token: str) -> Iterator[Connection]:
        with self.service.authorized(token, role="reader", experiment=self.scope.experiment) as (db, session):
            if session.principal.subject != self.scope.consumer:
                raise Forbidden
            yield db

    def publish(self, token: str) -> int:
        """Revisit open requests. Close each in the same update that freezes its delivery."""
        with self._reader(token) as db:
            pending = db.execute(
                """SELECT q.position,q.task,l.attempt,h.run,l.result_digest,r.payload,q.policy
                   FROM sample_requests q JOIN task_leases l ON l.task_id=q.task AND l.experiment=q.experiment
                   JOIN history_streams h ON h.attempt=l.attempt
                   JOIN scripted_results r ON r.attempt=l.attempt AND r.digest=l.result_digest
                   WHERE (q.experiment,q.search,q.consumer,q.request)=(%s,%s,%s,%s)
                   AND q.delivery IS NULL ORDER BY q.position""",
                astuple(self.scope),
            ).fetchall()
        published = 0
        for position, task, attempt, run, digest, data, policy in pending:
            try:
                outcome = _outcome(task, attempt, digest, data)
                if self.scoped:
                    from sprout_ext.search import Searches

                    sample = Searches(self.service, self.scope.experiment).sample(
                        token, self.scope.search, attempt
                    )
                else:
                    sample = self.history.export(token, Stream(attempt, run))
                with self._reader(token) as db:
                    edges, calls = _evidence(db, self.scope.experiment, sample)
                    payload: Row = dict(trajectory=sample.records, edges=edges, calls=calls, outcome=outcome)
                    revisions = []
                    if policy is not None:
                        facts = evidence(
                            db,
                            self.scope.experiment,
                            sample.records,
                            calls,
                            Policy(**policy),
                            self.scope.search,
                        )
                        payload["policy"] = facts
                        revisions = [span["revision"] for span in facts["insertions"] if span.get("revision")]
                    body = encode_json(payload)
                    published += db.execute(
                        """UPDATE sample_requests SET delivery=%s,result=%s,run=%s,payload=%s,digest=%s,
                           issue=NULL,revisions=%s
                           WHERE position=%s AND delivery IS NULL""",
                        (
                            uuid4().hex,
                            attempt,
                            run,
                            body,
                            sha256(body.encode()).hexdigest(),
                            revisions or None,
                            position,
                        ),
                    ).rowcount
            except Withheld as exc:
                with self._reader(token) as db:
                    db.execute(
                        "UPDATE sample_requests SET issue=%s WHERE position=%s AND delivery IS NULL",
                        (str(exc), position),
                    )
        return published

    def poll(
        self, token: str, *, cursor: int = 0, limit: int = 100, result_id: str | None = None
    ) -> list[dict[str, Any]]:
        """Prefer newer positions, then wrap to all outstanding IDs, including late publications."""
        with self._reader(token) as db:
            rows = db.execute(
                """SELECT position,delivery,result,run,payload,digest,revisions FROM sample_requests
                   WHERE (experiment,search,consumer,request)=(%s,%s,%s,%s)
                   AND delivery IS NOT NULL AND NOT acknowledged AND result=coalesce(%s,result)
                   ORDER BY position<=%s,position LIMIT %s""",
                (*astuple(self.scope), result_id, cursor, limit),
            )
            items = []
            for position, key, result, run, body, digest, revisions in rows:
                if sha256(body.encode()).hexdigest() != digest:
                    raise Withheld("damaged delivery")
                items.append(
                    dict(
                        **asdict(self.scope),
                        cursor=position,
                        delivery=key,
                        result=result,
                        run=run,
                        payload=body,
                        digest=digest,
                        score_revision=revisions,
                    )
                )
            return items

    def ack(self, token: str, delivery: str) -> bool:
        with self._reader(token) as db:
            row = db.execute(
                """SELECT acknowledged FROM sample_requests
                   WHERE (experiment,search,consumer,request)=(%s,%s,%s,%s)
                   AND delivery=%s AND policy IS NULL FOR UPDATE""",
                (*astuple(self.scope), delivery),
            ).fetchone()
            if row and not row[0]:
                db.execute("UPDATE sample_requests SET acknowledged=TRUE WHERE delivery=%s", (delivery,))
            return row is not None

    def issues(self, token: str) -> dict[str, str]:
        with self._reader(token) as db:
            return dict(
                db.execute(
                    """SELECT task,issue FROM sample_requests
                WHERE (experiment,search,consumer,request)=(%s,%s,%s,%s) AND issue IS NOT NULL""",
                    astuple(self.scope),
                ).fetchall()
            )

    def receipt(self, token: str, delivery: str, decision: Row) -> Row:
        validate(decision)
        with self._reader(token) as db:
            row = db.execute(
                """SELECT decision FROM sample_requests
                WHERE (experiment,search,consumer,request)=(%s,%s,%s,%s)
                AND delivery=%s AND policy IS NOT NULL FOR UPDATE""",
                (*astuple(self.scope), delivery),
            ).fetchone()
            if not row:
                raise Forbidden
            if row[0] is None:
                db.execute(
                    """UPDATE sample_requests SET acknowledged=TRUE,decision=%s WHERE delivery=%s""",
                    (Jsonb(decision), delivery),
                )
            elif row[0] != decision:
                raise Conflict("terminal receipt differs")
            return dict(delivery=delivery, decision=row[0] or decision)
