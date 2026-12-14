#!/usr/bin/env python3
"""ADR-0014 Part 1 prototype: verify mini-swe-agent==2.4.6 assumptions (D2 / C10).

Runs all 5 checks from ADR-0014 E16 / Spec Section 4.6 on real rootless Podman + btrfs
with real ``mini-swe-agent==2.4.6``, real ``GatewayServer`` + ``StepCheckpointPolicy``,
and a local scripted Chat Completions server (fake API key, no real model calls).

Safety guarantees on the shared btrfs store (``~/sprout-btrfs``):
- Never modifies or deletes ``<store>/bases/``.
- Never modifies or deletes pre-existing snapshots (e.g. ``sprout-ac280c609e96-*``).
- Every sandbox, container, network, and snapshot created by this script is tracked
  and removed in ``finally`` blocks.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import itertools
import json
import os
import shlex
import socket
import subprocess
import sys
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

# Ensure the worktree's `src/` is importable when run directly.
_REPO_ROOT = Path(__file__).resolve().parents[4]
if str(_REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT / "src"))

from harbor.agents.installed.mini_swe_agent import MiniSweAgent  # noqa: E402
from harbor.agents.model_connection import ResolvedModelConnection  # noqa: E402
from harbor.models.agent.context import AgentContext  # noqa: E402
from harbor.models.task.config import EnvironmentConfig  # noqa: E402
from harbor.models.trial.paths import TrialPaths  # noqa: E402

from sprout.gateway.routing import DEFAULT_ROUTE, ModelRoute, RoutingTable, endpoint  # noqa: E402
from sprout.gateway.server import GatewayServer  # noqa: E402
from sprout.harbor.checkpoint import StepCheckpointPolicy  # noqa: E402
from sprout.harbor.environment import PodmanEnvironment  # noqa: E402
from sprout.harbor.openhands import load_assistant_message  # noqa: E402
from sprout.run.events import RUN_FINISHED, RUN_STARTED, SANDBOX_CREATED, Usage  # noqa: E402
from sprout.run.journal import JournalWriter, read_journal  # noqa: E402
from sprout_sandbox.btrfs_store import BtrfsStore  # noqa: E402
from sprout_sandbox.podman_cli import default_podman_bin  # noqa: E402

PINNED_VERSION = "2.4.6"
PERSISTENCE_DIR = "/var/lib/sprout-mini-swe-agent"
RUNNER_SOURCE = Path(__file__).with_name("mini_swe_agent_runner_proto.py")
RUNNER_REMOTE = "/installed-agent/run_mini_swe_agent.py"
RESUME_MSG_REMOTE = "/installed-agent/resume_message.txt"
HOST_NAME = "host.containers.internal"
FAKE_UPSTREAM_KEY = "fake-scripted-upstream-key-never-in-sandbox"
BASE_IMAGE = "docker.io/library/python:3.11-slim"
HAPROXY_IMAGE = (
    "docker.io/library/haproxy@sha256:836f65081bc532d2d024641ca868122105cca2f150effd2e04f8c155258b9ef8"
)
AGENT_MOUNTS = [
    {"type": "bind", "source": "/path/to/trial/" + name, "target": "/logs/" + name}
    for name in ("verifier", "agent", "artifacts")
]
UV_ENV_PREFIX = (
    'if [ -f "$HOME/.local/bin/env" ]; then . "$HOME/.local/bin/env"; '
    'else export PATH="$HOME/.local/bin:$PATH"; fi; '
)
STRIPPED_ENV = frozenset({"OPENAI_API_KEY", "MSWEA_API_KEY", "OPENAI_BASE_URL", "OPENAI_API_BASE"})

INSTRUCTION = "Write lines to log.txt and finish when done."
INSERTED_BASH_MESSAGE: dict[str, Any] = {
    "role": "assistant",
    "content": "Check the log first.",
    "tool_calls": [
        {
            "id": "call_inserted_1",
            "type": "function",
            "function": {
                "name": "bash",
                "arguments": json.dumps({"command": "echo inserted >> log.txt"}),
            },
        }
    ],
}
INSERTED_TEXT_ONLY_MESSAGE: dict[str, Any] = {"role": "assistant", "content": "Done."}
USER_WAKE_MESSAGE = '  Line one.\r\n继续排查：{"step": 4, "note": "日本語 & 中文 & é"}\r\n  '


# --- Redaction (no host paths in printed evidence) ---


def sanitize(text: str, *, tmp_root: Path | None = None) -> str:
    out = text
    if tmp_root is not None:
        out = out.replace(str(tmp_root), "<tmp>")
    out = out.replace(str(_REPO_ROOT), "<repo>")
    out = out.replace(str(Path.home()), "~")
    return out


# --- Scripted Chat Completions server ---


@dataclass
class ChatServer:
    url: str
    requests: list[dict[str, Any]] = field(default_factory=list)


@contextmanager
def scripted_chat_server(replies: list[dict[str, Any]]) -> Iterator[ChatServer]:
    script = iter(deepcopy(replies))
    numbering = itertools.count(1)
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if self.path != "/v1/chat/completions":
                self._answer(404, {"error": {"message": f"no route {self.path}"}})
                return
            with lock:
                server.requests.append(json.loads(body))
                reply = next(script, None)
                if reply is None:
                    status, payload = 500, {"error": {"message": "scripted model has no reply left"}}
                else:
                    status, payload = 200, reply
                    for choice in payload.get("choices", []):
                        for call in choice.get("message", {}).get("tool_calls") or []:
                            if call.get("id") is None:
                                call["id"] = f"call-{next(numbering)}"
            self._answer(status, payload)

        def _answer(self, status: int, body: dict[str, Any]) -> None:
            data = json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    httpd.daemon_threads = True
    server = ChatServer(url=f"http://127.0.0.1:{httpd.server_port}")
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def bash_reply(
    *commands: str,
    content: str = "Running command.",
    ids: tuple[str, ...] | None = None,
) -> dict[str, Any]:
    calls = [
        {
            "id": ids[idx] if ids is not None else None,
            "type": "function",
            "function": {"name": "bash", "arguments": json.dumps({"command": cmd})},
        }
        for idx, cmd in enumerate(commands)
    ]
    return {
        "id": "chatcmpl-proto",
        "object": "chat.completion",
        "model": "scripted",
        "choices": [
            {
                "index": 0,
                "finish_reason": "tool_calls",
                "message": {"role": "assistant", "content": content, "tool_calls": calls},
            }
        ],
        "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
    }


def _host_address() -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect(("1.1.1.1", 53))
        return str(probe.getsockname()[0])


# --- Prototype Harbor agent matching Spec Section 4.3 ---


class ProtoSproutMiniSweAgent(MiniSweAgent):
    """Throwaway prototype of ``SproutMiniSweAgent`` matching Spec Section 4.3."""

    def __init__(
        self,
        *args: Any,
        resume_message_file: str | Path | None = None,
        resume_assistant_message_file: str | Path | None = None,
        **kwargs: Any,
    ) -> None:
        if not kwargs.get("version"):
            kwargs["version"] = PINNED_VERSION
        super().__init__(*args, **kwargs)
        self._resume_message_file = resume_message_file
        self._resume_assistant_message_file = resume_assistant_message_file
        self._gateway_connection: tuple[str, str] | None = None
        self.installed_fresh: bool = False
        self.install_diagnostics: dict[str, Any] = {}

    @property
    def extra_env(self) -> dict[str, str]:
        return {k: v for k, v in self._extra_env.items() if k not in STRIPPED_ENV}

    @property
    def model_connection(self) -> ResolvedModelConnection:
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

    async def install(self, environment: PodmanEnvironment) -> None:  # type: ignore[override]
        await environment.exec(
            f"mkdir -p {PERSISTENCE_DIR} && chmod 777 {PERSISTENCE_DIR}",
            user="root",
        )
        run_user = environment.run_user.partition(":")[0]
        with environment.with_default_user(run_user):
            check = await environment.exec(f"{UV_ENV_PREFIX} uv tool list 2>/dev/null")
            already_installed = check.return_code == 0 and f"mini-swe-agent v{self._version}" in check.stdout
            self.install_diagnostics["pre_check_rc"] = check.return_code
            self.install_diagnostics["pre_check_stdout"] = check.stdout.strip()
            self.install_diagnostics["already_installed"] = already_installed

            if not already_installed:
                self.installed_fresh = True
                await environment.exec(
                    'grep -q run_mini_swe_agent.py "$HOME/.local/bin/mini-swe-agent" 2>/dev/null '
                    '&& rm -f "$HOME/.local/bin/mini-swe-agent" || true'
                )
                await super().install(environment)
            else:
                self.installed_fresh = False

            pre_shim = await environment.exec(
                'ls -la "$HOME/.local/bin/mini-swe-agent" && head -n 5 "$HOME/.local/bin/mini-swe-agent"'
            )
            self.install_diagnostics["pre_shim_entry"] = pre_shim.stdout.strip()

        await environment.upload_file(RUNNER_SOURCE, RUNNER_REMOTE)
        await environment.exec(f"chmod a+r {RUNNER_REMOTE}", user="root")

        with environment.with_default_user(run_user):
            dir_res = await environment.exec(f"{UV_ENV_PREFIX} uv tool dir")
            if dir_res.return_code != 0 or not dir_res.stdout.strip():
                raise RuntimeError(f"uv tool dir failed: rc={dir_res.return_code} {dir_res.stderr}")
            tool_dir = dir_res.stdout.strip().splitlines()[-1].strip()
            self.install_diagnostics["uv_tool_dir"] = tool_dir

            py_bin = shlex.quote(f"{tool_dir}/mini-swe-agent/bin/python")
            shim_body = f"#!/bin/sh\nexec {py_bin} {RUNNER_REMOTE} \"$@\"\n"
            write_cmd = (
                'rm -f "$HOME/.local/bin/mini-swe-agent" && '
                'cat > "$HOME/.local/bin/mini-swe-agent" <<\'SPROUT_SHIM_EOF\'\n'
                f"{shim_body}"
                "SPROUT_SHIM_EOF\n"
                'chmod +x "$HOME/.local/bin/mini-swe-agent"'
            )
            wr = await environment.exec(write_cmd)
            if wr.return_code != 0:
                raise RuntimeError(f"writing shim failed: rc={wr.return_code} {wr.stderr}")
            self.install_diagnostics["shim_body"] = shim_body

            post_list = await environment.exec(f"{UV_ENV_PREFIX} uv tool list 2>/dev/null")
            self.install_diagnostics["post_shim_uv_tool_list"] = post_list.stdout.strip()

    async def run(
        self,
        instruction: str,
        environment: PodmanEnvironment,  # type: ignore[override]
        context: AgentContext,
    ) -> None:
        inserted_message = (
            load_assistant_message(Path(self._resume_assistant_message_file))
            if self._resume_assistant_message_file
            else None
        )
        base_url = self._get_env("OPENAI_BASE_URL", "OPENAI_API_BASE")
        if not base_url:
            raise ValueError("OPENAI_BASE_URL or OPENAI_API_BASE must be set")
        api_key = self._get_env("MSWEA_API_KEY", "OPENAI_API_KEY")
        table = RoutingTable({DEFAULT_ROUTE: ModelRoute(base_url=endpoint(base_url), api_key=api_key)})

        variables: dict[str, str] = {"SPROUT_PERSISTENCE_DIR": PERSISTENCE_DIR}
        if environment.snapshot:
            variables["SPROUT_RESUME_MODE"] = "1"
        if self._resume_message_file:
            await environment.upload_file(self._resume_message_file, RESUME_MSG_REMOTE)
            await environment.exec(f"chmod a+r {RESUME_MSG_REMOTE}", user="root")
            variables["SPROUT_RESUME_MESSAGE_FILE"] = RESUME_MSG_REMOTE

        sandbox_id = environment.sandbox.require_id()
        loop = asyncio.get_running_loop()

        def take_snapshot(name: str) -> str | None:
            return asyncio.run_coroutine_threadsafe(environment.take_snapshot(name), loop).result()

        with JournalWriter(
            self.logs_dir / "trajectory.jsonl", agent_id=self.name(), sandbox_id=sandbox_id
        ) as journal:
            if environment.snapshot:
                journal.emit(
                    "fork.origin",
                    snapshot_id=environment.snapshot,
                    source_run_id=environment.source_run_id,
                    source_step=environment.source_step,
                    branch_step=environment.source_step,
                )
            journal.emit(
                SANDBOX_CREATED,
                sandbox_id=sandbox_id,
                backend="podman",
                image=environment.image,
                store=str(environment.store),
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
                take_snapshot=take_snapshot,
                session_ckpt=PERSISTENCE_DIR,
                first_step=(environment.source_step or 0) + 1,
                inserted_message=inserted_message,
            )
            gateway = GatewayServer(table, journal=journal, host=_host_address(), request_policy=policy)
            gateway.start()
            gateway_url = f"http://{HOST_NAME}:{urlsplit(gateway.base_url).port}/v1"
            variables.update(
                {
                    "OPENAI_API_KEY": token.token,
                    "OPENAI_BASE_URL": gateway_url,
                    "OPENAI_API_BASE": gateway_url,
                }
            )
            status = "failed"
            try:
                self._gateway_connection = (token.token, gateway_url)
                try:
                    with environment.scoped_exec_env(variables):
                        await super().run(instruction, environment, context)
                finally:
                    self._gateway_connection = None
                await asyncio.to_thread(policy.capture_final)
                status = "completed"
            finally:
                await asyncio.to_thread(policy.close)
                await asyncio.to_thread(gateway.stop)
                journal.emit(RUN_FINISHED, status=status)


# --- Resource tracker & store safety ---


def _podman_json(*args: str) -> list[dict[str, Any]]:
    proc = subprocess.run([default_podman_bin(), *args], capture_output=True, text=True, check=True, timeout=60)
    return json.loads(proc.stdout or "[]")


def _store_inventory(store: Path) -> dict[str, set[str]]:
    def _names(p: Path) -> set[str]:
        return {entry.name for entry in p.iterdir()} if p.is_dir() else set()

    containers = {
        name for item in _podman_json("ps", "-a", "--format", "json") for name in (item.get("Names") or [])
    }
    networks = {item["name"] for item in _podman_json("network", "ls", "--format", "json") if item.get("name")}
    return {
        "bases": _names(store / "bases"),
        "sandboxes": _names(store / "sandboxes"),
        "snapshots": _names(store / "snapshots"),
        "containers": containers,
        "networks": networks,
    }


def _btrfs_ro(path: Path) -> str:
    proc = subprocess.run(["btrfs", "property", "get", str(path), "ro"], capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def _snapshot_digest(snapshot_dir: Path, rel_paths: list[str]) -> dict[str, str]:
    digests: dict[str, str] = {}
    for rel in rel_paths:
        target = snapshot_dir / rel
        if target.is_file():
            digests[rel] = hashlib.sha256(target.read_bytes()).hexdigest()
        else:
            digests[rel] = "<missing>"
    return digests


def _read_snapshot_file(snapshot_dir: Path, rel: str) -> bytes:
    """Read a file from a snapshot, falling back to ``podman unshare`` for subuid-owned files."""
    target = snapshot_dir / rel
    try:
        return target.read_bytes()
    except PermissionError:
        proc = subprocess.run(
            [default_podman_bin(), "unshare", "cat", str(target)],
            capture_output=True,
            check=True,
            timeout=30,
        )
        return proc.stdout


@dataclass
class TrialRun:
    trial_dir: Path
    requests: list[dict[str, Any]]
    journal: list[dict[str, Any]]
    checkpoints: list[dict[str, Any]]
    gateway_events: list[dict[str, Any]]
    agent: ProtoSproutMiniSweAgent
    context: AgentContext
    error: Exception | None = None

    def snapshot_id(self, step: int) -> str:
        matches = [c["snapshot_id"] for c in self.checkpoints if c["step"] == step]
        if len(matches) != 1:
            raise AssertionError(f"expected 1 checkpoint for step {step}, got {matches}")
        return str(matches[0])


class Harness:
    def __init__(self, store: Path, tmp_root: Path) -> None:
        self.store = store.expanduser().resolve()
        self.tmp_root = tmp_root
        self.active_envs: list[PodmanEnvironment] = []
        self.created_snapshots: list[str] = []
        self._counter = itertools.count(1)

    def make_env(
        self,
        name: str,
        *,
        image: str = BASE_IMAGE,
        dockerfile: str | None = None,
        workdir: str | None = "/app",
        default_user: str | None = None,
        snapshot: str | None = None,
        source_run_id: str | None = None,
        source_step: int | None = None,
    ) -> tuple[PodmanEnvironment, TrialPaths]:
        idx = next(self._counter)
        base = self.tmp_root / f"{idx:02d}-{name}"
        env_dir = base / "environment"
        env_dir.mkdir(parents=True, exist_ok=True)
        if dockerfile is not None:
            (env_dir / "Dockerfile").write_text(dockerfile)
        trial_paths = TrialPaths(base / "trial")
        trial_paths.mkdir()
        cfg_data: dict[str, Any] = {"docker_image": image}
        if workdir is not None:
            cfg_data["workdir"] = workdir
        env = PodmanEnvironment(
            env_dir,
            name,
            f"proto14_{idx:02d}_{name}",
            trial_paths,
            EnvironmentConfig.model_validate(cfg_data),
            store=self.store,
            mounts=AGENT_MOUNTS,
            snapshot=snapshot,
            source_run_id=source_run_id,
            source_step=source_step,
        )
        if default_user is not None:
            env.default_user = default_user
        return env, trial_paths

    async def start_env(self, env: PodmanEnvironment) -> PodmanEnvironment:
        await env.start(force_build=False)
        self.active_envs.append(env)
        workdir = env.task_env_config.workdir
        if workdir and not env.snapshot:
            qwd = shlex.quote(workdir)
            await env.exec(
                f"[ -d {qwd} ] || (mkdir -p {qwd} && chmod 777 {qwd})",
                cwd="/",
                user="root",
            )
        return env

    async def stop_env(self, env: PodmanEnvironment) -> None:
        try:
            await env.stop(delete=True)
        finally:
            if env in self.active_envs:
                self.active_envs.remove(env)

    async def run_trial(
        self,
        name: str,
        replies: list[dict[str, Any]],
        *,
        image: str = BASE_IMAGE,
        dockerfile: str | None = None,
        workdir: str | None = "/app",
        default_user: str | None = None,
        snapshot: str | None = None,
        source_run_id: str | None = None,
        source_step: int | None = None,
        resume_message_file: Path | None = None,
        resume_assistant_message_file: Path | None = None,
        expect_error: bool = False,
    ) -> TrialRun:
        env, trial_paths = self.make_env(
            name,
            image=image,
            dockerfile=dockerfile,
            workdir=workdir,
            default_user=default_user,
            snapshot=snapshot,
            source_run_id=source_run_id,
            source_step=source_step,
        )
        await self.start_env(env)
        try:
            with scripted_chat_server(replies) as upstream:
                agent = ProtoSproutMiniSweAgent(
                    logs_dir=trial_paths.agent_dir,
                    model_name="openai/scripted",
                    extra_env={
                        "OPENAI_API_KEY": FAKE_UPSTREAM_KEY,
                        "OPENAI_BASE_URL": upstream.url + "/v1",
                    },
                    resume_message_file=resume_message_file,
                    resume_assistant_message_file=resume_assistant_message_file,
                )
                context = AgentContext()
                await agent.setup(env)
                err: Exception | None = None
                try:
                    await agent.run(INSTRUCTION, env, context)
                except Exception as exc:
                    if not expect_error:
                        raise
                    err = exc
                # Download /logs/agent from container (as Harbor Trial does) so populate_context_post_run works.
                try:
                    await env.download_dir("/logs/agent", trial_paths.agent_dir)
                except Exception:
                    pass
                agent.populate_context_post_run(context)

            journal = read_journal(trial_paths.agent_dir / "trajectory.jsonl")
            checkpoints = [r for r in journal if r["type"] == "checkpoint.captured"]
            gateway_events = [r for r in journal if r["type"] == "gateway.request"]
            for ckpt in checkpoints:
                sid = ckpt.get("snapshot_id")
                if sid:
                    self.created_snapshots.append(sid)
            return TrialRun(
                trial_dir=trial_paths.trial_dir,
                requests=upstream.requests,
                journal=journal,
                checkpoints=checkpoints,
                gateway_events=gateway_events,
                agent=agent,
                context=context,
                error=err,
            )
        finally:
            await self.stop_env(env)

    async def cleanup(self) -> None:
        errors: list[str] = []
        for env in list(self.active_envs):
            try:
                await self.stop_env(env)
            except Exception as exc:
                errors.append(f"stop_env({env.session_id}): {exc}")
        btrfs = BtrfsStore(self.store)
        for sid in reversed(list(dict.fromkeys(self.created_snapshots))):
            try:
                if (self.store / "snapshots" / sid).is_dir():
                    await btrfs.delete_snapshot(sid)
            except Exception as exc:
                errors.append(f"delete_snapshot({sid}): {exc}")
        self.created_snapshots.clear()
        if errors:
            raise RuntimeError("cleanup errors: " + "; ".join(errors))


# --- The 5 Checks ---


async def check_1_install_shim_nonroot(harness: Harness) -> dict[str, Any]:
    """Check 1: uv tool install mini-swe-agent==2.4.6, uv tool dir shim, and non-root $HOME."""
    print("=== CHECK 1: uv tool install mini-swe-agent==2.4.6, uv tool dir shim, non-root $HOME ===")
    results: dict[str, Any] = {}

    # 1A: Root container (python:3.11-slim)
    print("\n--- 1A: Root container (docker.io/library/python:3.11-slim) ---")
    env_root, paths_root = harness.make_env("c1_root", image=BASE_IMAGE, workdir="/app")
    await harness.start_env(env_root)
    try:
        id_res = await env_root.exec('echo "user=$(id -un) uid=$(id -u) home=$HOME"')
        print(f"identity: {id_res.stdout.strip()}")
        agent_root = ProtoSproutMiniSweAgent(
            logs_dir=paths_root.agent_dir,
            model_name="openai/scripted",
            extra_env={"OPENAI_API_KEY": FAKE_UPSTREAM_KEY, "OPENAI_BASE_URL": "http://127.0.0.1:1/v1"},
        )
        await agent_root.setup(env_root)
        diag = agent_root.install_diagnostics
        print(f"installed_fresh (1st setup): {agent_root.installed_fresh}")
        print(f"pre-shim entry:\n{diag['pre_shim_entry']}")
        print(f"uv tool dir: {diag['uv_tool_dir']}")
        print(f"written shim:\n{diag['shim_body'].strip()}")
        print(f"post-shim uv tool list:\n{diag['post_shim_uv_tool_list']}")

        help_res = await env_root.exec(f"{UV_ENV_PREFIX} mini-swe-agent --help")
        assert help_res.return_code == 0, f"mini-swe-agent --help failed: {help_res}"
        help_head = "\n".join(help_res.stdout.splitlines()[:8])
        print(f"mini-swe-agent --help rc={help_res.return_code}:\n{help_head}")

        ver_cmd = agent_root.get_version_command()
        assert ver_cmd is not None
        ver_res = await env_root.exec(ver_cmd)
        parsed_ver = agent_root.parse_version(ver_res.stdout)
        print(f"get_version_command rc={ver_res.return_code} raw={ver_res.stdout.strip()!r} parsed={parsed_ver!r}")
        assert parsed_ver == PINNED_VERSION, f"expected {PINNED_VERSION}, got {parsed_ver!r}"

        # Verify 2nd setup skips PyPI install via uv tool list detection even with POSIX shim in place
        agent_root_2 = ProtoSproutMiniSweAgent(
            logs_dir=paths_root.agent_dir,
            model_name="openai/scripted",
            extra_env={"OPENAI_API_KEY": FAKE_UPSTREAM_KEY, "OPENAI_BASE_URL": "http://127.0.0.1:1/v1"},
        )
        await agent_root_2.setup(env_root)
        print(f"installed_fresh (2nd setup, same version): {agent_root_2.installed_fresh}")
        assert agent_root_2.installed_fresh is False, "expected 2nd setup to skip uv tool install"

        # Probe version-change behavior on an already-installed snapshot (Part 2 design check):
        # Test Harbor's exact `uv tool install mini-swe-agent==2.4.5 ...` after removing our shim.
        probe_rm = await env_root.exec(
            'grep -q run_mini_swe_agent.py "$HOME/.local/bin/mini-swe-agent" 2>/dev/null '
            '&& rm -f "$HOME/.local/bin/mini-swe-agent" && echo "shim_removed=yes" || echo "shim_removed=no"'
        )
        probe_chg = await env_root.exec(
            f"{UV_ENV_PREFIX} uv tool install mini-swe-agent==2.4.5 --with litellm --with orjson --with fastapi"
        )
        print(
            f"version-change probe (2.4.6 -> 2.4.5 without uv uninstall): "
            f"{probe_rm.stdout.strip()}, rc={probe_chg.return_code}"
        )
        if probe_chg.stdout.strip():
            print("  stdout: " + " | ".join(probe_chg.stdout.strip().splitlines()[-3:]))
        if probe_chg.stderr.strip():
            print("  stderr: " + " | ".join(probe_chg.stderr.strip().splitlines()[-3:]))
        results["1A_root"] = "PASS"
    finally:
        await harness.stop_env(env_root)

    # 1B: Non-root user with custom $HOME=/srv/agent (overlay + default_user="agent")
    print("\n--- 1B: Non-root user (agent, $HOME=/srv/agent) + full 1-step run & resume skip ---")
    nonroot_dockerfile = f"FROM {BASE_IMAGE}\nRUN useradd --create-home --home-dir /srv/agent agent\n"
    run_nr = await harness.run_trial(
        "c1_nonroot_run",
        [bash_reply("id -un > /srv/agent/who.txt && echo $HOME >> /srv/agent/who.txt && echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT")],
        image=BASE_IMAGE,
        dockerfile=nonroot_dockerfile,
        workdir="/srv/agent",
        default_user="agent",
    )
    diag_nr = run_nr.agent.install_diagnostics
    print(f"non-root installed_fresh: {run_nr.agent.installed_fresh}")
    print(f"non-root uv tool dir: {diag_nr['uv_tool_dir']}")
    print(f"non-root shim:\n{diag_nr['shim_body'].strip()}")
    print(f"non-root post-shim uv tool list:\n{diag_nr['post_shim_uv_tool_list']}")
    assert diag_nr["uv_tool_dir"].startswith("/srv/agent/"), f"unexpected tool dir: {diag_nr['uv_tool_dir']}"
    assert len(run_nr.checkpoints) == 1
    snap_nr_id = run_nr.snapshot_id(1)
    snap_nr_dir = harness.store / "snapshots" / snap_nr_id
    who_lines = _read_snapshot_file(snap_nr_dir, "srv/agent/who.txt").decode("utf-8").splitlines()
    state_nr = json.loads(_read_snapshot_file(snap_nr_dir, f"{PERSISTENCE_DIR[1:]}/state.json").decode("utf-8"))
    print(f"non-root snapshot /srv/agent/who.txt: {who_lines}")
    print(
        f"non-root snapshot state.json: api_calls={state_nr['trajectory']['info']['model_stats']['api_calls']} "
        f"exit_status={state_nr['trajectory']['info']['exit_status']!r}"
    )
    assert who_lines == ["agent", "/srv/agent"], f"expected ['agent', '/srv/agent'], got {who_lines}"
    assert state_nr["trajectory"]["info"]["exit_status"] == "Submitted"

    # Verify non-root resume skips uv tool install
    env_nr_res, paths_nr_res = harness.make_env(
        "c1_nonroot_resume_check",
        image=BASE_IMAGE,
        workdir="/srv/agent",
        default_user="agent",
        snapshot=snap_nr_id,
        source_run_id=run_nr.journal[0]["run_id"],
        source_step=1,
    )
    await harness.start_env(env_nr_res)
    try:
        agent_nr_res = ProtoSproutMiniSweAgent(
            logs_dir=paths_nr_res.agent_dir,
            model_name="openai/scripted",
            extra_env={"OPENAI_API_KEY": FAKE_UPSTREAM_KEY, "OPENAI_BASE_URL": "http://127.0.0.1:1/v1"},
        )
        await agent_nr_res.setup(env_nr_res)
        help_nr = await env_nr_res.exec(f"{UV_ENV_PREFIX} mini-swe-agent --help")
        print(
            f"non-root resume installed_fresh={agent_nr_res.installed_fresh} "
            f"mini-swe-agent --help rc={help_nr.return_code}"
        )
        assert agent_nr_res.installed_fresh is False
        assert help_nr.return_code == 0
        results["1B_nonroot_agent"] = "PASS"
    finally:
        await harness.stop_env(env_nr_res)

    # 1C: Genuine OCI non-root image (haproxy, Config.User="haproxy", no default_user override)
    print("\n--- 1C: OCI Config.User='haproxy' image (cached base, no default_user override) ---")
    env_hap, paths_hap = harness.make_env("c1_haproxy", image=HAPROXY_IMAGE, workdir=None)
    await harness.start_env(env_hap)
    try:
        probe = await env_hap.exec(
            'echo "run_user=$(id -un) uid=$(id -u) home=$HOME"; '
            'stat -c "home_owner=%U:%G mode=%a" "$HOME"; '
            'test -w "$HOME" && echo "home_writable=yes" || echo "home_writable=no"'
        )
        print(f"haproxy probe (sandbox.run_user={env_hap.run_user!r}):\n{probe.stdout.strip()}")
        assert env_hap.run_user == "haproxy"
        if "home_writable=yes" in probe.stdout:
            agent_hap = ProtoSproutMiniSweAgent(
                logs_dir=paths_hap.agent_dir,
                model_name="openai/scripted",
                extra_env={"OPENAI_API_KEY": FAKE_UPSTREAM_KEY, "OPENAI_BASE_URL": "http://127.0.0.1:1/v1"},
            )
            await agent_hap.setup(env_hap)
            help_hap = await env_hap.exec(f"{UV_ENV_PREFIX} mini-swe-agent --help")
            print(
                f"haproxy uv tool dir={agent_hap.install_diagnostics['uv_tool_dir']} "
                f"--help rc={help_hap.return_code}"
            )
            assert help_hap.return_code == 0
            results["1C_oci_haproxy"] = "PASS"
        else:
            print("NOTE: haproxy image $HOME (/var/lib/haproxy) is not writable by haproxy (root-owned); testing fallback observation")
            results["1C_oci_haproxy"] = "OBSERVED_UNWRITABLE_HOME"
    finally:
        await harness.stop_env(env_hap)

    print("CHECK 1 RESULT: PASS")
    return results


async def check_2_per_step_snapshots(harness: Harness) -> TrialRun:
    """Check 2: state.json is written into each step's btrfs snapshot before the next request."""
    print("\n=== CHECK 2: Per-step state.json persisted in btrfs snapshots before next gateway request ===")
    replies = [
        bash_reply("echo line-1 >> log.txt", content="Step 1: write line-1.", ids=("call-1",)),
        bash_reply("echo line-2 >> log.txt", content="Step 2: write line-2.", ids=("call-2",)),
        bash_reply("echo line-3 >> log.txt", content="Step 3: write line-3.", ids=("call-3",)),
        bash_reply("echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT", content="Step 4: submit.", ids=("call-4",)),
    ]
    run = await harness.run_trial("c2_source", replies, image=BASE_IMAGE, workdir="/app")

    print(f"upstream requests: {len(run.requests)}")
    print(
        "checkpoints: "
        + json.dumps(
            [(c["step"], c["snapshot_id"], c["captured"], c["final"]) for c in run.checkpoints]
        )
    )
    print("gateway events: " + json.dumps([(g["status"], g["usage"]) for g in run.gateway_events]))

    assert len(run.requests) == 4, f"expected 4 requests, got {len(run.requests)}"
    assert [(c["step"], c["captured"], c["final"]) for c in run.checkpoints] == [
        (1, True, False),
        (2, True, False),
        (3, True, False),
        (4, True, True),
    ]

    expected_logs = {
        1: ["line-1"],
        2: ["line-1", "line-2"],
        3: ["line-1", "line-2", "line-3"],
        4: ["line-1", "line-2", "line-3"],
    }
    for step in (1, 2, 3, 4):
        sid = run.snapshot_id(step)
        snap_dir = harness.store / "snapshots" / sid
        ro = _btrfs_ro(snap_dir)
        log_lines = _read_snapshot_file(snap_dir, "app/log.txt").decode("utf-8").splitlines()
        state = json.loads(_read_snapshot_file(snap_dir, f"{PERSISTENCE_DIR[1:]}/state.json").decode("utf-8"))
        msgs = state["trajectory"]["messages"]
        stats = state["trajectory"]["info"]["model_stats"]
        roles = [m.get("role") for m in msgs]
        print(
            f"  step-{step} ({sid}): {ro}, log.txt={log_lines}, "
            f"api_calls={stats['api_calls']}, n_msgs={len(msgs)}, roles={roles}, "
            f"n_consec_fmt_err={state['n_consecutive_format_errors']}"
        )
        assert ro == "ro=true", f"step-{step} not read-only: {ro}"
        assert log_lines == expected_logs[step], f"step-{step} log mismatch: {log_lines}"
        assert stats["api_calls"] == step
        if step < 4:
            assert roles[-1] == "tool", f"step-{step} expected last role 'tool', got {roles}"
            wire_msgs = run.requests[step]["messages"]
            assert len(msgs) == len(wire_msgs), f"step-{step} msg count {len(msgs)} != wire {len(wire_msgs)}"
            wire_stripped_keys: set[str] = set()
            for idx, (saved_m, wire_m) in enumerate(zip(msgs, wire_msgs, strict=True)):
                saved_clean = {k: v for k, v in saved_m.items() if k != "extra"}
                wire_stripped_keys |= set(saved_clean) - set(wire_m)
                for field_name in ("role", "content", "tool_call_id", "tool_calls"):
                    assert saved_clean.get(field_name) == wire_m.get(field_name), (
                        f"step-{step} msg[{idx}].{field_name} mismatch: "
                        f"saved={saved_clean.get(field_name)!r} wire={wire_m.get(field_name)!r}"
                    )
            if wire_stripped_keys:
                print(f"    (LiteLLM wire-stripped keys vs state.json: {sorted(wire_stripped_keys)})")
        else:
            assert roles[-3:] == ["assistant", "tool", "exit"], f"step-4 tail roles: {roles[-3:]}"
            assert msgs[-1]["extra"]["exit_status"] == "Submitted"

    # Verify Harbor ATIF conversion succeeded and provider key never leaked
    atif_path = run.trial_dir / "agent" / "trajectory.json"
    assert atif_path.is_file(), "ATIF trajectory.json not produced"
    atif = json.loads(atif_path.read_text())
    print(
        f"ATIF trajectory.json: agent={atif['agent']['name']} v{atif['agent']['version']}, "
        f"steps={len(atif['steps'])}, final_metrics={atif['final_metrics']}"
    )
    step4_dir = harness.store / "snapshots" / run.snapshot_id(4)
    leaked = [
        str(p)
        for p in [
            *(step4_dir / PERSISTENCE_DIR[1:]).rglob("*"),
            *run.trial_dir.rglob("*"),
        ]
        if p.is_file() and FAKE_UPSTREAM_KEY.encode() in p.read_bytes()
    ]
    assert leaked == [], f"provider key leaked in {leaked}"
    print("provider key leak check: 0 occurrences in snapshots and trial dir")
    print("CHECK 2 RESULT: PASS")
    return run


async def check_3_direct_resume_parity(harness: Harness, source: TrialRun) -> None:
    """Check 3: Resume from step 2 sends exact request 3, skips steps 1-2, keeps step-2 ro."""
    print("\n=== CHECK 3: Direct resume from step 2 (request 3 parity & source snapshot ro) ===")
    step2_id = source.snapshot_id(2)
    step2_dir = harness.store / "snapshots" / step2_id
    source_run_id = source.journal[0]["run_id"]
    tracked_files = ["app/log.txt", f"{PERSISTENCE_DIR[1:]}/state.json"]
    before_ro = _btrfs_ro(step2_dir)
    before_digests = _snapshot_digest(step2_dir, tracked_files)

    replies = [
        bash_reply("echo line-3 >> log.txt", content="Step 3: write line-3.", ids=("call-3",)),
        bash_reply("echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT", content="Step 4: submit.", ids=("call-4",)),
    ]
    resumed = await harness.run_trial(
        "c3_resume_step2",
        replies,
        image=BASE_IMAGE,
        workdir="/app",
        snapshot=step2_id,
        source_run_id=source_run_id,
        source_step=2,
    )

    after_ro = _btrfs_ro(step2_dir)
    after_digests = _snapshot_digest(step2_dir, tracked_files)
    final_dir = harness.store / "snapshots" / resumed.snapshot_id(4)
    final_log = _read_snapshot_file(final_dir, "app/log.txt").decode("utf-8").splitlines()
    req3_equal = resumed.requests[0]["messages"] == source.requests[2]["messages"]
    req4_equal = resumed.requests[1]["messages"] == source.requests[3]["messages"]

    print(f"installed_fresh on resume: {resumed.agent.installed_fresh}")
    print(f"resumed upstream requests: {len(resumed.requests)}")
    print(f"request 3 messages == source request 3 messages: {req3_equal}")
    print(f"request 4 messages == source request 4 messages: {req4_equal}")
    print(f"resumed checkpoints: {[(c['step'], c['snapshot_id'], c['final']) for c in resumed.checkpoints]}")
    print(f"resumed final log.txt: {final_log}")
    print(f"source step-2 ro before/after: {before_ro} / {after_ro}")
    print(f"source step-2 file digests unchanged: {before_digests == after_digests}")

    assert resumed.agent.installed_fresh is False, "resume should skip PyPI install"
    assert len(resumed.requests) == 2
    assert req3_equal, (
        f"request 3 mismatch!\nresumed={json.dumps(resumed.requests[0]['messages'], indent=2)}\n"
        f"source={json.dumps(source.requests[2]['messages'], indent=2)}"
    )
    assert req4_equal, "request 4 mismatch"
    assert [(c["step"], c["captured"], c["final"]) for c in resumed.checkpoints] == [
        (3, True, False),
        (4, True, True),
    ]
    assert final_log == ["line-1", "line-2", "line-3"], f"unexpected log: {final_log}"
    assert before_ro == "ro=true" and after_ro == "ro=true"
    assert before_digests == after_digests
    assert (resumed.trial_dir / "agent" / "trajectory.json").is_file()
    print("CHECK 3 RESULT: PASS")


async def check_4_local_reply_bash_and_format_error(harness: Harness, source: TrialRun) -> None:
    """Check 4: LocalReply bash tool call executes (0 usage, step-3 snapshot, status=inserted) & text-only FormatError."""
    print("\n=== CHECK 4: LocalReply inserted bash tool call & text-only FormatError ===")
    step2_id = source.snapshot_id(2)
    step2_dir = harness.store / "snapshots" / step2_id
    source_run_id = source.journal[0]["run_id"]
    tracked_files = ["app/log.txt", f"{PERSISTENCE_DIR[1:]}/state.json"]
    before_digests = _snapshot_digest(step2_dir, tracked_files)

    # 4A: Inserted bash tool call
    print("\n--- 4A: Inserted bash tool call via real LocalReply ---")
    bash_msg_file = harness.tmp_root / "inserted_bash.json"
    bash_msg_file.write_text(json.dumps(INSERTED_BASH_MESSAGE), encoding="utf-8")

    res_bash = await harness.run_trial(
        "c4a_inserted_bash",
        [bash_reply("echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT", content="Finish after inserted bash.")],
        image=BASE_IMAGE,
        workdir="/app",
        snapshot=step2_id,
        source_run_id=source_run_id,
        source_step=2,
        resume_assistant_message_file=bash_msg_file,
    )
    step3_dir = harness.store / "snapshots" / res_bash.snapshot_id(3)
    step3_log = _read_snapshot_file(step3_dir, "app/log.txt").decode("utf-8").splitlines()
    step3_state = json.loads(_read_snapshot_file(step3_dir, f"{PERSISTENCE_DIR[1:]}/state.json").decode("utf-8"))
    gw_summary = [(g["status"], g["usage"]) for g in res_bash.gateway_events]
    print(f"upstream requests count: {len(res_bash.requests)}")
    print(f"gateway events: {json.dumps(gw_summary)}")
    print(f"checkpoints: {[(c['step'], c['snapshot_id'], c['final']) for c in res_bash.checkpoints]}")
    print(f"step-3 snapshot log.txt: {step3_log}")
    print(
        "request 4 tail (last 2 msgs): "
        + json.dumps(res_bash.requests[0]["messages"][-2:], ensure_ascii=False)
    )

    assert len(res_bash.requests) == 1
    assert len(res_bash.gateway_events) == 2
    assert res_bash.gateway_events[0]["status"] == "inserted"
    assert res_bash.gateway_events[0]["usage"] == Usage().as_dict()
    assert res_bash.gateway_events[1]["status"] == "ok"
    assert [(c["step"], c["captured"], c["final"]) for c in res_bash.checkpoints] == [
        (3, True, False),
        (4, True, True),
    ]
    assert step3_log == ["line-1", "line-2", "inserted"]
    *prefix, ins_msg, tool_msg = res_bash.requests[0]["messages"]
    assert prefix == source.requests[2]["messages"]
    assert ins_msg["role"] == "assistant"
    assert ins_msg["tool_calls"][0]["id"] == "call_inserted_1"
    assert ins_msg["tool_calls"][0]["function"]["name"] == "bash"
    assert tool_msg["role"] == "tool" and tool_msg["tool_call_id"] == "call_inserted_1"
    assert step3_state["trajectory"]["info"]["model_stats"]["api_calls"] == 3

    # 4B: Text-only assistant reply -> FormatError -> continues to step 4
    print("\n--- 4B: Text-only assistant reply via real LocalReply -> FormatError -> step 4 ---")
    text_msg_file = harness.tmp_root / "inserted_text_only.json"
    text_msg_file.write_text(json.dumps(INSERTED_TEXT_ONLY_MESSAGE), encoding="utf-8")

    res_text = await harness.run_trial(
        "c4b_inserted_text_only",
        [
            bash_reply(
                "echo after-format-error >> log.txt && echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT",
                content="Recover with bash call.",
            )
        ],
        image=BASE_IMAGE,
        workdir="/app",
        snapshot=step2_id,
        source_run_id=source_run_id,
        source_step=2,
        resume_assistant_message_file=text_msg_file,
    )
    step3_txt_dir = harness.store / "snapshots" / res_text.snapshot_id(3)
    step3_txt_state = json.loads(
        _read_snapshot_file(step3_txt_dir, f"{PERSISTENCE_DIR[1:]}/state.json").decode("utf-8")
    )
    step4_txt_dir = harness.store / "snapshots" / res_text.snapshot_id(4)
    step4_txt_log = _read_snapshot_file(step4_txt_dir, "app/log.txt").decode("utf-8").splitlines()
    last_step3_msg = step3_txt_state["trajectory"]["messages"][-1]
    print(f"upstream requests count: {len(res_text.requests)}")
    print(f"gateway events: {json.dumps([(g['status'], g['usage']) for g in res_text.gateway_events])}")
    print(f"checkpoints: {[(c['step'], c['snapshot_id'], c['final']) for c in res_text.checkpoints]}")
    print(
        f"step-3 state: n_consecutive_format_errors={step3_txt_state['n_consecutive_format_errors']}, "
        f"last_msg_role={last_step3_msg['role']!r}, "
        f"interrupt_type={last_step3_msg.get('extra', {}).get('interrupt_type')!r}, "
        f"content={last_step3_msg['content']!r}"
    )
    print(f"step-4 snapshot log.txt: {step4_txt_log}")

    assert len(res_text.requests) == 1
    assert [g["status"] for g in res_text.gateway_events] == ["inserted", "ok"]
    assert res_text.gateway_events[0]["usage"] == Usage().as_dict()
    assert [(c["step"], c["captured"], c["final"]) for c in res_text.checkpoints] == [
        (3, True, False),
        (4, True, True),
    ]
    assert step3_txt_state["n_consecutive_format_errors"] == 1
    assert last_step3_msg["role"] == "user"
    assert last_step3_msg["extra"]["interrupt_type"] == "FormatError"
    assert last_step3_msg["extra"]["response"]["choices"][0]["message"]["content"] == "Done."
    *prefix_txt, fmt_err_msg = res_text.requests[0]["messages"]
    assert prefix_txt == source.requests[2]["messages"]
    assert fmt_err_msg["role"] == "user" and "No tool calls found" in fmt_err_msg["content"]
    assert step4_txt_log == ["line-1", "line-2", "after-format-error"]

    assert _btrfs_ro(step2_dir) == "ro=true"
    assert _snapshot_digest(step2_dir, tracked_files) == before_digests
    print("CHECK 4 RESULT: PASS")


async def check_5_ended_final_step(harness: Harness, source: TrialRun) -> None:
    """Check 5: User message (CRLF + non-ASCII) wakes ended final step; assistant message fails with ValueError."""
    print("\n=== CHECK 5: Ended final step — user message wake (CRLF + non-ASCII) & assistant ValueError ===")
    step2_id = source.snapshot_id(2)
    step4_id = source.snapshot_id(4)
    step4_dir = harness.store / "snapshots" / step4_id
    source_run_id = source.journal[0]["run_id"]
    tracked_files = ["app/log.txt", f"{PERSISTENCE_DIR[1:]}/state.json"]
    before_step4_digests = _snapshot_digest(step4_dir, tracked_files)

    user_msg_file = harness.tmp_root / "user_wake.txt"
    user_msg_file.write_bytes(USER_WAKE_MESSAGE.encode("utf-8"))

    # 5A-1: User message at step 2
    print("\n--- 5A-1: User message (CRLF + non-ASCII) at step 2 ---")
    res_u2 = await harness.run_trial(
        "c5a1_user_step2",
        [bash_reply("echo woken-step2 >> log.txt && echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT")],
        image=BASE_IMAGE,
        workdir="/app",
        snapshot=step2_id,
        source_run_id=source_run_id,
        source_step=2,
        resume_message_file=user_msg_file,
    )
    *hist_u2, added_u2 = res_u2.requests[0]["messages"]
    print(f"step-2 user resume upstream requests: {len(res_u2.requests)}")
    print(f"added message exact match: {added_u2 == {'role': 'user', 'content': USER_WAKE_MESSAGE}}")
    print(f"added message repr: {added_u2!r}")
    assert len(res_u2.requests) == 1
    assert hist_u2 == source.requests[2]["messages"]
    assert added_u2 == {"role": "user", "content": USER_WAKE_MESSAGE}

    # 5A-2: User message at ended final step 4
    print("\n--- 5A-2: User message (CRLF + non-ASCII) at ended final step 4 ---")
    step4_state_before = json.loads(
        _read_snapshot_file(step4_dir, f"{PERSISTENCE_DIR[1:]}/state.json").decode("utf-8")
    )
    print(
        "source step-4 tail roles before wake: "
        f"{[m.get('role') for m in step4_state_before['trajectory']['messages'][-3:]]}"
    )

    res_u4 = await harness.run_trial(
        "c5a2_user_step4_ended",
        [bash_reply("echo woken-final >> log.txt && echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT")],
        image=BASE_IMAGE,
        workdir="/app",
        snapshot=step4_id,
        source_run_id=source_run_id,
        source_step=4,
        resume_message_file=user_msg_file,
    )
    req_u4_msgs = res_u4.requests[0]["messages"]
    roles_u4 = [m.get("role") for m in req_u4_msgs]
    step5_dir = harness.store / "snapshots" / res_u4.snapshot_id(5)
    step5_log = _read_snapshot_file(step5_dir, "app/log.txt").decode("utf-8").splitlines()
    print(f"step-4 wake upstream requests: {len(res_u4.requests)}")
    print(f"step-4 wake request roles: {roles_u4}")
    print(f"step-4 wake tail 3 messages: {json.dumps(req_u4_msgs[-3:], ensure_ascii=False)}")
    print(f"exact UTF-8 bytes preserved (CRLF + non-ASCII): {req_u4_msgs[-1]['content'] == USER_WAKE_MESSAGE}")
    print(f"step-5 snapshot log.txt: {step5_log}")
    print(f"checkpoints: {[(c['step'], c['snapshot_id'], c['final']) for c in res_u4.checkpoints]}")

    assert len(res_u4.requests) == 1
    assert "exit" not in roles_u4
    assert roles_u4[-3:] == ["assistant", "tool", "user"]
    assert req_u4_msgs[-3]["tool_calls"][0]["id"] == req_u4_msgs[-2]["tool_call_id"]
    assert req_u4_msgs[-1] == {"role": "user", "content": USER_WAKE_MESSAGE}
    assert step5_log == ["line-1", "line-2", "line-3", "woken-final"]
    assert [(c["step"], c["captured"], c["final"]) for c in res_u4.checkpoints] == [(5, True, True)]

    # 5B: Assistant message at ended final step 4 -> 0 requests, capture_final raises ValueError
    print("\n--- 5B: Assistant message at ended final step 4 -> 0 requests, ValueError ---")
    asst_msg_file = harness.tmp_root / "inserted_bash_step4.json"
    asst_msg_file.write_text(json.dumps(INSERTED_BASH_MESSAGE), encoding="utf-8")

    res_a4 = await harness.run_trial(
        "c5b_assistant_step4_ended",
        [],
        image=BASE_IMAGE,
        workdir="/app",
        snapshot=step4_id,
        source_run_id=source_run_id,
        source_step=4,
        resume_assistant_message_file=asst_msg_file,
        expect_error=True,
    )
    print(f"upstream requests count: {len(res_a4.requests)}")
    print(f"gateway events: {res_a4.gateway_events}")
    print(f"checkpoints: {res_a4.checkpoints}")
    print(f"raised error: {type(res_a4.error).__name__}: {res_a4.error}")
    print(f"journal last event: {res_a4.journal[-1]}")

    assert res_a4.requests == []
    assert res_a4.gateway_events == []
    assert res_a4.checkpoints == []
    assert isinstance(res_a4.error, ValueError), f"expected ValueError, got {res_a4.error!r}"
    assert "not inserted" in str(res_a4.error)
    assert res_a4.journal[-1]["type"] == "run.finished" and res_a4.journal[-1]["status"] == "failed"

    assert _btrfs_ro(step4_dir) == "ro=true"
    assert _snapshot_digest(step4_dir, tracked_files) == before_step4_digests
    print("source step-4 snapshot ro=true and unchanged: True")
    print("CHECK 5 RESULT: PASS")


CHECK_FILES = {
    1: "check-01-install-shim-nonroot.txt",
    2: "check-02-per-step-snapshots.txt",
    3: "check-03-resume-parity.txt",
    4: "check-04-local-reply-bash-format-error.txt",
    5: "check-05-ended-final-step.txt",
}


class _TeeStdout:
    """Tee live stdout to both the terminal and a sanitized in-memory buffer."""

    def __init__(self, wrapped: Any, *, tmp_root: Path | None = None) -> None:
        self._wrapped = wrapped
        self._tmp_root = tmp_root
        self.chunks: list[str] = []

    def write(self, data: str) -> int:
        self.chunks.append(sanitize(data, tmp_root=self._tmp_root))
        return int(self._wrapped.write(data))

    def flush(self) -> None:
        self._wrapped.flush()

    def text(self) -> str:
        return "".join(self.chunks)


@contextmanager
def _capture_check(
    evidence_dir: Path | None,
    check_num: int,
    *,
    header: str,
    cmd_display: str,
    tmp_root: Path,
) -> Iterator[None]:
    if evidence_dir is None:
        yield
        return
    tee = _TeeStdout(sys.stdout, tmp_root=tmp_root)
    old_stdout = sys.stdout
    sys.stdout = tee  # type: ignore[assignment]
    rc = 0
    try:
        yield
    except BaseException:
        rc = 1
        raise
    finally:
        sys.stdout = old_stdout
        evidence_dir.mkdir(parents=True, exist_ok=True)
        out_path = evidence_dir / CHECK_FILES[check_num]
        body = (
            f"# Command: {cmd_display}\n"
            f"# Exit code: {rc}\n\n"
            f"{header}\n"
            f"{tee.text().lstrip()}"
        )
        out_path.write_text(body, encoding="utf-8")


async def run_selected(checks: list[int], store: Path, evidence_dir: Path | None = None) -> int:
    resolved_store = store.expanduser().resolve()
    before = _store_inventory(resolved_store)
    podman_ver = subprocess.run(
        [default_podman_bin(), "--version"], capture_output=True, text=True, check=True
    ).stdout.strip()
    btrfs_ver = subprocess.run(
        ["btrfs", "--version"], capture_output=True, text=True, check=True
    ).stdout.strip()
    env_line = f"Environment: {podman_ver} | {btrfs_ver} | store={sanitize(str(resolved_store))}"
    pre_line = f"Pre-existing snapshots (untouched): {sorted(before['snapshots'])}"
    header = f"{env_line}\n{pre_line}"
    print(env_line)
    print(pre_line)

    check_arg = "1" if checks == [1] else ("2-5" if checks == [2, 3, 4, 5] else ",".join(map(str, checks)))
    cmd_display = (
        f"python3 docs/evidence/0014-mini-swe-agent-via-harbor/part1/prototype_mini_swe_agent.py "
        f"--check {check_arg}"
    )

    with tempfile.TemporaryDirectory(prefix="sprout-proto-0014-") as tmp:
        tmp_root = Path(tmp)
        harness = Harness(resolved_store, tmp_root)
        try:
            if 1 in checks:
                with _capture_check(evidence_dir, 1, header=header, cmd_display=cmd_display, tmp_root=tmp_root):
                    await check_1_install_shim_nonroot(harness)

            need_source = any(c in checks for c in (2, 3, 4, 5))
            source: TrialRun | None = None
            if need_source:
                with _capture_check(evidence_dir, 2, header=header, cmd_display=cmd_display, tmp_root=tmp_root):
                    source = await check_2_per_step_snapshots(harness)
            if 3 in checks:
                assert source is not None
                with _capture_check(evidence_dir, 3, header=header, cmd_display=cmd_display, tmp_root=tmp_root):
                    await check_3_direct_resume_parity(harness, source)
            if 4 in checks:
                assert source is not None
                with _capture_check(evidence_dir, 4, header=header, cmd_display=cmd_display, tmp_root=tmp_root):
                    await check_4_local_reply_bash_and_format_error(harness, source)
            if 5 in checks:
                assert source is not None
                with _capture_check(evidence_dir, 5, header=header, cmd_display=cmd_display, tmp_root=tmp_root):
                    await check_5_ended_final_step(harness, source)
        finally:
            await harness.cleanup()

    after = _store_inventory(resolved_store)
    deltas = {k: sorted(after[k] - before[k]) for k in before}
    missing = {k: sorted(before[k] - after[k]) for k in before}
    cleanup_lines = [
        "",
        "=== STORE & PODMAN CLEANUP CHECK ===",
        f"added leftovers: {deltas}",
        f"removed pre-existing items: {missing}",
    ]
    for line in cleanup_lines:
        print(line)
    assert all(not v for v in deltas.values()), f"leftovers remain: {deltas}"
    assert all(not v for v in missing.values()), f"pre-existing items removed: {missing}"
    ok_line = "CLEANUP RESULT: PASS (0 leftovers, all bases & pre-existing snapshots intact)"
    print(ok_line)
    if evidence_dir is not None:
        footer = "\n".join([*cleanup_lines, ok_line, ""])
        for check_num in checks:
            out_path = evidence_dir / CHECK_FILES[check_num]
            if out_path.is_file():
                out_path.write_text(out_path.read_text(encoding="utf-8") + footer, encoding="utf-8")
    return 0


def parse_checks(spec: str) -> list[int]:
    if spec == "all":
        return [1, 2, 3, 4, 5]
    if spec == "2-5":
        return [2, 3, 4, 5]
    out: list[int] = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        val = int(part)
        if val not in (1, 2, 3, 4, 5):
            raise ValueError(f"check must be 1..5, got {val}")
        out.append(val)
    return sorted(set(out))


def main() -> int:
    parser = argparse.ArgumentParser(description="ADR-0014 Part 1 mini-swe-agent prototype")
    parser.add_argument(
        "--check",
        default="all",
        help="Checks to run: 1, 2, 3, 4, 5, 2-5, comma list, or all (default: all)",
    )
    parser.add_argument(
        "--store",
        default=str(Path.home() / "sprout-btrfs"),
        help="Path to btrfs store (default: ~/sprout-btrfs)",
    )
    parser.add_argument(
        "--evidence-dir",
        default=None,
        help="Optional directory to write verbatim per-check output logs",
    )
    args = parser.parse_args()
    checks = parse_checks(args.check)
    evidence_dir = Path(args.evidence_dir) if args.evidence_dir else None
    return asyncio.run(run_selected(checks, Path(args.store), evidence_dir=evidence_dir))


if __name__ == "__main__":
    raise SystemExit(main())
