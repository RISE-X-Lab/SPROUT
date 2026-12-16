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
    """Delete a trial's recorded snapshots from its btrfs store (or report them when ``dry_run=True``)."""
    from sprout._run.sweep import journal_path, journal_snapshots, sweep_async

    target_path = Path(target).expanduser().resolve()
    resolved_journal = journal_path(target_path)
    if not resolved_journal.is_file():
        raise TrialNotFoundError(f"trial journal not found: {resolved_journal}")
    try:
        found = journal_snapshots(resolved_journal)
    except (OSError, ValueError) as error:
        raise TrialNotFoundError(f"cannot read trial journal {resolved_journal}: {error}") from error

    recorded_store = Path(found.store).expanduser().resolve() if found.store else None
    resolved_store = Path(store).expanduser().resolve() if store is not None else recorded_store
    if found.swept:
        return SweepResult(
            journal_path=found.path,
            store=resolved_store,
            snapshot_ids=found.ids,
            dry_run=dry_run,
            already_swept=True,
            deleted=0,
            failed=0,
        )
    if recorded_store is not None and resolved_store != recorded_store:
        from sprout_sandbox.btrfs_store import config_path

        remaining = [
            snapshot_id
            for snapshot_id in found.ids
            if (recorded_store / "snapshots" / snapshot_id).is_dir()
            or config_path(recorded_store / "snapshots" / snapshot_id).exists()
        ]
        if remaining:
            raise SproutError(
                f"trial journal records store {recorded_store} which still holds {len(remaining)} "
                f"snapshot(s); sweep {recorded_store} instead of {resolved_store}"
            )
    if dry_run:
        return SweepResult(
            journal_path=found.path,
            store=resolved_store,
            snapshot_ids=found.ids,
            dry_run=True,
            already_swept=False,
            deleted=0,
            failed=0,
        )
    if found.backend != "podman":
        raise SproutError(f"a {found.backend} run; no way to delete its snapshots is known here")
    if resolved_store is None:
        raise SproutError("a podman run whose journal does not name its store; pass store=<dir>")
    try:
        deleted, failed = await sweep_async(found, resolved_store)
    except ValueError as error:
        raise SproutError(str(error)) from error
    return SweepResult(
        journal_path=found.path,
        store=resolved_store,
        snapshot_ids=found.ids,
        dry_run=False,
        already_swept=False,
        deleted=deleted,
        failed=failed,
    )
