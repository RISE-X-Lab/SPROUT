"""Linux calls on filesystems and disk files: freeze, clone, extent maps, loop mounts.

Operations that mount, freeze, or clone require root and an XFS volume with reflink.
Extent-map comparison is pure Python and runs without privileges.
"""

from __future__ import annotations

import ctypes
import errno
import fcntl
import os
import struct
import subprocess
from collections.abc import Sequence
from pathlib import Path

FIFREEZE = 0xC0045877
FITHAW = 0xC0045878
FICLONE = 0x40049409
EXT4_IOC_SHUTDOWN = 0x8004587D
SHUTDOWN_WITHOUT_LOG_FLUSH = 2
FS_IOC_FIEMAP = 0xC020660B
FIEMAP_SYNC = 1
EXTENT_LAST = 0x1
#: Kernel does not know the final physical block yet: UNKNOWN or DELALLOC.
EXTENT_UNSETTLED = 0x2 | 0x4
EXTENT_UNWRITTEN = 0x800
_FIEMAP_HEADER = struct.Struct("=QQIIII")
_FIEMAP_EXTENT = struct.Struct("=QQQQQIIII")
_FIEMAP_BATCH = 2048
DEFAULT_CMD_TIMEOUT = 120.0

#: (logical start, logical end, physical start or None if unsettled, flags)
Extent = tuple[int, int, int | None, int]

_libc = ctypes.CDLL(None, use_errno=True)


def run(*argv: str, timeout: float = DEFAULT_CMD_TIMEOUT) -> str:
    """Run a command with a bounded timeout and return stdout; raise ``RuntimeError`` on failure."""
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(f"{' '.join(argv)}: timed out after {timeout} s") from error
    if done.returncode:
        raise RuntimeError(f"{' '.join(argv)}: exit {done.returncode}: {done.stderr.strip()[-500:]}")
    return done.stdout


def syncfs(fd: int) -> None:
    """Flush dirty data of the filesystem containing ``fd`` to its block device."""
    if _libc.syncfs(fd):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def freeze(fd: int) -> None:
    """Freeze writes to the filesystem containing ``fd``."""
    fcntl.ioctl(fd, FIFREEZE, 0)


def thaw(fd: int) -> bool:
    """Thaw the filesystem of ``fd``; return False if it was not frozen."""
    try:
        fcntl.ioctl(fd, FITHAW, 0)
    except OSError as error:
        if error.errno == errno.EINVAL:
            return False
        raise
    return True


def shut_down(fd: int) -> None:
    """Permanently shut down an ext4 filesystem until remounted."""
    fcntl.ioctl(fd, EXT4_IOC_SHUTDOWN, struct.pack("=I", SHUTDOWN_WITHOUT_LOG_FLUSH))


def clone(source_fd: int, target_fd: int) -> None:
    """Clone ``source_fd`` into ``target_fd`` via XFS ``FICLONE``."""
    fcntl.ioctl(target_fd, FICLONE, source_fd)


def extents(path: Path) -> list[Extent]:
    """Return the extent map of a file in logical order; holes are omitted."""
    found: list[Extent] = []
    fd = os.open(path, os.O_RDONLY)
    try:
        position = 0
        while True:
            buffer = bytearray(_FIEMAP_HEADER.size + _FIEMAP_BATCH * _FIEMAP_EXTENT.size)
            _FIEMAP_HEADER.pack_into(buffer, 0, position, 2**63 - 1, FIEMAP_SYNC, 0, _FIEMAP_BATCH, 0)
            fcntl.ioctl(fd, FS_IOC_FIEMAP, buffer)
            count = _FIEMAP_HEADER.unpack_from(buffer)[3]
            if not count:
                return found
            flags = 0
            for i in range(count):
                offset = _FIEMAP_HEADER.size + i * _FIEMAP_EXTENT.size
                start, physical, length, _, _, flags, _, _, _ = _FIEMAP_EXTENT.unpack_from(buffer, offset)
                place = None if flags & EXTENT_UNSETTLED else physical
                found.append((start, start + length, place, flags & EXTENT_UNWRITTEN))
                position = start + length
            if flags & EXTENT_LAST:
                return found
    finally:
        os.close(fd)


def changed_ranges(old: Sequence[Extent], new: Sequence[Extent]) -> list[tuple[int, int]]:
    """Return logical byte ranges that do not share physical blocks between two live clones."""
    edges = sorted({edge for start, end, _, _ in (*old, *new) for edge in (start, end)})
    changed: list[tuple[int, int]] = []
    i = j = 0
    for start, end in zip(edges, edges[1:], strict=False):
        while i < len(old) and old[i][1] <= start:
            i += 1
        while j < len(new) and new[j][1] <= start:
            j += 1
        before = old[i] if i < len(old) and old[i][0] <= start else None
        after = new[j] if j < len(new) and new[j][0] <= start else None
        if before is None and after is None:
            continue
        if before is not None and after is not None and before[2] is not None and after[2] is not None:
            same_place = before[2] - before[0] == after[2] - after[0]
            if same_place and before[3] == after[3]:
                continue
        if changed and changed[-1][1] == start:
            changed[-1] = (changed[-1][0], end)
        else:
            changed.append((start, end))
    return changed


def attach_loop(disk: Path, *, read_only: bool = False, direct_io: bool = True) -> str:
    """Attach ``disk`` to a free loop device with 4 KiB sectors and return its path."""
    argv = ["losetup", "--find", "--show", "--sector-size", "4096"]
    argv += ["--direct-io=on"] if direct_io else []
    argv += ["--read-only"] if read_only else []
    return run(*argv, str(disk)).strip()


def detach_loop(device: str) -> None:
    """Detach loop device ``device``."""
    run("losetup", "--detach", device)


def mount(source: str, target: Path, kind: str, options: str) -> None:
    """Mount filesystem ``source`` of type ``kind`` at ``target``."""
    target.mkdir(parents=True, exist_ok=True)
    run("mount", "-t", kind, "-o", options, source, str(target))


def unmount(target: Path, *, lazy: bool = False) -> None:
    """Unmount ``target``."""
    argv = ["umount", "-l", str(target)] if lazy else ["umount", str(target)]
    run(*argv)


def mount_disk_file(
    disk: Path, target: Path, options: str, *, read_only: bool = False, direct_io: bool = True
) -> None:
    """Mount the ext4 filesystem inside ``disk``; kernel releases the loop on unmount."""
    device = attach_loop(disk, read_only=read_only, direct_io=direct_io)
    try:
        mount(device, target, "ext4", options)
    finally:
        detach_loop(device)


def used_bytes(path: Path) -> int:
    """Return used bytes on the filesystem containing ``path``."""
    status = os.statvfs(path)
    return (status.f_blocks - status.f_bfree) * status.f_frsize
