"""Build a sandbox root from published disks: lazy read-only layers and one writable disk."""

from __future__ import annotations

import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path

from .blockdev import mount, mount_disk_file, unmount
from .format import SnapshotError
from .freezer import REPO
from .publisher import load_root
from .store import Store

MOUNT_DEADLINE = 60.0
#: The parts of the ext4 disk that overlayfs uses.
UPPER, WORK = "upper", "work"


def mount_overlay(lowers: Sequence[Path], writable: Path | None, target: Path) -> None:
    """Mount an overlay at ``target``. ``lowers`` is topmost first. Without ``writable`` it is read-only."""
    options = "index=off,metacopy=off,redirect_dir=off,lowerdir=" + ":".join(map(str, lowers))
    if writable is not None:
        for name in (UPPER, WORK):
            (writable / name).mkdir(exist_ok=True)
        (writable / UPPER).chmod(0o755)
        options += f",upperdir={writable / UPPER},workdir={writable / WORK}"
    mount("overlay", target, "overlay", options)


class LazyDisk:
    """One published disk, mounted read-only through ``lazy``."""

    def __init__(self, store_url: str, root: str, directory: Path, cache: Path, *flags: str) -> None:
        self.root, self.mount_point, self._fuse = root, directory / "mnt", directory / "fuse"
        directory.mkdir(parents=True, exist_ok=True)
        self._log = directory / "log"
        argv = [sys.executable, "-m", "ops.k8s_snapshots.lazy", "--store", store_url, "--root", root]
        argv += ["--cache", str(cache), "--mount", str(self._fuse), *flags]
        with self._log.open("w") as log:
            self.process = subprocess.Popen(argv, cwd=REPO, stdout=log, stderr=log, start_new_session=True)
        deadline = time.monotonic() + MOUNT_DEADLINE
        image = self._fuse / "disk.img"
        while not image.exists():
            if self.process.poll() is not None or time.monotonic() > deadline:
                self.process.kill()
                raise SnapshotError(f"lazy mount failed: {self.log.strip()[-500:]}")
            time.sleep(0.01)
        try:
            mount_disk_file(image, self.mount_point, "ro,noload,noatime", read_only=True, direct_io=False)
        except BaseException:
            unmount(self._fuse)
            self.process.wait()
            raise

    @property
    def log(self) -> str:
        return self._log.read_text()

    def close(self) -> None:
        unmount(self.mount_point)
        unmount(self._fuse)
        self.process.wait()


class RemoteSnapshot:
    """The layers of a published snapshot, ready for an overlay.

    ``image`` is the lowest layer when the node has it mounted already. It stays open.
    """

    def __init__(
        self,
        store_url: str,
        root: str,
        directory: Path,
        cache: Path,
        *flags: str,
        image: LazyDisk | None = None,
    ) -> None:
        below = load_root(Store(store_url), root).layers
        self.layers = (*below, root)
        if image and image.root != self.layers[0]:
            raise ValueError(f"the snapshot needs the image {self.layers[0]}, not {image.root}")
        self.disks: list[LazyDisk] = [image] if image else []
        self._kept = len(self.disks)
        try:
            for name in self.layers[self._kept :]:
                self.disks.append(LazyDisk(store_url, name, directory / name[:16], cache, *flags))
        except BaseException:
            self.close()
            raise

    @property
    def lowers(self) -> list[Path]:
        """The lower directories. The lowest layer is an image, so its files are at its top."""
        image, *writable = self.disks
        return [*(disk.mount_point / UPPER for disk in reversed(writable)), image.mount_point]

    def close(self) -> None:
        while len(self.disks) > self._kept:
            self.disks.pop().close()
