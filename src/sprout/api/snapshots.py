"""Public snapshot listing and shared checkpoint lookup for resume pre-flight checks."""

from __future__ import annotations

from pathlib import Path

from sprout.api.errors import TrialNotFoundError
from sprout.api.types import SnapshotInfo, SnapshotList

STEP_NUMBERING_NOTE = (
    "SPROUT step != Harbor trajectory.json step_id: a SPROUT step is one model reply. "
    "Use the Sprout step numbers of this list."
)


def inspect_snapshots(
    target: str | Path, *, store: str | Path | None = None
) -> tuple[SnapshotList, dict[int, str]]:
    """Read checkpoint records for ``target`` and return ``(SnapshotList, step -> run_id)``."""
    from sprout._run.events import CHECKPOINT_CAPTURED, SANDBOX_CREATED
    from sprout._run.journal import journal_events
    from sprout._run.sweep import journal_path
    from sprout_sandbox.btrfs_store import default_podman_store
    from sprout_sandbox.podman_images import read_config

    target_path = Path(target).expanduser().resolve()
    trial_dir = target_path if target_path.is_dir() else None
    resolved_journal = journal_path(target_path)
    if not resolved_journal.is_file():
        raise TrialNotFoundError(f"trial journal not found: {resolved_journal}")
    try:
        records = journal_events(resolved_journal)
    except (OSError, ValueError) as error:
        raise TrialNotFoundError(f"cannot read trial journal {resolved_journal}: {error}") from error

    journal_store: str | None = None
    swept = False
    checkpoints: list[dict[str, object]] = []
    for record in records:
        event_type = record.get("type")
        if event_type == SANDBOX_CREATED and record.get("store"):
            journal_store = str(record["store"])
        elif event_type == CHECKPOINT_CAPTURED:
            checkpoints.append(record)
        elif event_type == "snapshots.swept":
            swept = True

    resolved_store = (
        Path(store if store is not None else (journal_store or default_podman_store())).expanduser().resolve()
    )

    items: list[SnapshotInfo] = []
    run_ids: dict[int, str] = {}
    for record in checkpoints:
        raw_step = record.get("step")
        if not isinstance(raw_step, int) or isinstance(raw_step, bool):
            continue
        snapshot_id = str(record.get("snapshot_id") or "")
        captured = bool(record.get("captured", bool(snapshot_id)))
        final = bool(record.get("final", False))
        reason = str(record.get("reason") or ("captured" if captured else "failed"))
        if swept:
            store_status = "swept"
        elif not captured or not snapshot_id:
            store_status = "none"
        else:
            snapshot_path = resolved_store / "snapshots" / snapshot_id
            store_status = "missing"
            if snapshot_path.is_dir():
                try:
                    read_config(snapshot_path)
                except (OSError, ValueError):
                    pass
                else:
                    store_status = "present"
        resumable = captured and bool(snapshot_id) and store_status == "present"
        items.append(
            SnapshotInfo(
                step=raw_step,
                snapshot_id=snapshot_id,
                resumable=resumable,
                captured=captured,
                final=final,
                store_status=store_status,
                reason=reason,
            )
        )
        run_ids[raw_step] = str(record.get("run_id") or "")

    return (
        SnapshotList(
            trial_dir=trial_dir,
            journal_path=resolved_journal,
            store=resolved_store,
            swept=swept,
            snapshots=tuple(items),
            step_numbering_note=STEP_NUMBERING_NOTE,
        ),
        run_ids,
    )


async def list_snapshots(target: str | Path, *, store: str | Path | None = None) -> SnapshotList:
    """List recorded checkpoint steps of a trial directory or journal file and their store status."""
    snapshot_list, _ = inspect_snapshots(target, store=store)
    return snapshot_list
