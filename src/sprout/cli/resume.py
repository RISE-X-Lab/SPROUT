"""``sprout resume``: thin CLI wrapper over :func:`sprout.resume`."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys

import sprout


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register the ``resume`` subcommand."""
    parser = subparsers.add_parser(
        "resume",
        help="resume a Harbor trial from a recorded SPROUT step",
    )
    parser.add_argument("source_trial", help="source Harbor trial directory")
    parser.add_argument(
        "--step",
        type=int,
        required=True,
        help="SPROUT step number to resume from (see 'sprout snapshots')",
    )
    parser.add_argument(
        "--message-file",
        default=None,
        help="UTF-8 JSON file holding one user or assistant message object to insert",
    )
    parser.add_argument(
        "--no-snapshots",
        action="store_true",
        help="disable per-step btrfs snapshots for the resumed trial",
    )
    parser.add_argument("--trial-name", default=None, help="name for the resumed trial")
    parser.add_argument("--trials-dir", default=None, help="directory for the resumed trial")
    parser.add_argument("--store", default=None, help="btrfs store holding the source snapshot")
    parser.add_argument("--model", default=None, help="override the model name for the resumed trial")
    parser.add_argument("--podman-bin", default=None, help="path or name of the podman executable")
    parser.set_defaults(func=run_command)


def run_command(args: argparse.Namespace) -> int:
    """Run ``sprout resume`` and return its exit code."""
    try:
        result = asyncio.run(
            sprout.resume(
                args.source_trial,
                step=args.step,
                message_file=args.message_file,
                snapshots=not args.no_snapshots,
                trials_dir=args.trials_dir,
                trial_name=args.trial_name,
                model=args.model,
                store=args.store,
                podman_bin=args.podman_bin,
            )
        )
    except sprout.SproutError as error:
        print(f"sprout resume: {error}", file=sys.stderr)
        return 2

    print(f"trial_name: {result.trial_name}")
    print(f"trial_dir: {result.trial_dir}")
    if result.rewards is not None:
        print(f"rewards: {json.dumps(result.rewards, sort_keys=True)}")
    else:
        print("rewards: none")
    if not result.ok:
        print(
            f"sprout resume: trial failed ({result.exception_type}): {result.exception_message}",
            file=sys.stderr,
        )
        return 1
    return 0
