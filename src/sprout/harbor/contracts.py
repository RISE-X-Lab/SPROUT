"""I2 runtime sandbox and snapshot contracts for Sprout's Harbor agents.

Any Harbor ``BaseEnvironment`` that satisfies :class:`CheckpointableEnvironment` can host
``SproutOpenHandsSDK`` and ``SproutMiniSweAgent`` without coupling Core to Podman, btrfs, or
any cluster runtime.
"""

from __future__ import annotations

from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class ForkOrigin:
    """Resume origin of a sandbox started from an earlier snapshot."""

    snapshot_id: str
    source_run_id: str
    source_step: int
    source_trial: str | None = None


@dataclass(frozen=True)
class SandboxDescriptor:
    """Runtime metadata recorded in the journal once a sandbox has started."""

    backend: str
    sandbox_id: str
    image: str
    store: str | None
    run_user: str


class SandboxLostError(RuntimeError):
    """Raised when the sandbox's backing storage loses data and the rollout must abort."""


@runtime_checkable
class CheckpointableEnvironment(Protocol):
    """Minimal orthogonal contract between Sprout's Harbor agents and a snapshot-capable sandbox."""

    @property
    def fork_origin(self) -> ForkOrigin | None: ...

    def describe_sandbox(self) -> SandboxDescriptor: ...

    def gateway_bind_host(self) -> str: ...

    def expose_gateway(self, port: int) -> AbstractAsyncContextManager[str]: ...

    async def take_snapshot(self, name: str) -> str | None: ...

    async def flush_snapshots(self) -> frozenset[str]: ...
