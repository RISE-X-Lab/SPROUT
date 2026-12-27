"""Describe a directory tree so exactly that two descriptions compare file by file."""

from __future__ import annotations

import hashlib
import os
import stat
from collections.abc import Collection
from pathlib import Path

BLOCK = 4096
#: Mount points of the running sandbox. They are not part of the snapshot.
SKIPPED = frozenset({"proc", "sys", "dev", "net"})

Entry = list[object]


class TreeScanner:
    """Scans one tree again and again, and reads only the files that changed."""

    def __init__(self, root: Path, skipped: Collection[str] = SKIPPED) -> None:
        self._root, self._skipped = str(root), skipped
        self._seen: dict[str, tuple[tuple[int, ...], str, list[bytes]]] = {}
        #: Bytes in 4 KiB file blocks whose content the previous scan did not hold anywhere.
        self.new_bytes = 0

    def _content(self, path: str, info: os.stat_result) -> tuple[tuple[int, ...], str, list[bytes]]:
        key = (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        old = self._seen.get(path)
        if old and old[0] == key:
            return old
        whole, blocks = hashlib.blake2b(digest_size=20), []
        with open(path, "rb") as file:
            while data := file.read(256 * BLOCK):
                whole.update(data)
                for i in range(0, len(data), BLOCK):
                    blocks.append(hashlib.blake2b(data[i : i + BLOCK], digest_size=12).digest())
        return key, whole.hexdigest(), blocks

    def scan(self) -> dict[str, Entry]:
        """Return type, mode, owner, time, size, links, target, attributes and content by path."""
        entries: dict[str, Entry] = {}
        seen: dict[str, tuple[tuple[int, ...], str, list[bytes]]] = {}
        known = {block for _, _, blocks in self._seen.values() for block in blocks}
        zero = hashlib.blake2b(bytes(BLOCK), digest_size=12).digest()
        known.add(zero)
        self.new_bytes = 0
        pending = [self._root]
        while pending:
            directory = pending.pop()
            for item in os.scandir(directory):
                if directory == self._root and item.name in self._skipped:
                    continue
                info = item.stat(follow_symlinks=False)
                kind = stat.S_IFMT(info.st_mode)
                entry: Entry = [info.st_mode, info.st_uid, info.st_gid, info.st_mtime_ns]
                names = sorted(os.listxattr(item.path, follow_symlinks=False))
                entry.append([[n, os.getxattr(item.path, n, follow_symlinks=False).hex()] for n in names])
                if kind == stat.S_IFREG:
                    content = seen[item.path] = self._content(item.path, info)
                    entry += [info.st_size, info.st_nlink, content[1]]
                    if content is not self._seen.get(item.path):
                        fresh = set(content[2]) - known
                        known |= fresh
                        self.new_bytes += min(info.st_size, len(fresh) * BLOCK)
                elif kind == stat.S_IFLNK:
                    entry.append(os.readlink(item.path))
                elif kind == stat.S_IFDIR:
                    pending.append(item.path)
                else:
                    entry.append(info.st_rdev)
                entries[os.path.relpath(item.path, self._root)] = entry
        self._seen = seen
        return entries


def differences(expected: dict[str, Entry], actual: dict[str, Entry]) -> list[str]:
    """Return one line for each path that is missing, extra or different."""
    lines = [f"missing: {path}" for path in expected.keys() - actual.keys()]
    lines += [f"extra: {path}" for path in actual.keys() - expected.keys()]
    for path in expected.keys() & actual.keys():
        if expected[path] != actual[path]:
            lines.append(f"different: {path}: {expected[path]} != {actual[path]}")
    return sorted(lines)
