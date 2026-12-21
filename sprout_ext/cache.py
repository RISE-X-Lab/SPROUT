"""Verified Extension image inventory and placement. A poll is a hint, never a lease."""

from __future__ import annotations

import asyncio
import fcntl
import hashlib
import json
import os
import re
import time
from collections.abc import AsyncIterator, Iterable, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

from psycopg import Connection

from sprout_ext.client import Task
from sprout_ext.inputs import Bundle
from sprout_ext.leases import Admission
from sprout_ext.service import Session
from sprout_sandbox.btrfs_store import config_path
from sprout_sandbox.podman_cli import PodmanError, run_command
from sprout_sandbox.podman_images import CONFIG_KEYS, EXTRACTION_FORMAT, docker_reference
from sprout_sandbox.podman_pool import PodmanPool


@dataclass(frozen=True)
class Image:
    reference: str
    platform: str

    def __post_init__(self) -> None:
        if not re.fullmatch(
            r"[a-z0-9][a-z0-9._-]*(?::[0-9]+)?(?:/[a-z0-9][a-z0-9._-]*)*@sha256:[0-9a-f]{64}",
            self.reference,
        ) or not re.fullmatch(r"linux/[a-z0-9_]+(?:/[a-z0-9]+)?", self.platform):
            raise ValueError("expected a pinned Linux image")


def required_images(manifest: Mapping[str, Any]) -> tuple[Image, ...]:
    """Consume M1b's verified selections. Leave overlay replay to each trial."""
    images = dict.fromkeys(
        Image(docker_reference(base["image"]), manifest["run"]["platform"]) for base in manifest["bases"]
    )
    if not images:
        raise ValueError("missing base images")
    return tuple(images)


@dataclass(frozen=True)
class Observation:
    image: Image
    observed_at: float
    state: Literal["absent", "image-only", "ready", "unknown"]
    image_id: str | None = None
    reason: str = ""


@dataclass(frozen=True)
class Poll:
    """One outstanding poll per authenticated worker. Times must share the scheduler's clock."""

    worker: str
    polled_at: float
    connected: bool
    idle: bool
    exclusion: str | None
    inventory: tuple[Observation, ...]


@dataclass(frozen=True)
class Candidate:
    poll: Poll
    coverage: tuple[str, ...]
    exclusion: str | None


@dataclass(frozen=True)
class Placement:
    worker: str | None
    candidates: tuple[Candidate, ...]


def choose_worker(images: tuple[Image, ...], polls: Iterable[Poll], *, now: float, ttl: float) -> Placement:
    """Filter hard constraints, then prefer full, fresh coverage and the oldest eligible poll."""
    trace = []
    eligible = []
    for poll in polls:
        reason = poll.exclusion
        if not poll.connected:
            reason = "disconnected"
        elif not 0 <= now - poll.polled_at < ttl:
            reason = "stale poll"
        elif not poll.idle:
            reason = "busy"
        inventory = {item.image: item for item in poll.inventory}
        coverage = tuple(
            item.state
            if poll.connected and (item := inventory.get(image)) and 0 <= now - item.observed_at < ttl
            else "unknown"
            for image in images
        )
        trace.append(Candidate(poll, coverage, reason))
        if reason is None:
            eligible.append((not all(s == "ready" for s in coverage), poll.polled_at, poll.worker))
    return Placement(min(eligible)[2] if eligible else None, tuple(trace))


class CacheError(RuntimeError):
    """Safe to show to a worker operator. Never include raw command output."""

    def __init__(self, image: Image, reason: str, recovery: str) -> None:
        super().__init__(f"{image.reference} ({image.platform}): {reason}. {recovery}")
        self.image = image
        self.reason = reason
        self.recovery = recovery


_RECHECK = "Check the worker account, wrapper and local store, then retry preparation."
_REPAIR = "Check the managed base and sidecar before retrying preparation."


class PreparationPolicy(Protocol):
    """Capacity hooks for M1f. The caller owns reservation and pin lifetimes."""

    def pull_slot(self) -> AbstractAsyncContextManager[object]: ...
    async def before_extract(self, image: Image, image_id: str) -> None: ...
    async def pin(self, ready: Observation) -> None: ...


@asynccontextmanager
async def _lock(directory: Path, *key: str) -> AsyncIterator[None]:
    """Keep stable lock files. Closing the descriptor releases flock, including on cancellation."""
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    name = hashlib.sha256(json.dumps(key).encode()).hexdigest()
    with (directory / name).open("a") as handle:
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                await asyncio.sleep(0.025)
        yield


def _verify_image(image: Image, record: dict[str, Any]) -> str:
    digests = record.get("RepoDigests")
    if not isinstance(digests, list) or image.reference not in digests:
        raise CacheError(image, "repository digest mismatch", "Check the registry mirror and retry.")
    platform = f"{record.get('Os')}/{record.get('Architecture')}"
    if variant := record.get("Variant"):
        platform += f"/{variant}"
    if platform != image.platform:
        raise CacheError(image, "image platform mismatch", "Check the worker and mirror platform and retry.")
    match = re.fullmatch(r"(?:sha256:)?([0-9a-f]{64})", record.get("Id") or "")
    if not match or not isinstance(record.get("Config"), dict):
        raise CacheError(image, "invalid image ID or config", _RECHECK)
    return match[1]


@dataclass(frozen=True)
class Cache:
    """One enrolled account and graph root, using the trial pool's wrapper and managed btrfs store."""

    pool: PodmanPool
    uid: int
    graph_root: Path
    locks: Path

    async def _command(self, *args: str, pull: bool = False) -> str:
        return await run_command(
            [self.pool.podman_bin, *args],
            timeout=self.pool.BULK_TIMEOUT_S if pull else self.pool.timeout,
            cwd=self.pool.store.path,
        )

    async def inspect(self, image: Image) -> Observation:
        """Read inventory without pulling. Failure to verify identity must not look like a miss."""
        try:
            identity = await self._command(
                "info", "--format", "{{.Host.Security.Rootless}} {{.Store.GraphRoot}}"
            )
            rootless, _, root = identity.strip().partition(" ")
            if (
                self.uid != os.geteuid()
                or rootless != "true"
                or not Path(root).is_absolute()
                or Path(root).resolve() != self.graph_root
            ):
                raise CacheError(image, "worker account or graph root mismatch", _RECHECK)
            try:
                raw = await self._command("image", "inspect", "--format", "json", image.reference)
            except PodmanError as error:
                if "image not known" in str(error).lower():
                    return Observation(image, time.time(), "absent")
                raise
            parsed = json.loads(raw)
            record = parsed[0] if isinstance(parsed, list) and len(parsed) == 1 else parsed
            if not isinstance(record, dict):
                raise ValueError("invalid inspect record")
            image_id = _verify_image(image, record)
            reason = await self._base_problem(image_id, record)
            return Observation(image, time.time(), "image-only" if reason else "ready", image_id, reason)
        except (OSError, ValueError, TypeError, PodmanError):
            raise CacheError(image, "cannot verify local inventory", _RECHECK) from None

    async def _base_problem(self, image_id: str, record: dict[str, Any]) -> str:
        base = self.pool.store.bases / image_id
        sidecar = config_path(base)
        if base.is_symlink() or sidecar.is_symlink():
            return "unsafe base path"
        if not base.exists():
            return "missing base"
        if not base.is_dir() or not sidecar.is_file():
            return "invalid base or missing sidecar"
        try:
            data = json.loads(sidecar.read_text())
        except ValueError:
            return "invalid sidecar"
        if not isinstance(data, dict) or data.get("digest") != image_id:
            return "base identity mismatch"
        if data.get("extract") != EXTRACTION_FORMAT:
            return "obsolete extraction format"
        saved = data.get("repo_digests")
        if not isinstance(saved, list) or not any(ref in record["RepoDigests"] for ref in saved):
            return "base repository mismatch"
        if data.get("config") != {key: record["Config"].get(key) for key in CONFIG_KEYS}:
            return "base config mismatch"
        prop = await run_command(
            ["btrfs", "property", "get", "-ts", str(base), "ro"], timeout=self.pool.timeout
        )
        return "" if prop.strip() == "ro=true" else "base is not read-only"

    def image_lock(self, image: Image) -> AbstractAsyncContextManager[None]:
        """Acquire first, including during eviction. All stores share one private host lock directory."""
        return _lock(self.locks, "image", str(self.uid), str(self.graph_root), image.reference.split("@")[1])

    def base_lock(self, image_id: str) -> AbstractAsyncContextManager[None]:
        """Acquire second. Multiple repository digests can name the same local image ID."""
        return _lock(self.locks, "base", str(self.pool.store.path), image_id)

    async def _pull(self, image: Image) -> None:
        try:
            await self._command("pull", "--platform", image.platform, image.reference, pull=True)
        except PodmanError as error:
            if re.search(
                r"denied|unauthorized|authentication required|forbidden|\b40[13]\b", str(error), re.I
            ):
                raise CacheError(
                    image,
                    "registry access denied",
                    "Restore pull access for the worker account in its configured registry or mirror, "
                    "then retry prepare with the same pinned image.",
                ) from None
            raise CacheError(
                image, "image pull failed", "Check registry connectivity and retry prepare."
            ) from None
        except OSError:
            raise CacheError(image, "cannot run the pull wrapper", _RECHECK) from None

    async def _finish_pull(self, image: Image) -> None:
        """Keep both guards until the command exits, even across repeated caller cancellation."""
        pull = asyncio.create_task(self._pull(image))
        cancelled = None
        while not pull.done():
            try:
                # Cancelling asyncio.wait leaves the pull running under the command timeout.
                await asyncio.wait({pull})
            except asyncio.CancelledError as error:
                cancelled = error
        if cancelled is not None:
            if not pull.cancelled():
                pull.exception()
            raise cancelled
        pull.result()

    async def prepare(self, image: Image, *, policy: PreparationPolicy) -> Observation:
        """Warm or start through this path. Admission precedes it and trial pins outlive both locks."""
        async with self.image_lock(image):
            item = await self.inspect(image)
            if item.state == "absent":
                async with policy.pull_slot():
                    await self._finish_pull(image)
                item = await self.inspect(image)
            image_id = item.image_id
            if image_id is None:
                raise CacheError(image, "pull did not provide the requested image", _RECHECK)
            async with self.base_lock(image_id):
                current = await self.inspect(image)
                if current.image_id != image_id:
                    raise CacheError(image, "image changed during preparation", _RECHECK)
                if current.state != "ready":
                    if current.reason != "missing base":
                        raise CacheError(image, current.reason, _REPAIR)
                    await policy.before_extract(image, image_id)
                    try:
                        await self.pool.prepare(image.reference)
                    except (OSError, PodmanError, ValueError, TimeoutError):
                        raise CacheError(image, "base extraction failed", _REPAIR) from None
                    current = await self.inspect(image)
                    if current.state != "ready" or current.image_id != image_id:
                        raise CacheError(image, "base verification failed after extraction", _REPAIR)
                await policy.pin(current)
                return current

    @asynccontextmanager
    async def admission(
        self,
        session: Session,
        task: Task,
        bundle: Bundle,
        pins: Iterable[Observation],
        guard: Admission,
        *,
        ttl: float,
    ) -> AsyncIterator[Admission]:
        """Reinspect held bases before a short M1d operation in the local adapter.

        Supply the verified submission and keep the pins until work stops. The server guard checks
        current placement, pin ownership, capacity, cancellation and budget for each locked task.
        """
        deadline = time.monotonic() + ttl
        manifest = bundle.manifest
        held = {pin.image: pin for pin in pins}
        valid = task.digest == bundle.digest and manifest["run"]["model"] == "openai/scripted"
        for image in required_images(manifest):
            pin = held.get(image)
            if not valid or pin is None or pin.state != "ready":
                valid = False
                break
            current = await self.inspect(image)
            if current.state != "ready" or current.image_id != pin.image_id:
                valid = False
                break

        def admit(db: Connection, worker: Session, locked: Task) -> bool:
            return (
                valid
                and worker == session
                and worker.principal.experiment == task.experiment == locked.experiment
                and locked.task_id == task.task_id
                and locked.digest == task.digest
                and locked.request_digest == task.request_digest
                and guard(db, worker, locked) is True
                and time.monotonic() < deadline
            )

        try:
            yield admit
        finally:
            valid = False
