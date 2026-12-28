"""Writable sandbox disk with per-step XFS clones, background chunk upload, and bounded flushes.

Directory layout on the XFS volume:
- ``disk.img``: live ext4 disk loop-mounted at ``mnt``.
- ``steps/<n>.img``: XFS clone for step ``n`` while locally retained.
- ``steps/<n>.json``: root digest recorded atomically once step ``n`` is durable.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from .blockdev import changed_ranges, extents, mount_disk_file, run, unmount, used_bytes
from .format import SnapshotError
from .freezer import (
    DEFAULT_FREEZE_DEADLINE,
    DEFAULT_SYNC_DEADLINE,
    HELPER,
    FreezeFailed,
    Freezer,
    Timing,
    WriteLost,
)
from .publisher import DiskTable, Published, Publisher, load_root, load_table

#: ``barrier=0`` skips device flushes for the live disk; snapshots flush clones explicitly.
MOUNT_OPTIONS = "noatime,discard,barrier=0"
FORMAT_OPTIONS: tuple[str, ...] = ()
FREEZE_ATTEMPTS = 3
#: Retry delay after transient object-store or I/O upload failures, in seconds.
RETRY_DELAY = 1.0
#: Grace period while waiting for XFS space release before raising ``VolumeFull``.
RELEASE_GRACE = 30.0
DEFAULT_CLOSE_JOIN_TIMEOUT = 15.0

log = logging.getLogger("sprout_ext.k8s.sandbox")


class VolumeFull(SnapshotError):
    """The XFS volume exceeded ``volume_limit`` and no upload freed space in time."""


@dataclass(frozen=True)
class StepResult:
    """Measured timings for one ``snapshot`` call."""

    timing: Timing
    #: Milliseconds spent waiting for volume space.
    waited: float
    #: Total snapshot duration excluding ``waited``, in milliseconds.
    total: float


@dataclass(frozen=True)
class Durable:
    """Upload accounting for one durable step."""

    published: Published
    #: Bytes in 4 KiB blocks changed relative to the previous step.
    changed: int
    #: Seconds elapsed from local clone completion to durable root upload.
    lag: float


def format_disk(path: Path, size: int) -> None:
    """Create an empty ext4 disk image to clone via ``cp --reflink=always`` for each sandbox."""
    with path.open("wb") as file:
        file.truncate(size)
    initialise = ("-E", "lazy_itable_init=0,lazy_journal_init=0")
    run("mkfs.ext4", "-q", "-F", "-b", "4096", *initialise, *FORMAT_OPTIONS, str(path))


def write_durably(path: Path, text: str) -> None:
    """Atomically replace a small metadata file with fsync of file and parent directory."""
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as file:
        file.write(text)
        file.flush()
        os.fsync(file.fileno())
    os.replace(temporary, path)
    sync_directory(path.parent)


def sync_directory(path: Path) -> None:
    """Fsync directory entries for ``path``."""
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class SandboxDisk:
    """Mounted ext4 writable disk supporting per-step XFS snapshots and background uploads."""

    def __init__(
        self,
        directory: Path,
        publisher: Publisher,
        *,
        layers: tuple[str, ...] = (),
        volume_limit: int | None = None,
        keep_local: bool = False,
        helper: Sequence[str] = HELPER,
        freeze_deadline: float = DEFAULT_FREEZE_DEADLINE,
        sync_deadline: float = DEFAULT_SYNC_DEADLINE,
        notes: Path | None = None,
        on_durable: Callable[[int, Durable], None] | None = None,
    ) -> None:
        self.directory, self.publisher, self.layers = directory, publisher, layers
        self.volume_limit, self.keep_local = volume_limit, keep_local
        self.disk, self.mount_point = directory / "disk.img", directory / "mnt"
        self.steps = directory / "steps"
        self.durable: dict[int, Durable] = {}
        self._cloned_at: dict[int, float] = {}
        self._on_durable = on_durable
        self._changed = threading.Condition()
        self._stopping = False
        self._failure: BaseException | None = None
        self._last_error: str | None = None
        self._lost = False
        self._freezer = Freezer(
            self.mount_point,
            self.disk,
            deadline=freeze_deadline,
            sync_deadline=sync_deadline,
            helper=helper,
            notes=notes,
        )
        self._thread = threading.Thread(
            target=self._upload_loop, name=f"upload-{directory.name}", daemon=True
        )
        self._thread.start()

    @classmethod
    def create(cls, directory: Path, template: Path, publisher: Publisher, **options: object) -> SandboxDisk:
        """Initialize a sandbox directory by reflinking ``template`` and mounting ext4."""
        (directory / "steps").mkdir(parents=True)
        run("cp", "--reflink=always", str(template), str(directory / "disk.img"))
        cls._mount(directory)
        return cls(directory, publisher, **options)  # type: ignore[arg-type]

    @classmethod
    def reopen(cls, directory: Path, publisher: Publisher, **options: object) -> SandboxDisk:
        """Recover a sandbox after agent restart, thawing or rolling back to the last local step."""
        mount_point, steps = directory / "mnt", directory / "steps"
        mounted = os.path.ismount(mount_point)
        if mounted:
            Freezer.recover(mount_point)
        for partial in steps.glob("*.tmp"):
            partial.unlink()
        if not mounted:
            local = sorted(steps.glob("*.img"), key=lambda path: int(path.stem))
            if not local:
                raise SnapshotError(f"{directory}: the node restarted before the first step")
            fresh = directory / "disk.new"
            run("cp", "--reflink=always", "--remove-destination", str(local[-1]), str(fresh))
            os.replace(fresh, directory / "disk.img")
            cls._mount(directory)
        return cls(directory, publisher, **options)  # type: ignore[arg-type]

    @staticmethod
    def _mount(directory: Path) -> None:
        mount_disk_file(directory / "disk.img", directory / "mnt", MOUNT_OPTIONS)

    def local_steps(self) -> list[int]:
        """Return sorted step numbers that have a local clone file."""
        return sorted(int(path.stem) for path in self.steps.glob("*.img"))

    def recorded_steps(self) -> list[int]:
        """Return sorted step numbers known either locally or durably."""
        found = set(self.local_steps())
        for path in self.steps.glob("*.json"):
            if path.stem.isdigit():
                found.add(int(path.stem))
        return sorted(found)

    def root_of(self, step: int) -> str | None:
        """Return the durable root digest of ``step``, or None if not yet durable."""
        path = self.steps / f"{step}.json"
        if not path.is_file():
            return None
        return str(json.loads(path.read_text(encoding="utf-8"))["root"])

    @property
    def last_error(self) -> str | None:
        """Most recent upload error string; background uploader keeps retrying."""
        return self._last_error

    @property
    def is_lost(self) -> bool:
        """True once ``WriteLost`` has permanently shut down this live disk."""
        return self._lost

    def _check_open(self) -> None:
        if self._failure:
            raise SnapshotError("the uploader stopped") from self._failure
        if self._stopping:
            raise SnapshotError(f"{self.directory}: the disk is closed")

    def _wait_for_space(self, timeout: float | None) -> float:
        """Wait while volume usage exceeds ``volume_limit``; raise ``VolumeFull`` if stalled."""
        started = progress = time.monotonic()
        lowest = used_bytes(self.directory)
        while self.volume_limit is not None and (used := used_bytes(self.directory)) > self.volume_limit:
            with self._changed:
                self._check_open()
                if used < lowest or any(self.root_of(step) is None for step in self.local_steps()):
                    lowest, progress = min(used, lowest), time.monotonic()
                if time.monotonic() - progress > RELEASE_GRACE:
                    raise VolumeFull(f"{self.directory}: over the limit, and every step is durable")
                if timeout is not None and time.monotonic() - started > timeout:
                    raise VolumeFull(f"{self.directory}: no space after {timeout} s: {self._last_error}")
                self._changed.wait(0.1)
        return (time.monotonic() - started) * 1e3

    def snapshot(self, step: int, *, timeout: float | None = None) -> StepResult:
        """Clone the live disk for ``step`` and enqueue background upload."""
        self._check_open()
        if self._lost:
            raise WriteLost(f"{self.directory}: reopen the disk to go back to the last step")
        known = self.local_steps()
        if known and step <= known[-1]:
            raise ValueError(f"step {step} is not after step {known[-1]}")
        waited = self._wait_for_space(timeout)
        started = time.perf_counter()
        temporary, final = self.steps / f"{step}.tmp", self.steps / f"{step}.img"
        for attempt in range(1, FREEZE_ATTEMPTS + 1):
            temporary.unlink(missing_ok=True)
            try:
                timing = self._freezer.clone_to(temporary)
                break
            except WriteLost:
                self._lost = True
                temporary.unlink(missing_ok=True)
                self._freezer.shut_down()
                log.error("sandbox %s step %d: WriteLost; shut down live disk", self.directory.name, step)
                raise
            except FreezeFailed as error:
                log.warning(
                    "sandbox %s step %d: freeze attempt %d/%d failed: %s",
                    self.directory.name,
                    step,
                    attempt,
                    FREEZE_ATTEMPTS,
                    error,
                )
                if attempt == FREEZE_ATTEMPTS:
                    temporary.unlink(missing_ok=True)
                    raise
        with temporary.open("rb") as file:
            os.fsync(file.fileno())
        os.replace(temporary, final)
        sync_directory(self.steps)
        total = (time.perf_counter() - started) * 1e3
        with self._changed:
            self._cloned_at[step] = time.monotonic()
            self._changed.notify_all()
        log.info(
            "sandbox %s step %d cloned: sync=%.1fms frozen=%.1fms clone=%.1fms total=%.1fms",
            self.directory.name,
            step,
            timing.sync,
            timing.frozen,
            timing.clone,
            total,
        )
        return StepResult(timing, waited, total)

    def wait_durable(self, step: int, timeout: float | None = None) -> str:
        """Block until ``step`` is durable and return its root digest."""
        with self._changed:
            self._changed.wait_for(lambda: self._failure or self._stopping or self.root_of(step), timeout)
        root = self.root_of(step)
        if root:
            return root
        self._check_open()
        raise TimeoutError(f"step {step} is not durable after {timeout} s: {self._last_error}")

    def flush(self, *, timeout: float = 120.0) -> list[int]:
        """Wait up to ``timeout`` seconds for all cloned steps to upload; return pending step numbers."""
        deadline = time.monotonic() + max(0.0, timeout)
        steps = self.recorded_steps()
        pending: list[int] = []
        for step in steps:
            if self.root_of(step) is not None:
                continue
            remaining = max(0.0, deadline - time.monotonic())
            try:
                self.wait_durable(step, timeout=remaining)
            except (TimeoutError, SnapshotError) as error:
                log.warning("sandbox %s flush step %d incomplete: %s", self.directory.name, step, error)
                pending.append(step)
        return pending

    def _upload_loop(self) -> None:
        """Upload steps in order; retry store and I/O errors, halt on fatal bugs."""
        try:
            self._upload_steps()
        except BaseException as error:
            log.exception("sandbox %s uploader crashed", self.directory.name)
            with self._changed:
                self._failure = error
                self._changed.notify_all()

    def _next_step(self, after: int | None) -> int | None:
        """Wait for the next non-durable step, or return None once closing."""
        with self._changed:
            while not self._stopping:
                for step in self.local_steps():
                    if (after is None or step > after) and self.root_of(step) is None:
                        return step
                self._changed.wait()
        return None

    def _upload_steps(self) -> None:
        durable = [step for step in self.local_steps() if self.root_of(step)]
        previous = durable[-1] if durable else None
        for old in durable[:-1] if not self.keep_local else []:
            (self.steps / f"{old}.img").unlink()
        table: DiskTable | None = None if previous is not None else DiskTable()
        while (step := self._next_step(previous)) is not None:
            try:
                if table is None:
                    assert previous is not None
                    root = self.root_of(previous)
                    assert root is not None
                    table = load_table(self.publisher.store, load_root(self.publisher.store, root))
                table = self._upload_one(step, previous, table)
            except (SnapshotError, OSError) as error:
                self._last_error = f"{type(error).__name__}: {error}"
                log.warning(
                    "sandbox %s step %d upload failed (will retry): %s",
                    self.directory.name,
                    step,
                    self._last_error,
                )
                with self._changed:
                    self._changed.wait_for(lambda: self._stopping, RETRY_DELAY)
                continue
            if previous is not None and not self.keep_local:
                (self.steps / f"{previous}.img").unlink(missing_ok=True)
            previous = step
            with self._changed:
                self._changed.notify_all()

    def _upload_one(self, step: int, previous: int | None, table: DiskTable) -> DiskTable:
        image = self.steps / f"{step}.img"
        before = extents(self.steps / f"{previous}.img") if previous is not None else []
        ranges = changed_ranges(before, extents(image))
        labels = {"sandbox": self.directory.name, "step": str(step)}
        published, table = self.publisher.publish(image, ranges, table, layers=self.layers, labels=labels)
        lag = time.monotonic() - self._cloned_at.get(step, time.monotonic())
        record = Durable(published, sum(end - start for start, end in ranges), lag)
        if self._on_durable is not None:
            self._on_durable(step, record)
        write_durably(self.steps / f"{step}.json", json.dumps({"root": published.root}))
        self.durable[step] = record
        log.info(
            "sandbox %s step %d durable: root=%s uploaded=%dB lag=%.2fs",
            self.directory.name,
            step,
            published.root[:16],
            published.uploaded,
            lag,
        )
        return table

    def close(self, *, unmount_disk: bool = True, join_timeout: float = DEFAULT_CLOSE_JOIN_TIMEOUT) -> None:
        """Stop the uploader with a bounded wait, close the freezer, and optionally unmount ext4."""
        with self._changed:
            self._stopping = True
            self._changed.notify_all()
        self._thread.join(timeout=join_timeout)
        if self._thread.is_alive():
            log.warning(
                "sandbox %s uploader thread did not stop within %.1fs", self.directory.name, join_timeout
            )
        self._freezer.close()
        if unmount_disk:
            try:
                unmount(self.mount_point)
            except RuntimeError as error:
                log.warning(
                    "sandbox %s unmount failed (%s); falling back to lazy unmount", self.directory.name, error
                )
                unmount(self.mount_point, lazy=True)
