"""Async snapshot sweep for Sprout's public API."""

from __future__ import annotations

from pathlib import Path

from sprout.api.errors import SproutError, TrialNotFoundError
from sprout.api.types import SweepResult


async def sweep(
    target: str | Path,
    *,
    store: str | Path | None = None,
    dry_run: bool = False,
) -> SweepResult:
    """Delete a trial's recorded snapshots from its store (or report them when ``dry_run=True``)."""
    from sprout._run.snapshot_store import (
        VALID_PRESENCE,
        PodmanSnapshotStore,
        SnapshotStore,
        SnapshotStoreError,
        open_snapshot_store,
    )
    from sprout._run.sweep import journal_path, journal_snapshots, sweep_async

    target_path = Path(target).expanduser().resolve()
    resolved_journal = journal_path(target_path)
    if not resolved_journal.is_file():
        raise TrialNotFoundError(f"trial journal not found: {resolved_journal}")
    try:
        found = journal_snapshots(resolved_journal)
    except (OSError, ValueError) as error:
        raise TrialNotFoundError(f"cannot read trial journal {resolved_journal}: {error}") from error

    def open_backend_store(location: str | Path | None) -> SnapshotStore:
        try:
            return open_snapshot_store(found.backend, location)
        except SnapshotStoreError as error:
            raise SproutError(str(error)) from error

    raw_store: str | Path | None = store if store is not None else found.store
    if found.swept:
        swept_location: Path | str | None = None
        if raw_store is not None:
            if found.backend == "podman":
                try:
                    swept_location = PodmanSnapshotStore(raw_store).location
                except SnapshotStoreError:
                    swept_location = str(raw_store)
            else:
                swept_location = str(raw_store)
        return SweepResult(
            journal_path=found.path,
            store=swept_location,
            snapshot_ids=found.ids,
            dry_run=dry_run,
            already_swept=True,
            deleted=0,
            failed=0,
        )

    target_store: SnapshotStore | None = None
    if raw_store is not None or not dry_run:
        target_store = open_backend_store(raw_store)

    if found.store is not None and target_store is not None:
        recorded_store = open_backend_store(found.store)
        if target_store.location != recorded_store.location and found.ids:
            if isinstance(recorded_store, PodmanSnapshotStore):
                remaining = recorded_store.existing_artifacts(found.ids)
            else:
                try:
                    statuses = await recorded_store.status(found.ids)
                except SnapshotStoreError as error:
                    raise SproutError(str(error)) from error
                remaining = []
                for snapshot_id in found.ids:
                    presence = statuses.get(snapshot_id)
                    if presence not in VALID_PRESENCE:
                        raise SproutError(
                            f"snapshot store {found.backend!r} returned invalid status "
                            f"{presence!r} for {snapshot_id!r}"
                        )
                    if presence != "missing":
                        remaining.append(snapshot_id)
            if remaining:
                raise SproutError(
                    f"trial journal records store {recorded_store.location} which still holds "
                    f"{len(remaining)} snapshot(s); sweep {recorded_store.location} "
                    f"instead of {target_store.location}"
                )

    if dry_run:
        return SweepResult(
            journal_path=found.path,
            store=target_store.location if target_store is not None else None,
            snapshot_ids=found.ids,
            dry_run=True,
            already_swept=False,
            deleted=0,
            failed=0,
        )

    assert target_store is not None
    try:
        deleted, failed = await sweep_async(found, target_store)
    except SnapshotStoreError as error:
        raise SproutError(str(error)) from error
    return SweepResult(
        journal_path=found.path,
        store=target_store.location,
        snapshot_ids=found.ids,
        dry_run=False,
        already_swept=False,
        deleted=deleted,
        failed=failed,
    )
