"""XFS clone, chunked object upload, and lazy FUSE restore engine for Kubernetes sandboxes.

Exports are resolved lazily via PEP 562 ``__getattr__`` so importing low-level modules like
``sprout_ext.k8s.engine.format`` from ``sprout_ext.k8s.transport`` never triggers eager
imports of transport-dependent modules (avoiding circular imports).
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .branch import LazyDisk, RemoteSnapshot, mount_overlay
    from .format import (
        CHUNK_SIZE,
        FORMAT_VERSION,
        IMAGE_CHUNK_SIZE,
        MANIFEST_VERSION,
        PACK_LIMIT,
        SEGMENT_CHUNKS,
        CorruptObject,
        Root,
        SnapshotError,
        SnapshotManifest,
        image_manifest_key,
        is_valid_root_digest,
        is_valid_snapshot_id,
        manifest_key,
        pack_key,
        root_key,
        validate_snapshot_id,
    )
    from .freezer import FreezeFailed, Freezer, Timing, WriteLost
    from .publisher import ChunkIndex, DiskTable, Published, Publisher, load_root, load_table
    from .reader import ChunkReader, check_packs
    from .sandbox import Durable, SandboxDisk, StepResult, VolumeFull, format_disk

_EXPORTS: dict[str, tuple[str, str]] = {
    "CHUNK_SIZE": ("sprout_ext.k8s.engine.format", "CHUNK_SIZE"),
    "ChunkIndex": ("sprout_ext.k8s.engine.publisher", "ChunkIndex"),
    "ChunkReader": ("sprout_ext.k8s.engine.reader", "ChunkReader"),
    "CorruptObject": ("sprout_ext.k8s.engine.format", "CorruptObject"),
    "DiskTable": ("sprout_ext.k8s.engine.publisher", "DiskTable"),
    "Durable": ("sprout_ext.k8s.engine.sandbox", "Durable"),
    "FORMAT_VERSION": ("sprout_ext.k8s.engine.format", "FORMAT_VERSION"),
    "FreezeFailed": ("sprout_ext.k8s.engine.freezer", "FreezeFailed"),
    "Freezer": ("sprout_ext.k8s.engine.freezer", "Freezer"),
    "IMAGE_CHUNK_SIZE": ("sprout_ext.k8s.engine.format", "IMAGE_CHUNK_SIZE"),
    "LazyDisk": ("sprout_ext.k8s.engine.branch", "LazyDisk"),
    "MANIFEST_VERSION": ("sprout_ext.k8s.engine.format", "MANIFEST_VERSION"),
    "PACK_LIMIT": ("sprout_ext.k8s.engine.format", "PACK_LIMIT"),
    "Published": ("sprout_ext.k8s.engine.publisher", "Published"),
    "Publisher": ("sprout_ext.k8s.engine.publisher", "Publisher"),
    "RemoteSnapshot": ("sprout_ext.k8s.engine.branch", "RemoteSnapshot"),
    "Root": ("sprout_ext.k8s.engine.format", "Root"),
    "SEGMENT_CHUNKS": ("sprout_ext.k8s.engine.format", "SEGMENT_CHUNKS"),
    "SandboxDisk": ("sprout_ext.k8s.engine.sandbox", "SandboxDisk"),
    "SnapshotError": ("sprout_ext.k8s.engine.format", "SnapshotError"),
    "SnapshotManifest": ("sprout_ext.k8s.engine.format", "SnapshotManifest"),
    "StepResult": ("sprout_ext.k8s.engine.sandbox", "StepResult"),
    "Timing": ("sprout_ext.k8s.engine.freezer", "Timing"),
    "VolumeFull": ("sprout_ext.k8s.engine.sandbox", "VolumeFull"),
    "WriteLost": ("sprout_ext.k8s.engine.freezer", "WriteLost"),
    "check_packs": ("sprout_ext.k8s.engine.reader", "check_packs"),
    "format_disk": ("sprout_ext.k8s.engine.sandbox", "format_disk"),
    "image_manifest_key": ("sprout_ext.k8s.engine.format", "image_manifest_key"),
    "is_valid_root_digest": ("sprout_ext.k8s.engine.format", "is_valid_root_digest"),
    "is_valid_snapshot_id": ("sprout_ext.k8s.engine.format", "is_valid_snapshot_id"),
    "load_root": ("sprout_ext.k8s.engine.publisher", "load_root"),
    "load_table": ("sprout_ext.k8s.engine.publisher", "load_table"),
    "manifest_key": ("sprout_ext.k8s.engine.format", "manifest_key"),
    "mount_overlay": ("sprout_ext.k8s.engine.branch", "mount_overlay"),
    "pack_key": ("sprout_ext.k8s.engine.format", "pack_key"),
    "root_key": ("sprout_ext.k8s.engine.format", "root_key"),
    "validate_snapshot_id": ("sprout_ext.k8s.engine.format", "validate_snapshot_id"),
}

__all__ = (
    "CHUNK_SIZE",
    "ChunkIndex",
    "ChunkReader",
    "CorruptObject",
    "DiskTable",
    "Durable",
    "FORMAT_VERSION",
    "FreezeFailed",
    "Freezer",
    "IMAGE_CHUNK_SIZE",
    "LazyDisk",
    "MANIFEST_VERSION",
    "PACK_LIMIT",
    "Published",
    "Publisher",
    "RemoteSnapshot",
    "Root",
    "SEGMENT_CHUNKS",
    "SandboxDisk",
    "SnapshotError",
    "SnapshotManifest",
    "StepResult",
    "Timing",
    "VolumeFull",
    "WriteLost",
    "check_packs",
    "format_disk",
    "image_manifest_key",
    "is_valid_root_digest",
    "is_valid_snapshot_id",
    "load_root",
    "load_table",
    "manifest_key",
    "mount_overlay",
    "pack_key",
    "root_key",
    "validate_snapshot_id",
)


def __getattr__(name: str) -> Any:
    target = _EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr_name = target
    value = getattr(importlib.import_module(mod_name), attr_name)
    globals()[name] = value
    return value
