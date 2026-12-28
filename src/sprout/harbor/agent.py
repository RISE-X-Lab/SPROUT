"""Shared gateway, checkpointing, and admission runtime for Sprout's Harbor agents.

Both ``SproutOpenHandsSDK`` and ``SproutMiniSweAgent`` delegate environment validation,
``resume_message_file`` loading/staging, journal recording, ``StepCheckpointPolicy``, and
``GatewayServer`` lifecycle to this module so the shared run code lives in one file.
"""

from __future__ import annotations

import asyncio
import json
import logging
import tempfile
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn
from urllib.parse import urlsplit

from harbor.environments.base import BaseEnvironment
from harbor.models.task.config import NetworkMode
from harbor.models.task.paths import TaskPaths

from sprout._run.events import (
    CHECKPOINT_FLUSH_FAILED,
    FORK_ORIGIN,
    RUN_FINISHED,
    RUN_STARTED,
    SANDBOX_CREATED,
)
from sprout._run.journal import JournalWriter
from sprout.gateway.routing import DEFAULT_ROUTE, ModelRoute, RoutingTable, endpoint
from sprout.gateway.server import GATEWAY_EVENT, GatewayServer
from sprout.harbor.checkpoint import StepCheckpointPolicy
from sprout.harbor.contracts import CheckpointableEnvironment, SandboxLostError

_INSTALLED = "/installed-agent"
_MESSAGE = f"{_INSTALLED}/resume_message.txt"
_logger = logging.getLogger(__name__)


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
) -> CheckpointableEnvironment:
    """Return ``environment`` if the agent can run in it, else raise ``ValueError``."""
    if not isinstance(environment, BaseEnvironment) or not isinstance(environment, CheckpointableEnvironment):
        raise ValueError(
            f"{agent_name} needs --env sprout.harbor:PodmanEnvironment (or another CheckpointableEnvironment)"
        )
    env: Any = environment
    # Harbor runs each of these steps as one more agent phase. One sandbox holds one conversation.
    if TaskPaths(env.environment_dir.parent).has_configured_steps():
        raise ValueError(f"{agent_name} does not support a multi-step task ([[steps]] in task.toml)")
    if env.network_policy.network_mode == NetworkMode.NO_NETWORK:
        raise ValueError(
            f"{agent_label} in the sandbox needs a network to reach its model; the task allows none"
        )
    if options.resume_message_file is not None and environment.fork_origin is None:
        raise ValueError("resume_message_file needs a resume; give the environment a snapshot")
    if options.resume_message_file is not None:
        load_resume_message(Path(options.resume_message_file))
    return environment


async def run_with_gateway(
    *,
    sandbox: BaseEnvironment,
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
    if not isinstance(sandbox, CheckpointableEnvironment):
        raise TypeError(f"expected a CheckpointableEnvironment, got {type(sandbox).__name__}")
    ckpt: CheckpointableEnvironment = sandbox
    env: Any = sandbox
    message = (
        load_resume_message(Path(options.resume_message_file))
        if options.resume_message_file is not None
        else None
    )
    origin = ckpt.fork_origin
    table = RoutingTable({DEFAULT_ROUTE: ModelRoute(base_url=endpoint(base_url), api_key=api_key)})
    variables = {"SPROUT_PERSISTENCE_DIR": persistence_dir}
    if origin is not None:
        variables["SPROUT_RESUME_MODE"] = "1"
    if isinstance(message, bytes):
        with tempfile.TemporaryDirectory() as staging:
            staged = Path(staging) / "resume_message.txt"
            staged.write_bytes(message)
            await env.upload_file(staged, _MESSAGE)
        # The copy has the mode of the file on this host, and the agent's user can be another one.
        await env.exec(f"chmod a+r {_MESSAGE}", user="root")
        variables["SPROUT_RESUME_MESSAGE_FILE"] = _MESSAGE
    descriptor = ckpt.describe_sandbox()
    with JournalWriter(
        logs_dir / "trajectory.jsonl", agent_id=slot, sandbox_id=descriptor.sandbox_id
    ) as journal:
        if origin is not None:
            journal.emit(
                FORK_ORIGIN,
                snapshot_id=origin.snapshot_id,
                source_run_id=origin.source_run_id,
                source_step=origin.source_step,
                branch_step=origin.source_step,
                source_trial=origin.source_trial,
            )
        sandbox_payload: dict[str, Any] = {
            "sandbox_id": descriptor.sandbox_id,
            "backend": descriptor.backend,
            "image": descriptor.image,
        }
        if descriptor.store is not None:
            sandbox_payload["store"] = descriptor.store
        journal.emit(SANDBOX_CREATED, **sandbox_payload)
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
        loop = asyncio.get_running_loop()
        invoke_task: asyncio.Task[None] | None = None

        def cancel_agent(_error: SandboxLostError) -> None:
            task = invoke_task
            if task is not None and not task.done():
                task.cancel()

        def on_fatal(error: SandboxLostError) -> None:
            with suppress(RuntimeError):
                loop.call_soon_threadsafe(cancel_agent, error)

        policy = StepCheckpointPolicy(
            journal=journal,
            take_snapshot=_snapshots_of(ckpt) if options.snapshots else None,
            session_ckpt=persistence_dir,
            first_step=(origin.source_step if origin is not None else 0) + 1,
            inserted_message=message if isinstance(message, dict) else None,
            on_fatal=on_fatal,
        )
        gateway = GatewayServer(
            table,
            journal=journal,
            host=ckpt.gateway_bind_host(),
            request_policy=policy,
        )
        gateway.start()
        gateway_port = urlsplit(gateway.base_url).port
        assert gateway_port is not None
        status = "failed"
        flushed = False
        had_exception = False
        cancelled = False
        try:
            async with ckpt.expose_gateway(gateway_port) as gateway_url:
                variables.update(gateway_env(token.token, gateway_url))

                async def run_invoke() -> None:
                    with env.scoped_exec_env(variables):
                        await invoke(token.token, gateway_url)

                invoke_task = asyncio.create_task(run_invoke())
                if policy.fatal_error is not None:
                    invoke_task.cancel()
                try:
                    await invoke_task
                except BaseException:
                    if not invoke_task.done():
                        invoke_task.cancel()
                        with suppress(BaseException):
                            await invoke_task
                    if policy.fatal_error is not None:
                        raise policy.fatal_error from None
                    raise
                if policy.fatal_error is not None:
                    raise policy.fatal_error
                await asyncio.to_thread(policy.capture_final)
                await asyncio.to_thread(policy.close)
            if options.snapshots:
                flushed = True
                await _flush_and_record(ckpt, descriptor.sandbox_id, journal)
            if require_user_request and isinstance(message, bytes) and requests == 0:
                raise ValueError(
                    "the user message was not delivered: the agent sent no model request "
                    "(cost_limit already reached)"
                )
            status = "completed"
        except asyncio.CancelledError:
            had_exception = True
            cancelled = True
            raise
        except BaseException:
            had_exception = True
            raise
        finally:
            # In threads: a capture in progress needs this event loop to finish.
            await asyncio.to_thread(policy.close)
            await asyncio.to_thread(gateway.stop)
            if (
                had_exception
                and not cancelled
                and options.snapshots
                and not flushed
                and policy.fatal_error is None
            ):
                try:
                    await _flush_and_record(ckpt, descriptor.sandbox_id, journal)
                except Exception as flush_error:  # noqa: BLE001 - preserve original rollout exception
                    _logger.warning(
                        "sandbox %s failed to flush snapshots after rollout error: %s",
                        descriptor.sandbox_id,
                        flush_error,
                    )
                    journal.emit(
                        CHECKPOINT_FLUSH_FAILED,
                        snapshot_ids=[],
                        error=f"{type(flush_error).__name__}: {flush_error}",
                    )
            journal.emit(RUN_FINISHED, status=status)


async def _flush_and_record(ckpt: CheckpointableEnvironment, sandbox_id: str, journal: JournalWriter) -> None:
    """Flush pending snapshots and emit ``checkpoint.flush_failed`` if any failed to persist."""
    failed_flush = await ckpt.flush_snapshots()
    if failed_flush:
        failed_ids = sorted(failed_flush)
        _logger.warning(
            "sandbox %s failed to flush %d snapshot(s): %s",
            sandbox_id,
            len(failed_ids),
            ", ".join(failed_ids),
        )
        journal.emit(CHECKPOINT_FLUSH_FAILED, snapshot_ids=failed_ids)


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


def _snapshots_of(sandbox: CheckpointableEnvironment) -> Callable[[str], str | None]:
    """``sandbox.take_snapshot`` for the gateway's threads, run on the event loop of the caller."""
    loop = asyncio.get_running_loop()

    def take_snapshot(name: str) -> str | None:
        return asyncio.run_coroutine_threadsafe(sandbox.take_snapshot(name), loop).result()

    return take_snapshot
