"""Stdlib-only frozen result types returned by Sprout's public async API."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class TrialRun:
    """Structured result of one completed or failed Harbor trial."""

    trial_name: str
    trial_dir: Path
    task_name: str
    rewards: dict[str, float | int] | None
    exception_type: str | None = None
    exception_message: str | None = None
    started_at: str | None = None
    finished_at: str | None = None

    @property
    def ok(self) -> bool:
        return self.exception_type is None

    @property
    def reward(self) -> float | int | None:
        if not self.rewards:
            return None
        if "reward" in self.rewards:
            return self.rewards["reward"]
        return next(iter(self.rewards.values())) if len(self.rewards) == 1 else None


@dataclass(frozen=True)
class SnapshotInfo:
    """One checkpoint step recorded in a trial journal and its status in the store."""

    step: int
    snapshot_id: str
    resumable: bool
    captured: bool
    final: bool
    store_status: str
    reason: str


@dataclass(frozen=True)
class SnapshotList:
    """All checkpoint steps recorded in a trial journal and their availability in the store."""

    trial_dir: Path | None
    journal_path: Path
    store: Path | str
    swept: bool
    snapshots: tuple[SnapshotInfo, ...]
    step_numbering_note: str


@dataclass(frozen=True)
class SweepResult:
    """Outcome of sweeping a trial's snapshots from its store."""

    journal_path: Path
    store: Path | str | None
    snapshot_ids: tuple[str, ...]
    dry_run: bool
    already_swept: bool
    deleted: int
    failed: int
