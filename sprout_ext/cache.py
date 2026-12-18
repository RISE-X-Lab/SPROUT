"""Verified Extension image inventory and placement. A poll is a hint, never a lease."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from sprout_sandbox.podman_images import docker_reference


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
