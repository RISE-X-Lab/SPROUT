"""``SproutMiniSweAgent``: Harbor's mini-swe-agent, with per-step snapshots and resume.

Harbor's own agent installs the latest ``mini-swe-agent`` and calls the provider directly without
saving resumable state. This subclass pins ``mini-swe-agent==2.4.6`` by default (overridable via
Harbor's ``version`` option), routes Chat Completions calls through Sprout's shared gateway/checkpoint
runner (``sprout.harbor.agent``), and installs ``mini_swe_agent_runner.py`` behind a POSIX shim at
``$HOME/.local/bin/mini-swe-agent`` so every btrfs snapshot holds that step's conversation state.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from harbor.agents.installed import mini_swe_agent
from harbor.agents.model_connection import ResolvedModelConnection
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext

from sprout.harbor.agent import SproutOptions, check_environment, run_with_gateway
from sprout.harbor.contracts import CheckpointableEnvironment

#: Pinned release matching ``mini_swe_agent_runner.py``'s reliance on ``DefaultAgent`` internals.
DEFAULT_VERSION = "2.4.6"
#: Where mini-swe-agent persists conversation state inside the sandbox rootfs for each snapshot.
PERSISTENCE_DIR = "/var/lib/sprout-mini-swe-agent"
_STRIPPED_ENV = frozenset({"OPENAI_API_KEY", "MSWEA_API_KEY", "OPENAI_BASE_URL", "OPENAI_API_BASE"})
_MINI_RUNNER = "/installed-agent/run_mini_swe_agent.py"
_UV_ENV = (
    'if [ -f "$HOME/.local/bin/env" ]; then . "$HOME/.local/bin/env"; '
    'else export PATH="$HOME/.local/bin:$PATH"; fi;'
)


def _has_exact_tool_version(stdout: str, version: str) -> bool:
    """Return True iff ``uv tool list`` reports ``mini-swe-agent`` at exact release ``version``."""
    target = f"v{version}"
    return any(line.split()[:2] == ["mini-swe-agent", target] for line in stdout.splitlines())


class SproutMiniSweAgent(mini_swe_agent.MiniSweAgent):  # type: ignore[misc]
    """Harbor's ``mini-swe-agent`` on any ``CheckpointableEnvironment``."""

    def __init__(
        self,
        *args: Any,
        resume_message_file: str | Path | None = None,
        snapshots: bool = True,
        **kwargs: Any,
    ) -> None:
        """Pin ``mini-swe-agent==2.4.6`` unless ``version`` is passed; validate shared Sprout options."""
        if not kwargs.get("version"):
            kwargs["version"] = DEFAULT_VERSION
        super().__init__(*args, **kwargs)
        self._sprout = SproutOptions(snapshots=snapshots, resume_message_file=resume_message_file)
        self._gateway_connection: tuple[str, str] | None = None

    @property
    def extra_env(self) -> dict[str, str]:
        """The agent's variables for the sandbox, without the provider's key and URL."""
        return {key: value for key, value in self._extra_env.items() if key not in _STRIPPED_ENV}

    @property
    def model_connection(self) -> ResolvedModelConnection:
        """Point mini-swe-agent at Sprout's gateway while ``run`` executes; never expose host keys."""
        if self._gateway_connection is not None:
            token, gateway_url = self._gateway_connection
            return ResolvedModelConnection(
                provider="openai",
                api_key=token,
                base_url=gateway_url,
                configured_base_url=gateway_url,
                env={
                    "OPENAI_API_KEY": token,
                    "OPENAI_BASE_URL": gateway_url,
                    "OPENAI_API_BASE": gateway_url,
                },
            )
        return super().model_connection

    async def setup(self, environment: BaseEnvironment) -> None:
        # Not in ``install``, whose every error Harbor turns into a RuntimeError.
        self._checked(environment)
        await super().setup(environment)

    async def install(self, environment: BaseEnvironment) -> None:
        sandbox = self._checked(environment)
        await environment.exec(f"mkdir -p {PERSISTENCE_DIR} && chmod 777 {PERSISTENCE_DIR}", user="root")
        run_user = sandbox.describe_sandbox().run_user.partition(":")[0]
        with environment.with_default_user(run_user):
            check = await environment.exec(f"{_UV_ENV} uv tool list 2>/dev/null")
            already_installed = check.return_code == 0 and _has_exact_tool_version(
                check.stdout or "", self._version
            )
            if not already_installed:
                await environment.exec(
                    'grep -q run_mini_swe_agent.py "$HOME/.local/bin/mini-swe-agent" 2>/dev/null '
                    '&& rm -f "$HOME/.local/bin/mini-swe-agent" || true'
                )
                await super().install(environment)
        runner = Path(__file__).with_name("mini_swe_agent_runner.py")
        await environment.upload_file(runner, _MINI_RUNNER)
        await environment.exec(f"chmod a+r {_MINI_RUNNER}", user="root")
        with environment.with_default_user(run_user):
            # Remove uv's symlink before writing the POSIX shim so uv's tool venv stays intact.
            await self.exec_as_agent(
                environment,
                command=(
                    f"{_UV_ENV} "
                    'tool_dir=$(uv tool dir) && test -n "$tool_dir" && '
                    'py=$(printf "%s" "$tool_dir/mini-swe-agent/bin/python" | sed "s/\'/\'\\\\\'\'/g") && '
                    'rm -f "$HOME/.local/bin/mini-swe-agent" && '
                    f'printf "#!/bin/sh\\nexec \'%s\' {_MINI_RUNNER} \\"\\$@\\"\\n" "$py" '
                    '> "$HOME/.local/bin/mini-swe-agent" && '
                    'chmod +x "$HOME/.local/bin/mini-swe-agent"'
                ),
            )

    async def run(self, instruction: str, environment: BaseEnvironment, context: AgentContext) -> None:
        """Run mini-swe-agent through a local Sprout gateway and capture each step."""
        self._checked(environment)
        base_url = self._get_env("OPENAI_BASE_URL", "OPENAI_API_BASE")
        if not base_url:
            raise ValueError(
                "set OPENAI_BASE_URL or OPENAI_API_BASE to the provider's OpenAI-compatible endpoint"
            )
        api_key = self._get_env("MSWEA_API_KEY", "OPENAI_API_KEY")

        async def invoke(token: str, gateway_url: str) -> None:
            self._gateway_connection = (token, gateway_url)
            try:
                await super(SproutMiniSweAgent, self).run(instruction, environment, context)
            finally:
                self._gateway_connection = None

        await run_with_gateway(
            sandbox=environment,
            logs_dir=self.logs_dir,
            slot=self.name(),
            slot_version=self.version(),
            model_name=self.model_name,
            instruction=instruction,
            persistence_dir=PERSISTENCE_DIR,
            base_url=base_url,
            api_key=api_key,
            options=self._sprout,
            gateway_env=lambda token, url: {
                "OPENAI_API_KEY": token,
                "OPENAI_BASE_URL": url,
                "OPENAI_API_BASE": url,
            },
            invoke=invoke,
            require_user_request=True,
        )

    def _checked(self, environment: BaseEnvironment) -> CheckpointableEnvironment:
        """``environment`` if the agent can run in it. Raises ``ValueError`` if not."""
        return check_environment(
            environment,
            agent_name="SproutMiniSweAgent",
            agent_label="mini-swe-agent",
            options=self._sprout,
        )
