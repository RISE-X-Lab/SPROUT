"""Zero-cycle shared data contracts and low-level helpers for sprout_ext."""

from __future__ import annotations

import hashlib
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from harbor.publisher.packager import Packager
from psycopg import Connection

from sprout_ext.coord.service import Service
from sprout_ext.coord.store import Store
from sprout_ext.core.schema import ensure_submissions
from sprout_ext.host.inputs import Bundle


@dataclass(frozen=True)
class Task:
    experiment: str
    task_id: str
    digest: str
    state: str
    request_digest: str


class NotReady(Exception):
    """Preflight refused this root. No work may start."""


@dataclass(frozen=True)
class Result:
    task_id: str
    attempt: str
    trial_name: str
    rewards: dict[str, float | int] | None
    error: str | None


@dataclass(frozen=True)
class Evidence:
    """Worker observation plus the verifier and TrialRun exception fields."""

    worker: str
    rewards: dict[str, float | int] | None
    exception_type: str | None = None
    exception_message: str | None = None
    log: str = ""

    def classify(self) -> str:
        if self.worker == "budget":
            return "budget"
        if self.worker == "configuration" or self.exception_type in {"ValueError", "ValidationError"}:
            return "configuration"
        if (
            self.worker == "infrastructure"
            and self.rewards is None
            and self.exception_type
            in {"ConnectionError", "OSError", "BrokenPipeError", "ConnectionResetError"}
        ):
            return "infrastructure"
        if (
            self.worker == "completed"
            and not self.exception_type
            and not self.exception_message
            and self.rewards
            and self.rewards.keys() == {"reward"}
            and type(self.rewards["reward"]) in (int, float)
            and self.rewards["reward"] in (0, 1)
        ):
            return "success" if self.rewards["reward"] else "unsuccessful"
        return "ambiguous"


class LiveRunner(Protocol):
    """Protocol implemented by sprout_ext.host.runtime.Live so worker.py avoids circular imports."""

    def requested(self, db: Connection, task: Task) -> bool: ...

    def publish(self, service: Service) -> int: ...

    async def execute(
        self, worker: Any, task: Task, bundle: Bundle, path: Path, hold: Any, timeout: float
    ) -> Result | None: ...


def sha256_digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def verify_execution_tree(root: Path, execution: dict[str, Any]) -> None:
    if root.is_symlink() or not root.is_dir():
        raise NotReady("unsafe execution path")
    entries = execution["entries"]
    seen = set()
    for path in root.rglob("*"):
        name = path.relative_to(root).as_posix()
        expected = entries.get(name)
        info = path.lstat()
        if not expected or stat.S_IMODE(info.st_mode) != expected["mode"]:
            raise NotReady("execution tree mismatch")
        if "digest" in expected:
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise NotReady("unsafe execution file")
            if sha256_digest(path.read_bytes()) != expected["digest"]:
                raise NotReady("execution file digest mismatch")
        elif not stat.S_ISDIR(info.st_mode):
            raise NotReady("unsafe execution directory")
        seen.add(name)
    if seen != entries.keys():
        raise NotReady("execution layout mismatch")
    digest, _ = Packager.compute_content_hash(root)
    if "sha256:" + digest != execution["harbor_digest"]:
        raise NotReady("Harbor content hash mismatch")


def initialize_submissions(store: Store) -> None:
    """Install submission tables once at Run Store startup, alongside Service."""
    with store.transaction() as db:
        ensure_submissions(db)


def read_input(db: Connection, experiment: str, task_id: str) -> Bundle:
    """Server only. Call inside an authorized transaction after checking the caller's task access."""
    row = db.execute(
        """SELECT digest, payload FROM submitted_tasks JOIN input_bundles USING (digest)
           WHERE experiment=%s AND task_id=%s""",
        (experiment, task_id),
    ).fetchone()
    if row is None:
        raise KeyError("unknown task")
    bundle = Bundle(row[1])
    if bundle.digest != row[0]:
        raise ValueError("stored bundle digest mismatch")
    return bundle
