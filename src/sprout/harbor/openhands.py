"""``SproutOpenHandsSDK``: Harbor's OpenHands SDK agent, with a snapshot after each reply of the model.

Harbor's own agent installs OpenHands and starts it in the sandbox. This subclass adds two things. The
agent's model requests go through a Sprout gateway in Harbor's process, whose ``StepCheckpointPolicy``
captures each step. And OpenHands saves its conversation in the rootfs (``openhands_runner``), so that
each snapshot holds the conversation beside the files.

The gateway keeps the provider's key: the sandbox gets a token that only the gateway accepts. The journal
``agent/trajectory.jsonl`` names each step and its snapshot, and ``python -m ops.report snapshots`` lists
them. Harbor's ``agent/trajectory.json`` stays as it is.

In an environment that started from the snapshot of step k, the agent continues the saved conversation
with step k+1. It sends no instruction again, only the message of ``resume_message_file`` if there is one.
"""

from __future__ import annotations

import asyncio
import socket
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from harbor.agents.installed import openhands_sdk
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext
from harbor.models.task.config import NetworkMode
from harbor.models.task.paths import TaskPaths

from sprout.contract.sampling import endpoint
from sprout.harbor.checkpoint import StepCheckpointPolicy
from sprout.harbor.environment import PERSISTENCE_DIR, PodmanEnvironment
from sprout.worker.gateway.routing import DEFAULT_ROUTE, ModelRoute, RoutingTable
from sprout.worker.gateway.server import GatewayServer
from sprout.worker.run.events import RUN_FINISHED, RUN_STARTED, SANDBOX_CREATED
from sprout.worker.run.journal import JournalWriter

#: The variables of the provider connection. Only the gateway reads their values.
_KEY, _BASE_URL = "LLM_API_KEY", "LLM_BASE_URL"
#: How a container reaches this host. Podman maps the name to the host's outbound address.
_HOST_NAME = "host.containers.internal"
_INSTALLED = "/installed-agent"
_MESSAGE = f"{_INSTALLED}/resume_message.txt"


class SproutOpenHandsSDK(openhands_sdk.OpenHandsSDK):  # type: ignore[misc]
    """Harbor's ``openhands-sdk`` agent on a ``PodmanEnvironment``, with one snapshot for each step."""

    def __init__(self, *args: Any, resume_message_file: str | Path | None = None, **kwargs: Any) -> None:
        """``resume_message_file`` is a file on this host. A resume adds its exact text as one user message.

        It is a file because Harbor strips the value of an agent option and parses it as JSON."""
        super().__init__(*args, **kwargs)
        self._resume_message_file = resume_message_file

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
        with sandbox.with_default_user(sandbox.run_user.partition(":")[0]):
            await super().install(environment)
        harbor_runner = Path(openhands_sdk.__file__).with_name("openhands_sdk_runner.py")
        await sandbox.upload_file(harbor_runner, f"{_INSTALLED}/harbor_runner.py")
        runner = Path(__file__).with_name("openhands_runner.py")
        await sandbox.upload_file(runner, f"{_INSTALLED}/run_agent.py")

    async def run(self, instruction: str, environment: BaseEnvironment, context: AgentContext) -> None:
        """Run OpenHands through a gateway of its own, and capture each step.

        Raises ``ValueError`` without ``LLM_BASE_URL``, for an agent phase without a network, and for a
        ``resume_message_file`` in an environment that did not start from a snapshot."""
        sandbox = self._checked(environment)
        base_url = self._get_env(_BASE_URL)
        if not base_url:
            raise ValueError(f"set {_BASE_URL} to the provider's OpenAI-compatible endpoint")
        table = RoutingTable(
            {DEFAULT_ROUTE: ModelRoute(base_url=endpoint(base_url), api_key=self._get_env(_KEY))}
        )
        variables = {"SPROUT_PERSISTENCE_DIR": PERSISTENCE_DIR}
        if sandbox.snapshot:
            variables["SPROUT_RESUME_MODE"] = "1"
        if self._resume_message_file:
            await sandbox.upload_file(self._resume_message_file, _MESSAGE)
            # The copy has the mode of the file on this host, and the agent's user can be another one.
            await sandbox.exec(f"chmod a+r {_MESSAGE}", user="root")
            variables["SPROUT_RESUME_MESSAGE_FILE"] = _MESSAGE
        sandbox_id = sandbox.sandbox.require_id()
        with JournalWriter(
            self.logs_dir / "trajectory.jsonl", agent_id=self.name(), sandbox_id=sandbox_id
        ) as journal:
            if sandbox.snapshot:
                journal.emit(
                    "fork.origin",
                    snapshot_id=sandbox.snapshot,
                    source_run_id=sandbox.source_run_id,
                    source_step=sandbox.source_step,
                    branch_step=sandbox.source_step,
                )
            journal.emit(
                SANDBOX_CREATED,
                sandbox_id=sandbox_id,
                backend="podman",
                image=sandbox.image,
                store=str(sandbox.store),
            )
            journal.emit(
                RUN_STARTED,
                slot=self.name(),
                slot_version=self.version(),
                model=self.model_name,
                task_prompt=instruction,
            )
            token = table.mint(self.name(), run_id=journal.run_id)
            policy = StepCheckpointPolicy(
                journal=journal,
                take_snapshot=_snapshots_of(sandbox),
                session_ckpt=PERSISTENCE_DIR,
                first_step=(sandbox.source_step or 0) + 1,
            )
            gateway = GatewayServer(table, journal=journal, host=_host_address(), request_policy=policy)
            gateway.start()
            variables[_KEY] = token.token
            variables[_BASE_URL] = f"http://{_HOST_NAME}:{urlsplit(gateway.base_url).port}/v1"
            status = "failed"
            try:
                with sandbox.scoped_exec_env(variables):
                    await super().run(instruction, environment, context)
                await asyncio.to_thread(policy.capture_final)
                status = "completed"
            finally:
                # In threads: a capture in progress needs this event loop to finish.
                await asyncio.to_thread(policy.close)
                await asyncio.to_thread(gateway.stop)
                journal.emit(RUN_FINISHED, status=status)

    def _checked(self, environment: BaseEnvironment) -> PodmanEnvironment:
        """``environment`` if the agent can run in it. Raises ``ValueError`` if not."""
        if not isinstance(environment, PodmanEnvironment):
            raise ValueError("SproutOpenHandsSDK needs --env sprout.harbor:PodmanEnvironment")
        # Harbor runs each of these steps as one more agent phase. One sandbox holds one conversation.
        if TaskPaths(environment.environment_dir.parent).has_configured_steps():
            raise ValueError("SproutOpenHandsSDK does not support a multi-step task ([[steps]] in task.toml)")
        if environment.network_policy.network_mode == NetworkMode.NO_NETWORK:
            raise ValueError(
                "OpenHands in the sandbox needs a network to reach its model; the task allows none"
            )
        if self._resume_message_file and not environment.snapshot:
            raise ValueError("resume_message_file needs a resume; give the environment a snapshot")
        return environment


def _snapshots_of(sandbox: PodmanEnvironment) -> Callable[[str], str | None]:
    """``sandbox.take_snapshot`` for the gateway's threads, run on the event loop of the caller."""
    loop = asyncio.get_running_loop()

    def take_snapshot(name: str) -> str | None:
        return asyncio.run_coroutine_threadsafe(sandbox.take_snapshot(name), loop).result()

    return take_snapshot


def _host_address() -> str:
    """The address of this host on its default route, which ``host.containers.internal`` names.

    A connect of a UDP socket sends nothing. It only selects the local address."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect(("1.1.1.1", 53))
        return str(probe.getsockname()[0])
