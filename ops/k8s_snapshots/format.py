"""The object format of a disk image in the store: packs, segments and roots.

A disk is a run of fixed-size chunks. An all-zero chunk is a hole and is not stored.

- A pack holds the payloads of new chunks, then the segments that changed.
- A segment maps SEGMENT_CHUNKS consecutive chunk numbers to their places in packs.
- A root lists every segment of the disk, so a restore never replays earlier steps.

Packs and roots are named by the digest of their bytes. The root digest is the snapshot
id. It fixes each segment digest, and each segment fixes its chunk digests. A reader
checks each level, so a missing or damaged object is an error and never wrong data.
"""

from __future__ import annotations

import hashlib
import json
import struct
import zlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

#: Small chunks keep a small scattered change small (ADR-0005 has the measurement).
CHUNK_SIZE = 16 * 1024
IMAGE_CHUNK_SIZE = 64 * 1024
SEGMENT_CHUNKS = 128
#: A pack closes when its payload reaches this size, so a large step uploads in parallel.
PACK_LIMIT = 16 * 1024 * 1024
FORMAT_VERSION = 1
#: In a segment, this pack name means "the pack that holds this segment".
SELF = bytes(32)
_ENTRY = struct.Struct("<H32s32sII")


class SnapshotError(Exception):
    """A snapshot cannot be taken, published or read."""


class CorruptObject(SnapshotError):
    """The bytes of an object do not match its digest or its format."""


def digest(data: bytes | memoryview) -> bytes:
    return hashlib.blake2b(data, digest_size=32).digest()


def compress(data: bytes) -> bytes:
    """Return the zlib form of ``data``, or ``data`` itself when zlib does not make it smaller."""
    packed = zlib.compress(data, 1)
    return packed if len(packed) < len(data) else data


def decompress(payload: bytes, size: int, expected: bytes, what: str) -> bytes:
    """Undo ``compress`` for a value of ``size`` bytes, and check it against its digest."""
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
    """Where the payload of one chunk is, and what its content must be."""

    digest: bytes
    pack: bytes
    offset: int
    length: int


@dataclass(frozen=True)
class SegmentRef:
    """Where one segment is, and what its content must be."""

    digest: bytes
    pack: bytes
    offset: int
    length: int
    raw_length: int


def encode_segment(chunks: Mapping[int, ChunkRef]) -> bytes:
    """Encode chunks keyed by their number within the segment."""
    return b"".join(_ENTRY.pack(i, c.digest, c.pack, c.offset, c.length) for i, c in sorted(chunks.items()))


def decode_segment(data: bytes, holder: bytes) -> dict[int, ChunkRef]:
    """Decode a segment that the pack ``holder`` holds."""
    if len(data) % _ENTRY.size:
        raise CorruptObject("segment: a partial entry")
    return {
        i: ChunkRef(name, holder if pack == SELF else pack, offset, length)
        for i, name, pack, offset, length in _ENTRY.iter_unpack(data)
    }


@dataclass(frozen=True)
class Root:
    """A complete snapshot of one disk, and the disks that it lies on."""

    disk_size: int
    segments: Mapping[int, SegmentRef]
    chunk_size: int = CHUNK_SIZE
    #: Root digests of the read-only layers below this disk, lowest first.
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
        """Decode a root, and check it against ``name``, its hexadecimal digest."""
        if digest(data).hex() != name:
            raise CorruptObject(f"root {name}: the digest does not match")
        body = json.loads(zlib.decompress(data))
        if body["version"] != FORMAT_VERSION:
            raise SnapshotError(f"root {name}: unknown format version {body['version']}")
        packs = [bytes.fromhex(pack) for pack in body["packs"]]
        return Root(
            disk_size=body["disk_size"],
            chunk_size=body["chunk_size"],
            layers=tuple(body["layers"]),
            labels=body["labels"],
            segments={
                i: SegmentRef(bytes.fromhex(name_), packs[p], offset, length, raw)
                for i, p, offset, length, raw, name_ in body["segments"]
            },
        )


class PackBuilder:
    """The bytes of one pack, built in order."""

    def __init__(self) -> None:
        self._parts: list[bytes] = []
        self.size = 0

    def add(self, payload: bytes) -> int:
        """Append ``payload`` and return its offset."""
        offset = self.size
        self._parts.append(payload)
        self.size += len(payload)
        return offset

    def finish(self) -> tuple[bytes, bytes]:
        """Return the name and the bytes of the pack."""
        data = b"".join(self._parts)
        return digest(data), data


def pack_key(name: bytes) -> str:
    return f"packs/{name.hex()}"


def root_key(name: str) -> str:
    return f"roots/{name}"


def total_length(ranges: Iterable[tuple[int, int]]) -> int:
    return sum(end - start for start, end in ranges)
