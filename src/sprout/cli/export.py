"""``sprout export``: thin CLI wrapper over :func:`sprout.export`."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from decimal import Decimal
from typing import Any

import sprout


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register the ``export`` subcommand."""
    parser = subparsers.add_parser(
        "export",
        help="export raw model records of a trial (and its parent chain) as JSONL",
    )
    parser.add_argument("target", help="Harbor trial directory or trajectory.jsonl journal path")
    parser.add_argument("-o", "--output", default=None, help="write JSONL to this path instead of stdout")
    parser.set_defaults(func=run_command)


def _encode_json_line(value: Any) -> str:
    if isinstance(value, Decimal) and value.is_finite():
        return str(value)
    if isinstance(value, dict):
        items = ", ".join(
            f"{json.dumps(k if isinstance(k, str) else str(k), ensure_ascii=False)}: {_encode_json_line(v)}"
            for k, v in value.items()
        )
        return "{" + items + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_encode_json_line(item) for item in value) + "]"
    return json.dumps(value, ensure_ascii=False, default=str)


def run_command(args: argparse.Namespace) -> int:
    """Run ``sprout export`` and return its exit code."""
    try:
        records = asyncio.run(sprout.export(args.target, output=args.output))
    except sprout.SproutError as error:
        print(f"sprout export: {error}", file=sys.stderr)
        return 2

    if args.output is None:
        for record in records:
            print(_encode_json_line(record))
    return 0
