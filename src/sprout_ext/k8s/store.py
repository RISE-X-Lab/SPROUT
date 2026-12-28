"""I4 offline ``SnapshotStore`` driver for Kubernetes chunked object-storage snapshots.

Maps logical opaque ``snapshot_id`` strings to ``manifests/<snapshot_id>.json`` objects in
S3-compatible object storage:
- ``present``: manifest says ``present`` and the referenced ``roots/<root>`` object exists.
- ``uploading``: manifest is registered with status ``uploading``.
- ``missing``: manifest (or its referenced root) is absent (HTTP 404).
Unreachable endpoints, authentication errors, or corrupt manifests raise ``SnapshotStoreError``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from pathlib import Path

from sprout._run.snapshot_store import SnapshotPresence, SnapshotStoreError
from sprout_ext.k8s.engine.format import (
    CorruptObject,
    SnapshotError,
    SnapshotManifest,
    is_valid_snapshot_id,
    manifest_key,
    root_key,
    validate_snapshot_id,
)
from sprout_ext.k8s.transport import (
    ObjectMissing,
    Store,
    StoreAuthError,
    StoreConfigError,
    StoreUnavailable,
    normalize_store_location,
)


class K8sSnapshotStore:
    """I4 ``SnapshotStore`` backed by S3-compatible chunked snapshot object storage."""

    def __init__(
        self,
        location: str | Path,
        *,
        endpoint_url: str | None = None,
        timeout: float = 15.0,
        retry_for: float = 5.0,
    ) -> None:
        if not isinstance(location, str):
            raise SnapshotStoreError(f"k8s snapshot store location must be a URI string, got {location!r}")
        try:
            self._location = normalize_store_location(location)
        except StoreConfigError as error:
            raise SnapshotStoreError(str(error)) from error
        self._endpoint_url = endpoint_url
        self._timeout = timeout
        self._retry_for = retry_for
        self._store: Store | None = None

    @property
    def backend(self) -> str:
        return "k8s"

    @property
    def location(self) -> str:
        return self._location

    def _client(self) -> Store:
        if self._store is None:
            try:
                self._store = Store(
                    self._location,
                    endpoint_url=self._endpoint_url,
                    timeout=self._timeout,
                    retry_for=self._retry_for,
                )
            except StoreConfigError as error:
                raise SnapshotStoreError(str(error)) from error
        return self._store

    def _check_one(self, client: Store, snapshot_id: str) -> SnapshotPresence:
        if not is_valid_snapshot_id(snapshot_id):
            return "missing"
        key = manifest_key(snapshot_id)
        try:
            raw = client.get(key)
        except ObjectMissing:
            return "missing"
        except (StoreUnavailable, StoreAuthError, SnapshotError) as error:
            raise SnapshotStoreError(
                f"failed to inspect snapshot {snapshot_id!r} at {self._location}: {error}"
            ) from error
        try:
            manifest = SnapshotManifest.decode(raw, expected_id=snapshot_id)
        except CorruptObject as error:
            raise SnapshotStoreError(
                f"corrupt manifest for {snapshot_id!r} at {self._location}: {error}"
            ) from error
        if manifest.status == "uploading":
            return "uploading"
        assert manifest.root is not None
        try:
            root_present = client.exists(root_key(manifest.root))
        except (StoreUnavailable, StoreAuthError, SnapshotError) as error:
            raise SnapshotStoreError(
                f"failed to verify root {manifest.root!r} for {snapshot_id!r} at {self._location}: {error}"
            ) from error
        return "present" if root_present else "missing"

    def _status_sync(self, snapshot_ids: Sequence[str]) -> dict[str, SnapshotPresence]:
        client = self._client()
        result: dict[str, SnapshotPresence] = {}
        for snapshot_id in snapshot_ids:
            if snapshot_id in result:
                continue
            result[snapshot_id] = self._check_one(client, snapshot_id)
        return result

    async def status(self, snapshot_ids: Sequence[str]) -> Mapping[str, SnapshotPresence]:
        """Look up presence of each logical ``snapshot_id`` in the remote object store."""
        return await asyncio.to_thread(self._status_sync, snapshot_ids)

    def _delete_sync(self, snapshot_id: str) -> None:
        validate_snapshot_id(snapshot_id)
        client = self._client()
        try:
            client.delete(manifest_key(snapshot_id))
        except (StoreUnavailable, StoreAuthError, SnapshotError) as error:
            raise SnapshotStoreError(
                f"failed to delete snapshot {snapshot_id!r} at {self._location}: {error}"
            ) from error

    async def delete(self, snapshot_id: str) -> None:
        """Idempotently unbind ``snapshot_id`` by deleting its manifest (shared packs remain for GC)."""
        validate_snapshot_id(snapshot_id)
        await asyncio.to_thread(self._delete_sync, snapshot_id)

    def close(self) -> None:
        """Close underlying HTTP connections, if opened."""
        if self._store is not None:
            self._store.close()
            self._store = None


def open_k8s_snapshot_store(location: str | Path | None) -> K8sSnapshotStore:
    """Entry-point opener registered under ``sprout.snapshot_stores`` as ``k8s``."""
    if location is None or (isinstance(location, str) and not location.strip()):
        raise SnapshotStoreError(
            "a k8s run whose journal does not name its store; pass --store <s3://bucket/prefix>"
        )
    if isinstance(location, Path):
        raise SnapshotStoreError(f"k8s snapshot store requires a URI (s3:// or http(s)://), got {location!r}")
    return K8sSnapshotStore(location)
