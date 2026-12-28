"""I3 Node Snapshot Agent (DaemonSet service) managing per-node XFS disks and FUSE restores.

Each Kubernetes worker node runs one ``NodeSnapshotAgent`` with access to its local XFS volume.
It prepares writable overlayfs rootfs directories for fresh or resumed sandboxes, takes fast
per-step XFS clones with immediate opaque ``snapshot_id`` assignment, publishes chunked packs,
roots, and logical manifests in the background, flushes pending uploads, and cleans up disks.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import shutil
import socket
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import unquote
from uuid import uuid4

from sprout_ext.k8s.engine.blockdev import mount_disk_file, unmount
from sprout_ext.k8s.engine.branch import LazyDisk, RemoteSnapshot, mount_overlay
from sprout_ext.k8s.engine.format import (
    IMAGE_CHUNK_SIZE,
    SnapshotError,
    SnapshotManifest,
    image_manifest_key,
    is_valid_root_digest,
    manifest_key,
    validate_snapshot_id,
)
from sprout_ext.k8s.engine.freezer import WriteLost
from sprout_ext.k8s.engine.publisher import ChunkIndex, Publisher
from sprout_ext.k8s.engine.sandbox import Durable, SandboxDisk, StepResult, format_disk
from sprout_ext.k8s.transport import ObjectMissing, Store, StoreConfigError, normalize_store_location

log = logging.getLogger("sprout_ext.k8s.agent")

DEFAULT_DISK_SIZE_MB = 2048
_SAFE_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")


class AgentRequestError(RuntimeError):
    """Structured HTTP error returned by ``NodeSnapshotAgent``."""

    def __init__(self, status: int, message: str, *, code: str = "agent_error") -> None:
        super().__init__(message)
        self.status = status
        self.code = code


class DiskSession(Protocol):
    """Minimal disk lifecycle protocol so unit tests can substitute fake XFS disks."""

    @property
    def rootfs(self) -> Path: ...

    @property
    def layers(self) -> tuple[str, ...]: ...

    def snapshot(self, step: int) -> StepResult: ...

    def flush(self, *, timeout: float) -> list[int]: ...

    def close(self) -> None: ...


class _XfsDiskSession:
    """Real XFS + overlayfs + optional FUSE ``RemoteSnapshot`` session for one sandbox."""

    def __init__(
        self,
        *,
        directory: Path,
        disk: SandboxDisk,
        rootfs: Path,
        remote: RemoteSnapshot | None = None,
        extra_lazy: LazyDisk | None = None,
    ) -> None:
        self._directory = directory
        self._disk = disk
        self._rootfs = rootfs
        self._remote = remote
        self._extra_lazy = extra_lazy
        self._closed = False

    @property
    def rootfs(self) -> Path:
        return self._rootfs

    @property
    def layers(self) -> tuple[str, ...]:
        return self._disk.layers

    def snapshot(self, step: int) -> StepResult:
        return self._disk.snapshot(step)

    def flush(self, *, timeout: float) -> list[int]:
        return self._disk.flush(timeout=timeout)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if os.path.ismount(self._rootfs):
            try:
                unmount(self._rootfs)
            except RuntimeError as error:
                log.warning("unmount rootfs %s failed (%s); using lazy unmount", self._rootfs, error)
                unmount(self._rootfs, lazy=True)
        self._disk.close(unmount_disk=True)
        if self._remote is not None:
            self._remote.close()
        if self._extra_lazy is not None:
            self._extra_lazy.close()
        shutil.rmtree(self._directory, ignore_errors=True)


@dataclass
class _SandboxHandle:
    sandbox_id: str
    image: str
    store_location: str
    store: Store
    session: DiskSession
    restored_from: str | None = None
    next_step: int = 0
    step_to_id: dict[int, str] = field(default_factory=dict)
    step_to_name: dict[int, str] = field(default_factory=dict)
    present_steps: set[int] = field(default_factory=set)
    closed: bool = False
    manifest_lock: threading.Lock = field(default_factory=threading.Lock)
    op_lock: threading.Lock = field(default_factory=threading.Lock)


@dataclass(frozen=True)
class _PreparedImage:
    root: str
    mount_point: Path


SessionFactory = Callable[
    [str, str, Store, str | None, str | None, Callable[[int, Durable], None]],
    DiskSession,
]


def _image_slug(image: str) -> str:
    digest_suffix = hashlib.sha256(image.encode("utf-8")).hexdigest()[:12]
    prefix = _SAFE_SLUG_RE.sub("-", image).strip("-.")[:40] or "img"
    return f"{prefix}-{digest_suffix}"


def _make_snapshot_id(sandbox_id: str, step: int) -> str:
    slug = _SAFE_SLUG_RE.sub("-", sandbox_id).strip("-.")[:36] or "sbx"
    return validate_snapshot_id(f"k8s-{slug}-s{step}-{uuid4().hex[:8]}")


class NodeSnapshotAgent:
    """Per-node service managing XFS sandbox volumes, snapshots, uploads, and FUSE restores."""

    def __init__(
        self,
        volume_root: Path,
        *,
        node_name: str | None = None,
        endpoint_url: str | None = None,
        disk_size_bytes: int = DEFAULT_DISK_SIZE_MB * 1024 * 1024,
        base_image_disk: Path | None = None,
        image_disks: Mapping[str, Path] | None = None,
        freeze_deadline: float = 10.0,
        sync_deadline: float = 60.0,
        volume_limit: int | None = None,
        session_factory: SessionFactory | None = None,
    ) -> None:
        self.volume_root = volume_root
        self.node_name = node_name or socket.gethostname()
        self.endpoint_url = endpoint_url
        self.disk_size_bytes = disk_size_bytes
        self.base_image_disk = base_image_disk
        self.image_disks = dict(image_disks or {})
        self.freeze_deadline = freeze_deadline
        self.sync_deadline = sync_deadline
        self.volume_limit = volume_limit
        self._session_factory = session_factory

        self.sandboxes_dir = volume_root / "sandboxes"
        self.images_dir = volume_root / "images"
        self.cache_dir = volume_root / "cache"
        self.notes_dir = volume_root / "notes"
        self.template_path = volume_root / "empty.img"

        for directory in (self.sandboxes_dir, self.images_dir, self.cache_dir, self.notes_dir):
            directory.mkdir(parents=True, exist_ok=True)

        self._lock = threading.Lock()
        self._template_lock = threading.Lock()
        self._image_locks: dict[str, threading.Lock] = {}
        self._sandboxes: dict[str, _SandboxHandle] = {}
        self._preparing: set[str] = set()
        self._stores: dict[str, Store] = {}
        self._publishers: dict[str, Publisher] = {}
        self._chunk_indices: dict[str, ChunkIndex] = {}
        self._prepared_images: dict[tuple[str, str], _PreparedImage] = {}
        self._mounted_images: set[Path] = set()

    def _get_store(self, location: str) -> Store:
        try:
            canonical = normalize_store_location(location)
        except StoreConfigError as error:
            raise AgentRequestError(400, str(error), code="invalid_store") from error
        with self._lock:
            existing = self._stores.get(canonical)
            if existing is not None:
                return existing
        try:
            created = Store(canonical, endpoint_url=self.endpoint_url)
        except StoreConfigError as error:
            raise AgentRequestError(400, str(error), code="invalid_store") from error
        with self._lock:
            store = self._stores.setdefault(canonical, created)
            if store is not created:
                created.close()
            return store

    def _get_chunk_index(self, store_location: str) -> ChunkIndex:
        """Return a ``ChunkIndex`` strictly isolated to ``store_location``."""
        with self._lock:
            index = self._chunk_indices.get(store_location)
            if index is None:
                index = ChunkIndex()
                self._chunk_indices[store_location] = index
            return index

    def _get_publisher(self, store: Store) -> Publisher:
        index = self._get_chunk_index(store.location)
        with self._lock:
            existing = self._publishers.get(store.location)
            if existing is not None:
                return existing
            publisher = Publisher(store, index=index)
            self._publishers[store.location] = publisher
            return publisher

    def _ensure_template(self) -> Path:
        if self.template_path.is_file():
            return self.template_path
        with self._template_lock:
            if not self.template_path.is_file():
                tmp = self.template_path.with_name(f"empty.{uuid4().hex}.tmp")
                try:
                    format_disk(tmp, self.disk_size_bytes)
                    os.replace(tmp, self.template_path)
                except BaseException:
                    tmp.unlink(missing_ok=True)
                    raise
        return self.template_path

    def _get_image_lock(self, slug: str) -> threading.Lock:
        with self._lock:
            lock = self._image_locks.get(slug)
            if lock is None:
                lock = threading.Lock()
                self._image_locks[slug] = lock
            return lock

    def _resolve_local_image_disk(self, image: str) -> Path | None:
        if image in self.image_disks and self.image_disks[image].is_file():
            return self.image_disks[image]
        slug_disk = self.images_dir / f"{_image_slug(image)}.img"
        if slug_disk.is_file():
            return slug_disk
        if self.base_image_disk is not None and self.base_image_disk.is_file():
            return self.base_image_disk
        return None

    def _ensure_base_image(self, image: str, store: Store) -> tuple[str, Path, LazyDisk | None]:
        """Return ``(base_root_digest, base_mount_point, optional_lazy_disk)`` for ``image``."""
        key = (store.location, image)
        slug = _image_slug(image)
        with self._get_image_lock(slug):
            with self._lock:
                cached = self._prepared_images.get(key)
            if cached is not None and os.path.ismount(cached.mount_point):
                return cached.root, cached.mount_point, None

            local_disk = self._resolve_local_image_disk(image)
            if local_disk is not None:
                img_key = image_manifest_key(slug)
                root_digest: str | None = None
                try:
                    meta = json.loads(store.get(img_key).decode("utf-8"))
                    candidate = meta.get("root") if isinstance(meta, dict) else None
                    if is_valid_root_digest(candidate) and store.exists(f"roots/{candidate}"):
                        assert isinstance(candidate, str)
                        root_digest = candidate
                except (ObjectMissing, ValueError, SnapshotError):
                    root_digest = None
                if root_digest is None:
                    img_publisher = Publisher(
                        store, index=self._get_chunk_index(store.location), chunk_size=IMAGE_CHUNK_SIZE
                    )
                    try:
                        published, _ = img_publisher.publish_image(local_disk, labels={"image": image})
                    finally:
                        img_publisher.close()
                    root_digest = published.root
                    store.put(img_key, json.dumps({"image": image, "root": root_digest}).encode("utf-8"))
                # Mount only after remote publication succeeds so S3 failures leak zero mounts.
                mount_point = self.images_dir / slug / "mnt"
                if not os.path.ismount(mount_point):
                    mount_disk_file(local_disk, mount_point, "ro,noload,noatime", read_only=True)
                with self._lock:
                    self._mounted_images.add(mount_point)
                    self._prepared_images[key] = _PreparedImage(root=root_digest, mount_point=mount_point)
                return root_digest, mount_point, None

            img_key = image_manifest_key(slug)
            try:
                meta = json.loads(store.get(img_key).decode("utf-8"))
                candidate = meta.get("root") if isinstance(meta, dict) else None
                if not is_valid_root_digest(candidate):
                    raise AgentRequestError(
                        502,
                        f"corrupt base image manifest for {image!r}: invalid root digest {candidate!r}",
                        code="corrupt_manifest",
                    )
                assert isinstance(candidate, str)
                root_digest = candidate
            except AgentRequestError:
                raise
            except (ObjectMissing, KeyError, ValueError, SnapshotError) as error:
                raise AgentRequestError(
                    404, f"base image {image!r} is not staged locally or in store {store.location}: {error}"
                ) from error
            lazy_dir = self.images_dir / f"lazy-{slug}-{uuid4().hex[:6]}"
            lazy_disk = LazyDisk(
                store.location, root_digest, lazy_dir, self.cache_dir, endpoint_url=self.endpoint_url
            )
            return root_digest, lazy_disk.mount_point, lazy_disk

    def _create_xfs_session(
        self,
        sandbox_id: str,
        image: str,
        store: Store,
        snapshot_id: str | None,
        restored_root: str | None,
        on_durable: Callable[[int, Durable], None],
    ) -> DiskSession:
        directory = self.sandboxes_dir / sandbox_id
        if directory.exists():
            shutil.rmtree(directory)
        template = self._ensure_template()
        publisher = self._get_publisher(store)
        remote: RemoteSnapshot | None = None
        extra_lazy: LazyDisk | None = None
        disk: SandboxDisk | None = None
        rootfs = directory / "rootfs"
        rootfs_mounted = False
        try:
            if restored_root is not None:
                remote = RemoteSnapshot(
                    store.location,
                    restored_root,
                    directory / "remote",
                    self.cache_dir,
                    endpoint_url=self.endpoint_url,
                )
                layers = remote.layers
                lowers = remote.lowers
            else:
                base_root, base_mount, extra_lazy = self._ensure_base_image(image, store)
                layers = (base_root,)
                lowers = [base_mount]
            disk = SandboxDisk.create(
                directory / "disk",
                template,
                publisher,
                layers=layers,
                volume_limit=self.volume_limit,
                freeze_deadline=self.freeze_deadline,
                sync_deadline=self.sync_deadline,
                notes=self.notes_dir,
                on_durable=on_durable,
            )
            mount_overlay(lowers, disk.mount_point, rootfs)
            rootfs_mounted = True
            return _XfsDiskSession(
                directory=directory, disk=disk, rootfs=rootfs, remote=remote, extra_lazy=extra_lazy
            )
        except BaseException:
            if rootfs_mounted and os.path.ismount(rootfs):
                try:
                    unmount(rootfs)
                except RuntimeError:
                    unmount(rootfs, lazy=True)
            if disk is not None:
                disk.close(unmount_disk=True)
            if remote is not None:
                remote.close()
            if extra_lazy is not None:
                extra_lazy.close()
            shutil.rmtree(directory, ignore_errors=True)
            raise

    def _resolve_restore_manifest(self, store: Store, snapshot_id: str) -> SnapshotManifest:
        try:
            validate_snapshot_id(snapshot_id)
        except ValueError as error:
            raise AgentRequestError(400, str(error), code="invalid_snapshot_id") from error
        try:
            raw = store.get(manifest_key(snapshot_id))
        except ObjectMissing as error:
            raise AgentRequestError(
                404, f"snapshot {snapshot_id!r} not found in {store.location}", code="snapshot_missing"
            ) from error
        except SnapshotError as error:
            raise AgentRequestError(
                502, f"failed to read manifest for {snapshot_id!r}: {error}", code="store_error"
            ) from error
        try:
            manifest = SnapshotManifest.decode(raw, expected_id=snapshot_id)
        except SnapshotError as error:
            raise AgentRequestError(
                502, f"corrupt manifest for {snapshot_id!r}: {error}", code="corrupt_manifest"
            ) from error
        if manifest.status != "present" or not manifest.root:
            raise AgentRequestError(
                409,
                f"snapshot {snapshot_id!r} is not durable (status={manifest.status!r})",
                code="snapshot_uploading",
            )
        return manifest

    def health(self) -> dict[str, Any]:
        """Return node agent liveness and active sandbox count."""
        with self._lock:
            active = len(self._sandboxes)
        return {
            "status": "ok",
            "node": self.node_name,
            "volume_root": str(self.volume_root),
            "active_sandboxes": active,
        }

    def prepare(
        self,
        *,
        sandbox_id: str,
        image: str,
        store_location: str,
        snapshot_id: str | None = None,
    ) -> dict[str, Any]:
        """Prepare a writable sandbox rootfs on this node (fresh or restored from ``snapshot_id``)."""
        try:
            validate_snapshot_id(sandbox_id)
        except ValueError as error:
            raise AgentRequestError(400, f"invalid sandbox_id: {error}", code="invalid_sandbox_id") from error
        with self._lock:
            if sandbox_id in self._sandboxes or sandbox_id in self._preparing:
                raise AgentRequestError(
                    409,
                    f"sandbox {sandbox_id!r} already exists or is preparing",
                    code="already_exists",
                )
            self._preparing.add(sandbox_id)

        try:
            store = self._get_store(store_location)
            restored_root: str | None = None
            if snapshot_id is not None:
                manifest = self._resolve_restore_manifest(store, snapshot_id)
                restored_root = manifest.root

            handle_box: list[_SandboxHandle] = []

            def on_durable(step: int, record: Durable) -> None:
                handle = handle_box[0]
                sid = handle.step_to_id[step]
                name = handle.step_to_name.get(step, f"step-{step}")
                with handle.manifest_lock:
                    if handle.closed:
                        return
                    manifest = SnapshotManifest(
                        snapshot_id=sid,
                        status="present",
                        root=record.published.root,
                        layers=handle.session.layers,
                        image=handle.image,
                        sandbox_id=handle.sandbox_id,
                        step=step,
                        created_at=datetime.now(UTC).isoformat(),
                        labels={"name": name, "node": self.node_name},
                    )
                    handle.store.put(manifest_key(sid), manifest.encode())
                    handle.present_steps.add(step)

            factory = self._session_factory or self._create_xfs_session
            try:
                session = factory(sandbox_id, image, store, snapshot_id, restored_root, on_durable)
            except AgentRequestError:
                raise
            except SnapshotError as error:
                raise AgentRequestError(502, f"prepare failed for {sandbox_id!r}: {error}") from error
            except (OSError, RuntimeError, ValueError) as error:
                raise AgentRequestError(500, f"prepare failed for {sandbox_id!r}: {error}") from error

            handle = _SandboxHandle(
                sandbox_id=sandbox_id,
                image=image,
                store_location=store.location,
                store=store,
                session=session,
                restored_from=snapshot_id,
            )
            handle_box.append(handle)
            with self._lock:
                self._sandboxes[sandbox_id] = handle
        finally:
            with self._lock:
                self._preparing.discard(sandbox_id)
        log.info(
            "prepared sandbox %s on %s (image=%s restored_from=%s rootfs=%s)",
            sandbox_id,
            self.node_name,
            image,
            snapshot_id,
            session.rootfs,
        )
        return {
            "sandbox_id": sandbox_id,
            "node": self.node_name,
            "rootfs": str(session.rootfs),
            "layers": list(session.layers),
            "restored_from": snapshot_id,
            "restored_root": restored_root,
        }

    def snapshot(self, sandbox_id: str, *, name: str) -> dict[str, Any]:
        """Clone the live disk of ``sandbox_id`` and return an opaque ``snapshot_id`` immediately."""
        with self._lock:
            handle = self._sandboxes.get(sandbox_id)
        if handle is None:
            raise AgentRequestError(404, f"unknown sandbox {sandbox_id!r}", code="sandbox_not_found")
        with handle.op_lock:
            if handle.closed:
                raise AgentRequestError(404, f"sandbox {sandbox_id!r} is closed", code="sandbox_not_found")
            step = handle.next_step + 1
            snapshot_id = _make_snapshot_id(sandbox_id, step)
            handle.step_to_id[step] = snapshot_id
            handle.step_to_name[step] = name
            try:
                result = handle.session.snapshot(step)
            except WriteLost as error:
                handle.step_to_id.pop(step, None)
                handle.step_to_name.pop(step, None)
                raise AgentRequestError(410, str(error), code="write_lost") from error
            except (SnapshotError, OSError, RuntimeError) as error:
                handle.step_to_id.pop(step, None)
                handle.step_to_name.pop(step, None)
                raise AgentRequestError(500, str(error), code="snapshot_failed") from error
            handle.next_step = step

            # Register "uploading" manifest strictly before "present" completes or cleanup closes it.
            with handle.manifest_lock:
                if not handle.closed and step not in handle.present_steps:
                    pending = SnapshotManifest(
                        snapshot_id=snapshot_id,
                        status="uploading",
                        root=None,
                        layers=handle.session.layers,
                        image=handle.image,
                        sandbox_id=handle.sandbox_id,
                        step=step,
                        created_at=datetime.now(UTC).isoformat(),
                        labels={"name": name, "node": self.node_name},
                    )
                    try:
                        handle.store.put(manifest_key(snapshot_id), pending.encode(), retry_for=1.0)
                    except SnapshotError as error:
                        log.warning(
                            "sandbox %s step %d: uploading manifest PUT skipped (%s); uploader will publish",
                            sandbox_id,
                            step,
                            error,
                        )
        return {
            "sandbox_id": sandbox_id,
            "snapshot_id": snapshot_id,
            "step": step,
            "name": name,
            "sync_ms": round(result.timing.sync, 2),
            "frozen_ms": round(result.timing.frozen, 2),
            "clone_ms": round(result.timing.clone, 2),
            "total_ms": round(result.total, 2),
        }

    def flush(self, sandbox_id: str, *, timeout: float = 120.0) -> dict[str, Any]:
        """Wait up to ``timeout`` seconds for all snapshots of ``sandbox_id`` to become durable."""
        with self._lock:
            handle = self._sandboxes.get(sandbox_id)
        if handle is None:
            raise AgentRequestError(404, f"unknown sandbox {sandbox_id!r}", code="sandbox_not_found")
        pending_steps = handle.session.flush(timeout=timeout)
        failed_ids = [handle.step_to_id[step] for step in pending_steps if step in handle.step_to_id]
        return {
            "sandbox_id": sandbox_id,
            "failed_snapshot_ids": failed_ids,
            "durable_count": len(handle.present_steps),
        }

    def cleanup(self, sandbox_id: str) -> dict[str, Any]:
        """Idempotently unmount and delete local disk/FUSE resources for ``sandbox_id``."""
        with self._lock:
            handle = self._sandboxes.pop(sandbox_id, None)
        if handle is None:
            return {"sandbox_id": sandbox_id, "cleaned": False}
        with handle.op_lock:
            with handle.manifest_lock:
                handle.closed = True
            handle.session.close()
        log.info("cleaned up sandbox %s on %s", sandbox_id, self.node_name)
        return {"sandbox_id": sandbox_id, "cleaned": True}

    def close(self) -> None:
        """Clean up all active sandboxes, publishers, and stores."""
        with self._lock:
            ids = list(self._sandboxes)
        for sandbox_id in ids:
            try:
                self.cleanup(sandbox_id)
            except (OSError, RuntimeError, SnapshotError) as error:
                log.warning("error cleaning up sandbox %s on close: %s", sandbox_id, error)
        with self._lock:
            publishers = list(self._publishers.values())
            stores = list(self._stores.values())
            mount_points = set(self._mounted_images) | {
                item.mount_point for item in self._prepared_images.values()
            }
            self._publishers.clear()
            self._stores.clear()
            self._chunk_indices.clear()
            self._prepared_images.clear()
            self._mounted_images.clear()
        for publisher in publishers:
            publisher.close()
        for store in stores:
            store.close()
        for mount_point in mount_points:
            if os.path.ismount(mount_point):
                try:
                    unmount(mount_point)
                except RuntimeError:
                    unmount(mount_point, lazy=True)


class NodeSnapshotServer(ThreadingHTTPServer):
    """Multi-threaded HTTP JSON server wrapping a ``NodeSnapshotAgent``."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], agent: NodeSnapshotAgent) -> None:
        super().__init__(address, _AgentRequestHandler)
        self.agent = agent


class _AgentRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: NodeSnapshotServer

    def log_message(self, format: str, *args: Any) -> None:
        log.debug("http: " + format, *args)

    def _send_json(self, status: int, body: Mapping[str, Any]) -> None:
        raw = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or "0")
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as error:
            raise AgentRequestError(400, f"invalid JSON body: {error}", code="bad_json") from error
        if not isinstance(parsed, dict):
            raise AgentRequestError(400, "request body must be a JSON object", code="bad_json")
        return parsed

    def _handle(self, handler: Callable[[], dict[str, Any]]) -> None:
        try:
            result = handler()
        except AgentRequestError as error:
            self._send_json(error.status, {"code": error.code, "error": str(error)})
        except Exception as error:  # noqa: BLE001 - surface structured 500 JSON to caller
            log.exception("unhandled node agent error on %s", self.path)
            self._send_json(500, {"code": "internal_error", "error": f"{type(error).__name__}: {error}"})
        else:
            self._send_json(200, result)

    def do_GET(self) -> None:
        if self.path == "/v1/health":
            self._handle(self.server.agent.health)
            return
        self._send_json(404, {"code": "not_found", "error": f"unknown path {self.path}"})

    def do_POST(self) -> None:
        if self.path == "/v1/sandboxes/prepare":

            def _prepare() -> dict[str, Any]:
                body = self._read_json()
                for field_name in ("sandbox_id", "image", "store"):
                    if not isinstance(body.get(field_name), str) or not body[field_name]:
                        raise AgentRequestError(400, f"missing required string field {field_name!r}")
                snap = body.get("snapshot_id")
                if snap is not None and not isinstance(snap, str):
                    raise AgentRequestError(400, "snapshot_id must be a string when provided")
                return self.server.agent.prepare(
                    sandbox_id=body["sandbox_id"],
                    image=body["image"],
                    store_location=body["store"],
                    snapshot_id=snap,
                )

            self._handle(_prepare)
            return

        parts = [unquote(part) for part in self.path.strip("/").split("/")]
        if len(parts) == 4 and parts[0] == "v1" and parts[1] == "sandboxes":
            sandbox_id, action = parts[2], parts[3]
            if action == "snapshot":

                def _snap() -> dict[str, Any]:
                    body = self._read_json()
                    name = str(body.get("name") or "step")
                    return self.server.agent.snapshot(sandbox_id, name=name)

                self._handle(_snap)
                return
            if action == "flush":

                def _flush() -> dict[str, Any]:
                    body = self._read_json()
                    timeout = float(body.get("timeout", 120.0))
                    return self.server.agent.flush(sandbox_id, timeout=timeout)

                self._handle(_flush)
                return

        self._send_json(404, {"code": "not_found", "error": f"unknown path {self.path}"})

    def do_DELETE(self) -> None:
        parts = [unquote(part) for part in self.path.strip("/").split("/")]
        if len(parts) == 3 and parts[0] == "v1" and parts[1] == "sandboxes":
            sandbox_id = parts[2]
            self._handle(lambda: self.server.agent.cleanup(sandbox_id))
            return
        self._send_json(404, {"code": "not_found", "error": f"unknown path {self.path}"})


def main() -> None:
    """CLI entrypoint for the Node Snapshot Agent DaemonSet container."""
    parser = argparse.ArgumentParser(description="SPROUT Kubernetes Node Snapshot Agent")
    parser.add_argument(
        "--volume", type=Path, default=Path(os.environ.get("SPROUT_K8S_VOLUME", "/var/lib/sprout-k8s"))
    )
    parser.add_argument("--bind", default=os.environ.get("SPROUT_K8S_AGENT_BIND", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("SPROUT_K8S_AGENT_PORT", "9100")))
    parser.add_argument("--node-name", default=os.environ.get("SPROUT_K8S_NODE_NAME"))
    parser.add_argument("--s3-endpoint", default=os.environ.get("SPROUT_K8S_S3_ENDPOINT"))
    parser.add_argument(
        "--disk-size-mb",
        type=int,
        default=int(os.environ.get("SPROUT_K8S_DISK_SIZE_MB", str(DEFAULT_DISK_SIZE_MB))),
    )
    parser.add_argument("--base-image-disk", type=Path, default=None)
    args = parser.parse_args()

    logging.basicConfig(format="%(asctime)s %(name)s %(levelname)s: %(message)s", level=logging.INFO)
    base_disk = args.base_image_disk
    if base_disk is None and os.environ.get("SPROUT_K8S_BASE_IMAGE_DISK"):
        base_disk = Path(os.environ["SPROUT_K8S_BASE_IMAGE_DISK"])

    agent = NodeSnapshotAgent(
        args.volume,
        node_name=args.node_name,
        endpoint_url=args.s3_endpoint,
        disk_size_bytes=args.disk_size_mb * 1024 * 1024,
        base_image_disk=base_disk,
    )
    server = NodeSnapshotServer((args.bind, args.port), agent)
    log.info(
        "NodeSnapshotAgent listening on %s:%d (node=%s volume=%s)",
        args.bind,
        args.port,
        agent.node_name,
        args.volume,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        agent.close()


if __name__ == "__main__":
    main()
