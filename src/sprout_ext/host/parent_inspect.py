"""Local host filesystem, btrfs snapshot, and journal inspection for retained parent inputs."""

from __future__ import annotations

import fcntl
import json
import os
import re
import struct
import subprocess
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import sprout
from sprout_ext.core.contracts import NotReady
from sprout_ext.core.contracts import sha256_digest as _digest
from sprout_ext.core.contracts import verify_execution_tree as _verify
from sprout_ext.host.inputs import Bundle
from sprout_sandbox.btrfs_store import config_path
from sprout_sandbox.podman_images import read_config


class Rejected(Exception):
    """Report failed checks without disclosing local paths or input bytes."""


@dataclass(frozen=True)
class Parent:
    task: str
    bundle: str
    source: str
    execution: str
    attempt: str
    result: str
    installation: str
    store_id: str
    filesystem: str
    trial: str
    config: str
    journal: str
    run: str
    step: int
    snapshot: str
    subvolume: str
    sidecar: str


@dataclass(frozen=True)
class Status:
    state: str
    version: int


@dataclass(frozen=True)
class Receipt:
    branch: str
    version: int
    action: str
    actor: str
    task: str | None
    parent_id: str | None
    step: int | None
    budget: Decimal | None


@dataclass(frozen=True)
class Report:
    parent: Parent
    status: Status
    issues: tuple[str, ...]
    reason: str | None
    receipt: Receipt | None


@dataclass(frozen=True)
class Target:
    trial: Path
    step: int
    store: Path


def _read(*args: str) -> str:
    return subprocess.check_output(args, text=True, timeout=10, stderr=subprocess.DEVNULL).strip()


def _filesystem(path: Path) -> str:
    return str(UUID(_read("findmnt", "-n", "-o", "UUID", "--target", str(path))))


# Linux btrfs.h and btrfs_tree.h. GET_SUBVOL_INFO reads the containing root,
# even for ordinary directories, so check the directory inode first.
_BTRFS_IOC_GET_SUBVOL_INFO = 0x81F8943C
_BTRFS_FIRST_FREE_OBJECTID = 256
_BTRFS_ROOT_SUBVOL_RDONLY = 1 << 0


def _subvolume(path: Path) -> tuple[str, bool]:
    fd = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if os.fstat(fd).st_ino != _BTRFS_FIRST_FREE_OBJECTID:
            raise ValueError("not a subvolume root")
        info = fcntl.ioctl(fd, _BTRFS_IOC_GET_SUBVOL_INFO, bytes(504))
    finally:
        os.close(fd)
    # In btrfs_ioctl_get_subvol_info_args, flags and UUID follow the name and four u64s.
    flags, raw = struct.unpack_from("=Q16s", info, 288)
    identity = UUID(bytes=raw)
    if not identity.int:
        raise ValueError("missing snapshot uuid")
    return str(identity), bool(flags & _BTRFS_ROOT_SUBVOL_RDONLY)


@dataclass(frozen=True)
class Local:
    """Operator-owned paths and probes. Cooperating deletion must take the exclusive pin."""

    root: Path
    store: Path
    filesystem: Callable[[Path], str] = _filesystem
    subvolume: Callable[[Path], tuple[str, bool]] = _subvolume

    @contextmanager
    def pin(self, *, exclusive: bool = False) -> Iterator[None]:
        if not _safe(self.store) or not self.store.is_dir():
            raise Rejected("store path")
        fd = os.open(self.store, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
            fcntl.flock(fd, mode | fcntl.LOCK_NB)
            yield
        finally:
            os.close(fd)


def _safe(path: Path) -> bool:
    try:
        return path.is_absolute() and path.resolve() == path
    except (RuntimeError, OSError):
        return False


def _file(path: Path, label: str, issues: list[str]) -> bytes:
    try:
        if _safe(path) and path.is_file() and path.stat().st_nlink == 1:
            return path.read_bytes()
    except OSError:
        pass
    issues.append(label)
    return b""


def _object(data: bytes) -> dict[str, Any]:
    value = json.loads(data)
    if not isinstance(value, dict):
        raise ValueError("expected object")
    return value


async def _inspect(
    local: Local,
    bundle: Bundle,
    trial: Path,
    step: int,
    expected: Parent | None,
    store_id: str,
    filesystem: str,
) -> dict[str, Any]:
    issues: list[str] = []
    if not _safe(trial) or not trial.is_dir():
        raise Rejected("trial path")
    marker = _file(local.store / ".sprout-store-id", "marker", issues)
    if marker.strip() != store_id.encode():
        issues.append("marker")
    try:
        if local.filesystem(local.store) != filesystem:
            issues.append("filesystem")
    except (OSError, ValueError, subprocess.SubprocessError):
        issues.append("filesystem")
    config = _file(trial / "config.json", "config", issues)
    journal = _file(trial / "agent" / "trajectory.jsonl", "journal", issues)
    task = local.root / "inputs" / bundle.digest.removeprefix("sha256:")
    try:
        raw = _object(config)
        source = raw["task"]
        if (
            not isinstance(source, dict)
            or source.get("path") != str(task)
            or source.get("git_url") is not None
            or source.get("name") is not None
            or not _safe(task)
        ):
            issues.append("task path")
        if raw.get("trial_name") != trial.name:
            issues.append("trial name")
    except (KeyError, ValueError):
        issues.append("config")
    if not _safe(task):
        issues.append("task path")
    else:
        try:
            _verify(task, bundle.manifest["execution"])
        except (NotReady, OSError, ValueError):
            issues.append("task content")

    snapshot = expected.snapshot if expected else ""
    run = ""
    try:
        records = [_object(line) for line in journal.splitlines() if line.strip()]
        if not journal.endswith(b"\n"):
            issues.append("journal")
        starts = [r.get("run_id") for r in records if r.get("type") == "run.started"]
        if len(starts) != 1 or not isinstance(starts[0], str) or not starts[0].strip():
            issues.append("run")
        else:
            run = starts[0]
        stores = [r.get("store") for r in records if r.get("type") == "sandbox.created"]
        if stores != [str(local.store)]:
            issues.append("journal store")
        if any(r.get("type") == "snapshots.swept" for r in records):
            issues.append("swept")
        checkpoints = [r for r in records if r.get("type") == "checkpoint.captured"]
        matches = [r for r in checkpoints if type(r.get("step")) is int and r["step"] == step]
        if len(matches) != 1:
            issues.append("step")
        else:
            entry = matches[0]
            if entry.get("run_id") != run:
                issues.append("checkpoint run")
            if entry.get("captured") is not True:
                issues.append("uncaptured step")
            if expected and entry.get("snapshot_id") != expected.snapshot:
                issues.append("snapshot id")
            if not expected:
                snapshot = entry.get("snapshot_id", "")
        # Validate every path before core enumerates the entire journal.
        if any(
            not isinstance(sid, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", sid)
            or not _safe(local.store / "snapshots" / sid)
            or not _safe(config_path(local.store / "snapshots" / sid))
            for r in checkpoints
            if (sid := r.get("snapshot_id"))
        ):
            issues.append("snapshot id")
        elif journal:
            listing = await sprout.list_snapshots(trial, store=local.store)
            if listing.swept:
                issues.append("swept")
            if not any(
                item.step == step and item.snapshot_id == snapshot and item.resumable
                for item in listing.snapshots
            ):
                issues.append("unavailable checkpoint")
    except (OSError, ValueError, TypeError, sprout.SproutError):
        issues.append("journal")
    if not isinstance(snapshot, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", snapshot):
        raise Rejected(", ".join(dict.fromkeys([*issues, "snapshot id"])))
    path = local.store / "snapshots" / snapshot
    sidecar = _file(config_path(path), "sidecar", issues)
    uuid = ""
    if not _safe(path) or not path.is_dir():
        issues.append("missing snapshot")
    else:
        try:
            if local.filesystem(path) != filesystem:
                issues.append("filesystem")
            uuid, readonly = local.subvolume(path)
            uuid = str(UUID(uuid))
            if readonly is not True:
                issues.append("read-only")
        except (ValueError, OSError, subprocess.SubprocessError):
            issues.append("snapshot uuid")
        try:
            if not isinstance(_object(sidecar).get("config"), dict):
                raise ValueError
            read_config(path)
        except (ValueError, OSError):
            issues.append("sidecar")
    observed = dict(
        config=_digest(config),
        journal=_digest(journal),
        run=run,
        snapshot=snapshot,
        subvolume=uuid,
        sidecar=_digest(sidecar),
    )
    if expected:
        for field, value in observed.items():
            if value != getattr(expected, field):
                issues.append("snapshot uuid" if field == "subvolume" else field)
    if issues:
        raise Rejected(", ".join(dict.fromkeys(issues)))
    return observed
