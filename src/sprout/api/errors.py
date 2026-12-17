"""Error types raised by Sprout's public async API."""

from __future__ import annotations


class SproutError(Exception):
    """Base error for invalid Sprout API inputs or missing trial or snapshot state."""


class InvalidResumeError(SproutError, ValueError):
    """Invalid resume arguments or message file."""


class SnapshotNotFoundError(SproutError):
    """Requested step does not exist, has no captured snapshot, was swept, or is missing on disk."""


class TrialNotFoundError(SproutError):
    """Target trial directory, config.json, or trajectory.jsonl is missing or unreadable."""


class ExportError(SproutError):
    """Export target or parent chain is missing, incomplete, cyclic, or lacks raw model records."""
