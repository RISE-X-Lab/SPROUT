"""Shared gateway, checkpointing, and admission runtime for Sprout's Harbor agents.

Both ``SproutOpenHandsSDK`` and ``SproutMiniSweAgent`` delegate environment validation,
``resume_message_file`` loading/staging, journal recording, ``StepCheckpointPolicy``, and
``GatewayServer`` lifecycle to this module so the shared run code lives in one file.
"""

from __future__ import annotations

import asyncio
import json
import socket
import tempfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn
from urllib.parse import urlsplit

from harbor.environments.base import BaseEnvironment
from harbor.models.task.config import NetworkMode
from harbor.models.task.paths import TaskPaths

from sprout._run.events import FORK_ORIGIN, RUN_FINISHED, RUN_STARTED, SANDBOX_CREATED
from sprout._run.journal import JournalWriter
from sprout.gateway.routing import DEFAULT_ROUTE, ModelRoute, RoutingTable, endpoint
from sprout.gateway.server import GATEWAY_EVENT, GatewayServer
from sprout.harbor.checkpoint import StepCheckpointPolicy
from sprout.harbor.environment import PodmanEnvironment

#: How a container reaches this host. Podman maps the name to the host's outbound address.
_HOST_NAME = "host.containers.internal"
_INSTALLED = "/installed-agent"
_MESSAGE = f"{_INSTALLED}/resume_message.txt"


@dataclass(frozen=True)
class SproutOptions:
    """Shared snapshot and resume options accepted by Sprout's Harbor agents."""

    snapshots: bool = True
    resume_message_file: str | Path | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.snapshots, bool):
            raise ValueError(f"snapshots must be a bool, got {self.snapshots!r}")


def check_environment(
    environment: BaseEnvironment,
    *,
    agent_name: str,
    agent_label: str,
    options: SproutOptions,
) -> PodmanEnvironment:
    """Return ``environment`` if the agent can run in it, else raise ``ValueError``."""
    if not isinstance(environment, PodmanEnvironment):
        raise ValueError(f"{agent_name} needs --env sprout.harbor:PodmanEnvironment")
    # Harbor runs each of these steps as one more agent phase. One sandbox holds one conversation.
    if TaskPaths(environment.environment_dir.parent).has_configured_steps():
        raise ValueError(f"{agent_name} does not support a multi-step task ([[steps]] in task.toml)")
    if environment.network_policy.network_mode == NetworkMode.NO_NETWORK:
        raise ValueError(
            f"{agent_label} in the sandbox needs a network to reach its model; the task allows none"
        )
    if options.resume_message_file is not None and not environment.snapshot:
        raise ValueError("resume_message_file needs a resume; give the environment a snapshot")
    if options.resume_message_file is not None:
        load_resume_message(Path(options.resume_message_file))
    return environment


async def run_with_gateway(
    *,
    sandbox: PodmanEnvironment,
    logs_dir: Path,
    slot: str,
    slot_version: str | None,
    model_name: str | None,
    instruction: str,
    persistence_dir: str,
    base_url: str,
    api_key: str | None,
    options: SproutOptions,
    gateway_env: Callable[[str, str], dict[str, str]],
    invoke: Callable[[str, str], Awaitable[None]],
    require_user_request: bool = False,
) -> None:
    """Run an agent behind a local Sprout gateway with per-step checkpoints and resume support."""
    message = (
        load_resume_message(Path(options.resume_message_file))
        if options.resume_message_file is not None
        else None
    )
    table = RoutingTable({DEFAULT_ROUTE: ModelRoute(base_url=endpoint(base_url), api_key=api_key)})
    variables = {"SPROUT_PERSISTENCE_DIR": persistence_dir}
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
    with JournalWriter(logs_dir / "trajectory.jsonl", agent_id=slot, sandbox_id=sandbox_id) as journal:
        if sandbox.snapshot:
            journal.emit(
                FORK_ORIGIN,
                snapshot_id=sandbox.snapshot,
                source_run_id=sandbox.source_run_id,
                source_step=sandbox.source_step,
                branch_step=sandbox.source_step,
                source_trial=sandbox.source_trial,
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
            slot=slot,
            slot_version=slot_version,
            model=model_name,
            task_prompt=instruction,
        )
        requests = 0

        def count_request(record: dict[str, Any]) -> None:
            nonlocal requests
            if record["type"] == GATEWAY_EVENT:
                requests += 1

        journal.subscribe(count_request)
        token = table.mint(slot, run_id=journal.run_id)
        policy = StepCheckpointPolicy(
            journal=journal,
            take_snapshot=_snapshots_of(sandbox) if options.snapshots else None,
            session_ckpt=persistence_dir,
            first_step=(sandbox.source_step or 0) + 1,
            inserted_message=message if isinstance(message, dict) else None,
        )
        gateway = GatewayServer(table, journal=journal, host=_host_address(), request_policy=policy)
        gateway.start()
        gateway_url = f"http://{_HOST_NAME}:{urlsplit(gateway.base_url).port}/v1"
        variables.update(gateway_env(token.token, gateway_url))
        status = "failed"
        try:
            with sandbox.scoped_exec_env(variables):
                await invoke(token.token, gateway_url)
            await asyncio.to_thread(policy.capture_final)
            await asyncio.to_thread(policy.close)
            if require_user_request and isinstance(message, bytes) and requests == 0:
                raise ValueError(
                    "the user message was not delivered: the agent sent no model request "
                    "(step_limit or cost_limit already reached)"
                )
            status = "completed"
        finally:
            # In threads: a capture in progress needs this event loop to finish.
            await asyncio.to_thread(policy.close)
            await asyncio.to_thread(gateway.stop)
            journal.emit(RUN_FINISHED, status=status)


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
