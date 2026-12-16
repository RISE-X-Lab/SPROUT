"""``sprout snapshots``: thin CLI printer over :func:`sprout.list_snapshots`."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys

import sprout


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register the ``snapshots`` subcommand."""
    parser = subparsers.add_parser(
        "snapshots",
        help="list SPROUT steps and resumable snapshots of a trial",
    )
    parser.add_argument("target", help="Harbor trial directory or trajectory.jsonl journal path")
    parser.add_argument("--store", default=None, help="btrfs store holding the snapshots")
    parser.add_argument("--json", action="store_true", help="print snapshot information as JSON")
    parser.set_defaults(func=run_command)


def _format_table(result: sprout.SnapshotList) -> str:
    headers = ("STEP", "SNAPSHOT_ID", "RESUMABLE", "FINAL", "STORE", "REASON")
    rows = [
        (
            str(item.step),
            item.snapshot_id or "-",
            "yes" if item.resumable else "no",
            "yes" if item.final else "no",
            item.store_status,
            item.reason,
        )
        for item in result.snapshots
    ]
    widths = [max(len(header), *(len(row[i]) for row in rows)) for i, header in enumerate(headers)]
    lines = ["  ".join(header.ljust(widths[i]) for i, header in enumerate(headers))]
    lines.extend("  ".join(row[i].ljust(widths[i]) for i in range(len(headers))) for row in rows)
    return "\n".join(lines)


def run_command(args: argparse.Namespace) -> int:
    """Run ``sprout snapshots`` and return its exit code."""
    try:
        result = asyncio.run(sprout.list_snapshots(args.target, store=args.store))
    except sprout.SproutError as error:
        print(f"sprout snapshots: {error}", file=sys.stderr)
        return 2

    if args.json:
        payload = {
            "trial_dir": str(result.trial_dir) if result.trial_dir is not None else None,
            "journal_path": str(result.journal_path),
            "store": str(result.store),
            "swept": result.swept,
            "step_numbering_note": result.step_numbering_note,
            "snapshots": [
                {
                    "step": item.step,
                    "snapshot_id": item.snapshot_id,
                    "resumable": item.resumable,
                    "captured": item.captured,
                    "final": item.final,
                    "store_status": item.store_status,
                    "reason": item.reason,
                }
                for item in result.snapshots
            ],
        }
        print(json.dumps(payload, indent=2))
        return 0

    print(f"Note: {result.step_numbering_note}")
    if not result.snapshots:
        print(f"No resumable snapshots recorded ({result.journal_path}).")
        return 0

    print(_format_table(result))
    resumable = sum(1 for item in result.snapshots if item.resumable)
    swept_suffix = " (swept)" if result.swept else ""
    print(f"\n{resumable}/{len(result.snapshots)} resumable (store: {result.store}){swept_suffix}")
    return 0
