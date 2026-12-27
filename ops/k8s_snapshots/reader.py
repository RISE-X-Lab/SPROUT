"""Read the chunks of a published disk through a checked local cache."""

from __future__ import annotations

import contextlib
import logging
import os
import threading
from collections import OrderedDict, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .format import ChunkRef, CorruptObject, SnapshotError, decompress, pack_key
from .publisher import DiskTable
from .store import Store

#: A miss reads this much of the pack around the chunk, because neighbours are often read next.
WINDOW = 1024 * 1024
MEMORY_CHUNKS = 2048
log = logging.getLogger("lazy")


def check_packs(store: Store, table: DiskTable) -> None:
    """Raise when a pack that the disk needs is missing or shorter than the disk expects."""
    needed: dict[bytes, int] = {}
    for chunks in table.chunks.values():
        for ref in chunks.values():
            needed[ref.pack] = max(needed.get(ref.pack, 0), ref.offset + ref.length)
    with ThreadPoolExecutor(16) as pool:
        for (pack, length), size in zip(
            needed.items(), pool.map(lambda pack: store.size(pack_key(pack)), needed), strict=True
        ):
            if size < length:
                raise CorruptObject(f"{pack_key(pack)}: {size} bytes, expected at least {length}")


class ChunkReader:
    """Reads chunks through a memory cache and a directory of payloads on the local disk."""

    def __init__(self, store: Store, table: DiskTable, chunk_size: int, cache: Path) -> None:
        self._store, self._chunk_size, self._cache = store, chunk_size, cache
        self._table = table
        self._by_pack: dict[bytes, list[ChunkRef]] = defaultdict(list)
        for chunks in table.chunks.values():
            for ref in chunks.values():
                self._by_pack[ref.pack].append(ref)
        for refs in self._by_pack.values():
            refs.sort(key=lambda ref: ref.offset)
        self._memory: OrderedDict[bytes, bytes] = OrderedDict()
        self._lock = threading.Lock()
        self._busy: dict[tuple[bytes, int], threading.Lock] = defaultdict(threading.Lock)
        self.fetched = 0
        cache.mkdir(parents=True, exist_ok=True)

    def _path(self, ref: ChunkRef) -> Path:
        name = ref.digest.hex()
        return self._cache / name[:2] / name

    def _check(self, ref: ChunkRef, payload: bytes) -> bytes:
        """Return the chunk, padded to full size, or raise when the payload is wrong."""
        return decompress(payload, self._chunk_size, ref.digest, f"chunk {ref.digest.hex()}")

    def _cached(self, ref: ChunkRef) -> bytes | None:
        with self._lock:
            if ref.digest in self._memory:
                self._memory.move_to_end(ref.digest)
                return self._memory[ref.digest]
        path = self._path(ref)
        try:
            data = self._check(ref, path.read_bytes())
        except FileNotFoundError:
            return None
        except CorruptObject as error:
            log.warning("local cache: %s: fetching it again", error)
            path.unlink(missing_ok=True)
            return None
        except OSError as error:
            log.warning("local cache: %s", error)
            return None
        self._remember(ref, data)
        return data

    def _remember(self, ref: ChunkRef, data: bytes) -> None:
        with self._lock:
            self._memory[ref.digest] = data
            while len(self._memory) > MEMORY_CHUNKS:
                self._memory.popitem(last=False)

    def _fetch(self, wanted: ChunkRef) -> bytes:
        """Read the part of the pack around ``wanted``, keep the good chunks, and return the wanted one."""
        slot = wanted.offset // WINDOW
        with self._lock:
            busy = self._busy[wanted.pack, slot]
        with busy:
            if (data := self._cached(wanted)) is not None:
                return data
            near = [ref for ref in self._by_pack[wanted.pack] if ref.offset // WINDOW == slot]
            start, end = near[0].offset, max(ref.offset + ref.length for ref in near)
            body = self._store.get(pack_key(wanted.pack), start, end - start)
            self.fetched += len(body)
            for ref in near:
                payload = body[ref.offset - start :][: ref.length]
                try:
                    checked = self._check(ref, payload)
                except CorruptObject:
                    if ref is wanted:
                        raise
                    continue
                self._store_locally(ref, payload)
                if ref.digest == wanted.digest:
                    data = checked
            assert data is not None
            self._remember(wanted, data)
            return data

    def _store_locally(self, ref: ChunkRef, payload: bytes) -> None:
        """Keep a payload for later. A full cache volume makes later reads slower, not wrong."""
        path = self._path(ref)
        temporary = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}")
        try:
            path.parent.mkdir(exist_ok=True)
            temporary.write_bytes(payload)
            os.replace(temporary, path)
        except OSError as error:
            log.warning("local cache: %s", error)
            with contextlib.suppress(OSError):
                temporary.unlink(missing_ok=True)

    def read(self, offset: int, length: int) -> bytes:
        size, parts = self._chunk_size, []
        end = offset + length
        while offset < end:
            number, skip = divmod(offset, size)
            take = min(size - skip, end - offset)
            ref = self._table.get(number)
            if ref is None:
                parts.append(bytes(take))
            else:
                data = self._cached(ref)
                parts.append((self._fetch(ref) if data is None else data)[skip : skip + take])
            offset += take
        return b"".join(parts)

    def prefetch(self) -> None:
        """Fetch every pack in the background. Reads do not wait for this."""
        with ThreadPoolExecutor(8) as pool:
            for refs in self._by_pack.values():
                seen: set[int] = set()
                for ref in refs:
                    if (slot := ref.offset // WINDOW) not in seen:
                        seen.add(slot)
                        pool.submit(self._prefetch_one, ref)

    def _prefetch_one(self, ref: ChunkRef) -> None:
        try:
            if self._cached(ref) is None:
                self._fetch(ref)
        except SnapshotError as error:
            log.warning("prefetch: %s", error)
