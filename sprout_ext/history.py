"""Attempt journals in the private Run Store. No filesystem lookups during export."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from psycopg import Connection

from sprout._run.events import (
    CHECKPOINT_CAPTURED,
    FORK_ORIGIN,
    GATEWAY_RAW,
    JOURNAL_SCHEMA_VERSION,
    RUN_FINISHED,
)
from sprout._run.export import _parse_json_number
from sprout._run.journal import encode_json
from sprout_ext.leases import Lease, Leases
from sprout_ext.service import Forbidden, Service
from sprout_ext.store import Store


class Conflict(ValueError):
    """An immutable record already exists with different content."""


class Withheld(ValueError):
    """The requested chain cannot be sampled."""


@dataclass(frozen=True)
class Stream:
    attempt: str
    run: str


@dataclass(frozen=True)
class Parent:
    """Trusted worker binding for the selected local trial and accepted result."""

    trial: Path
    result: Stream
    step: int


@dataclass(frozen=True)
class Chunk:
    seq: int
    body: bytes
    digest: str


@dataclass(frozen=True)
class Manifest:
    final: int
    raw: int
    digest: str


@dataclass(frozen=True)
class View:
    events: tuple[dict[str, Any], ...]
    ack: int
    gaps: tuple[tuple[int, int], ...]
    manifest: Manifest | None
    issues: tuple[str, ...]


@dataclass(frozen=True)
class RecordID:
    stream: Stream
    seq: int


@dataclass(frozen=True)
class Sample:
    records: tuple[dict[str, Any], ...]
    ids: tuple[RecordID, ...]
    lineage: tuple[Stream, ...]
    usage: dict[RecordID, dict[str, int]]


def initialize_history(store: Store) -> None:
    """Install after the submission and lease tables. Keep audit rows across lease replacement."""
    with store.transaction() as db:
        db.execute("SELECT pg_advisory_xact_lock(1397772884)")
        db.execute("""
            CREATE TABLE IF NOT EXISTS history_streams (
                attempt TEXT PRIMARY KEY, run TEXT NOT NULL, experiment TEXT NOT NULL,
                task TEXT NOT NULL REFERENCES submitted_tasks, generation BIGINT NOT NULL,
                subject TEXT NOT NULL, conflict BOOLEAN NOT NULL DEFAULT false,
                final BIGINT, raw_count BIGINT, stream_hash TEXT,
                UNIQUE (experiment,run), UNIQUE (attempt,run)
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS history_chunks (
                attempt TEXT NOT NULL, run TEXT NOT NULL, seq BIGINT NOT NULL CHECK (seq>0),
                body BYTEA NOT NULL, digest TEXT NOT NULL,
                PRIMARY KEY (attempt,run,seq),
                FOREIGN KEY (attempt,run) REFERENCES history_streams(attempt,run)
            )
        """)


def _hash(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def _positive(value: object) -> bool:
    return type(value) is int and 0 < value < 2**63


def _name(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and "/" not in value and "\\" not in value


def _invalid(token: str) -> None:
    raise ValueError("non-finite number")


def _decode(body: bytes, run: str, seq: int) -> dict[str, Any]:
    if not body.endswith(b"\n") or body.count(b"\n") != 1:
        raise ValueError("expected one complete line")
    event = json.loads(body.decode(), parse_float=_parse_json_number, parse_constant=_invalid)
    if (
        not isinstance(event, dict)
        or event.get("v") != JOURNAL_SCHEMA_VERSION
        or not _name(event.get("type"))
        or event.get("run_id") != run
        or not _positive(event.get("seq"))
        or event["seq"] != seq
    ):
        raise ValueError("invalid journal identity")
    return event


def _parent(event: dict[str, Any]) -> Stream:
    step = event.get("source_step")
    if (
        "source_trial" in event
        or not _name(event.get("source_result"))
        or not _name(event.get("source_run_id"))
        or not _positive(step)
        or event.get("branch_step", step) != step
    ):
        raise Withheld("invalid parent edge")
    return Stream(event["source_result"], event["source_run_id"])


def _accepted(db: Connection, experiment: str, stream: Stream) -> None:
    row = db.execute(
        """
        SELECT 1 FROM history_streams h JOIN task_leases l
        ON (h.attempt,h.task,h.experiment,h.generation)=(l.attempt,l.task_id,l.experiment,l.generation)
        JOIN submitted_tasks t ON t.task_id=l.task_id AND t.experiment=l.experiment
        WHERE h.experiment=%s AND h.attempt=%s AND h.run=%s
        AND t.state='finished' AND l.result_digest IS NOT NULL
        """,
        (experiment, stream.attempt, stream.run),
    ).fetchone()
    if not row:
        raise Withheld("missing edge or unaccepted result")


def _view(db: Connection, experiment: str, stream: Stream) -> View:
    row = db.execute(
        """
        SELECT final,raw_count,stream_hash,conflict FROM history_streams
        WHERE experiment=%s AND attempt=%s AND run=%s FOR SHARE
    """,
        (experiment, stream.attempt, stream.run),
    ).fetchone()
    if row is None:
        raise Forbidden
    final, count, digest, conflict = row
    manifest = Manifest(final, count, digest) if final is not None else None
    issues = ["conflict"] if conflict else []
    events = []
    gaps = []
    last = 0
    sha = hashlib.sha256()
    for seq, body, checksum in db.execute(
        """
        SELECT seq,body,digest FROM history_chunks WHERE attempt=%s AND run=%s ORDER BY seq
    """,
        (stream.attempt, stream.run),
    ):
        if seq > last + 1:
            gaps.append((last + 1, seq - 1))
        last = seq
        sha.update(body)
        try:
            if _hash(body) != checksum:
                raise ValueError
            events.append(_decode(body, stream.run, seq))
        except ValueError:
            gaps.append((seq, seq))
            issues.append("corrupt chunk")
    if manifest is None:
        issues.append("open tail")
    else:
        if last < final:
            gaps.append((last + 1, final))
        if (
            last != final
            or sha.hexdigest() != digest
            or sum(e["type"] == GATEWAY_RAW for e in events) != count
        ):
            issues.append("manifest mismatch")
    if gaps:
        issues.insert(0, "sequence gap")
    if (
        not events
        or events[-1]["type"] != RUN_FINISHED
        or not _name(events[-1].get("status"))
        or any(e["type"] == RUN_FINISHED for e in events[:-1])
    ):
        issues.append("terminal event")
    return View(tuple(events), gaps[0][0] - 1 if gaps else last, tuple(gaps), manifest, tuple(issues))


UsageReader = Callable[[Connection, RecordID], Mapping[str, int] | None]


class History:
    """Trusted server adapter. Only a lease holder can bind an attempt to a journal."""

    def __init__(self, service: Service, experiment: str, *, usage: UsageReader | None = None):
        self.service = service
        self.experiment = experiment
        self.usage = usage

    def register(self, leases: Leases, token: str, lease: Lease, run: str) -> Stream:
        if lease.experiment != self.experiment or not _name(run):
            raise Forbidden
        with leases.writing(token, lease) as db:
            db.execute(
                """
                INSERT INTO history_streams(attempt,run,experiment,task,generation,subject)
                SELECT attempt,%s,experiment,task_id,generation,subject FROM task_leases
                WHERE attempt=%s ON CONFLICT DO NOTHING
            """,
                (run, lease.attempt),
            )
            if not db.execute(
                "SELECT 1 FROM history_streams WHERE attempt=%s AND run=%s", (lease.attempt, run)
            ).fetchone():
                raise Conflict("attempt or run already bound")
        return Stream(lease.attempt, run)

    def _owned(self, db: Connection, subject: str, stream: Stream) -> tuple[Any, ...]:
        row = db.execute(
            """
            SELECT final,raw_count,stream_hash,conflict FROM history_streams
            WHERE experiment=%s AND attempt=%s AND run=%s AND subject=%s FOR UPDATE
        """,
            (self.experiment, stream.attempt, stream.run, subject),
        ).fetchone()
        if row is None:
            raise Forbidden
        return row

    def confirmed(self, token: str, stream: Stream) -> list[str]:
        """Check bytes in PostgreSQL and return hashes only up to the first gap or mismatch."""
        with self.service.authorized(token, role="worker", experiment=self.experiment) as (db, session):
            if self._owned(db, session.principal.subject, stream)[3]:
                raise Conflict("stream quarantined")
            hashes: list[str] = []
            for seq, digest, actual in db.execute(
                """
                SELECT seq,digest,encode(sha256(body),'hex') FROM history_chunks
                WHERE attempt=%s AND run=%s ORDER BY seq
                """,
                (stream.attempt, stream.run),
            ):
                if seq != len(hashes) + 1 or actual != digest:
                    break
                hashes.append(digest)
            return hashes

    def verified(self, token: str, stream: Stream) -> bool:
        with self.service.authorized(token, role="worker", experiment=self.experiment) as (db, session):
            self._owned(db, session.principal.subject, stream)
            return not _view(db, self.experiment, stream).issues

    def put(self, token: str, stream: Stream, item: Chunk | Manifest) -> None:
        """Append evidence to the original attempt, without granting any lease or result authority."""
        key = (stream.attempt, stream.run)
        with self.service.authorized(token, role="worker", experiment=self.experiment) as (db, session):
            final, count, digest, conflict = self._owned(db, session.principal.subject, stream)
            if conflict:
                raise Conflict("stream quarantined")
            if isinstance(item, Chunk):
                if not _positive(item.seq) or item.digest != _hash(item.body):
                    raise ValueError("chunk integrity")
                row = db.execute(
                    """
                    SELECT body,digest FROM history_chunks
                    WHERE attempt=%s AND run=%s AND seq=%s FOR UPDATE
                    """,
                    (*key, item.seq),
                ).fetchone()
                if row and row[1] == item.digest:
                    if row[0] == item.body:
                        return
                    # Only restore damaged bytes to the original commitment. Never replace a valid body.
                    if _hash(row[0]) != row[1]:
                        db.execute(
                            "UPDATE history_chunks SET body=%s WHERE attempt=%s AND run=%s AND seq=%s",
                            (item.body, *key, item.seq),
                        )
                        return
                if not row and (final is None or item.seq <= final):
                    event = _decode(item.body, stream.run, item.seq)
                    if event["type"] == FORK_ORIGIN:
                        _accepted(db, self.experiment, _parent(event))
                    db.execute(
                        "INSERT INTO history_chunks VALUES (%s,%s,%s,%s,%s)",
                        (*key, item.seq, item.body, item.digest),
                    )
                    return
            else:
                if (
                    not _positive(item.final)
                    or type(item.raw) is not int
                    or not 0 <= item.raw <= item.final
                    or not re.fullmatch("[a-f0-9]{64}", item.digest)
                ):
                    raise ValueError("invalid manifest")
                if final is None:
                    db.execute(
                        "UPDATE history_streams SET final=%s,raw_count=%s,stream_hash=%s WHERE attempt=%s",
                        (item.final, item.raw, item.digest, stream.attempt),
                    )
                    return
                if item == Manifest(final, count, digest):
                    return
            db.execute("UPDATE history_streams SET conflict=true WHERE attempt=%s", (stream.attempt,))
        raise Conflict("conflicting history")

    def read(self, token: str, stream: Stream) -> View:
        with self.service.authorized(token, role="reader", experiment=self.experiment) as (db, _):
            return _view(db, self.experiment, stream)

    def export(self, token: str, stream: Stream, *, requested: tuple[str, ...] = ()) -> Sample:
        with self.service.authorized(token, role="reader", experiment=self.experiment) as (db, _):
            chain = []
            seen = set()
            cursor = stream
            limit = None
            while True:
                if cursor in seen:
                    raise Withheld("cycle")
                seen.add(cursor)
                _accepted(db, self.experiment, cursor)
                view = _view(db, self.experiment, cursor)
                if view.issues:
                    raise Withheld(", ".join(view.issues))
                forks = [e for e in view.events if e["type"] == FORK_ORIGIN]
                if forks and (len(forks) > 1 or forks[0]["seq"] != 1):
                    raise Withheld("invalid parent edge")
                fork = forks[0] if forks else None
                chain.append((cursor, view.events, fork, limit))
                if not fork:
                    break
                cursor = _parent(fork)
                step = fork["source_step"]
                limit = step if limit is None else min(limit, step)
            records = []
            ids = []
            usage = {}
            previous = 0
            for current, events, origin, bound in reversed(chain):
                source = origin["source_step"] if origin else 0
                if source > previous:
                    raise Withheld("missing parent step")
                rows = _records(events, source)
                previous = rows[-1][0]["step"]
                for event, snapshot in rows:
                    step = event["step"]
                    if bound is not None and step > bound:
                        continue
                    key = RecordID(current, event["seq"])
                    if requested:
                        report = self.usage(db, key) if self.usage else None
                        if report is None or any(
                            type(report.get(k)) is not int or report[k] < 0 for k in requested
                        ):
                            raise Withheld("incomplete usage")
                        usage[key] = {k: report[k] for k in requested}
                    ids.append(key)
                    records.append(
                        dict(
                            step=step,
                            trial=current.attempt,
                            run_id=current.run,
                            parent=origin["source_result"] if origin else None,
                            parent_run_id=origin["source_run_id"] if origin else None,
                            source_step=source or None,
                            from_parent=current != stream,
                            snapshot_id=snapshot,
                            status=event["status"],
                            http_status=event["http_status"],
                            request=event["request"],
                            response=event["response"],
                        )
                    )
            return Sample(tuple(records), tuple(ids), tuple(x[0] for x in reversed(chain)), usage)


def _records(events: tuple[dict[str, Any], ...], source: int) -> list[tuple[dict[str, Any], str | None]]:
    snapshots = {}
    records = []
    previous = source
    for event in events:
        kind = event["type"]
        if kind not in (GATEWAY_RAW, CHECKPOINT_CAPTURED):
            continue
        step = event.get("step")
        if type(step) is not int or not _positive(step):
            raise Withheld("invalid step")
        if kind == CHECKPOINT_CAPTURED:
            if (
                type(event.get("captured")) is not bool
                or event["captured"]
                and not _name(event.get("snapshot_id"))
            ):
                raise Withheld("invalid snapshot")
            snapshots[step] = event["snapshot_id"] if event["captured"] else None
            continue
        if step <= source or step not in (previous, previous + 1):
            raise Withheld("step gap or reversal")
        if (
            not _name(event.get("status"))
            or not _positive(event.get("http_status"))
            or not 100 <= event["http_status"] <= 599
            or not isinstance(event.get("request"), dict)
            or "response" not in event
        ):
            raise Withheld("invalid raw record")
        previous = step
        records.append(event)
    if not records:
        raise Withheld("no raw records")
    return [(e, snapshots.get(e["step"])) for e in records]


class Uploader:
    """Pin the append-only journal on the same filesystem until its manifest is acknowledged."""

    def __init__(self, api: History, stream: Stream, path: Path, pending: Path, parent: Parent | None = None):
        self.api = api
        self.stream = stream
        self.path = path
        self.parent = parent
        self.offset = self.sent = 0
        self.pin = pending / _hash(encode_json([stream.attempt, stream.run]).encode())

    def _normalize(self, event: dict[str, Any], body: bytes) -> bytes:
        parent = self.parent
        if event["type"] == FORK_ORIGIN:
            if (
                not parent
                or event["seq"] != 1
                or event.get("source_trial") != str(parent.trial.resolve())
                or event.get("source_run_id") != parent.result.run
                or event.get("source_step") != parent.step
            ):
                raise Withheld("unverified fork")
            del event["source_trial"]
            event["source_result"] = parent.result.attempt
            return (encode_json(event) + "\n").encode()
        if event["seq"] == 1 and parent:
            raise Withheld("missing fork")
        return body

    def sync(self, token: str, *, closed: bool = False) -> int:
        self.pin.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not self.pin.exists():
            self.pin.hardlink_to(self.path)
        if self.path.exists() and not self.path.samefile(self.pin):
            raise Conflict("journal replaced")
        hashes = self.api.confirmed(token, self.stream)
        # Rebuild the stream digest from the pinned file on close, including prior acknowledgments.
        if closed or len(hashes) < self.sent:
            self.offset = self.sent = 0
        sha = hashlib.sha256()
        count = 0
        with self.pin.open("rb") as source:
            source.seek(self.offset)
            for line in source:
                if not line.endswith(b"\n"):
                    if closed:
                        raise ValueError("truncated journal")
                    break
                seq = self.sent + 1
                event = _decode(line, self.stream.run, seq)
                body = self._normalize(event, line)
                if closed:
                    sha.update(body)
                    count += event["type"] == GATEWAY_RAW
                checksum = _hash(body)
                if seq > len(hashes) or hashes[seq - 1] != checksum:
                    self.api.put(token, self.stream, Chunk(seq, body, checksum))
                self.sent = seq
                self.offset = source.tell()
        if closed:
            if self.sent < len(hashes):
                raise Conflict("journal shortened")
            self.api.put(token, self.stream, Manifest(self.sent, count, sha.hexdigest()))
            if self.api.verified(token, self.stream):
                self.pin.unlink(missing_ok=True)
                return self.sent
        # The local cursor can be ahead of the intact prefix if bytes changed during this sync.
        return len(self.api.confirmed(token, self.stream))
