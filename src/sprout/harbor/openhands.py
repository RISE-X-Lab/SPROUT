"""``SproutOpenHandsSDK``: Harbor's OpenHands SDK agent, with a snapshot after each reply of the model.

Harbor's own agent installs OpenHands and starts it in the sandbox. This subclass adds two things. The
agent's model requests go through a Sprout gateway in Harbor's process, whose ``StepCheckpointPolicy``
captures each step. And OpenHands saves its conversation in the rootfs (``openhands_runner``), so that
each snapshot holds the conversation beside the files.

The gateway keeps the provider's key: the sandbox gets a token that only the gateway accepts. The journal
``agent/trajectory.jsonl`` names each step and its snapshot. Harbor's ``agent/trajectory.json`` stays
as it is.

In an environment that started from the snapshot of step k, the agent continues the saved conversation
with step k+1. It sends no instruction again; when ``resume_message_file`` is given, it loads one UTF-8
Chat Completions message JSON object and sends ``user`` ``content`` verbatim or inserts ``assistant``
locally through the gateway as reply k+1.
"""

from __future__ import annotations

import asyncio
import json
import socket
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any, NoReturn
from urllib.parse import urlsplit

from harbor.agents.installed import openhands_sdk
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext
from harbor.models.task.config import NetworkMode
from harbor.models.task.paths import TaskPaths

from sprout._run.events import RUN_FINISHED, RUN_STARTED, SANDBOX_CREATED
from sprout._run.journal import JournalWriter
from sprout.gateway.routing import DEFAULT_ROUTE, ModelRoute, RoutingTable, endpoint
from sprout.gateway.server import GatewayServer
from sprout.harbor.checkpoint import StepCheckpointPolicy
from sprout.harbor.environment import PERSISTENCE_DIR, PodmanEnvironment

#: The variables of the provider connection. Only the gateway reads their values.
_KEY, _BASE_URL = "LLM_API_KEY", "LLM_BASE_URL"
#: How a container reaches this host. Podman maps the name to the host's outbound address.
_HOST_NAME = "host.containers.internal"
_INSTALLED = "/installed-agent"
_MESSAGE = f"{_INSTALLED}/resume_message.txt"


class SproutOpenHandsSDK(openhands_sdk.OpenHandsSDK):  # type: ignore[misc]
    """Harbor's ``openhands-sdk`` agent on a ``PodmanEnvironment``, with one snapshot for each step."""

    def __init__(
        self,
        *args: Any,
        resume_message_file: str | Path | None = None,
        snapshots: bool = True,
        **kwargs: Any,
    ) -> None:
        """``resume_message_file`` holds one Chat Completions user or assistant JSON object on this host."""
        super().__init__(*args, **kwargs)
        if not isinstance(snapshots, bool):
            raise ValueError(f"snapshots must be a bool, got {snapshots!r}")
        self._resume_message_file = resume_message_file
        self._snapshots = snapshots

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

        Raises ``ValueError`` without ``LLM_BASE_URL``, for an agent phase without a network, or for an
        invalid or non-resume ``resume_message_file``."""
        sandbox = self._checked(environment)
        message = (
            load_resume_message(Path(self._resume_message_file))
            if self._resume_message_file is not None
            else None
        )
        base_url = self._get_env(_BASE_URL)
        if not base_url:
            raise ValueError(f"set {_BASE_URL} to the provider's OpenAI-compatible endpoint")
        table = RoutingTable(
            {DEFAULT_ROUTE: ModelRoute(base_url=endpoint(base_url), api_key=self._get_env(_KEY))}
        )
        variables = {"SPROUT_PERSISTENCE_DIR": PERSISTENCE_DIR}
        if sandbox.snapshot:
            variables["SPROUT_RESUME_MODE"] = "1"
        if isinstance(message, bytes):
            with tempfile.TemporaryDirectory() as staging:
                staged = Path(staging) / "resume_message.txt"
                staged.write_bytes(message)
                await sandbox.upload_file(staged, _MESSAGE)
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
                take_snapshot=_snapshots_of(sandbox) if self._snapshots else None,
                session_ckpt=PERSISTENCE_DIR,
                first_step=(sandbox.source_step or 0) + 1,
                inserted_message=message if isinstance(message, dict) else None,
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
        if self._resume_message_file is not None and not environment.snapshot:
            raise ValueError("resume_message_file needs a resume; give the environment a snapshot")
        if self._resume_message_file is not None:
            load_resume_message(Path(self._resume_message_file))
        return environment


def _reject_json_constant(token: str) -> NoReturn:
    raise ValueError(f"unexpected non-standard JSON constant {token!r}")


def load_resume_message(path: Path) -> bytes | dict[str, Any]:
    """Load and validate one Chat Completions user or assistant message JSON object from ``path``.

    Returns the exact UTF-8 bytes of ``content`` for ``role == "user"``, or the message dict
    unchanged for ``role == "assistant"``. Raises ``ValueError`` if unreadable or invalid.
    """
    try:
        raw = path.read_bytes().decode("utf-8")
        try:
            data = json.loads(raw, parse_constant=_reject_json_constant)
        except ValueError as error:
            raise ValueError(f"resume_message_file is not valid JSON: {error}") from error
        if not isinstance(data, dict):
            raise ValueError("resume_message_file must hold one JSON object")
        role = data.get("role")
        if role == "user":
            content = data.get("content")
            if not isinstance(content, str):
                raise ValueError("resume_message_file user message must have a string content")
            return content.encode("utf-8")
        if role == "assistant":
            _validate_assistant_tool_calls(data.get("tool_calls"))
            return data
        raise ValueError("resume_message_file role must be 'user' or 'assistant'")
    except OSError as error:
        raise ValueError(f"cannot read resume_message_file: {error}") from error
    except UnicodeError as error:
        raise ValueError(f"resume_message_file is not valid UTF-8: {error}") from error


def _validate_assistant_tool_calls(tool_calls: object) -> None:
    if tool_calls is None:
        return
    if not isinstance(tool_calls, list):
        raise ValueError("resume_message_file tool_calls must be a list")
    for index, call in enumerate(tool_calls):
        if not isinstance(call, dict):
            raise ValueError(f"resume_message_file tool_calls[{index}] must be an object")
        call_id = call.get("id")
        if not isinstance(call_id, str) or not call_id:
            raise ValueError(f"resume_message_file tool_calls[{index}] must have a non-empty id")
        if call.get("type") != "function":
            raise ValueError(f"resume_message_file tool_calls[{index}] must have type 'function'")
        function = call.get("function")
        if (
            not isinstance(function, dict)
            or not isinstance(function.get("name"), str)
            or not function["name"]
        ):
            raise ValueError(f"resume_message_file tool_calls[{index}] must have function.name")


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
