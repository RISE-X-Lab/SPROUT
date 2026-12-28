"""Chunked disk publisher: turns changed disk ranges into packs and a root in object storage.

Uploads only chunks missing from the local deduplication index, seals packs at ``PACK_LIMIT``,
and publishes the root object last so an interrupted upload leaves no visible snapshot.
"""

from __future__ import annotations

import errno
import os
import threading
import time
from collections.abc import Iterable, Iterator, Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from pathlib import Path

from sprout_ext.k8s.transport import Store

from .format import (
    CHUNK_SIZE,
    PACK_LIMIT,
    SEGMENT_CHUNKS,
    SELF,
    ChunkRef,
    PackBuilder,
    Root,
    SegmentRef,
    compress,
    decode_segment,
    decompress,
    digest,
    encode_segment,
    pack_key,
    root_key,
)


@dataclass
class DiskTable:
    """Complete chunk table of one snapshot held in memory between steps."""

    chunks: dict[int, dict[int, ChunkRef]] = field(default_factory=dict)
    segments: dict[int, SegmentRef] = field(default_factory=dict)

    def get(self, number: int) -> ChunkRef | None:
        return self.chunks.get(number // SEGMENT_CHUNKS, {}).get(number % SEGMENT_CHUNKS)

    def updated(self, changes: Mapping[int, ChunkRef | None]) -> tuple[DiskTable, set[int]]:
        """Return a new table with ``changes`` applied and the set of touched segment numbers."""
        chunks = dict(self.chunks)
        touched = {number // SEGMENT_CHUNKS for number in changes}
        for segment in touched:
            chunks[segment] = dict(chunks.get(segment, {}))
        for number, ref in changes.items():
            segment, place = divmod(number, SEGMENT_CHUNKS)
            if ref is None:
                chunks[segment].pop(place, None)
            else:
                chunks[segment][place] = ref
        return DiskTable(chunks, dict(self.segments)), touched


class ChunkIndex:
    """Thread-safe deduplication index of chunks already uploaded to the store."""

    def __init__(self) -> None:
        self._refs: dict[bytes, ChunkRef] = {}
        self._lock = threading.Lock()

    def find(self, name: bytes) -> ChunkRef | None:
        return self._refs.get(name)

    def add(self, refs: Iterable[ChunkRef]) -> None:
        with self._lock:
            for ref in refs:
                self._refs.setdefault(ref.digest, ref)


@dataclass(frozen=True)
class Published:
    """Summary of one published disk step."""

    root: str
    #: Bytes in the changed ranges rounded out to whole chunks.
    scanned: int
    #: Uncompressed bytes of chunks not yet present in the store.
    new_raw: int
    #: Uncompressed bytes of changed chunks already present elsewhere in the store.
    reused: int
    #: Total bytes uploaded (packs plus root).
    uploaded: int
    packs: int
    seconds: float


def data_ranges(path: Path) -> list[tuple[int, int]]:
    """Return non-hole byte ranges of ``path`` using ``SEEK_DATA`` / ``SEEK_HOLE``."""
    found: list[tuple[int, int]] = []
    position = 0
    with path.open("rb") as file:
        size = os.fstat(file.fileno()).st_size
        while position < size:
            try:
                start = os.lseek(file.fileno(), position, os.SEEK_DATA)
            except OSError as error:
                if error.errno == errno.ENXIO:
                    break
                raise
            position = os.lseek(file.fileno(), start, os.SEEK_HOLE)
            found.append((start, position))
    return found


def load_root(store: Store, name: str) -> Root:
    """Fetch and verify a root object by its hex digest ``name``."""
    return Root.decode(store.get(root_key(name)), name)


def load_table(store: Store, root: Root) -> DiskTable:
    """Fetch and verify every segment referenced by ``root``."""

    def one(item: tuple[int, SegmentRef]) -> tuple[int, dict[int, ChunkRef]]:
        number, ref = item
        payload = store.get(pack_key(ref.pack), ref.offset, ref.length)
        data = decompress(payload, ref.raw_length, ref.digest, f"segment {number}")
        return number, decode_segment(data, ref.pack)

    with ThreadPoolExecutor(16) as pool:
        return DiskTable(dict(pool.map(one, root.segments.items())), dict(root.segments))


class Publisher:
    """Publishes disk images to ``Store``; one instance is shared across sandboxes on a node."""

    def __init__(
        self, store: Store, *, index: ChunkIndex | None = None, chunk_size: int = CHUNK_SIZE, threads: int = 8
    ) -> None:
        self.store = store
        self.index = index if index is not None else ChunkIndex()
        self.chunk_size = chunk_size
        self._pool = ThreadPoolExecutor(threads, thread_name_prefix="publish")

    def close(self) -> None:
        self._pool.shutdown()

    def _numbers(self, ranges: Iterable[tuple[int, int]]) -> list[int]:
        size = self.chunk_size
        return sorted({n for start, end in ranges for n in range(start // size, (end - 1) // size + 1)})

    def _read(self, fd: int, number: int, known: ChunkRef | None) -> tuple[bytes, bytes] | ChunkRef | None:
        """Return None for zero chunk, existing ``ChunkRef`` if unchanged/known, or ``(digest, payload)``."""
        data = os.pread(fd, self.chunk_size, number * self.chunk_size)
        if not data.strip(b"\0"):
            return None
        name = digest(data)
        if known is not None and known.digest == name:
            return known
        return self.index.find(name) or (name, compress(data))

    def _scan(
        self, fd: int, numbers: list[int], table: DiskTable
    ) -> Iterator[tuple[int, tuple[bytes, bytes] | ChunkRef | None]]:
        """Read chunks in bounded batches to keep memory use flat."""
        for i in range(0, len(numbers), 512):
            batch = numbers[i : i + 512]
            yield from zip(
                batch, self._pool.map(lambda n: self._read(fd, n, table.get(n)), batch), strict=True
            )

    def publish(
        self,
        disk: Path,
        ranges: Iterable[tuple[int, int]],
        base: DiskTable,
        *,
        layers: tuple[str, ...] = (),
        labels: Mapping[str, str] | None = None,
    ) -> tuple[Published, DiskTable]:
        """Upload chunks in ``ranges`` that differ from ``base``, then publish the root object."""
        started = time.monotonic()
        numbers = self._numbers(ranges)
        changes: dict[int, ChunkRef | None] = {}
        fresh: dict[bytes, ChunkRef] = {}
        waiting: list[tuple[int, bytes]] = []
        pack = PackBuilder()
        uploads: list[Future[None]] = []
        sent = new_raw = reused = 0

        def send(key: str, data: bytes) -> None:
            nonlocal sent
            sent += len(data)
            uploads.append(self._pool.submit(self.store.put, key, data))

        def seal() -> None:
            """Upload the current pack and stamp its digest into chunks inside it."""
            nonlocal pack
            name, data = pack.finish()
            for item in [ref for ref in fresh.values() if ref.pack == SELF]:
                fresh[item.digest] = replace(item, pack=name)
            send(pack_key(name), data)
            pack = PackBuilder()

        fd = os.open(disk, os.O_RDONLY)
        try:
            disk_size = os.fstat(fd).st_size
            if disk_size % self.chunk_size:
                raise ValueError(f"{disk}: the size is not a multiple of {self.chunk_size}")
            for number, found in self._scan(fd, numbers, base):
                if not isinstance(found, tuple):
                    changes[number] = found
                    if found is not None and found != base.get(number):
                        reused += self.chunk_size
                    continue
                name, payload = found
                waiting.append((number, name))
                if name in fresh:
                    reused += self.chunk_size
                    continue
                fresh[name] = ChunkRef(name, SELF, pack.add(payload), len(payload))
                new_raw += self.chunk_size
                if pack.size >= PACK_LIMIT:
                    seal()
        finally:
            os.close(fd)
        changes.update((number, fresh[name]) for number, name in waiting)
        table, touched = base.updated(changes)
        placed: dict[int, tuple[int, int, int, bytes]] = {}
        for segment in sorted(touched):
            if not table.chunks[segment]:
                del table.chunks[segment]
                table.segments.pop(segment, None)
                continue
            raw = encode_segment(table.chunks[segment])
            old = table.segments.get(segment)
            if old is not None and table.chunks[segment] == base.chunks.get(segment):
                continue
            payload = compress(raw)
            placed[segment] = (pack.add(payload), len(payload), len(raw), digest(raw))
        if pack.size:
            holder, data = pack.finish()
            send(pack_key(holder), data)
            for name, ref in fresh.items():
                if ref.pack == SELF:
                    fresh[name] = replace(ref, pack=holder)
            for segment, (offset, length, raw_length, name) in placed.items():
                table.segments[segment] = SegmentRef(name, holder, offset, length, raw_length)
            for number, name in waiting:
                segment, place = divmod(number, SEGMENT_CHUNKS)
                table.chunks[segment][place] = fresh[name]
        packs = len(uploads)
        for upload in uploads:
            upload.result()
        self.index.add(fresh.values())
        encoded = Root(disk_size, table.segments, self.chunk_size, layers, dict(labels or {})).encode()
        root = digest(encoded).hex()
        self.store.put(root_key(root), encoded)
        result = Published(
            root,
            len(numbers) * self.chunk_size,
            new_raw,
            reused,
            sent + len(encoded),
            packs,
            time.monotonic() - started,
        )
        return result, table

    def publish_image(
        self, disk: Path, labels: Mapping[str, str] | None = None
    ) -> tuple[Published, DiskTable]:
        """Publish an entire disk file (such as a read-only base image)."""
        return self.publish(disk, data_ranges(disk), DiskTable(), labels=labels)
