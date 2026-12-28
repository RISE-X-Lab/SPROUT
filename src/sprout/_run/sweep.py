"""The deletion of the snapshots that a run's journal names, and the mark of a swept journal.

A run names each snapshot that it captured in a ``checkpoint.captured`` record of its journal, and
its backend and podman store in ``sandbox.created``. A sweep appends a ``snapshots.swept`` record,
and a later sweep of the same journal skips it.
"""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sprout._run.events import CHECKPOINT_CAPTURED, SANDBOX_CREATED
from sprout._run.journal import journal_events
from sprout._run.snapshot_store import (
    PodmanSnapshotStore,
    SnapshotStore,
    SnapshotStoreError,
    UnknownSnapshotBackendError,
    open_snapshot_store,
)


@dataclass(frozen=True)
class JournalSnapshots:
    """The snapshots that the journal at ``path`` names, in the order of their first record."""

    path: Path
    ids: tuple[str, ...]
    #: The backend of the run's sandbox: ``podman`` when the journal names none.
    backend: str
    #: The store location that the journal names, if any (local path or remote URI).
    store: str | None
    #: Whether a sweep marked the journal already.
    swept: bool
    #: The highest ``seq`` of the journal's records.
    last_seq: int


def journal_path(target: Path) -> Path:
    """The journal file of ``target``: ``agent/trajectory.jsonl`` under a trial dir, else ``target``."""
    return target / "agent" / "trajectory.jsonl" if target.is_dir() else target


def sandbox_origin_from_records(records: Sequence[Mapping[str, Any]]) -> tuple[str, str | None]:
    """Extract ``(backend, store)`` from ``sandbox.created`` records (defaulting to ``podman``)."""
    backend = "podman"
    store: str | None = None
    for record in records:
        if record.get("type") != SANDBOX_CREATED:
            continue
        if record.get("backend"):
            backend = str(record["backend"])
            store = str(record["store"]) if record.get("store") else None
        elif record.get("store"):
            store = str(record["store"])
    return backend, store


def journal_snapshots(path: Path) -> JournalSnapshots:
    """What the journal of ``path`` (a trial directory or ``.jsonl`` file) says about its snapshots."""
    resolved = journal_path(path)
    records = journal_events(resolved)
    backend, store = sandbox_origin_from_records(records)
    ids: list[str] = []
    last_seq, swept = 0, False
    for record in records:
        last_seq = max(last_seq, record.get("seq") or 0)
        if record.get("type") == CHECKPOINT_CAPTURED and record.get("snapshot_id"):
            if record["snapshot_id"] not in ids:
                ids.append(record["snapshot_id"])
        if record.get("type") == "snapshots.swept":
            swept = True
    return JournalSnapshots(resolved, tuple(ids), backend, store, swept, last_seq)


def snapshot_deleter(backend: str, store: str | None) -> Callable[[str], bool] | str:
    """A function that deletes one snapshot of ``backend``, or the reason that there is none.

    It returns True if the snapshot is gone afterwards, and reports per-snapshot failures on stderr.
    """
    try:
        snapshot_store = open_snapshot_store(backend, store)
        if isinstance(snapshot_store, PodmanSnapshotStore):
            snapshot_store.require_btrfs()
    except UnknownSnapshotBackendError:
        return "a %s run; no way to delete its snapshots is known here" % backend
    except SnapshotStoreError as error:
        if backend == "podman" and not store:
            return str(error)
        return "a %s run: %s" % (backend, error)

    def delete(snapshot_id: str) -> bool:
        try:
            asyncio.run(snapshot_store.delete(snapshot_id))
        except Exception as error:  # noqa: BLE001 - reported per snapshot, never raised
            print("%s: %s" % (snapshot_id, error), file=sys.stderr)
            return False
        return True

    return delete


def _mark_swept(snapshots: JournalSnapshots, deleted: int, failed: int) -> None:
    """Append the ``snapshots.swept`` marker, folding any torn last line into ``torn_tail``."""
    marker = {
        "v": 2,
        "type": "snapshots.swept",
        "seq": snapshots.last_seq + 1,
        "run_id": "sweep",
        "agent_id": "sweep",
        "backend": snapshots.backend,
        "deleted": deleted,
        "failed": failed,
    }
    data = snapshots.path.read_bytes()
    whole_lines_end = data.rfind(b"\n") + 1
    torn = data[whole_lines_end:].decode("utf-8", errors="replace")
    if torn:
        marker["torn_tail"] = torn
        with snapshots.path.open("r+b") as stream:
            stream.truncate(whole_lines_end)
    with snapshots.path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(marker) + "\n")


def sweep(snapshots: JournalSnapshots, delete: Callable[[str], bool]) -> tuple[int, int]:
    """Delete each of ``snapshots`` with ``delete``, mark the journal swept, and return the counts.

    The counts are the deleted and the failed snapshots. A torn last line of the journal moves into
    the mark, as ``torn_tail``, so that the journal stays a file of whole lines.
    """
    deleted = failed = 0
    for snapshot_id in snapshots.ids:
        if delete(snapshot_id):
            deleted += 1
        else:
            failed += 1
    _mark_swept(snapshots, deleted, failed)
    return deleted, failed


async def sweep_async(snapshots: JournalSnapshots, store: SnapshotStore | Path | str) -> tuple[int, int]:
    """Delete each of ``snapshots`` via ``store`` on the running event loop; mark when all succeed."""
    snapshot_store = (
        store if isinstance(store, SnapshotStore) else open_snapshot_store(snapshots.backend, store)
    )
    if isinstance(snapshot_store, PodmanSnapshotStore):
        snapshot_store.require_btrfs()
    deleted = failed = 0
    for snapshot_id in snapshots.ids:
        try:
            await snapshot_store.delete(snapshot_id)
        except SnapshotStoreError:
            raise
        except Exception as error:  # noqa: BLE001 - reported per snapshot, never raised
            print("%s: %s" % (snapshot_id, error), file=sys.stderr)
            failed += 1
        else:
            deleted += 1
    if failed == 0:
        _mark_swept(snapshots, deleted, failed)
    return deleted, failed
