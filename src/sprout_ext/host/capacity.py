"""Space and pull admission for cooperating Extension processes on a managed Linux host."""

from __future__ import annotations

import asyncio
import fcntl
import hashlib
import json
import math
import os
import re
import subprocess
import tempfile
import time
from collections.abc import AsyncIterator, Callable
from contextlib import ExitStack, asynccontextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import BinaryIO

from sprout_ext.coord.leases import Admission
from sprout_ext.coord.service import Session
from sprout_ext.core.contracts import Task
from sprout_ext.host.cache import Cache, Image, Observation, _lock
from sprout_ext.host.inputs import Bundle
from sprout_sandbox.btrfs_store import config_path


class Paused(RuntimeError):
    """Admission must wait for a new measurement."""


class _Shortage(Paused):
    def __init__(self, message: str, paths: set[Path]):
        super().__init__(message)
        self.paths = paths


def _inventory(cache: Cache) -> Path:
    scope = (cache.uid, str(cache.graph_root), str(cache.pool.store.path))
    return cache.locks / hashlib.sha256(json.dumps(scope).encode()).hexdigest()


def _file_identity(path: Path) -> list[int]:
    stat = path.lstat()
    return [stat.st_dev, stat.st_ino, stat.st_ctime_ns]


def _identity(base: Path) -> list[list[int]]:
    return [_file_identity(base), _file_identity(config_path(base))]


@dataclass(frozen=True)
class Space:
    data: int
    metadata: int

    def __post_init__(self) -> None:
        if any(type(n) is not int or n < 0 for n in (self.data, self.metadata)):
            raise ValueError("expected nonnegative byte counts")

    def __add__(self, other: Space) -> Space:
        return Space(self.data + other.data, self.metadata + other.metadata)


@dataclass(frozen=True)
class Growth:
    pull: Space
    extract: Space
    sandbox: Space
    upload: Space


@dataclass(frozen=True)
class Volume:
    """Free bytes. Only non-btrfs filesystems omit a separate metadata pool."""

    key: str
    data: int
    metadata: int | None


def measure_linux(path: Path) -> Volume | None:
    """Measure btrfs pools and their share of unallocated device bytes in one sample."""

    def read(*args: str) -> str:
        return subprocess.check_output(args, text=True, stderr=subprocess.DEVNULL, timeout=5)

    mount = read("findmnt", "-n", "-o", "FSTYPE,UUID", "--target", str(path)).split()
    stat = os.statvfs(path)
    free = stat.f_bavail * stat.f_frsize
    if len(mount) not in (1, 2):
        return None
    if mount[0] != "btrfs":
        return Volume(f"dev:{path.stat().st_dev}", free, None)
    if len(mount) != 2:
        return None
    usage = read("btrfs", "filesystem", "usage", "-b", str(path))
    lines = [" ".join(line.split()) for line in usage.splitlines()]
    if "Device missing: 0" not in lines or "Multiple profiles: no" not in lines:
        return None
    unallocated = re.findall(r"Device unallocated:\s*(\d+)$", usage, re.MULTILINE)
    if len(unallocated) != 1:
        return None
    # Split physical bytes before converting each half to logical bytes. A DUP
    # block consumes two physical copies. Never offer the same byte to both pools.
    share = int(unallocated[0]) // 2
    pools: dict[str, int] = {}
    for line in lines:
        if not line.startswith(("Data,", "Metadata,", "Data+", "Metadata+")):
            continue
        match = re.fullmatch(
            r"(Data|Metadata),(single|DUP):\s+Size:(\d+),\s+Used:(\d+)(?:\s+\([\d.]+%\))?", line
        )
        if not match or match[1] in pools:
            return None
        remaining = int(match[3]) - int(match[4])
        if remaining < 0:
            return None
        pools[match[1]] = remaining + share // (2 if match[2] == "DUP" else 1)
    if pools.keys() != {"Data", "Metadata"}:
        return None
    return Volume("btrfs:" + mount[1], min(free, pools["Data"]), pools["Metadata"])


def _try_lock(file: BinaryIO, mode: int = fcntl.LOCK_EX) -> bool:
    try:
        fcntl.flock(file, mode | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False


def _outstanding(directory: Path) -> dict[str, Space]:
    total: dict[str, Space] = {}
    for path in directory.glob("*.hold"):
        try:
            file = path.open("rb")
        except FileNotFoundError:
            continue
        with file:
            if _try_lock(file):
                path.unlink(missing_ok=True)
                continue
            for key, pair in json.load(file).items():
                total[key] = total.get(key, Space(0, 0)) + Space(**pair)
    return total


@dataclass(frozen=True)
class Capacity:
    cache: Cache
    uploads: Path
    floor: Space
    pulls: int
    measure: Callable[[Path], Volume | None] = measure_linux
    interval: float = 30

    def __post_init__(self) -> None:
        if (
            type(self.pulls) is not int
            or self.pulls < 1
            or not math.isfinite(self.interval)
            or self.interval <= 0
        ):
            raise ValueError("expected positive pull count and interval")

    def _sample(self, plan: Growth) -> tuple[dict[str, Space], dict[str, Volume], dict[str, set[Path]]]:
        needs: dict[str, Space] = {}
        free: dict[str, Volume] = {}
        paths: dict[str, set[Path]] = {}
        store = self.cache.pool.store.path
        for path, estimate in (
            (self.cache.graph_root, plan.pull),
            (store, plan.extract + plan.sandbox),
            (self.uploads, plan.upload),
        ):
            sample = self.measure(path)
            if not sample or not sample.key or (path == store and sample.metadata is None):
                raise Paused("unknown filesystem or metadata")
            if (
                type(sample.data) is not int
                or sample.data < 0
                or (sample.metadata is not None and (type(sample.metadata) is not int or sample.metadata < 0))
            ):
                raise Paused("invalid capacity")
            key = sample.key
            paths.setdefault(key, set()).add(path)
            needs[key] = needs.get(key, Space(0, 0)) + estimate
            old = free.get(key)
            if old:
                if (old.metadata is None) != (sample.metadata is None):
                    raise Paused("inconsistent filesystem")
                sample = Volume(
                    key,
                    min(old.data, sample.data),
                    None if old.metadata is None else min(old.metadata, sample.metadata or 0),
                )
            free[key] = sample
        return needs, free, paths

    async def _check(self, plan: Growth, existing: dict[str, Space] | None = None) -> dict[str, Space]:
        """Caller owns the host admission lock. A live recheck already appears in outstanding holds."""
        try:
            needs, free, paths = await asyncio.to_thread(self._sample, plan)
            if existing is not None and existing != needs:
                raise Paused("filesystem changed")
            held = _outstanding(self.cache.locks)
        except (OSError, ValueError, TypeError, AttributeError, subprocess.SubprocessError):
            raise Paused("unknown space or reservation") from None
        for key, amount in needs.items():
            required = held.get(key, Space(0, 0)) + self.floor
            if existing is None:
                required += amount
            sample = free[key]
            if sample.data < required.data:
                raise _Shortage(f"{key} data {sample.data} < {required.data}", paths[key])
            if sample.metadata is not None and sample.metadata < required.metadata:
                raise _Shortage(f"{key} metadata {sample.metadata} < {required.metadata}", paths[key])
        return needs

    @asynccontextmanager
    async def reserve(self, plan: Growth) -> AsyncIterator[Reservation]:
        """Reserve the whole plan before warm-up or claim. Keep the context through cleanup."""
        directory = self.cache.locks
        with ExitStack() as stack:
            async with _lock(directory, "admission"):
                limits = directory / "pull-limit"
                if not limits.exists():
                    limits.write_text(str(self.pulls))
                if limits.read_text() != str(self.pulls):
                    raise Paused("inconsistent host pull limit")
                needs = await self._check(plan)
                file = stack.enter_context(
                    tempfile.NamedTemporaryFile(dir=directory, suffix=".hold", delete=False)
                )
                stack.callback(Path(file.name).unlink, missing_ok=True)
                fcntl.flock(file, fcntl.LOCK_EX)
                file.write(json.dumps({key: asdict(amount) for key, amount in needs.items()}).encode())
                file.flush()
                hold = Reservation(self, plan, needs, stack)
            monitor = asyncio.create_task(hold._monitor())
            try:
                yield hold
            finally:
                hold.paused.set()
                monitor.cancel()


class Reservation:
    def __init__(self, manager: Capacity, plan: Growth, needs: dict[str, Space], stack: ExitStack):
        self.manager = manager
        self.plan = plan
        self.reserved = needs
        self._stack = stack
        self.paused = asyncio.Event()
        self._checked = time.monotonic()
        self._pins: list[Observation] = []

    @property
    def pins(self) -> tuple[Observation, ...]:
        return tuple(self._pins)

    @asynccontextmanager
    async def admission(
        self, session: Session, task: Task, bundle: Bundle, guard: Admission, *, ttl: float
    ) -> AsyncIterator[Admission]:
        """Open only around the local lease operation. Keep the outer reservation through use."""
        async with self.manager.cache.admission(
            session,
            task,
            bundle,
            self.pins,
            lambda db, worker, current: self.eligible and guard(db, worker, current) is True,
            ttl=ttl,
        ) as admit:
            await self.check()
            yield admit

    @property
    def eligible(self) -> bool:
        """Memory-only predicate for the locked server guard."""
        return not self.paused.is_set() and time.monotonic() - self._checked < 2 * self.manager.interval

    async def check(self) -> None:
        if self.paused.is_set():
            raise Paused("reservation inactive")
        try:
            async with _lock(self.manager.cache.locks, "admission"):
                await self.manager._check(self.plan, self.reserved)
                self._checked = time.monotonic()
        except (Paused, OSError):
            self.paused.set()
            raise

    async def _monitor(self) -> None:
        while not self.paused.is_set():
            await asyncio.sleep(self.manager.interval)
            try:
                await self.check()
            except (Paused, OSError):
                return

    @asynccontextmanager
    async def pull_slot(self) -> AsyncIterator[None]:
        while True:
            for index in range(self.manager.pulls):
                with (self.manager.cache.locks / f"pull-{index}").open("ab") as file:
                    if _try_lock(file):
                        await self.check()
                        yield
                        return
            await asyncio.sleep(0.025)

    async def before_extract(self, image: Image, image_id: str) -> None:
        await self.check()

    async def pin(self, ready: Observation) -> None:
        await self.check()
        if ready.state != "ready" or not ready.image_id or not re.fullmatch("[0-9a-f]{64}", ready.image_id):
            raise Paused("unverified base")
        file = self._stack.enter_context((self.manager.cache.locks / f"{ready.image_id}.pin").open("ab"))
        if not _try_lock(file, fcntl.LOCK_SH):
            raise Paused("eviction in progress")
        cache = self.manager.cache
        directory = _inventory(cache)
        directory.mkdir(exist_ok=True)
        marker = directory / ready.image_id
        entry = dict(image=asdict(ready.image), identity=_identity(cache.pool.store.bases / ready.image_id))
        # Serialized by the base lock. A partial record can never authorize deletion.
        with tempfile.NamedTemporaryFile(dir=directory, mode="w", delete=False) as temp:
            json.dump(entry, temp)
        os.replace(temp.name, marker)
        self._pins.append(ready)
