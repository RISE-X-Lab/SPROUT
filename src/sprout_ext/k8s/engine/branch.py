"""Assemble a sandbox overlay from lazy read-only FUSE layers and a writable XFS disk."""

from __future__ import annotations

import logging
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path

from sprout_ext.k8s.transport import Store

from .blockdev import mount, mount_disk_file, unmount
from .format import SnapshotError
from .publisher import load_root

MOUNT_DEADLINE = 60.0
CLOSE_TIMEOUT = 10.0
#: Overlayfs subdirectories inside each writable ext4 disk.
UPPER, WORK = "upper", "work"

log = logging.getLogger("sprout_ext.k8s.branch")


def mount_overlay(lowers: Sequence[Path], writable: Path | None, target: Path) -> None:
    """Mount an overlayfs at ``target``; ``lowers`` is ordered topmost first."""
    options = "index=off,metacopy=off,redirect_dir=off,lowerdir=" + ":".join(map(str, lowers))
    if writable is not None:
        for name in (UPPER, WORK):
            (writable / name).mkdir(exist_ok=True)
        (writable / UPPER).chmod(0o755)
        options += f",upperdir={writable / UPPER},workdir={writable / WORK}"
    mount("overlay", target, "overlay", options)


class LazyDisk:
    """One published disk mounted read-only via the ``sprout_ext.k8s.engine.lazy`` FUSE helper."""

    def __init__(
        self,
        store_url: str,
        root: str,
        directory: Path,
        cache: Path,
        *flags: str,
        endpoint_url: str | None = None,
    ) -> None:
        self.root, self.mount_point, self._fuse = root, directory / "mnt", directory / "fuse"
        directory.mkdir(parents=True, exist_ok=True)
        self._log = directory / "log"
        argv = [
            sys.executable,
            "-m",
            "sprout_ext.k8s.engine.lazy",
            "--store",
            store_url,
            "--root",
            root,
            "--cache",
            str(cache),
            "--mount",
            str(self._fuse),
            *flags,
        ]
        if endpoint_url:
            argv += ["--endpoint", endpoint_url]
        with self._log.open("w") as log_file:
            self.process = subprocess.Popen(argv, stdout=log_file, stderr=log_file, start_new_session=True)
        deadline = time.monotonic() + MOUNT_DEADLINE
        image = self._fuse / "disk.img"
        while not image.exists():
            if self.process.poll() is not None or time.monotonic() > deadline:
                self.process.kill()
                try:
                    self.process.wait(timeout=CLOSE_TIMEOUT)
                except subprocess.TimeoutExpired:
                    log.error("lazy helper pid=%s did not exit after kill", self.process.pid)
                raise SnapshotError(f"lazy mount failed: {self.log.strip()[-500:]}")
            time.sleep(0.01)
        try:
            mount_disk_file(image, self.mount_point, "ro,noload,noatime", read_only=True, direct_io=False)
        except BaseException:
            self._teardown_fuse()
            raise

    @property
    def log(self) -> str:
        return self._log.read_text(errors="replace") if self._log.is_file() else ""

    def _teardown_fuse(self) -> None:
        try:
            unmount(self._fuse)
        except RuntimeError as error:
            log.warning("lazy unmount %s failed (%s); falling back to lazy unmount", self._fuse, error)
            try:
                unmount(self._fuse, lazy=True)
            except RuntimeError as lazy_error:
                log.warning("lazy unmount -l %s failed: %s", self._fuse, lazy_error)
        try:
            self.process.wait(timeout=CLOSE_TIMEOUT)
        except subprocess.TimeoutExpired:
            log.warning("lazy helper pid=%s hung after unmount; killing", self.process.pid)
            self.process.kill()
            try:
                self.process.wait(timeout=CLOSE_TIMEOUT)
            except subprocess.TimeoutExpired:
                log.error("lazy helper pid=%s did not exit after kill", self.process.pid)

    def close(self) -> None:
        """Unmount the loop ext4 mount and FUSE helper with bounded timeouts."""
        try:
            unmount(self.mount_point)
        except RuntimeError as error:
            log.warning("unmount %s failed (%s); trying lazy unmount", self.mount_point, error)
            unmount(self.mount_point, lazy=True)
        self._teardown_fuse()


class RemoteSnapshot:
    """All read-only layers of a published snapshot mounted lazily for an overlay."""

    def __init__(
        self,
        store_url: str,
        root: str,
        directory: Path,
        cache: Path,
        *flags: str,
        image: LazyDisk | None = None,
        endpoint_url: str | None = None,
    ) -> None:
        store = Store(store_url, endpoint_url=endpoint_url)
        try:
            below = load_root(store, root).layers
        finally:
            store.close()
        self.layers = (*below, root)
        if image and image.root != self.layers[0]:
            raise ValueError(f"the snapshot needs the image {self.layers[0]}, not {image.root}")
        self.disks: list[LazyDisk] = [image] if image else []
        self._kept = len(self.disks)
        try:
            for idx, name in enumerate(self.layers[self._kept :], start=self._kept):
                self.disks.append(
                    LazyDisk(
                        store_url,
                        name,
                        directory / f"{idx:02d}-{name[:16]}",
                        cache,
                        *flags,
                        endpoint_url=endpoint_url,
                    )
                )
        except BaseException:
            self.close()
            raise

    @property
    def lowers(self) -> list[Path]:
        """Lower directories ordered topmost first; the lowest layer is the base image root."""
        image, *writable = self.disks
        return [*(disk.mount_point / UPPER for disk in reversed(writable)), image.mount_point]

    def close(self) -> None:
        """Close all layers opened by this ``RemoteSnapshot``."""
        while len(self.disks) > self._kept:
            self.disks.pop().close()
