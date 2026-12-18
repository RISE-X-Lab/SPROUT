"""Verified Extension image inventory and placement. A poll is a hint, never a lease."""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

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
