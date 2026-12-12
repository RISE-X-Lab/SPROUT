"""Harbor 0.22.0 trials on Sprout's podman sandboxes, with a snapshot for each step of OpenHands.

Harbor loads both classes by import path: ``--env sprout.harbor:PodmanEnvironment`` and
``--agent sprout.harbor:SproutOpenHandsSDK``. The package runs in Harbor's process and needs the
``harbor`` extra. ``docs/HARBOR_PLUGIN.md`` describes how to use it.
"""

from sprout.harbor.environment import PodmanEnvironment
from sprout.harbor.openhands import SproutOpenHandsSDK

__all__ = ["PodmanEnvironment", "SproutOpenHandsSDK"]
