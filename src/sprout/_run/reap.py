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


def _normalize_store(value: object) -> str | None:
    """Canonicalize a non-empty store path label, or return ``None``."""
    if isinstance(value, str) and value:
        return str(Path(value).expanduser().resolve())
    return None


@dataclass(frozen=True)
class _PodmanResult:
    returncode: int | None
    stdout: str = ""
    stderr: str = ""
    missing_binary: bool = False


class PodmanClient:
    """The podman backend's sandboxes, listed and removed without a pool.

    A sandbox is a container, a network, a rootfs subvolume and a run directory. The client finds
    them when the container is gone too: a rootfs in one of ``stores``, a network by the pool's
    labels. A host without podman has nothing to list."""

    def __init__(
        self,
        podman_bin: str | None = None,
        stores: Iterable[str] = (),
        *,
        discover_stores: bool = True,
    ) -> None:
        self.podman_bin = podman_bin or default_podman_bin()
        self.stores = sorted({str(Path(store).expanduser().resolve()) for store in stores})
        self._discover_stores = discover_stores
        self._discovered_stores: set[str] = set()
        self.inventory_failed = False

    def _run_podman(self, *args: str) -> _PodmanResult:
        try:
            completed = subprocess.run([self.podman_bin, *args], capture_output=True, text=True, timeout=120)
        except FileNotFoundError:
            return _PodmanResult(returncode=None, missing_binary=True)
        except (OSError, subprocess.TimeoutExpired) as error:
            return _PodmanResult(returncode=None, stderr=str(error))
        return _PodmanResult(
            returncode=completed.returncode, stdout=completed.stdout, stderr=completed.stderr
        )

    def _podman(self, *args: str) -> str | None:
        """stdout of a podman command, or ``None`` (with stderr reported) when it failed."""
        result = self._run_podman(*args)
        if result.returncode != 0:
            if result.stderr.strip():
                print("podman %s: %s" % (args[0], result.stderr.strip().splitlines()[-1]), file=sys.stderr)
            return None
        return result.stdout

    def _matches_store(self, store: str | None) -> bool:
        return self._discover_stores or (store is not None and store in self.stores)

    def list_sandboxes(self) -> list[dict[str, Any]]:
        """Every managed container, every sandbox network, and every rootfs in a known store.

        A network appears only when no container of the same name is listed, and a rootfs
        appears only when both listings succeeded and neither container nor network matched."""
        containers = self._containers()
        networks = self._networks()
        self.inventory_failed = containers is None or networks is None
        result: list[dict[str, Any]] = []
        seen: set[str] = set()
        for container in containers or []:
            seen.add(container["id"])
            if self._matches_store(container["store"]):
                result.append({k: v for k, v in container.items() if k != "store"})
        # A network left without its container keeps the pool's labels (including ``sprout.pid``
        # and ``sprout.store``), so list networks before unlabeled rootfs directories.
        for network in networks or []:
            if network["name"] not in seen:
                seen.add(network["name"])
                if not self._matches_store(network["store"]):
                    continue
                created = _parse_ts(network["created"])
                result.append(
                    {
                        "id": network["name"],
                        "created_at": created.isoformat() if created else None,
                        "names": [],
                        "pid": network["pid"],
                    }
                )
        # Skip unlabeled rootfs discovery if container or network listing failed, so a live
        # sandbox cannot be misclassified as ownerless.
        if not self.inventory_failed:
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

    def _networks(self) -> list[dict[str, Any]] | None:
        """The sandbox networks podman holds -- name, store, owner pid, creation time."""
        raw = self._podman("network", "ls", "--filter", "label=" + MANAGED_LABEL, "--format", "json")
        if raw is None:
            return None
        try:
            items = json.loads(raw or "[]")
        except ValueError:
            return None
        if not isinstance(items, list):
            return None
        result: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict) or not item.get("name"):
                continue
            labels = item.get("labels") or {}
            store = _normalize_store(labels.get(STORE_LABEL))
            if self._discover_stores and store:
                self._discovered_stores.add(store)
            result.append(
                {
                    "name": item["name"],
                    "store": store,
                    "pid": _parse_pid(labels.get(PID_LABEL)),
                    "created": item.get("created"),
                }
            )
        return result

    def _containers(self) -> list[dict[str, Any]] | None:
        raw = self._podman("ps", "-a", "--filter", "label=" + MANAGED_LABEL, "--format", "json")
        if raw is None:
            return None
        try:
            items = json.loads(raw or "[]")
        except ValueError:
            return None
        if not isinstance(items, list):
            return None
        result: list[dict[str, Any]] = []
        for item in items:
            names = item.get("Names") or []
            if not names:
                continue
            created = item.get("Created")
            labels = item.get("Labels") or {}
            store = _normalize_store(labels.get(STORE_LABEL))
            if self._discover_stores and store:
                self._discovered_stores.add(store)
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
                    "store": store,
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
        reclaimed, _ = self._delete_sandbox(sandbox_id, protect_live_owner=False)
        return reclaimed

    def _delete_sandbox(self, sandbox_id: str, *, protect_live_owner: bool) -> tuple[bool, int | None]:
        """Remove one sandbox; return ``(reclaimed, live_owner_pid)``."""
        inspect = self._run_podman("inspect", "--type", "container", "--format", "json", sandbox_id)
        if inspect.missing_binary:
            stores = [store for store in self.stores if (Path(store) / "sandboxes" / sandbox_id).is_dir()]
            return (
                self._discard_traces(
                    sandbox_id, stores, [str(Path(store) / "run" / sandbox_id) for store in self.stores]
                ),
                None,
            )
        if inspect.returncode != 0:
            if inspect.stderr.strip():
                print("podman inspect: %s" % inspect.stderr.strip().splitlines()[-1], file=sys.stderr)
            containers = self._containers()
            if containers is None or any(item["id"] == sandbox_id for item in containers):
                return False, None
            networks = self._networks()
            if networks is None:
                return False, None
            if protect_live_owner:
                for network in networks:
                    pid = network["pid"]
                    if network["name"] == sandbox_id and isinstance(pid, int) and _pid_alive(pid):
                        return False, pid
            # No container is left. The rootfs can be in a known store or in the store that the
            # network's label names, and the run directory is under <store>/run/<sandbox_id>.
            network_stores = (
                {
                    network["store"]
                    for network in networks
                    if network["name"] == sandbox_id and network["store"]
                }
                if self._discover_stores
                else set()
            )
            known = sorted(set(self.stores) | self._discovered_stores | network_stores)
            stores = [store for store in known if (Path(store) / "sandboxes" / sandbox_id).is_dir()]
            return (
                self._discard_traces(
                    sandbox_id, stores, [str(Path(store) / "run" / sandbox_id) for store in known]
                ),
                None,
            )
        # The container's labels identify its owner and store. Removal then follows the
        # pool's own teardown order: container, network, rootfs, run directory.
        [info] = json.loads(inspect.stdout)
        labels = (info.get("Config") or {}).get("Labels") or {}
        if protect_live_owner:
            observed_pid = _parse_pid(labels.get(PID_LABEL))
            if observed_pid is not None and _pid_alive(observed_pid):
                return False, observed_pid
        store = _normalize_store(labels.get(STORE_LABEL))
        if self._podman("rm", "-f", sandbox_id) is None:
            return False, None
        run_dirs = [str(Path(store) / "run" / sandbox_id)] if store else []
        return self._discard_traces(sandbox_id, [store] if store else [], run_dirs), None

    def _discard_traces(self, sandbox_id: str, stores: list[str], run_dirs: list[str]) -> bool:
        """Remove the sandbox's network, its rootfs in each of ``stores``, and its ``run`` directories.

        True if the network and each rootfs are gone afterwards."""
        # ``network exists`` exits 0 when present and 1 when absent; any other status is a lookup error.
        probe = self._run_podman("network", "exists", sandbox_id)
        if probe.missing_binary or probe.returncode == 1:
            reclaimed = True
        elif probe.returncode == 0:
            reclaimed = self._podman("network", "rm", sandbox_id) is not None
        else:
            if probe.stderr.strip():
                print("podman network: %s" % probe.stderr.strip().splitlines()[-1], file=sys.stderr)
            reclaimed = False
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
    inventory_failed: bool = False


def reap_sandboxes(
    *,
    store: str | Path | None = None,
    podman_bin: str | None = None,
    older_than: timedelta | None = None,
    dry_run: bool = False,
) -> ReapResult:
    """Reclaim sandboxes whose owner process has exited, keeping live and unknown-owner ones.

    Unknown-owner sandboxes are reclaimed only when ``older_than`` is set and their timestamp is at
    or before ``datetime.now(UTC) - older_than``. Snapshots are never deleted.
    """
    stores = [str(Path(store).expanduser())] if store is not None else [default_podman_store()]
    client = PodmanClient(podman_bin=podman_bin, stores=stores, discover_stores=store is None)
    cutoff = datetime.now(UTC) - older_than if older_than is not None else None

    planned: list[ReapEntry] = []
    kept: list[ReapEntry] = []
    for sandbox in client.list_sandboxes():
        sandbox_id = str(sandbox["id"])
        pid = sandbox.get("pid")
        if isinstance(pid, int):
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

    final_planned: list[ReapEntry] = []
    deleted: list[str] = []
    failed: list[str] = []
    if dry_run:
        final_planned = planned
    else:
        for entry in planned:
            reclaimed, live_pid = client._delete_sandbox(entry.sandbox_id, protect_live_owner=True)
            if live_pid is not None:
                kept.append(ReapEntry(entry.sandbox_id, f"owner pid {live_pid} is alive", pid=live_pid))
                continue
            final_planned.append(entry)
            if reclaimed:
                deleted.append(entry.sandbox_id)
            else:
                failed.append(entry.sandbox_id)

    return ReapResult(
        planned=tuple(final_planned),
        kept=tuple(kept),
        deleted=tuple(deleted),
        failed=tuple(failed),
        dry_run=dry_run,
        inventory_failed=client.inventory_failed,
    )
