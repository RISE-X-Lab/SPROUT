"""``sprout sweep``: thin CLI wrapper over :func:`sprout.sweep` (dry run by default)."""

from __future__ import annotations

import argparse
import asyncio
import sys

import sprout


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register the ``sweep`` subcommand."""
    parser = subparsers.add_parser(
        "sweep",
        help="delete recorded snapshots of one or more trials (dry run without --yes)",
    )
    parser.add_argument(
        "targets",
        nargs="+",
        help="Harbor trial directory or trajectory.jsonl journal path (one or more)",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="actually delete snapshots (default is a dry run)",
    )
    parser.add_argument("--store", default=None, help="btrfs store holding the snapshots")
    parser.set_defaults(func=run_command)


def _print_result(result: sprout.SweepResult) -> None:
    if result.already_swept:
        print(f"{result.journal_path}: already swept ({len(result.snapshot_ids)} recorded)")
        return
    if result.dry_run:
        if not result.snapshot_ids:
            print(f"{result.journal_path}: no snapshots recorded (dry run)")
            return
        store_label = str(result.store) if result.store is not None else "(unknown store)"
        print(
            f"{result.journal_path}: would delete {len(result.snapshot_ids)} snapshot(s) "
            f"from {store_label} (pass --yes to delete):"
        )
        for snapshot_id in result.snapshot_ids:
            print(f"  {snapshot_id}")
        return
    print(f"{result.journal_path}: deleted {result.deleted}, failed {result.failed} (store: {result.store})")


async def _sweep_targets(targets: list[str], *, store: str | None, dry_run: bool) -> int:
    exit_code = 0
    for target in targets:
        try:
            result = await sprout.sweep(target, store=store, dry_run=dry_run)
        except sprout.SproutError as error:
            print(f"sprout sweep: {error}", file=sys.stderr)
            return 2
        _print_result(result)
        if result.failed > 0:
            exit_code = 1
    return exit_code


def run_command(args: argparse.Namespace) -> int:
    """Run ``sprout sweep`` and return its exit code."""
    return asyncio.run(_sweep_targets(args.targets, store=args.store, dry_run=not args.yes))
