"""Durable root submissions. Only the Run Store process handles SQLite connections."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from sprout_ext.inputs import Bundle, stage_task
from sprout_ext.service import Service
from sprout_ext.store import Store


@dataclass(frozen=True)
class Task:
    experiment: str
    task_id: str
    digest: str
    state: str


class SubmissionConflict(Exception):
    """The same caller already used this key for another input in this experiment."""


def initialize_submissions(store: Store) -> None:
    """Install once at Run Store startup, alongside Service."""
    with store.transaction() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS input_bundles (
                digest TEXT PRIMARY KEY NOT NULL, payload BLOB NOT NULL
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS submitted_tasks (
                task_id TEXT PRIMARY KEY NOT NULL, experiment TEXT NOT NULL,
                subject TEXT NOT NULL, submission_key TEXT NOT NULL,
                digest TEXT NOT NULL REFERENCES input_bundles(digest),
                state TEXT NOT NULL DEFAULT 'queued',
                UNIQUE (experiment, subject, submission_key)
            )
        """)


def submit(service: Service, token: str, experiment: str, key: str, bundle: Bundle) -> Task:
    """Verify outside the write transaction, then authorize again when committing the input and task."""
    if not key.strip():
        raise ValueError("missing submission key")
    digest = bundle.digest
    with service.authorized(token, role="submitter", experiment=experiment):
        pass
    with TemporaryDirectory() as tmp:
        stage_task(bundle.payload, digest, Path(tmp) / "verified")
    with service.authorized(token, role="submitter", experiment=experiment) as (db, session):
        identity = experiment, session.principal.subject, key
        row = db.execute(
            """SELECT task_id, digest, state FROM submitted_tasks
               WHERE experiment=? AND subject=? AND submission_key=?""",
            identity,
        ).fetchone()
        if row:
            if row[1] != digest:
                raise SubmissionConflict
            return Task(experiment, *row)
        db.execute(
            "INSERT INTO input_bundles VALUES (?, ?) ON CONFLICT(digest) DO NOTHING",
            (digest, bundle.payload),
        )
        task_id = uuid4().hex
        db.execute(
            """INSERT INTO submitted_tasks (task_id, experiment, subject, submission_key, digest)
               VALUES (?, ?, ?, ?, ?)""",
            (task_id, *identity, digest),
        )
        return Task(experiment, task_id, digest, "queued")


def reopen(service: Service, token: str, experiment: str) -> list[Task]:
    """Return the experiment's tasks in submission order, with their current states."""
    with service.authorized(token, role="reader", experiment=experiment) as (db, _):
        rows = db.execute(
            """SELECT task_id, digest, state FROM submitted_tasks
               WHERE experiment=? ORDER BY rowid""",
            (experiment,),
        )
        return [Task(experiment, *row) for row in rows]


def read_input(db: sqlite3.Connection, experiment: str, task_id: str) -> Bundle:
    """Server only. Call inside an authorized transaction after checking the caller's task access."""
    row = db.execute(
        """SELECT digest, payload FROM submitted_tasks JOIN input_bundles USING (digest)
           WHERE experiment=? AND task_id=?""",
        (experiment, task_id),
    ).fetchone()
    if row is None:
        raise KeyError("unknown task")
    bundle = Bundle(row[1])
    if bundle.digest != row[0]:
        raise ValueError("stored bundle digest mismatch")
    return bundle
