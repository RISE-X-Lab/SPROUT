"""I4 offline snapshot store contract, driver registry, and built-in Podman/btrfs driver.

Core queries and sweeps recorded trial snapshots exclusively through :class:`SnapshotStore`.
Extension drivers register in-process via :func:`register_snapshot_store` or via Python
entry points under the ``sprout.snapshot_stores`` group. Journal backend strings are never
interpreted as module import paths.
"""

from __future__ import annotations

import importlib.metadata
import re
import threading
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Literal, Protocol, cast, runtime_checkable

from sprout_sandbox import BtrfsStore
from sprout_sandbox.btrfs_store import config_path
from sprout_sandbox.podman_images import read_config

SnapshotPresence = Literal["present", "missing", "uploading"]
SNAPSHOT_STORE_ENTRY_POINT_GROUP = "sprout.snapshot_stores"
VALID_PRESENCE: frozenset[str] = frozenset({"present", "missing", "uploading"})
_BACKEND_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")


class SnapshotStoreError(RuntimeError):
    """A snapshot store backend is unknown, misconfigured, or unreachable."""


class UnknownSnapshotBackendError(SnapshotStoreError):
    """No snapshot store driver is registered for the requested backend name."""


@runtime_checkable
class SnapshotStore(Protocol):
    """Offline snapshot status lookup and idempotent deletion for one sandbox backend."""

    @property
    def backend(self) -> str: ...

    @property
    def location(self) -> Path | str:
        """Canonical store location (resolved ``Path`` for podman; normalized URI without trailing slash)."""
        ...

    async def status(self, snapshot_ids: Sequence[str]) -> Mapping[str, SnapshotPresence]: ...

    async def delete(self, snapshot_id: str) -> None: ...


SnapshotStoreOpener = Callable[[str | Path | None], SnapshotStore]


class PodmanSnapshotStore:
    """Built-in offline snapshot store backed by a local Podman btrfs store directory."""

    def __init__(self, location: str | Path) -> None:
        if isinstance(location, str) and not location.strip():
            raise SnapshotStoreError("podman store path must not be empty")
        self._location = Path(location).expanduser().resolve()
        self._btrfs: BtrfsStore | None = None

    @property
    def backend(self) -> str:
        return "podman"

    @property
    def location(self) -> Path:
        return self._location

    async def status(self, snapshot_ids: Sequence[str]) -> Mapping[str, SnapshotPresence]:
        """Return ``present`` for each snapshot whose subvolume and image config exist on disk."""
        result: dict[str, SnapshotPresence] = {}
        snapshots_dir = self._location / "snapshots"
        for snapshot_id in snapshot_ids:
            state: SnapshotPresence = "missing"
            if snapshot_id and "/" not in snapshot_id and snapshot_id not in (".", ".."):
                snapshot_path = snapshots_dir / snapshot_id
                if snapshot_path.is_dir():
                    try:
                        read_config(snapshot_path)
                    except (OSError, ValueError):
                        pass
                    else:
                        state = "present"
            result[snapshot_id] = state
        return result

    def existing_artifacts(self, snapshot_ids: Sequence[str]) -> list[str]:
        """Return snapshot IDs that still have a subvolume directory or config sidecar on disk."""
        snapshots_dir = self._location / "snapshots"
        remaining: list[str] = []
        for snapshot_id in snapshot_ids:
            if not snapshot_id or "/" in snapshot_id or snapshot_id in (".", ".."):
                continue
            snapshot_path = snapshots_dir / snapshot_id
            if snapshot_path.is_dir() or config_path(snapshot_path).exists():
                remaining.append(snapshot_id)
        return remaining

    def require_btrfs(self) -> BtrfsStore:
        """Validate the btrfs mount and return the underlying :class:`BtrfsStore`."""
        if self._btrfs is None:
            try:
                self._btrfs = BtrfsStore(self._location)
            except ValueError as error:
                raise SnapshotStoreError(str(error)) from error
        return self._btrfs

    async def delete(self, snapshot_id: str) -> None:
        """Idempotently delete ``snapshot_id`` and its config JSON from the btrfs store."""
        if not snapshot_id or "/" in snapshot_id or snapshot_id in (".", ".."):
            raise ValueError(f"invalid snapshot id: {snapshot_id!r}")
        btrfs = self.require_btrfs()
        path = btrfs.snapshots / snapshot_id
        if path.is_dir() or config_path(path).exists():
            await btrfs.delete_snapshot(snapshot_id)


def _open_podman_store(location: str | Path | None) -> SnapshotStore:
    if location is None or (isinstance(location, str) and not location.strip()):
        raise SnapshotStoreError(
            "a podman run whose journal does not name its store; pass --store <dir> "
            "(the store its subvolumes live in)"
        )
    return PodmanSnapshotStore(location)


_BUILTIN_OPENERS: dict[str, SnapshotStoreOpener] = {"podman": _open_podman_store}
_REGISTRY_LOCK = threading.Lock()
_REGISTRY: dict[str, SnapshotStoreOpener] = {}


def register_snapshot_store(backend: str, opener: SnapshotStoreOpener) -> None:
    """Register an in-process snapshot store ``opener`` for ``backend``."""
    if not isinstance(backend, str) or not _BACKEND_NAME_RE.fullmatch(backend):
        raise ValueError(f"invalid snapshot store backend name {backend!r}; expected ^[a-z0-9][a-z0-9._-]*$")
    if backend in _BUILTIN_OPENERS:
        raise ValueError(f"cannot override built-in snapshot store backend {backend!r}")
    if not callable(opener):
        raise TypeError("opener must be callable")
    with _REGISTRY_LOCK:
        _REGISTRY[backend] = opener


def unregister_snapshot_store(backend: str) -> None:
    """Remove an in-process snapshot store registration for ``backend``, if present."""
    with _REGISTRY_LOCK:
        _REGISTRY.pop(backend, None)


def _resolve_opener(backend: str) -> SnapshotStoreOpener:
    """Look up an opener by exact backend name; never dynamically import journal strings."""
    builtin = _BUILTIN_OPENERS.get(backend)
    if builtin is not None:
        return builtin
    with _REGISTRY_LOCK:
        registered = _REGISTRY.get(backend)
    if registered is not None:
        return registered
    matches = [
        ep
        for ep in importlib.metadata.entry_points(group=SNAPSHOT_STORE_ENTRY_POINT_GROUP)
        if ep.name == backend
    ]
    if not matches:
        raise UnknownSnapshotBackendError(f"unknown snapshot store backend {backend!r}")
    if len(matches) > 1:
        raise SnapshotStoreError(f"multiple snapshot store entry points registered for backend {backend!r}")
    try:
        loaded = matches[0].load()
    except Exception as error:  # noqa: BLE001 - surface broken entry points explicitly
        raise SnapshotStoreError(f"failed to load snapshot store backend {backend!r}: {error}") from error
    if not callable(loaded):
        raise SnapshotStoreError(f"snapshot store entry point for {backend!r} is not callable")
    return cast(SnapshotStoreOpener, loaded)


def open_snapshot_store(backend: str, location: str | Path | None) -> SnapshotStore:
    """Resolve ``backend`` and open a :class:`SnapshotStore` at ``location``."""
    opener = _resolve_opener(backend)
    try:
        store = opener(location)
    except SnapshotStoreError:
        raise
    except Exception as error:  # noqa: BLE001 - wrap driver configuration/open errors consistently
        raise SnapshotStoreError(f"failed to open snapshot store {backend!r}: {error}") from error
    if not isinstance(store, SnapshotStore):
        raise SnapshotStoreError(
            f"snapshot store driver for {backend!r} returned {type(store).__name__}, expected a SnapshotStore"
        )
    return store
