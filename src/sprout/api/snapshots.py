"""Public snapshot listing and shared checkpoint lookup for resume pre-flight checks."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from sprout.api.errors import SproutError, TrialNotFoundError
from sprout.api.types import SnapshotInfo, SnapshotList

STEP_NUMBERING_NOTE = (
    "SPROUT step != Harbor trajectory.json step_id: a SPROUT step is one model reply. "
    "Use the Sprout step numbers of this list."
)


async def inspect_snapshots(
    target: str | Path, *, store: str | Path | None = None
) -> tuple[SnapshotList, dict[int, str]]:
    """Read checkpoint records for ``target`` and return ``(SnapshotList, step -> run_id)``."""
    from sprout._run.events import CHECKPOINT_CAPTURED
    from sprout._run.journal import journal_events
    from sprout._run.snapshot_store import (
        VALID_PRESENCE,
        PodmanSnapshotStore,
        SnapshotPresence,
        SnapshotStoreError,
        open_snapshot_store,
    )
    from sprout._run.sweep import journal_path, sandbox_origin_from_records
    from sprout_sandbox.btrfs_store import default_podman_store

    target_path = Path(target).expanduser().resolve()
    trial_dir = target_path if target_path.is_dir() else None
    resolved_journal = journal_path(target_path)
    if not resolved_journal.is_file():
        raise TrialNotFoundError(f"trial journal not found: {resolved_journal}")
    try:
        records = journal_events(resolved_journal)
    except (OSError, ValueError) as error:
        raise TrialNotFoundError(f"cannot read trial journal {resolved_journal}: {error}") from error

    journal_backend, journal_store = sandbox_origin_from_records(records)
    swept = False
    checkpoints: list[dict[str, object]] = []
    for record in records:
        event_type = record.get("type")
        if event_type == CHECKPOINT_CAPTURED:
            checkpoints.append(record)
        elif event_type == "snapshots.swept":
            swept = True

    raw_store: str | Path | None = store if store is not None else journal_store
    if journal_backend == "podman" and raw_store is None:
        raw_store = default_podman_store()

    store_location: Path | str
    statuses: Mapping[str, SnapshotPresence] = {}
    if swept:
        if journal_backend == "podman":
            assert raw_store is not None
            try:
                store_location = PodmanSnapshotStore(raw_store).location
            except SnapshotStoreError as error:
                raise SproutError(str(error)) from error
        else:
            store_location = str(raw_store) if raw_store is not None else ""
    else:
        try:
            snapshot_store = open_snapshot_store(journal_backend, raw_store)
        except SnapshotStoreError as error:
            raise SproutError(str(error)) from error
        store_location = snapshot_store.location
        captured_ids = list(
            dict.fromkeys(
                str(record.get("snapshot_id") or "")
                for record in checkpoints
                if isinstance(record.get("step"), int)
                and not isinstance(record.get("step"), bool)
                and bool(record.get("captured", bool(record.get("snapshot_id"))))
                and bool(record.get("snapshot_id"))
            )
        )
        if captured_ids:
            try:
                statuses = await snapshot_store.status(captured_ids)
            except SnapshotStoreError as error:
                raise SproutError(str(error)) from error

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
            presence = statuses.get(snapshot_id)
            if presence not in VALID_PRESENCE:
                raise SproutError(
                    f"snapshot store {journal_backend!r} returned invalid status "
                    f"{presence!r} for {snapshot_id!r}"
                )
            store_status = presence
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
            store=store_location,
            swept=swept,
            snapshots=tuple(items),
            step_numbering_note=STEP_NUMBERING_NOTE,
        ),
        run_ids,
    )


async def list_snapshots(target: str | Path, *, store: str | Path | None = None) -> SnapshotList:
    """List recorded checkpoint steps of a trial directory or journal file and their store status."""
    snapshot_list, _ = await inspect_snapshots(target, store=store)
    return snapshot_list
