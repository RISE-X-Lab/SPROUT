"""``sprout doctor`` and ``sprout reap``: host-maintenance commands over ``sprout._run``."""

from __future__ import annotations

import argparse
import json
import sys


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register the ``doctor`` and ``reap`` subcommands."""
    doctor = subparsers.add_parser(
        "doctor",
        help="check Podman, btrfs store, and keyring readiness on this host",
    )
    doctor.add_argument("--json", action="store_true", help="print the host report as JSON")
    doctor.add_argument("--podman-bin", default=None, help="path or name of the podman executable")
    doctor.add_argument("--store", default=None, help="btrfs store directory to check")
    doctor.set_defaults(func=run_doctor)

    reap = subparsers.add_parser(
        "reap",
        help="reclaim Podman sandboxes left by dead processes (never deletes snapshots)",
    )
    reap.add_argument(
        "--dry-run",
        action="store_true",
        help="report what would be reclaimed without deleting anything",
    )
    reap.add_argument(
        "--older-than",
        default=None,
        help="also reclaim sandboxes with unknown owner older than this duration (e.g. 30m, 24h, 7d)",
    )
    reap.add_argument("--store", default=None, help="btrfs store directory to scan for orphan rootfs")
    reap.add_argument("--podman-bin", default=None, help="path or name of the podman executable")
    reap.set_defaults(func=run_reap)


def run_doctor(args: argparse.Namespace) -> int:
    """Run ``sprout doctor`` and return 0 when all checks pass, else 1."""
    from sprout._run.doctor import host_report

    report = host_report(podman_bin=args.podman_bin, store=args.store)
    if args.json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        for name, check in report.checks.items():
            print(f"{check.status:4s}  {name:8s}  {check.detail}")
    return 0 if report.ok else 1


def run_reap(args: argparse.Namespace) -> int:
    """Run ``sprout reap`` and return 0 on success, 1 on deletion failure, 2 on bad duration."""
    from sprout._run.reap import parse_duration, reap_sandboxes

    older_than = None
    if args.older_than is not None:
        try:
            older_than = parse_duration(args.older_than)
        except ValueError as error:
            print(f"sprout reap: {error}", file=sys.stderr)
            return 2

    result = reap_sandboxes(
        store=args.store,
        podman_bin=args.podman_bin,
        older_than=older_than,
        dry_run=args.dry_run,
    )
    for entry in result.planned:
        if result.dry_run:
            verb = "would reclaim"
        elif entry.sandbox_id in result.deleted:
            verb = "reclaimed"
        else:
            verb = "failed"
        print(f"{verb:13s}  {entry.sandbox_id}  ({entry.reason})")
    for entry in result.kept:
        print(f"{'kept':13s}  {entry.sandbox_id}  ({entry.reason})")
    if result.inventory_failed:
        print("sprout reap: podman inventory failed; orphan rootfs scan skipped", file=sys.stderr)
    if not result.planned and not result.kept:
        if not result.inventory_failed:
            print("No managed sandboxes found.")
    elif result.dry_run:
        print(f"Dry run: {len(result.planned)} planned, {len(result.kept)} kept.")
    else:
        print(f"Reaped {len(result.deleted)}, failed {len(result.failed)}, kept {len(result.kept)}.")
    return 1 if (result.failed or result.inventory_failed) else 0
