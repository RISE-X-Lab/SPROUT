"""The writable disk of one sandbox: per-step snapshots, background upload, bounded local space.

The layout under the sandbox directory on the XFS volume:

- ``disk.img``: the live disk. It holds ext4 and is loop-mounted at ``mnt``.
- ``steps/<n>.img``: the clone for step n. It exists only when the step is locally available.
- ``steps/<n>.json``: the root digest of step n. It exists only when the step is durable.
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from .blockdev import changed_ranges, extents, mount_disk_file, run, unmount, used_bytes
from .format import SnapshotError
from .freezer import HELPER, FreezeFailed, Freezer, Timing, WriteLost
from .publisher import DiskTable, Published, Publisher, load_root, load_table

#: ``barrier=0`` leaves out the device flushes of ext4. They would protect only the live disk, which
#: a node restart discards. ``snapshot`` flushes each clone itself.
MOUNT_OPTIONS = "noatime,discard,barrier=0"
FORMAT_OPTIONS: tuple[str, ...] = ()
FREEZE_ATTEMPTS = 3
#: How long the uploader waits before it tries a failed step again, in seconds.
RETRY_DELAY = 1.0
#: How long a full volume with nothing left to upload may stay without a release, in seconds. XFS
#: frees deleted clones in the background, and other sandboxes on the volume upload too.
RELEASE_GRACE = 30.0


class VolumeFull(SnapshotError):
    """The volume is over its limit, and no upload can release space."""


@dataclass(frozen=True)
class StepResult:
    """What one snapshot call cost the sandbox."""

    timing: Timing
    #: Time spent waiting for space on the volume, in milliseconds.
    waited: float
    #: The whole call without ``waited``, in milliseconds.
    total: float


@dataclass(frozen=True)
class Durable:
    """What one step cost to upload."""

    published: Published
    #: Bytes in 4 KiB blocks that changed since the previous step.
    changed: int
    #: Seconds from the local clone to the root in the store. It includes time in the queue.
    lag: float


def format_disk(path: Path, size: int) -> None:
    """Create an empty ext4 disk file. Clone one such file for each sandbox."""
    with path.open("wb") as file:
        file.truncate(size)
    initialise = ("-E", "lazy_itable_init=0,lazy_journal_init=0")
    run("mkfs.ext4", "-q", "-F", "-b", "4096", *initialise, *FORMAT_OPTIONS, str(path))


def write_durably(path: Path, text: str) -> None:
    """Replace a small file so that a crash leaves the old one or the new one."""
    temporary = path.with_suffix(".tmp")
    with temporary.open("w") as file:
        file.write(text)
        file.flush()
        os.fsync(file.fileno())
    os.replace(temporary, path)
    sync_directory(path.parent)


def sync_directory(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class SandboxDisk:
    """A mounted writable disk that takes snapshots and uploads them in the background."""

    def __init__(
        self,
        directory: Path,
        publisher: Publisher,
        *,
        layers: tuple[str, ...] = (),
        volume_limit: int | None = None,
        keep_local: bool = False,
        helper: Sequence[str] = HELPER,
        freeze_deadline: float = 10,
    ) -> None:
        self.directory, self.publisher, self.layers = directory, publisher, layers
        self.volume_limit, self.keep_local = volume_limit, keep_local
        self.disk, self.mount_point = directory / "disk.img", directory / "mnt"
        self.steps = directory / "steps"
        self.durable: dict[int, Durable] = {}
        self._cloned_at: dict[int, float] = {}
        self._changed = threading.Condition()
        self._stopping = False
        self._failure: BaseException | None = None
        self._last_error: str | None = None
        self._lost = False
        self._freezer = Freezer(self.mount_point, self.disk, deadline=freeze_deadline, helper=helper)
        self._thread = threading.Thread(
            target=self._upload_loop, name=f"upload-{directory.name}", daemon=True
        )
        self._thread.start()

    @classmethod
    def create(cls, directory: Path, template: Path, publisher: Publisher, **options: object) -> SandboxDisk:
        """Make a sandbox directory with a clone of the empty disk ``template``, and mount it."""
        (directory / "steps").mkdir(parents=True)
        run("cp", "--reflink=always", str(template), str(directory / "disk.img"))
        cls._mount(directory)
        return cls(directory, publisher, **options)  # type: ignore[arg-type]

    @classmethod
    def reopen(cls, directory: Path, publisher: Publisher, **options: object) -> SandboxDisk:
        """Take over a sandbox after the agent died.

        A mount that still exists goes on, and is thawed first. Without a mount, after a node
        restart or a ``close``, the last local step replaces the live disk.
        """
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
            # A new file, because an old mount that is still in use elsewhere may write to the old one.
            fresh = directory / "disk.new"
            run("cp", "--reflink=always", "--remove-destination", str(local[-1]), str(fresh))
            os.replace(fresh, directory / "disk.img")
            cls._mount(directory)
        return cls(directory, publisher, **options)  # type: ignore[arg-type]

    @staticmethod
    def _mount(directory: Path) -> None:
        mount_disk_file(directory / "disk.img", directory / "mnt", MOUNT_OPTIONS)

    def local_steps(self) -> list[int]:
        return sorted(int(path.stem) for path in self.steps.glob("*.img"))

    def root_of(self, step: int) -> str | None:
        """Return the root digest of a durable step, or None."""
        path = self.steps / f"{step}.json"
        return json.loads(path.read_text())["root"] if path.is_file() else None

    @property
    def last_error(self) -> str | None:
        """The last upload error. The uploader goes on trying."""
        return self._last_error

    def _check_open(self) -> None:
        if self._failure:
            raise SnapshotError("the uploader stopped") from self._failure
        if self._stopping:
            raise SnapshotError(f"{self.directory}: the disk is closed")

    def _wait_for_space(self, timeout: float | None) -> float:
        """Block while the volume is over its limit. Return the wait in milliseconds.

        Raise ``VolumeFull`` when no step of this sandbox waits for its upload, and nothing else
        releases space either.
        """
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
        """Make step ``step`` locally available. Wait first if the volume is over its limit.

        The step must be larger than each earlier one. This raises when no valid clone exists.
        ``WriteLost`` stops the live disk, because it lacks data. Every later call raises it too.
        """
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
                raise
            except FreezeFailed:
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
        return StepResult(timing, waited, total)

    def wait_durable(self, step: int, timeout: float | None = None) -> str:
        """Block until ``step`` is durable, and return its root digest."""
        with self._changed:
            self._changed.wait_for(lambda: self._failure or self._stopping or self.root_of(step), timeout)
        root = self.root_of(step)
        if root:
            return root
        self._check_open()
        raise TimeoutError(f"step {step} is not durable after {timeout} s: {self._last_error}")

    def _upload_loop(self) -> None:
        """Upload the steps in order. Retry store and I/O errors forever, and stop on any other."""
        try:
            self._upload_steps()
        except BaseException as error:
            with self._changed:
                self._failure = error
                self._changed.notify_all()

    def _next_step(self, after: int | None) -> int | None:
        """Wait for the next step that is not durable. Return None when the disk closes."""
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
        write_durably(self.steps / f"{step}.json", json.dumps({"root": published.root}))
        lag = time.monotonic() - self._cloned_at.get(step, time.monotonic())
        self.durable[step] = Durable(published, sum(end - start for start, end in ranges), lag)
        return table

    def close(self, *, unmount_disk: bool = True) -> None:
        """Stop the uploader after its current step, and unmount the disk."""
        with self._changed:
            self._stopping = True
            self._changed.notify_all()
        self._thread.join()
        self._freezer.close()
        if unmount_disk:
            unmount(self.mount_point)
