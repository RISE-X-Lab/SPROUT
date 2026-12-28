"""``SproutOpenHandsSDK``: Harbor's OpenHands SDK agent, with a snapshot after each reply of the model.

Harbor's own agent installs OpenHands and starts it in the sandbox. This subclass routes model
requests through Sprout's shared gateway/checkpoint runner (``sprout.harbor.agent``) and uploads
``openhands_runner.py`` so OpenHands persists its conversation in the rootfs alongside task files.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from harbor.agents.installed import openhands_sdk
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext

from sprout.harbor.agent import SproutOptions, check_environment, run_with_gateway
from sprout.harbor.contracts import CheckpointableEnvironment
from sprout.harbor.environment import PERSISTENCE_DIR

#: The variables of the provider connection. Only the gateway reads their values.
_KEY, _BASE_URL = "LLM_API_KEY", "LLM_BASE_URL"
_INSTALLED = "/installed-agent"


class SproutOpenHandsSDK(openhands_sdk.OpenHandsSDK):  # type: ignore[misc]
    """Harbor's ``openhands-sdk`` agent on any ``CheckpointableEnvironment``."""

    def __init__(
        self,
        *args: Any,
        resume_message_file: str | Path | None = None,
        snapshots: bool = True,
        **kwargs: Any,
    ) -> None:
        """``resume_message_file`` holds one Chat Completions user or assistant JSON object on this host."""
        super().__init__(*args, **kwargs)
        self._sprout = SproutOptions(snapshots=snapshots, resume_message_file=resume_message_file)

    @property
    def extra_env(self) -> dict[str, str]:
        """The agent's variables for the sandbox, without the provider's key and URL.

        Harbor puts this environment on each command of the agent."""
        return {key: value for key, value in self._extra_env.items() if key not in (_KEY, _BASE_URL)}

    async def setup(self, environment: BaseEnvironment) -> None:
        # Not in ``install``, whose every error Harbor turns into a RuntimeError.
        self._checked(environment)
        await super().setup(environment)

    async def install(self, environment: BaseEnvironment) -> None:
        sandbox = self._checked(environment)
        # Harbor gives the venv to the default user, or to root. An image with another User needs its own.
        with environment.with_default_user(sandbox.describe_sandbox().run_user.partition(":")[0]):
            await super().install(environment)
        harbor_runner = Path(openhands_sdk.__file__).with_name("openhands_sdk_runner.py")
        await environment.upload_file(harbor_runner, f"{_INSTALLED}/harbor_runner.py")
        runner = Path(__file__).with_name("openhands_runner.py")
        await environment.upload_file(runner, f"{_INSTALLED}/run_agent.py")

    async def run(self, instruction: str, environment: BaseEnvironment, context: AgentContext) -> None:
        """Run OpenHands through a gateway of its own, and capture each step.

        Raises ``ValueError`` without ``LLM_BASE_URL``, for an agent phase without a network, or for an
        invalid or non-resume ``resume_message_file``."""
        self._checked(environment)
        base_url = self._get_env(_BASE_URL)
        if not base_url:
            raise ValueError(f"set {_BASE_URL} to the provider's OpenAI-compatible endpoint")

        async def invoke(_token: str, _gateway_url: str) -> None:
            await super(SproutOpenHandsSDK, self).run(instruction, environment, context)

        await run_with_gateway(
            sandbox=environment,
            logs_dir=self.logs_dir,
            slot=self.name(),
            slot_version=self.version(),
            model_name=self.model_name,
            instruction=instruction,
            persistence_dir=PERSISTENCE_DIR,
            base_url=base_url,
            api_key=self._get_env(_KEY),
            options=self._sprout,
            gateway_env=lambda token, url: {_KEY: token, _BASE_URL: url},
            invoke=invoke,
        )

    def _checked(self, environment: BaseEnvironment) -> CheckpointableEnvironment:
        """``environment`` if the agent can run in it. Raises ``ValueError`` if not."""
        return check_environment(
            environment,
            agent_name="SproutOpenHandsSDK",
            agent_label="OpenHands",
            options=self._sprout,
        )
