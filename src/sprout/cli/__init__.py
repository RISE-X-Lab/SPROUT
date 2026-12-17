"""Thin command-line interface over Sprout's public async API and host-maintenance commands."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence

from sprout.cli import export, host, resume, snapshots, sweep


def build_parser() -> argparse.ArgumentParser:
    """Build the top-level ``sprout`` parser with its six subcommands."""
    parser = argparse.ArgumentParser(
        prog="sprout",
        description="Inspect, resume, export, and clean up checkpointed Harbor trials on Podman and btrfs.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    snapshots.register(sub)
    resume.register(sub)
    sweep.register(sub)
    host.register(sub)
    export.register(sub)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Parse ``argv`` (default ``sys.argv[1:]``), run the selected command, and return its exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)
    handler: Callable[[argparse.Namespace], int] = args.func
    return handler(args)
