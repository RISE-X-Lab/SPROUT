"""Helpers for the large tests on the real podman, btrfs-progs and btrfs store of this host.

``Leftovers`` takes stock of a store and of the containers and networks owned by this test run
(matching ``sprout.managed=1``, ``sprout.store=<store>`` and ``sprout.pid``), so ``remove_leftovers``
only deletes resources created by the test and never touches other experiments on a shared host.
``shell`` and ``checked`` run a command in a sandbox through ``podman exec``.
"""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import AsyncIterator, Collection
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

from sprout_sandbox import BtrfsStore, Sandbox
from sprout_sandbox.podman_cli import default_podman_bin
from sprout_sandbox.podman_containers import MANAGED_LABEL, PID_LABEL, STORE_LABEL, PodmanContainers
from sprout_sandbox.podman_images import image_info

#: The image of most large tests. The first run pulls it and extracts its base, which stays in the store.
LIVE_IMAGE = "docker.io/library/python:3.11-slim"


def podman(*args: str, stdin: str | None = None) -> str:
    """The stdout of the podman that the pool runs, with ``args``. Raises if it exits non-zero."""
    completed = subprocess.run(
        [default_podman_bin(), *args], input=stdin, capture_output=True, text=True, check=True, timeout=1800
    )
    return completed.stdout


def _store_containers(store: Path) -> list[tuple[str, str | None]]:
    """``(name, pid_label)`` for every sprout-managed container associated with ``store``."""
    raw = podman(
        "ps",
        "-a",
        "--filter",
        "label=" + MANAGED_LABEL,
        "--filter",
        "label=%s=%s" % (STORE_LABEL, store.resolve()),
        "--format",
        "json",
    )
    items = json.loads(raw or "[]")
    found: list[tuple[str, str | None]] = []
    for item in items if isinstance(items, list) else []:
        names = item.get("Names") or []
        if names:
            found.append((names[0], (item.get("Labels") or {}).get(PID_LABEL)))
    return found


def owned_containers(store: Path, pids: Collection[int]) -> set[str]:
    """Names of sprout-managed containers on ``store`` whose ``sprout.pid`` is in ``pids``."""
    wanted = {str(pid) for pid in pids}
    return {name for name, pid in _store_containers(store) if pid in wanted}


def owned_networks(store: Path, pids: Collection[int]) -> set[str]:
    """Names of sprout-managed networks on ``store`` whose ``sprout.pid`` is in ``pids``."""
    wanted = {str(pid) for pid in pids}
    raw = podman(
        "network",
        "ls",
        "--filter",
        "label=" + MANAGED_LABEL,
        "--filter",
        "label=%s=%s" % (STORE_LABEL, store.resolve()),
        "--format",
        "json",
    )
    items = json.loads(raw or "[]")
    found: set[str] = set()
    for item in items if isinstance(items, list) else []:
        name = item.get("name")
        pid = (item.get("labels") or {}).get(PID_LABEL)
        if name and pid in wanted:
            found.add(name)
    return found


def entries(directory: Path) -> set[str]:
    """The names in ``directory``, or none if it does not exist."""
    return {path.name for path in directory.iterdir()} if directory.is_dir() else set()


@dataclass(frozen=True)
class Leftovers:
    """What exists now for this test: owned containers and networks, plus store directories."""

    containers: frozenset[str]
    networks: frozenset[str]
    sandboxes: frozenset[str]
    snapshots: frozenset[str]
    runs: frozenset[str]

    @classmethod
    def now(cls, store: Path, *, pids: Collection[int] | None = None) -> Leftovers:
        owner_pids = (os.getpid(),) if pids is None else tuple(pids)
        return cls(
            containers=frozenset(owned_containers(store, owner_pids)),
            networks=frozenset(owned_networks(store, owner_pids)),
            sandboxes=frozenset(entries(store / "sandboxes")),
            snapshots=frozenset(entries(store / "snapshots")),
            runs=frozenset(entries(store / "run")),
        )

    def appeared_since(self, earlier: Leftovers) -> Leftovers:
        """What exists now and did not exist at ``earlier``."""
        return Leftovers(
            containers=self.containers - earlier.containers,
            networks=self.networks - earlier.networks,
            sandboxes=self.sandboxes - earlier.sandboxes,
            snapshots=self.snapshots - earlier.snapshots,
            runs=self.runs - earlier.runs,
        )


def nothing() -> Leftovers:
    """No container, network, sandbox, snapshot or run directory."""
    empty: frozenset[str] = frozenset()
    return Leftovers(containers=empty, networks=empty, sandboxes=empty, snapshots=empty, runs=empty)


async def remove_leftovers(store: Path, earlier: Leftovers, *, pids: Collection[int] | None = None) -> None:
    """Remove only the containers, networks, sandboxes and snapshots created by ``pids`` after ``earlier``."""
    owner_pids = (os.getpid(),) if pids is None else tuple(pids)
    wanted = {str(pid) for pid in owner_pids}
    appeared = Leftovers.now(store, pids=owner_pids).appeared_since(earlier)
    foreign_sandboxes = {name for name, pid in _store_containers(store) if pid not in wanted}
    own_sandboxes = {
        entry.removesuffix(".json")
        for entry in appeared.sandboxes
        if entry.removesuffix(".json") not in foreign_sandboxes
    }
    btrfs_store = BtrfsStore(store)
    containers = PodmanContainers(btrfs_store, default_podman_bin(), store / "run", 120.0)
    for sandbox_id in sorted(appeared.containers | appeared.networks | own_sandboxes):
        await containers.discard(sandbox_id)
    for snapshot_id in sorted(appeared.snapshots):
        if snapshot_id.endswith(".json"):
            continue
        if any(snapshot_id.startswith(foreign + "-") for foreign in foreign_sandboxes):
            continue
        if (store / "snapshots" / snapshot_id).is_dir():
            await btrfs_store.delete_snapshot(snapshot_id)


async def shell(sandbox: Sandbox, command: str) -> tuple[str, int]:
    """The stdout and the exit code of ``command``, run in ``sandbox`` via ``podman exec``."""
    outcome = await sandbox.exec(command, timeout=30)
    assert not outcome.timed_out, command
    return outcome.stdout, outcome.exit_code


async def checked(sandbox: Sandbox, command: str) -> str:
    """The stdout of ``command``, stripped. Raises ``AssertionError`` with stderr unless it exits 0."""
    outcome = await sandbox.exec(command, timeout=30)
    assert not outcome.timed_out and outcome.exit_code == 0, (
        command,
        outcome.exit_code,
        outcome.stdout,
        outcome.stderr,
    )
    return outcome.stdout.strip()


async def image_id(image: str) -> str:
    """The id of the local image ``image``, the name of its base in a store."""
    record = await image_info(image, podman_bin=default_podman_bin())
    return str(record["Id"])


@asynccontextmanager
async def built_image(tag: str, dockerfile: str, *, context: Path, store: Path) -> AsyncIterator[str]:
    """The local image ``tag``, built from ``dockerfile``. Its base and the image go after the block."""
    podman("build", "-q", "-t", tag, "-f", "-", str(context), stdin=dockerfile)
    try:
        yield tag
    finally:
        base_store = BtrfsStore(store)
        await base_store.discard(base_store.bases / await image_id(tag))
        subprocess.run([default_podman_bin(), "rmi", "-f", tag], capture_output=True, timeout=300)
