"""Harbor 0.22.0 trials on Sprout's podman sandboxes, with per-step snapshots for supported agents.

Harbor loads the environment and agents by import path: ``--env sprout.harbor:PodmanEnvironment``,
``--agent sprout.harbor:SproutOpenHandsSDK``, and ``--agent sprout.harbor:SproutMiniSweAgent``. The
package runs in Harbor's process and needs the ``harbor`` extra. ``docs/HARBOR_PLUGIN.md`` describes
how to use it.
"""

from sprout.harbor.contracts import (
    CheckpointableEnvironment,
    ForkOrigin,
    SandboxDescriptor,
    SandboxLostError,
)
from sprout.harbor.environment import PodmanEnvironment
from sprout.harbor.mini_swe_agent import SproutMiniSweAgent
from sprout.harbor.openhands import SproutOpenHandsSDK

__all__ = [
    "CheckpointableEnvironment",
    "ForkOrigin",
    "PodmanEnvironment",
    "SandboxDescriptor",
    "SandboxLostError",
    "SproutMiniSweAgent",
    "SproutOpenHandsSDK",
]
