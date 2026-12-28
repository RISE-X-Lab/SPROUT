"""Object format for chunked XFS disk snapshots: packs, segments, roots, and manifests.

A disk is a sequence of fixed-size chunks. All-zero chunks are holes and are omitted.
Packs store new chunk payloads and changed segments; roots list every segment of a disk so
restores never replay earlier steps. Logical opaque snapshot IDs map to manifests pointing
at a root digest once durable (or recording ``uploading`` while background upload runs).
"""

from __future__ import annotations

import hashlib
import json
import re
import struct
import zlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

#: Small chunks keep scattered filesystem changes compact on upload.
CHUNK_SIZE = 16 * 1024
IMAGE_CHUNK_SIZE = 64 * 1024
SEGMENT_CHUNKS = 128
#: A pack seals once its payload reaches this size so large steps upload in parallel.
PACK_LIMIT = 16 * 1024 * 1024
FORMAT_VERSION = 1
MANIFEST_VERSION = 1
#: Sentinel pack name in a segment meaning "the pack that holds this segment".
SELF = bytes(32)
_ENTRY = struct.Struct("<H32s32sII")
_SNAPSHOT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_ROOT_HEX_RE = re.compile(r"^[0-9a-f]{64}$")

ManifestState = Literal["uploading", "present"]


class SnapshotError(Exception):
    """A snapshot cannot be taken, published, or read."""


class CorruptObject(SnapshotError):
    """The bytes of an object do not match its digest or format."""


def validate_snapshot_id(snapshot_id: str) -> str:
    """Validate an opaque snapshot identifier and return it, else raise ``ValueError``."""
    if not isinstance(snapshot_id, str) or not _SNAPSHOT_ID_RE.fullmatch(snapshot_id):
        raise ValueError(f"invalid snapshot id: {snapshot_id!r}")
    if snapshot_id in (".", ".."):
        raise ValueError(f"invalid snapshot id: {snapshot_id!r}")
    return snapshot_id


def is_valid_snapshot_id(snapshot_id: object) -> bool:
    """Return True when ``snapshot_id`` is a safe single-segment identifier."""
    return (
        isinstance(snapshot_id, str)
        and snapshot_id not in (".", "..")
        and bool(_SNAPSHOT_ID_RE.fullmatch(snapshot_id))
    )


def is_valid_root_digest(value: object) -> bool:
    """Return True when ``value`` is a lowercase 64-character hex root digest."""
    return isinstance(value, str) and bool(_ROOT_HEX_RE.fullmatch(value))


def digest(data: bytes | memoryview) -> bytes:
    """Return the 32-byte BLAKE2b digest of ``data``."""
    return hashlib.blake2b(data, digest_size=32).digest()


def compress(data: bytes) -> bytes:
    """Return zlib-compressed ``data``, or ``data`` unchanged when compression does not shrink it."""
    packed = zlib.compress(data, 1)
    return packed if len(packed) < len(data) else data


def decompress(payload: bytes, size: int, expected: bytes, what: str) -> bytes:
    """Undo ``compress`` for a value of ``size`` bytes and verify its digest."""
    data = payload
    if len(payload) != size:
        try:
            inflater = zlib.decompressobj()
            data = inflater.decompress(payload, size)
        except zlib.error as error:
            raise CorruptObject(f"{what}: {error}") from error
    if len(data) != size or digest(data) != expected:
        raise CorruptObject(f"{what}: the digest does not match")
    return data


@dataclass(frozen=True)
class ChunkRef:
    """Location and expected digest of one chunk payload."""

    digest: bytes
    pack: bytes
    offset: int
    length: int


@dataclass(frozen=True)
class SegmentRef:
    """Location and expected digest of one encoded segment."""

    digest: bytes
    pack: bytes
    offset: int
    length: int
    raw_length: int


def encode_segment(chunks: Mapping[int, ChunkRef]) -> bytes:
    """Encode chunks keyed by their index within a segment."""
    return b"".join(_ENTRY.pack(i, c.digest, c.pack, c.offset, c.length) for i, c in sorted(chunks.items()))


def decode_segment(data: bytes, holder: bytes) -> dict[int, ChunkRef]:
    """Decode a segment stored in pack ``holder``."""
    if len(data) % _ENTRY.size:
        raise CorruptObject("segment: a partial entry")
    return {
        i: ChunkRef(name, holder if pack == SELF else pack, offset, length)
        for i, name, pack, offset, length in _ENTRY.iter_unpack(data)
    }


@dataclass(frozen=True)
class Root:
    """Complete snapshot of one disk and the read-only layers beneath it."""

    disk_size: int
    segments: Mapping[int, SegmentRef]
    chunk_size: int = CHUNK_SIZE
    #: Root digests of read-only layers beneath this disk, lowest first.
    layers: tuple[str, ...] = ()
    labels: Mapping[str, str] = field(default_factory=dict)

    def encode(self) -> bytes:
        packs = sorted({s.pack for s in self.segments.values()})
        number = {pack: i for i, pack in enumerate(packs)}
        body = {
            "version": FORMAT_VERSION,
            "disk_size": self.disk_size,
            "chunk_size": self.chunk_size,
            "layers": list(self.layers),
            "labels": dict(self.labels),
            "packs": [pack.hex() for pack in packs],
            "segments": [
                [i, number[s.pack], s.offset, s.length, s.raw_length, s.digest.hex()]
                for i, s in sorted(self.segments.items())
            ],
        }
        return zlib.compress(json.dumps(body, sort_keys=True, separators=(",", ":")).encode(), 6)

    @staticmethod
    def decode(data: bytes, name: str) -> Root:
        """Decode a root and verify its digest against ``name``."""
        if digest(data).hex() != name:
            raise CorruptObject(f"root {name}: the digest does not match")
        try:
            body = json.loads(zlib.decompress(data))
        except (zlib.error, ValueError) as error:
            raise CorruptObject(f"root {name}: invalid payload: {error}") from error
        if not isinstance(body, dict):
            raise CorruptObject(f"root {name}: payload must be a JSON object")
        if body.get("version") != FORMAT_VERSION:
            raise SnapshotError(f"root {name}: unknown format version {body.get('version')}")
        raw_layers = body.get("layers")
        if not isinstance(raw_layers, list) or not all(is_valid_root_digest(layer) for layer in raw_layers):
            raise CorruptObject(f"root {name}: invalid layers list")
        disk_size = body.get("disk_size")
        chunk_size = body.get("chunk_size")
        if (
            not isinstance(disk_size, int)
            or isinstance(disk_size, bool)
            or disk_size < 0
            or not isinstance(chunk_size, int)
            or isinstance(chunk_size, bool)
            or chunk_size <= 0
        ):
            raise CorruptObject(f"root {name}: invalid disk_size/chunk_size")
        raw_labels = body.get("labels", {})
        if not isinstance(raw_labels, dict):
            raise CorruptObject(f"root {name}: invalid labels")
        try:
            packs = [bytes.fromhex(pack) for pack in body["packs"]]
            segments = {
                i: SegmentRef(bytes.fromhex(name_), packs[p], offset, length, raw)
                for i, p, offset, length, raw, name_ in body["segments"]
            }
        except (KeyError, TypeError, ValueError, IndexError) as error:
            raise CorruptObject(f"root {name}: malformed packs/segments: {error}") from error
        return Root(
            disk_size=disk_size,
            chunk_size=chunk_size,
            layers=tuple(raw_layers),
            labels={str(k): str(v) for k, v in raw_labels.items()},
            segments=segments,
        )


@dataclass(frozen=True)
class SnapshotManifest:
    """Logical manifest mapping an opaque ``snapshot_id`` to a durable ``root`` digest."""

    snapshot_id: str
    status: ManifestState
    root: str | None = None
    layers: tuple[str, ...] = ()
    image: str = ""
    sandbox_id: str = ""
    step: int = 0
    created_at: str = ""
    labels: Mapping[str, str] = field(default_factory=dict)

    def encode(self) -> bytes:
        validate_snapshot_id(self.snapshot_id)
        if self.status not in ("uploading", "present"):
            raise SnapshotError(f"invalid manifest status: {self.status!r}")
        if self.status == "present" and (not self.root or not _ROOT_HEX_RE.fullmatch(self.root)):
            raise SnapshotError(f"present manifest {self.snapshot_id!r} requires a 64-hex root digest")
        body: dict[str, Any] = {
            "version": MANIFEST_VERSION,
            "snapshot_id": self.snapshot_id,
            "status": self.status,
            "root": self.root,
            "layers": list(self.layers),
            "image": self.image,
            "sandbox_id": self.sandbox_id,
            "step": self.step,
            "created_at": self.created_at,
            "labels": dict(self.labels),
        }
        return json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")

    @staticmethod
    def decode(data: bytes, expected_id: str | None = None) -> SnapshotManifest:
        """Decode and validate a snapshot manifest JSON payload."""
        try:
            body = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as error:
            raise CorruptObject(f"manifest decode failed: {error}") from error
        if not isinstance(body, dict):
            raise CorruptObject("manifest must be a JSON object")
        if body.get("version") != MANIFEST_VERSION:
            raise CorruptObject(f"unsupported manifest version: {body.get('version')!r}")
        sid = body.get("snapshot_id")
        if not is_valid_snapshot_id(sid):
            raise CorruptObject(f"invalid manifest snapshot_id: {sid!r}")
        assert isinstance(sid, str)
        if expected_id is not None and sid != expected_id:
            raise CorruptObject(f"manifest id mismatch: expected {expected_id!r}, got {sid!r}")
        status = body.get("status")
        if status not in ("uploading", "present"):
            raise CorruptObject(f"manifest {sid!r}: invalid status {status!r}")
        root = body.get("root")
        if status == "present":
            if not isinstance(root, str) or not _ROOT_HEX_RE.fullmatch(root):
                raise CorruptObject(f"manifest {sid!r}: invalid root digest {root!r}")
        elif root is not None and (not isinstance(root, str) or not _ROOT_HEX_RE.fullmatch(root)):
            raise CorruptObject(f"manifest {sid!r}: invalid root digest {root!r}")
        raw_layers = body.get("layers", [])
        if not isinstance(raw_layers, list) or not all(isinstance(item, str) for item in raw_layers):
            raise CorruptObject(f"manifest {sid!r}: invalid layers field")
        raw_labels = body.get("labels", {})
        if not isinstance(raw_labels, dict):
            raise CorruptObject(f"manifest {sid!r}: invalid labels field")
        step = body.get("step", 0)
        if not isinstance(step, int) or isinstance(step, bool) or step < 0:
            raise CorruptObject(f"manifest {sid!r}: invalid step {step!r}")
        return SnapshotManifest(
            snapshot_id=sid,
            status=status,
            root=root,
            layers=tuple(raw_layers),
            image=str(body.get("image") or ""),
            sandbox_id=str(body.get("sandbox_id") or ""),
            step=step,
            created_at=str(body.get("created_at") or ""),
            labels={str(k): str(v) for k, v in raw_labels.items()},
        )


class PackBuilder:
    """Accumulates payloads into one pack in order."""

    def __init__(self) -> None:
        self._parts: list[bytes] = []
        self.size = 0

    def add(self, payload: bytes) -> int:
        """Append ``payload`` and return its byte offset."""
        offset = self.size
        self._parts.append(payload)
        self.size += len(payload)
        return offset

    def finish(self) -> tuple[bytes, bytes]:
        """Return ``(pack_digest, pack_bytes)``."""
        data = b"".join(self._parts)
        return digest(data), data


def pack_key(name: bytes) -> str:
    """Object key for a pack digest."""
    return f"packs/{name.hex()}"


def root_key(name: str) -> str:
    """Object key for a root digest."""
    return f"roots/{name}"


def manifest_key(snapshot_id: str) -> str:
    """Object key for a logical snapshot manifest."""
    return f"manifests/{validate_snapshot_id(snapshot_id)}.json"


def image_manifest_key(image_key: str) -> str:
    """Object key for a cached base image root pointer."""
    return f"images/{validate_snapshot_id(image_key)}.json"


def total_length(ranges: Iterable[tuple[int, int]]) -> int:
    """Return total byte length covered by ``ranges``."""
    return sum(end - start for start, end in ranges)
