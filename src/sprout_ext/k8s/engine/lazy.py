"""On-demand read-only FUSE filesystem exposing one published disk as ``disk.img``.

``pyfuse3`` and ``trio`` are imported lazily inside runtime functions so importing the
``sprout_ext.k8s`` package on controller hosts without FUSE bindings remains lightweight.
"""

from __future__ import annotations

import argparse
import errno
import importlib
import logging
import os
import stat
import threading
from pathlib import Path
from typing import Any

from sprout_ext.k8s.transport import Store

from .format import SnapshotError
from .publisher import load_root, load_table
from .reader import ChunkReader, check_packs

FILE_NAME = b"disk.img"
FILE_INODE = 2
log = logging.getLogger("sprout_ext.k8s.lazy")


def make_disk_file_ops(reader: ChunkReader, size: int) -> Any:
    """Create a ``pyfuse3.Operations`` instance serving ``disk.img`` via ``reader``."""
    pyfuse3: Any = importlib.import_module("pyfuse3")
    trio: Any = importlib.import_module("trio")

    class DiskFile(pyfuse3.Operations):  # type: ignore[misc]
        """Read-only FUSE filesystem containing a single ``disk.img`` file."""

        def __init__(self) -> None:
            super().__init__()
            self._reader = reader
            self._size = size
            self._limit = trio.CapacityLimiter(32)

        async def getattr(self, inode: int, ctx: object = None) -> Any:
            entry = pyfuse3.EntryAttributes()
            entry.st_ino = inode
            is_file = inode == FILE_INODE
            entry.st_mode = stat.S_IFREG | 0o400 if is_file else stat.S_IFDIR | 0o500
            entry.st_size = self._size if is_file else 0
            entry.st_blksize = 4096
            entry.entry_timeout = entry.attr_timeout = 3600
            return entry

        async def lookup(self, parent: int, name: bytes, ctx: object = None) -> Any:
            if parent != pyfuse3.ROOT_INODE or name != FILE_NAME:
                raise pyfuse3.FUSEError(errno.ENOENT)
            return await self.getattr(FILE_INODE)

        async def open(self, inode: int, flags: int, ctx: object = None) -> Any:
            if flags & (os.O_WRONLY | os.O_RDWR):
                raise pyfuse3.FUSEError(errno.EROFS)
            return pyfuse3.FileInfo(fh=inode, keep_cache=True)

        async def read(self, handle: int, offset: int, length: int) -> bytes:
            count = max(0, min(length, self._size - offset))
            try:
                data: bytes = await trio.to_thread.run_sync(
                    self._reader.read, offset, count, limiter=self._limit
                )
                return data
            except (SnapshotError, OSError) as error:
                log.error("read at %d: %s", offset, error)
                raise pyfuse3.FUSEError(errno.EIO) from error

    return DiskFile()


def main() -> None:
    """Mount a published root digest read-only at ``--mount`` via FUSE."""
    pyfuse3: Any = importlib.import_module("pyfuse3")
    trio: Any = importlib.import_module("trio")

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", required=True)
    parser.add_argument("--endpoint", default=None)
    parser.add_argument("--root", required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--mount", type=Path, required=True)
    parser.add_argument("--retry-for", type=float, default=20.0)
    parser.add_argument("--prefetch", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(format="lazy: %(message)s", level=logging.INFO)
    store = Store(args.store, endpoint_url=args.endpoint, retry_for=args.retry_for)
    try:
        root = load_root(store, args.root)
        table = load_table(store, root)
        check_packs(store, table)
    except SnapshotError as error:
        raise SystemExit(f"cannot mount {args.root}: {error}") from error
    reader = ChunkReader(store, table, root.chunk_size, args.cache)
    args.mount.mkdir(parents=True, exist_ok=True)
    pyfuse3.init(make_disk_file_ops(reader, root.disk_size), str(args.mount), {"fsname=sprout-lazy", "ro"})
    if args.prefetch:
        threading.Thread(target=reader.prefetch, daemon=True).start()
    try:
        trio.run(pyfuse3.main)
    finally:
        pyfuse3.close(unmount=True)


if __name__ == "__main__":
    main()
