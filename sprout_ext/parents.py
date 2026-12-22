"""Retained parent inputs for one enrolled worker. Only the local Run Store adapter handles SQL."""

from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import ExitStack, asynccontextmanager, contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from psycopg import Connection
from psycopg.types.json import Jsonb

import sprout
from sprout_ext.client import read_input
from sprout_ext.inputs import Bundle
from sprout_ext.service import Forbidden, Principal, Service, Session, Unauthorized
from sprout_ext.store import Store
from sprout_ext.worker import NotReady, Result, _digest, _verify
from sprout_sandbox.btrfs_store import config_path
from sprout_sandbox.podman_images import read_config


class Rejected(Exception):
    """Report failed checks without disclosing local paths or input bytes."""


@dataclass(frozen=True)
class Parent:
    task: str
    bundle: str
    source: str
    execution: str
    attempt: str
    result: str
    installation: str
    store_id: str
    filesystem: str
    trial: str
    config: str
    journal: str
    run: str
    step: int
    snapshot: str
    subvolume: str
    sidecar: str


@dataclass(frozen=True)
class Status:
    state: str
    version: int


@dataclass(frozen=True)
class Target:
    trial: Path
    step: int
    store: Path


def _read(*args: str) -> str:
    return subprocess.check_output(args, text=True, timeout=10, stderr=subprocess.DEVNULL).strip()


def _filesystem(path: Path) -> str:
    return str(UUID(_read("findmnt", "-n", "-o", "UUID", "--target", str(path))))


def _subvolume(path: Path) -> tuple[str, bool]:
    info = _read("btrfs", "subvolume", "show", str(path))
    match = re.search(r"^\s*UUID:\s*([\da-fA-F-]+)\s*$", info, re.M)
    if not match:
        raise ValueError("missing snapshot uuid")
    return str(UUID(match[1])), _read("btrfs", "property", "get", "-ts", str(path), "ro") == "ro=true"


@dataclass(frozen=True)
class Local:
    """Operator-owned paths and probes. Cooperating deletion must take the exclusive pin."""

    root: Path
    store: Path
    filesystem: Callable[[Path], str] = _filesystem
    subvolume: Callable[[Path], tuple[str, bool]] = _subvolume

    @contextmanager
    def pin(self, *, exclusive: bool = False) -> Iterator[None]:
        if not _safe(self.store) or not self.store.is_dir():
            raise Rejected("store path")
        fd = os.open(self.store, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
            fcntl.flock(fd, mode | fcntl.LOCK_NB)
            yield
        finally:
            os.close(fd)


def install(store: Store) -> None:
    """Install after the root worker tables. A dependency is never a pollable root."""
    with store.transaction() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS parent_inputs (
                id TEXT PRIMARY KEY, experiment TEXT NOT NULL,
                attempt TEXT NOT NULL REFERENCES scripted_results(attempt),
                step INTEGER NOT NULL CHECK(step>0), proof JSONB NOT NULL,
                UNIQUE(attempt,step)
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS parent_branches (
                id TEXT PRIMARY KEY, parent_id TEXT NOT NULL REFERENCES parent_inputs,
                version BIGINT NOT NULL DEFAULT 1, proof_epoch BIGINT,
                needs_choice BOOLEAN NOT NULL DEFAULT FALSE
            )
        """)


def _safe(path: Path) -> bool:
    try:
        return path.is_absolute() and path.resolve() == path
    except (RuntimeError, OSError):
        return False


def _file(path: Path, label: str, issues: list[str]) -> bytes:
    try:
        if _safe(path) and path.is_file() and path.stat().st_nlink == 1:
            return path.read_bytes()
    except OSError:
        pass
    issues.append(label)
    return b""


def _object(data: bytes) -> dict[str, Any]:
    value = json.loads(data)
    if not isinstance(value, dict):
        raise ValueError("expected object")
    return value


async def _inspect(
    local: Local,
    bundle: Bundle,
    trial: Path,
    step: int,
    expected: Parent | None,
    store_id: str,
    filesystem: str,
) -> dict[str, Any]:
    issues: list[str] = []
    if not _safe(trial) or not trial.is_dir():
        raise Rejected("trial path")
    marker = _file(local.store / ".sprout-store-id", "marker", issues)
    if marker.strip() != store_id.encode():
        issues.append("marker")
    try:
        if local.filesystem(local.store) != filesystem:
            issues.append("filesystem")
    except (OSError, ValueError, subprocess.SubprocessError):
        issues.append("filesystem")
    config = _file(trial / "config.json", "config", issues)
    journal = _file(trial / "agent" / "trajectory.jsonl", "journal", issues)
    task = local.root / "inputs" / bundle.digest.removeprefix("sha256:")
    try:
        raw = _object(config)
        source = raw["task"]
        if (
            not isinstance(source, dict)
            or source.get("path") != str(task)
            or source.get("git_url") is not None
            or source.get("name") is not None
            or not _safe(task)
        ):
            issues.append("task path")
        if raw.get("trial_name") != trial.name:
            issues.append("trial name")
    except (KeyError, ValueError):
        issues.append("config")
    if not _safe(task):
        issues.append("task path")
    else:
        try:
            _verify(task, bundle.manifest["execution"])
        except (NotReady, OSError, ValueError):
            issues.append("task content")

    snapshot = expected.snapshot if expected else ""
    run = ""
    try:
        records = [_object(line) for line in journal.splitlines() if line.strip()]
        if not journal.endswith(b"\n"):
            issues.append("journal")
        starts = [r.get("run_id") for r in records if r.get("type") == "run.started"]
        if len(starts) != 1 or not isinstance(starts[0], str) or not starts[0].strip():
            issues.append("run")
        else:
            run = starts[0]
        stores = [r.get("store") for r in records if r.get("type") == "sandbox.created"]
        if stores != [str(local.store)]:
            issues.append("journal store")
        if any(r.get("type") == "snapshots.swept" for r in records):
            issues.append("swept")
        checkpoints = [r for r in records if r.get("type") == "checkpoint.captured"]
        matches = [r for r in checkpoints if type(r.get("step")) is int and r["step"] == step]
        if len(matches) != 1:
            issues.append("step")
        else:
            entry = matches[0]
            if entry.get("run_id") != run:
                issues.append("checkpoint run")
            if entry.get("captured") is not True:
                issues.append("uncaptured step")
            if expected and entry.get("snapshot_id") != expected.snapshot:
                issues.append("snapshot id")
            if not expected:
                snapshot = entry.get("snapshot_id", "")
        # Validate every path before core enumerates the entire journal.
        if any(
            not isinstance(sid, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", sid)
            or not _safe(local.store / "snapshots" / sid)
            or not _safe(config_path(local.store / "snapshots" / sid))
            for r in checkpoints
            if (sid := r.get("snapshot_id"))
        ):
            issues.append("snapshot id")
        elif journal:
            listing = await sprout.list_snapshots(trial, store=local.store)
            if listing.swept:
                issues.append("swept")
            if not any(
                item.step == step and item.snapshot_id == snapshot and item.resumable
                for item in listing.snapshots
            ):
                issues.append("unavailable checkpoint")
    except (OSError, ValueError, TypeError, sprout.SproutError):
        issues.append("journal")
    if not isinstance(snapshot, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", snapshot):
        raise Rejected(", ".join(dict.fromkeys([*issues, "snapshot id"])))
    path = local.store / "snapshots" / snapshot
    sidecar = _file(config_path(path), "sidecar", issues)
    uuid = ""
    if not _safe(path) or not path.is_dir():
        issues.append("missing snapshot")
    else:
        try:
            if local.filesystem(path) != filesystem:
                issues.append("filesystem")
            uuid, readonly = local.subvolume(path)
            uuid = str(UUID(uuid))
            if readonly is not True:
                issues.append("read-only")
        except (ValueError, OSError, subprocess.SubprocessError):
            issues.append("snapshot uuid")
        try:
            if not isinstance(_object(sidecar).get("config"), dict):
                raise ValueError
            read_config(path)
        except (ValueError, OSError):
            issues.append("sidecar")
    observed = dict(
        config=_digest(config),
        journal=_digest(journal),
        run=run,
        snapshot=snapshot,
        subvolume=uuid,
        sidecar=_digest(sidecar),
    )
    if expected:
        for field, value in observed.items():
            if value != getattr(expected, field):
                issues.append("snapshot uuid" if field == "subvolume" else field)
    if issues:
        raise Rejected(", ".join(dict.fromkeys(issues)))
    return observed


@dataclass(frozen=True)
class Parents:
    """Trusted adapter configured with an enrolled installation, never a display label."""

    service: Service
    worker: Principal
    store_id: str
    filesystem: str

    def __post_init__(self) -> None:
        if self.worker.role != "worker":
            raise Forbidden
        UUID(self.store_id)
        UUID(self.filesystem)

    @contextmanager
    def _worker(self, token: str) -> Iterator[tuple[Connection, Session]]:
        with self.service.authorized(token, role="worker", experiment=self.worker.experiment) as (
            db,
            session,
        ):
            if session.principal != self.worker:
                raise Forbidden
            yield db, session

    async def record(self, token: str, task: str, step: int, local: Local) -> str:
        """Anchor one captured step to a sealed root while its original session is current."""
        if type(step) is not int or step <= 0:
            raise Rejected("step")
        experiment = self.worker.experiment
        with self._worker(token) as (db, session):
            row = db.execute(
                """
                SELECT l.attempt,l.result_digest,r.payload FROM submitted_tasks t
                JOIN task_leases l USING(task_id)
                JOIN scripted_results r ON r.attempt=l.attempt AND r.digest=l.result_digest
                WHERE t.experiment=%s AND t.task_id=%s AND t.state='finished'
                    AND l.subject=%s AND l.epoch=%s
            """,
                (experiment, task, self.worker.subject, session.epoch),
            ).fetchone()
            if not row or _digest(row[2]) != row[1]:
                raise Rejected("sealed result")
            result = Result(**json.loads(row[2]))
            if (
                result.task_id != task
                or result.attempt != row[0]
                or result.error is not None
                or result.trial_name != "root-" + row[0]
            ):
                raise Rejected("sealed result identity")
            bundle = read_input(db, experiment, task)
        trial = Path("trials") / result.trial_name
        with local.pin():
            observed = await _inspect(
                local, bundle, local.root / trial, step, None, self.store_id, self.filesystem
            )
            parent = Parent(
                task,
                bundle.digest,
                bundle.manifest["source"]["tree_digest"],
                bundle.manifest["execution"]["tree_digest"],
                result.attempt,
                row[1],
                self.worker.subject,
                self.store_id,
                self.filesystem,
                str(trial),
                step=step,
                **observed,
            )
            with self._worker(token) as (db, current):
                if current != session:
                    raise Unauthorized
                db.execute(
                    """INSERT INTO parent_inputs VALUES (%s,%s,%s,%s,%s)
                           ON CONFLICT(attempt,step) DO NOTHING""",
                    (uuid4().hex, experiment, parent.attempt, step, Jsonb(asdict(parent))),
                )
                stored = db.execute(
                    "SELECT id,proof FROM parent_inputs WHERE attempt=%s AND step=%s", (parent.attempt, step)
                ).fetchone()
                if not stored or stored[1] != asdict(parent):
                    raise Rejected("immutable parent")
                return str(stored[0])

    def queue(self, token: str, parent_id: str) -> str:
        branch = uuid4().hex
        with self.service.authorized(token, role="submitter", experiment=self.worker.experiment) as (db, _):
            if not db.execute(
                """INSERT INTO parent_branches(id,parent_id)
                SELECT %s,id FROM parent_inputs WHERE id=%s AND experiment=%s""",
                (branch, parent_id, self.worker.experiment),
            ).rowcount:
                raise Rejected("missing parent")
        return branch

    def _load(self, db: Connection, branch: str) -> tuple[Parent, Status]:
        row = db.execute(
            """SELECT p.proof,b.version,b.proof_epoch,b.needs_choice
            FROM parent_branches b JOIN parent_inputs p ON p.id=b.parent_id
            WHERE b.id=%s AND p.experiment=%s FOR UPDATE OF b""",
            (branch, self.worker.experiment),
        ).fetchone()
        if not row:
            raise Rejected("missing branch")
        proof, version, epoch, lost = row
        parent = Parent(**proof)
        if parent.installation != self.worker.subject:
            raise Forbidden
        if lost:
            return parent, Status("needs_choice", version)
        if epoch is not None:
            if self._same_store(parent) and self.service._session_current(db, self.worker, epoch):
                return parent, Status("released", version)
            self._invalidate(db, branch, version)
            version += 1
        return parent, Status("waiting_for_parent", version)

    def _same_store(self, parent: Parent) -> bool:
        return (parent.store_id, parent.filesystem) == (self.store_id, self.filesystem)

    @staticmethod
    def _invalidate(db: Connection, branch: str, version: int) -> None:
        db.execute(
            """UPDATE parent_branches SET version=version+1,proof_epoch=NULL
             WHERE id=%s AND version=%s AND proof_epoch IS NOT NULL AND NOT needs_choice""",
            (branch, version),
        )

    def status(self, token: str, branch: str) -> Status:
        """Derive availability from the current session on every read, including after restart."""
        with self.service.authorized(token, role="reader", experiment=self.worker.experiment) as (db, _):
            return self._load(db, branch)[1]

    def confirm_loss(self, token: str, branch: str, version: int) -> bool:
        """The submitter confirms deletion or permanent loss. Absence alone cannot do this."""
        with self.service.authorized(token, role="submitter", experiment=self.worker.experiment) as (db, _):
            parent, _ = self._load(db, branch)
            if not self._same_store(parent):
                raise Rejected("enrollment mismatch")
            return (
                db.execute(
                    """UPDATE parent_branches SET needs_choice=TRUE,proof_epoch=NULL,version=version+1
                 WHERE id=%s AND version=%s AND NOT needs_choice""",
                    (branch, version),
                ).rowcount
                == 1
            )

    def _bundle(self, db: Connection, parent: Parent) -> Bundle:
        try:
            bundle = read_input(db, self.worker.experiment, parent.task)
        except ValueError as exc:
            raise Rejected("stored bundle digest mismatch") from exc
        except KeyError as exc:
            raise Rejected("missing stored task") from exc
        if (
            bundle.digest != parent.bundle
            or bundle.manifest["source"]["tree_digest"] != parent.source
            or bundle.manifest["execution"]["tree_digest"] != parent.execution
        ):
            raise Rejected("task digests")
        return bundle

    @contextmanager
    def _matching(
        self, token: str, branch: str, required: Status
    ) -> Iterator[tuple[Connection, Session, Parent, Bundle | None]]:
        """Commit invalidation before surfacing a stored-input refusal."""
        failure = None
        with self._worker(token) as (db, session):
            parent, status = self._load(db, branch)
            bundle = None
            try:
                if not self._same_store(parent):
                    raise Rejected("enrollment mismatch")
                if status == required:
                    bundle = self._bundle(db, parent)
            except Rejected as exc:
                if status == required and status.state == "released":
                    self._invalidate(db, branch, status.version)
                failure = exc
            else:
                yield db, session, parent, bundle
        if failure:
            raise failure

    @asynccontextmanager
    async def _checked(
        self, token: str, branch: str, version: int, local: Local, *, release: bool
    ) -> AsyncIterator[Target | None]:
        required = Status("waiting_for_parent" if release else "released", version)
        with self._matching(token, branch, required) as (_, session, parent, bundle):
            trial = local.root / parent.trial
        if bundle is None:
            yield None
            return
        with ExitStack() as stack:
            try:
                stack.enter_context(local.pin())
                await _inspect(local, bundle, trial, parent.step, parent, self.store_id, self.filesystem)
            except (Rejected, OSError):
                if not release:
                    with self._worker(token) as (db, _):
                        self._invalidate(db, branch, version)
                raise
            with self._matching(token, branch, required) as (db, current, observed, checked):
                if current != session:
                    raise Unauthorized
                same = observed == parent and checked is not None
                if same and release:
                    same = (
                        db.execute(
                            """UPDATE parent_branches SET proof_epoch=%s
                        WHERE id=%s AND version=%s AND proof_epoch IS NULL AND NOT needs_choice""",
                            (session.epoch, branch, version),
                        ).rowcount
                        == 1
                    )
            yield Target(trial, parent.step, local.store) if same else None

    async def prove(self, token: str, branch: str, version: int, local: Local) -> bool:
        """Report once. A stale version, duplicate report or confirmed loss cannot release work."""
        async with self._checked(token, branch, version, local, release=True) as target:
            return target is not None

    @asynccontextmanager
    async def pinned(self, token: str, branch: str, version: int, local: Local) -> AsyncIterator[Target]:
        """Enter immediately before resume and retain through use. No lease or spend authority."""
        async with self._checked(token, branch, version, local, release=False) as target:
            if target is None:
                raise Rejected("no current proof")
            yield target
