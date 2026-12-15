"""Reclaim Podman sandboxes that outlived their run. Snapshots are never reclaimed here.

:class:`PodmanClient` lists every managed container, network and rootfs subvolume without a pool,
and removes a sandbox's traces in teardown order: container, network, rootfs, run directory.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sprout_sandbox.btrfs_store import BtrfsStore, default_podman_store
from sprout_sandbox.podman_cli import default_podman_bin
from sprout_sandbox.podman_containers import MANAGED_LABEL, PID_LABEL, STORE_LABEL

_DURATION = re.compile(r"^(\d+(?:\.\d+)?)\s*([smhd])$")


def parse_duration(text: str) -> timedelta:
    """A number and a unit (``s``, ``m``, ``h`` or ``d``), such as ``30m``, as a timedelta.

    Raises ``ValueError`` for any other text."""
    match = _DURATION.match(text.strip().lower())
    if not match:
        raise ValueError("bad duration %r (use 30m, 24h, 7d)" % text)
    value, unit = float(match.group(1)), match.group(2)
    return timedelta(**{{"s": "seconds", "m": "minutes", "h": "hours", "d": "days"}[unit]: value})


def _pid_alive(pid: int | None) -> bool:
    """True if the process still exists. An unknown pid counts as alive.

    Reaping a sandbox that a live run still needs is worse than leaving a stale entry for the
    next pass."""
    if not pid:
        return True
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # exists, owned by someone else
    except (TypeError, ValueError):
        return True  # a pid value that is not a number


def _parse_pid(value: object) -> int | None:
    """Parse a positive integer PID from a container or network label, or return ``None``."""
    if isinstance(value, str) and value.isdigit():
        parsed = int(value)
        return parsed if parsed > 0 else None
    return None


class PodmanClient:
    """The podman backend's sandboxes, listed and removed without a pool.

    A sandbox is a container, a network, a rootfs subvolume and a run directory. The client finds
    them when the container is gone too: a rootfs in one of ``stores``, a network by the pool's
    labels. A host without podman has nothing to list."""

    def __init__(self, podman_bin: str | None = None, stores: Iterable[str] = ()) -> None:
        self.podman_bin = podman_bin or default_podman_bin()
        self.stores = sorted({str(Path(store).expanduser().resolve()) for store in stores})
        self._discovered_stores: set[str] = set()

    def _podman(self, *args: str) -> str | None:
        """stdout of a podman command, or ``None`` (with stderr reported) when it failed."""
        try:
            completed = subprocess.run([self.podman_bin, *args], capture_output=True, text=True, timeout=120)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if completed.returncode != 0:
            if completed.stderr.strip():
                print("podman %s: %s" % (args[0], completed.stderr.strip().splitlines()[-1]), file=sys.stderr)
            return None
        return completed.stdout

    def list_sandboxes(self) -> list[dict[str, Any]]:
        """Every managed container, every sandbox network, and every rootfs in a known store.

        A network appears only when no container of the same name is listed, and a rootfs
        appears only when neither its container nor its network is listed."""
        result = self._containers()
        seen = {item["id"] for item in result}
        # A network left without its container keeps the pool's labels (including ``sprout.pid``
        # and ``sprout.store``), so list networks before unlabeled rootfs directories.
        for network in self._networks():
            if network["name"] not in seen:
                seen.add(network["name"])
                created = _parse_ts(network["created"])
                result.append(
                    {
                        "id": network["name"],
                        "created_at": created.isoformat() if created else None,
                        "names": [],
                        "pid": network["pid"],
                    }
                )
        # A rootfs whose container and network are both gone has no label to find it by, so each
        # known store is searched.
        for store in sorted(set(self.stores) | self._discovered_stores):
            directory = Path(store) / "sandboxes"
            if not directory.is_dir():
                continue
            for rootfs in sorted(directory.iterdir()):
                if not rootfs.is_dir() or rootfs.name in seen:
                    continue
                seen.add(rootfs.name)
                result.append(
                    {
                        "id": rootfs.name,
                        "created_at": datetime.fromtimestamp(rootfs.stat().st_mtime, tz=UTC).isoformat(),
                        "names": [],
                        "pid": None,
                    }
                )
        return result

    def _networks(self) -> list[dict[str, Any]]:
        """The sandbox networks podman holds -- name, store, owner pid, creation time."""
        raw = self._podman("network", "ls", "--filter", "label=" + MANAGED_LABEL, "--format", "json")
        try:
            items = json.loads(raw or "[]")
        except ValueError:
            return []
        result: list[dict[str, Any]] = []
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict) or not item.get("name"):
                continue
            labels = item.get("labels") or {}
            store = labels.get(STORE_LABEL)
            if isinstance(store, str) and store:
                self._discovered_stores.add(str(Path(store).expanduser().resolve()))
            result.append(
                {
                    "name": item["name"],
                    "store": store,
                    "pid": _parse_pid(labels.get(PID_LABEL)),
                    "created": item.get("created"),
                }
            )
        return result

    def _containers(self) -> list[dict[str, Any]]:
        raw = self._podman("ps", "-a", "--filter", "label=" + MANAGED_LABEL, "--format", "json")
        try:
            items = json.loads(raw or "[]")
        except ValueError:
            return []
        result: list[dict[str, Any]] = []
        for item in items if isinstance(items, list) else []:
            names = item.get("Names") or []
            if not names:
                continue
            created = item.get("Created")
            labels = item.get("Labels") or {}
            store = labels.get(STORE_LABEL)
            if isinstance(store, str) and store:
                self._discovered_stores.add(str(Path(store).expanduser().resolve()))
            result.append(
                {
                    "id": names[0],
                    "created_at": (
                        datetime.fromtimestamp(created, tz=UTC).isoformat()
                        if isinstance(created, (int, float))
                        else None
                    ),
                    # The pool names every container here, so none is a
                    # deliberately named artifact.
                    "names": [],
                    "pid": _parse_pid(labels.get(PID_LABEL)),
                }
            )
        return result

    def leftovers(self, sandbox_id: str) -> list[str]:
        """What of a sandbox still exists: its container, its network, a rootfs in a known store.

        It writes nothing to stderr, because most sandboxes asked about are already gone. A podman
        that cannot run gives an ``unknown`` entry, never an empty answer: "nothing left" must be shown."""
        found = []
        for kind in ("container", "network"):
            try:
                code = subprocess.run(
                    [self.podman_bin, kind, "exists", sandbox_id], capture_output=True, timeout=120
                ).returncode
            except (OSError, subprocess.TimeoutExpired) as error:
                found.append("unknown (%s exists: %s)" % (kind, error))
                continue
            if code == 0:
                found.append(kind)
            elif code != 1:
                found.append("unknown (%s exists exited %d)" % (kind, code))
        found += [
            "rootfs in %s" % store
            for store in self.stores
            if (Path(store) / "sandboxes" / sandbox_id).exists()
        ]
        return found

    def delete_sandbox(self, sandbox_id: str) -> bool:
        """Remove the sandbox's container, network, rootfs and run directory.

        True if the container, the network and the rootfs are gone afterwards."""
        raw = self._podman("inspect", "--type", "container", "--format", "json", sandbox_id)
        if raw is None:
            if any(item["id"] == sandbox_id for item in self._containers()):
                return False  # still listed but not inspectable: not reclaimed, and not claimed to be
            # No container is left. The rootfs can be in a known store or in the store that the
            # network's label names, and the run directory is under <store>/run/<sandbox_id>.
            known = sorted(
                set(self.stores)
                | self._discovered_stores
                | {
                    network["store"]
                    for network in self._networks()
                    if network["name"] == sandbox_id and network["store"]
                }
            )
            stores = [store for store in known if (Path(store) / "sandboxes" / sandbox_id).is_dir()]
            return self._discard_traces(
                sandbox_id, stores, [str(Path(store) / "run" / sandbox_id) for store in known]
            )
        # The container's store label locates the rest of the sandbox. Removal then follows the
        # pool's own teardown order: container, network, rootfs, run directory.
        [info] = json.loads(raw)
        store = ((info.get("Config") or {}).get("Labels") or {}).get(STORE_LABEL)
        if self._podman("rm", "-f", sandbox_id) is None:
            return False
        run_dirs = [str(Path(store) / "run" / sandbox_id)] if store else []
        return self._discard_traces(sandbox_id, [store] if store else [], run_dirs)

    def _discard_traces(self, sandbox_id: str, stores: list[str], run_dirs: list[str]) -> bool:
        """Remove the sandbox's network, its rootfs in each of ``stores``, and its ``run`` directories.

        True if the network and each rootfs are gone afterwards."""
        # A sandbox of an older pool has no network of its own. ``network exists`` then fails
        # without output, so it counts as gone.
        reclaimed = (
            self._podman("network", "exists", sandbox_id) is None
            or self._podman("network", "rm", sandbox_id) is not None
        )
        for store in stores:
            try:
                btrfs = BtrfsStore(store)
                asyncio.run(btrfs.discard_rootfs(btrfs.sandboxes / sandbox_id, podman_bin=self.podman_bin))
            except Exception as error:  # noqa: BLE001 - the container is gone, so say what is left
                print(
                    "%s: container removed but its rootfs in %s was not: %s" % (sandbox_id, store, error),
                    file=sys.stderr,
                )
                reclaimed = False
        for directory in run_dirs:
            shutil.rmtree(directory, ignore_errors=True)
        return reclaimed


def _parse_ts(text: object) -> datetime | None:
    if not text or not isinstance(text, str):
        return None
    candidate = text.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


@dataclass(frozen=True)
class ReapEntry:
    """One sandbox considered by ``reap_sandboxes``: planned for deletion or kept, with its reason."""

    sandbox_id: str
    reason: str
    pid: int | None = None


@dataclass(frozen=True)
class ReapResult:
    """Outcome of planning and optionally deleting orphaned Podman sandboxes."""

    planned: tuple[ReapEntry, ...]
    kept: tuple[ReapEntry, ...]
    deleted: tuple[str, ...]
    failed: tuple[str, ...]
    dry_run: bool


def reap_sandboxes(
    *,
    store: str | Path | None = None,
    podman_bin: str | None = None,
    older_than: timedelta | None = None,
    dry_run: bool = False,
    now: datetime | None = None,
) -> ReapResult:
    """Reclaim sandboxes whose owner process has exited, keeping live and unknown-owner ones.

    Unknown-owner sandboxes are reclaimed only when ``older_than`` is set and their timestamp is at
    or before ``now - older_than``. Snapshots are never deleted.
    """
    stores = [str(Path(store).expanduser())] if store is not None else [default_podman_store()]
    client = PodmanClient(podman_bin=podman_bin, stores=stores)
    current = now if now is not None else datetime.now(UTC)
    cutoff = current - older_than if older_than is not None else None

    planned: list[ReapEntry] = []
    kept: list[ReapEntry] = []
    for sandbox in client.list_sandboxes():
        sandbox_id = str(sandbox["id"])
        pid = sandbox.get("pid")
        if isinstance(pid, int) and not isinstance(pid, bool):
            if _pid_alive(pid):
                kept.append(ReapEntry(sandbox_id, f"owner pid {pid} is alive", pid=pid))
            else:
                planned.append(ReapEntry(sandbox_id, f"owner pid {pid} is gone", pid=pid))
            continue
        if cutoff is None:
            kept.append(ReapEntry(sandbox_id, "owner unknown (pass --older-than to reclaim)"))
            continue
        created = _parse_ts(sandbox.get("created_at"))
        if created is not None and created <= cutoff:
            planned.append(ReapEntry(sandbox_id, f"owner unknown, created {sandbox.get('created_at')}"))
        else:
            kept.append(ReapEntry(sandbox_id, "owner unknown (younger than cutoff)"))

    deleted: list[str] = []
    failed: list[str] = []
    if not dry_run:
        for entry in planned:
            if client.delete_sandbox(entry.sandbox_id):
                deleted.append(entry.sandbox_id)
            else:
                failed.append(entry.sandbox_id)

    return ReapResult(
        planned=tuple(planned),
        kept=tuple(kept),
        deleted=tuple(deleted),
        failed=tuple(failed),
        dry_run=dry_run,
    )
