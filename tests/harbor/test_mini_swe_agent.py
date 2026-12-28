"""``SproutMiniSweAgent`` on fakes, runner unit checks, and live Podman/btrfs ``slow`` tests (ADR-0014)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

pytest.importorskip("harbor", reason="install the harbor extra: pip install -e '.[harbor]'")

from harbor.agents.installed.mini_swe_agent import MiniSweAgent  # noqa: E402
from harbor.environments.base import ExecResult  # noqa: E402
from harbor.environments.docker.docker import DockerEnvironment  # noqa: E402
from harbor.models.agent.context import AgentContext  # noqa: E402
from harbor.models.task.config import NetworkMode, NetworkPolicy  # noqa: E402
from harbor.models.trial.config import TrialConfig  # noqa: E402
from harbor.models.trial.result import TrialResult  # noqa: E402
from harbor.trial.trial import Trial  # noqa: E402

import sprout  # noqa: E402
from sprout._run.events import Usage  # noqa: E402
from sprout._run.journal import read_journal  # noqa: E402
from sprout.api.trials import _resolve_agent  # noqa: E402
from sprout.harbor import PodmanEnvironment, SproutMiniSweAgent, mini_swe_agent, mini_swe_agent_runner  # noqa: E402
from sprout.harbor import agent as harbor_agent  # noqa: E402
from sprout.harbor import environment as harbor_env  # noqa: E402
from sprout.harbor.checkpoint import StepCheckpointPolicy  # noqa: E402
from tests.harbor.conftest import commands  # noqa: E402
from tests.sprout_sandbox.harbor_trials import harbor_reward, live_harbor_store  # noqa: E402
from tests.sprout_sandbox.live import Leftovers, remove_leftovers  # noqa: E402
from tests.support.http import chat_server  # noqa: E402
from tests.support.paths import HARBOR_SHELL_TASK  # noqa: E402

pytestmark = pytest.mark.anyio

CONNECTION = {"OPENAI_API_KEY": "provider-key", "OPENAI_BASE_URL": "http://provider.example/v1"}

ASSISTANT_BASH_CALL: dict[str, Any] = {
    "role": "assistant",
    "content": "Check the log first.",
    "tool_calls": [
        {
            "id": "call_inserted_1",
            "type": "function",
            "function": {
                "name": "bash",
                "arguments": '{"command": "echo inserted >> log.txt"}',
            },
        }
    ],
}

MESSAGES = [
    "Stop editing config; inspect tests/test_app.py and fix the failing assertion.",
    '{"hint": true, "step": 2}',
    "  Re-run pytest -q\nCheck exit code.",
    "One line.\r\nAnd one more.\r\n",
    "检查 tests/test_app.py 并修复断言 — café",
    '{"role": "assistant", "content": "x"}',
]
MESSAGE_IDS = ["sentence", "json", "spaces-and-newline", "crlf", "non-ascii", "assistant-like-text"]


def _bash_reply(
    *commands_list: str,
    content: str = "Running command.",
    ids: tuple[str, ...] | None = None,
) -> dict[str, Any]:
    calls = [
        {
            "id": ids[idx] if ids is not None else None,
            "type": "function",
            "function": {"name": "bash", "arguments": json.dumps({"command": cmd})},
        }
        for idx, cmd in enumerate(commands_list)
    ]
    return {
        "id": "chatcmpl-mini-test",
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


def _seed_snapshot(podman_store: Path, step: int = 2) -> dict[str, Any]:
    snapshot = f"sprout-0123456789ab-000{step}-step-{step}"
    (podman_store / "snapshots" / snapshot).mkdir(parents=True, exist_ok=True)
    (podman_store / "snapshots" / (snapshot + ".json")).write_text("{}")
    return {"snapshot": snapshot, "source_run_id": "run-1", "source_step": step}


async def _trial_result(
    directory: Path,
    task: Path,
    environment: dict[str, Any],
    *,
    agent_kwargs: dict[str, Any] | None = None,
    agent_env: dict[str, str] | None = None,
) -> TrialResult:
    agent_config: dict[str, Any] = {
        "name": "sprout.harbor:SproutMiniSweAgent",
        "model_name": "openai/scripted",
        "env": CONNECTION if agent_env is None else agent_env,
    }
    if agent_kwargs:
        agent_config["kwargs"] = agent_kwargs
    config = {
        "task": {"path": str(task)},
        "trial_name": "trial",
        "trials_dir": str(directory / "trials"),
        "agent": agent_config,
        "environment": environment,
    }
    trial = await Trial.create(TrialConfig.model_validate(config))
    return await trial.run()


@pytest.fixture
def agent(tmp_path, monkeypatch) -> SproutMiniSweAgent:
    monkeypatch.setattr(harbor_env, "_host_address", lambda: "127.0.0.1")
    return SproutMiniSweAgent(
        logs_dir=tmp_path,
        model_name="openai/scripted",
        extra_env={
            "OPENAI_API_KEY": "provider-key",
            "MSWEA_API_KEY": "mswea-key",
            "OPENAI_BASE_URL": "http://provider.example/v1",
            "OPENAI_API_BASE": "http://alt.example/v1",
            "LANG": "C.UTF-8",
        },
    )


@pytest.fixture
async def environment(make_environment):
    started = make_environment()
    await started.start(force_build=False)
    yield started
    await started.stop(delete=True)


def test_api_resolves_mini_swe_agent_alias():
    assert _resolve_agent("mini-swe-agent") == "sprout.harbor:SproutMiniSweAgent"


def test_extra_env_strips_provider_credentials_and_preserves_other_vars(agent):
    assert agent.extra_env == {"LANG": "C.UTF-8"}


@pytest.mark.parametrize("bad", ["no", "false", 0, 1, None], ids=repr)
def test_snapshots_option_rejects_non_bool(tmp_path, bad):
    with pytest.raises(ValueError, match="snapshots must be a bool"):
        SproutMiniSweAgent(logs_dir=tmp_path, model_name="openai/scripted", snapshots=bad)


async def test_pinned_version_is_installed_by_default_and_overridden_by_version_kwarg(
    tmp_path, make_environment, fake_podman
):
    """ADR-0014 C4 (D6): default installs ``mini-swe-agent==2.4.6``; ``version="2.4.5"`` installs 2.4.5."""
    for version_kwarg, expected in ((None, "2.4.6"), ("2.4.5", "2.4.5")):
        kwargs: dict[str, Any] = {"logs_dir": tmp_path / expected, "model_name": "openai/scripted"}
        if version_kwarg is not None:
            kwargs["version"] = version_kwarg
        mini = SproutMiniSweAgent(**kwargs)
        assert mini.version() == expected

        env = make_environment(session_id=f"trial_{expected.replace('.', '_')}")
        await env.start(force_build=False)
        try:
            await mini.setup(env)
            ran = commands(fake_podman, env)
        finally:
            await env.stop(delete=True)

        assert any(f"mkdir -p {mini_swe_agent.PERSISTENCE_DIR}" in cmd for cmd in ran)
        assert any(f"uv tool install mini-swe-agent=={expected}" in cmd for cmd in ran)
        assert any('rm -f "$HOME/.local/bin/mini-swe-agent"' in cmd for cmd in ran)
        assert any("/installed-agent/run_mini_swe_agent.py" in cmd for cmd in ran)


async def test_install_skips_uv_tool_install_when_pinned_version_already_present(
    tmp_path, environment, monkeypatch
):
    """Resuming a snapshot that already has ``mini-swe-agent v2.4.6`` skips PyPI reinstall."""
    mini = SproutMiniSweAgent(logs_dir=tmp_path, model_name="openai/scripted")
    seen_commands: list[str] = []
    real_exec = PodmanEnvironment.exec

    async def fake_exec(self, command, *args, **kwargs):
        seen_commands.append(command)
        if "uv tool list" in command:
            return ExecResult(stdout="mini-swe-agent v2.4.6\n- mini-swe-agent\n", stderr="", return_code=0)
        return await real_exec(self, command, *args, **kwargs)

    monkeypatch.setattr(PodmanEnvironment, "exec", fake_exec)

    await mini.setup(environment)

    assert not any("uv tool install" in cmd for cmd in seen_commands)
    assert any('rm -f "$HOME/.local/bin/mini-swe-agent"' in cmd for cmd in seen_commands)


@pytest.mark.parametrize(
    ("requested", "uv_stdout"),
    [
        pytest.param("2.4", "mini-swe-agent v2.4.6\n- mini-swe-agent\n", id="prefix-2.4-vs-2.4.6"),
        pytest.param("2.4.6", "mini-swe-agent v2.4.60\n- mini-swe-agent\n", id="prefix-2.4.6-vs-2.4.60"),
        pytest.param(
            "2.4.6", "other-mini-swe-agent v2.4.6\n- other-mini-swe-agent\n", id="other-tool-same-suffix"
        ),
    ],
)
async def test_install_reinstalls_when_preinstalled_version_only_shares_prefix(
    tmp_path, environment, monkeypatch, requested, uv_stdout
):
    """ADR-0014 C4 regression: only exact ``mini-swe-agent v<version>`` match skips install."""
    mini = SproutMiniSweAgent(logs_dir=tmp_path, model_name="openai/scripted", version=requested)
    seen_commands: list[str] = []
    real_exec = PodmanEnvironment.exec

    async def fake_exec(self, command, *args, **kwargs):
        seen_commands.append(command)
        if "uv tool list" in command:
            return ExecResult(stdout=uv_stdout, stderr="", return_code=0)
        return await real_exec(self, command, *args, **kwargs)

    monkeypatch.setattr(PodmanEnvironment, "exec", fake_exec)

    await mini.setup(environment)

    assert any(f"uv tool install mini-swe-agent=={requested}" in cmd for cmd in seen_commands)
    assert any('rm -f "$HOME/.local/bin/mini-swe-agent"' in cmd for cmd in seen_commands)


# --- ADR-0014 C3 + ADR-0017 C3: pre-install refusals ---


def _invalid_message_cases() -> list[Any]:
    return [
        pytest.param(
            "message-file",
            json.dumps({"role": "user", "content": "Go on."}).encode("utf-8"),
            False,
            "resume_message_file needs a resume",
            id="message-without-resume",
        ),
        pytest.param("message-file", None, True, "cannot read resume_message_file", id="missing-file"),
        pytest.param("message-file", b"\xff\xfe", True, "not valid UTF-8", id="invalid-utf8"),
        pytest.param("message-file", b"{not json", True, "not valid JSON", id="invalid-json"),
        pytest.param(
            "message-file",
            b'{"role": "assistant", "content": "Done.", "confidence": NaN}',
            True,
            "not valid JSON",
            id="json-nan",
        ),
        pytest.param(
            "message-file",
            b'{"role": "assistant", "content": "Done.", "confidence": Infinity}',
            True,
            "not valid JSON",
            id="json-infinity",
        ),
        pytest.param(
            "message-file",
            b'{"role": "assistant", "content": "Done.", "confidence": -Infinity}',
            True,
            "not valid JSON",
            id="json-neg-infinity",
        ),
        pytest.param(
            "message-file",
            b'[{"role": "user", "content": "a"}]',
            True,
            "one JSON object",
            id="json-array",
        ),
        pytest.param("message-file", b'"hi"', True, "one JSON object", id="json-string"),
        pytest.param("message-file", b"Go on.", True, "not valid JSON", id="plain-text"),
        pytest.param(
            "message-file",
            b'{"hint": true, "step": 2}',
            True,
            "role must be 'user' or 'assistant'",
            id="missing-role",
        ),
        pytest.param(
            "message-file",
            json.dumps({"role": "system", "content": "hi"}).encode("utf-8"),
            True,
            "role must be 'user' or 'assistant'",
            id="role-system",
        ),
        pytest.param(
            "message-file",
            json.dumps({"role": "tool", "content": "hi"}).encode("utf-8"),
            True,
            "role must be 'user' or 'assistant'",
            id="role-tool",
        ),
        pytest.param(
            "message-file",
            json.dumps({"role": "Assistant", "content": "Done."}).encode("utf-8"),
            True,
            "role must be 'user' or 'assistant'",
            id="role-capital-assistant",
        ),
        pytest.param(
            "message-file",
            json.dumps({"role": "user"}).encode("utf-8"),
            True,
            "string content",
            id="user-missing-content",
        ),
        pytest.param(
            "message-file",
            json.dumps({"role": "user", "content": None}).encode("utf-8"),
            True,
            "string content",
            id="user-null-content",
        ),
        pytest.param(
            "message-file",
            json.dumps({"role": "user", "content": [{"type": "text", "text": "hi"}]}).encode("utf-8"),
            True,
            "string content",
            id="user-list-content",
        ),
        pytest.param(
            "message-file",
            json.dumps({"role": "user", "content": 42}).encode("utf-8"),
            True,
            "string content",
            id="user-number-content",
        ),
        pytest.param(
            "message-file",
            b'{"role": "user", "content": "\\ud800"}',
            True,
            "not valid UTF-8",
            id="user-lone-surrogate",
        ),
        pytest.param(
            "message-file",
            json.dumps({"role": "assistant", "content": "x", "tool_calls": "bad"}).encode("utf-8"),
            True,
            "tool_calls must be a list",
            id="non-list-tool-calls",
        ),
        pytest.param(
            "message-file",
            json.dumps({"role": "assistant", "content": "x", "tool_calls": ["bad"]}).encode("utf-8"),
            True,
            "must be an object",
            id="tool-call-not-object",
        ),
        pytest.param(
            "message-file",
            json.dumps(
                {
                    "role": "assistant",
                    "content": "x",
                    "tool_calls": [{"type": "function", "function": {"name": "bash"}}],
                }
            ).encode("utf-8"),
            True,
            "non-empty id",
            id="tool-call-missing-id",
        ),
        pytest.param(
            "message-file",
            json.dumps(
                {
                    "role": "assistant",
                    "content": "x",
                    "tool_calls": [{"id": "", "type": "function", "function": {"name": "bash"}}],
                }
            ).encode("utf-8"),
            True,
            "non-empty id",
            id="tool-call-empty-id",
        ),
        pytest.param(
            "message-file",
            json.dumps(
                {
                    "role": "assistant",
                    "content": "x",
                    "tool_calls": [{"id": "c1", "type": "custom", "function": {"name": "bash"}}],
                }
            ).encode("utf-8"),
            True,
            "type 'function'",
            id="tool-call-wrong-type",
        ),
        pytest.param(
            "message-file",
            json.dumps(
                {
                    "role": "assistant",
                    "content": "x",
                    "tool_calls": [{"id": "c1", "type": "function", "function": {"arguments": "{}"}}],
                }
            ).encode("utf-8"),
            True,
            "function.name",
            id="tool-call-missing-function-name",
        ),
        pytest.param(
            "message-file",
            json.dumps(
                {
                    "role": "assistant",
                    "content": "x",
                    "tool_calls": [{"id": "c1", "type": "function", "function": {"name": ""}}],
                }
            ).encode("utf-8"),
            True,
            "function.name",
            id="tool-call-empty-function-name",
        ),
    ]


@pytest.mark.parametrize(
    ("kind", "raw", "is_resume", "match"),
    [
        pytest.param(
            "other-env",
            None,
            False,
            "SproutMiniSweAgent needs --env sprout.harbor:PodmanEnvironment",
            id="other-environment-docker",
        ),
        pytest.param(
            "multi-step",
            None,
            False,
            "does not support a multi-step task ([[steps]] in task.toml)",
            id="multi-step-new-trial",
        ),
        pytest.param(
            "multi-step",
            None,
            True,
            "does not support a multi-step task ([[steps]] in task.toml)",
            id="multi-step-resume",
        ),
        pytest.param("no-network", None, False, "needs a network", id="no-network"),
        *_invalid_message_cases(),
    ],
)
async def test_invalid_environment_task_or_options_are_refused_before_install(
    tmp_path, monkeypatch, fake_podman, podman_store, make_environment, kind, raw, is_resume, match
):
    """ADR-0014 C3 & ADR-0017 C3: every invalid env, task, or message file raises ValueError pre-install."""
    if kind == "other-env":
        calls: list[str] = []

        def recorded(name: str):
            async def call(self, *args, **kwargs):
                calls.append(f"{name} {args} {kwargs}")

            return call

        for name in ("start", "stop", "exec", "upload_file"):
            monkeypatch.setattr(DockerEnvironment, name, recorded(name))
        result = await _trial_result(tmp_path, HARBOR_SHELL_TASK, {"type": "docker"})
        assert result.exception_info is not None
        assert result.exception_info.exception_type == "ValueError"
        assert match in result.exception_info.exception_message
        assert result.verifier_result is None
        assert [call for call in calls if "mini-swe-agent" in call or "installed-agent" in call] == []
        return

    if kind == "no-network":
        offline = make_environment(network_policy=NetworkPolicy(network_mode=NetworkMode.NO_NETWORK))
        mini = SproutMiniSweAgent(logs_dir=tmp_path, model_name="openai/scripted", extra_env=CONNECTION)
        with pytest.raises(ValueError, match=match):
            await mini.setup(offline)
        assert fake_podman.calls() == []
        return

    task = HARBOR_SHELL_TASK
    if kind == "multi-step":
        task = tmp_path / "task"
        (task / "environment").mkdir(parents=True)
        (task / "task.toml").write_text(
            '[environment]\ndocker_image = "python:3.11-slim"\n[[steps]]\nname = "a"\n[[steps]]\nname = "b"\n'
        )
        for step_name in ("a", "b"):
            (task / "steps" / step_name / "tests").mkdir(parents=True)
            (task / "steps" / step_name / "instruction.md").write_text(step_name)
            (task / "steps" / step_name / "tests" / "test.sh").write_text("true\n")

    options: dict[str, Any] = {"store": str(podman_store)}
    if is_resume:
        options |= _seed_snapshot(podman_store, step=2)

    agent_kwargs: dict[str, Any] | None = None
    if kind == "message-file":
        message_file = tmp_path / "message.json"
        if raw is not None:
            message_file.write_bytes(raw)
        agent_kwargs = {"resume_message_file": str(message_file)}

    result = await _trial_result(
        tmp_path,
        task,
        {"import_path": "sprout.harbor:PodmanEnvironment", "kwargs": options},
        agent_kwargs=agent_kwargs,
    )

    [receipt] = (tmp_path / "trials" / "trial").glob("*.podman.json")
    sandbox_id = json.loads(receipt.read_text())["sandbox_id"]
    execs = [call for call in fake_podman.calls() if call[:1] == ["exec"] and sandbox_id in call]
    assert result.exception_info is not None
    assert result.exception_info.exception_type == "ValueError"
    assert match in result.exception_info.exception_message
    assert result.verifier_result is None
    assert "uv tool install" not in json.dumps(execs)
    assert "mini-swe-agent" not in json.dumps(execs)
    assert not list((tmp_path / "trials").rglob("trajectory.jsonl"))


async def test_run_without_base_url_is_refused(tmp_path, monkeypatch, environment):
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.delenv("OPENAI_API_BASE", raising=False)
    mini = SproutMiniSweAgent(logs_dir=tmp_path, model_name="openai/scripted")

    with pytest.raises(ValueError, match="set OPENAI_BASE_URL or OPENAI_API_BASE"):
        await mini.run("Solve the task.", environment, AgentContext())


async def test_sandbox_gets_gateway_token_and_url_never_provider_key(agent, environment, monkeypatch):
    seen_env: dict[str, str] = {}
    seen_conn: list[Any] = []

    async def fake_run(self, instruction, env, context):
        seen_env.update(env._merge_env(None))
        seen_conn.append(self.model_connection)

    monkeypatch.setattr(MiniSweAgent, "run", fake_run)

    await agent.run("Solve the task.", environment, AgentContext())

    assert seen_env["OPENAI_API_KEY"] not in ("", "provider-key", "mswea-key")
    assert seen_env["OPENAI_BASE_URL"].startswith("http://host.containers.internal:")
    assert seen_env["OPENAI_API_BASE"] == seen_env["OPENAI_BASE_URL"]
    assert "MSWEA_API_KEY" not in seen_env
    assert seen_env["SPROUT_PERSISTENCE_DIR"] == mini_swe_agent.PERSISTENCE_DIR
    [conn] = seen_conn
    assert conn.api_key == seen_env["OPENAI_API_KEY"]
    assert conn.base_url == seen_env["OPENAI_BASE_URL"]
    assert conn.env["OPENAI_API_KEY"] == seen_env["OPENAI_API_KEY"]
    assert "MSWEA_API_KEY" not in conn.env
    assert agent._gateway_connection is None


async def test_user_and_assistant_role_files_stage_or_stay_on_host(
    tmp_path, monkeypatch, make_environment, fake_podman, podman_store
):
    """User message stages only UTF-8 content bytes; assistant message stays on host with 0 cp calls."""
    source = _seed_snapshot(podman_store, step=2)
    monkeypatch.setattr(harbor_env, "_host_address", lambda: "127.0.0.1")

    # (1) User JSON file
    user_file = tmp_path / "user.json"
    sample = "  Line one.\r\n检查 — café  "
    user_file.write_bytes(json.dumps({"role": "user", "content": sample}, ensure_ascii=False).encode())
    uploaded: list[tuple[Path, str, bytes]] = []
    seen_user_env: dict[str, str] = {}
    real_upload = PodmanEnvironment.upload_file

    async def capture_upload(self, source_path, target_path):
        staged = Path(source_path)
        uploaded.append((staged, str(target_path), staged.read_bytes()))
        await real_upload(self, source_path, target_path)

    async def fake_user_run(self, instruction, env, context):
        variables = env._merge_env(None)
        seen_user_env.update(variables)
        async with httpx.AsyncClient(
            base_url=variables["OPENAI_BASE_URL"].replace("host.containers.internal", "127.0.0.1"),
            headers={"Authorization": "Bearer " + variables["OPENAI_API_KEY"]},
        ) as client:
            response = await client.post("/chat/completions", json={"model": "m", "messages": []})
        assert response.status_code == 200

    monkeypatch.setattr(PodmanEnvironment, "upload_file", capture_upload)
    monkeypatch.setattr(MiniSweAgent, "run", fake_user_run)

    with chat_server([_bash_reply("true")]) as upstream_user:
        resumed_user = make_environment(session_id="u__env", **source)
        await resumed_user.start(force_build=False)
        try:
            mini = SproutMiniSweAgent(
                logs_dir=tmp_path / "u",
                model_name="openai/scripted",
                extra_env={"OPENAI_API_KEY": "provider-key", "OPENAI_BASE_URL": upstream_user.url + "/v1"},
                resume_message_file=user_file,
            )
            await mini.run("Solve.", resumed_user, AgentContext())
        finally:
            await resumed_user.stop(delete=True)

    assert [(t, b) for _, t, b in uploaded] == [("/installed-agent/resume_message.txt", sample.encode())]
    assert not uploaded[0][0].exists()
    assert seen_user_env["SPROUT_RESUME_MODE"] == "1"
    assert seen_user_env["SPROUT_RESUME_MESSAGE_FILE"] == "/installed-agent/resume_message.txt"

    # (2) Assistant JSON file
    assistant_file = tmp_path / "assistant.json"
    assistant_file.write_text(json.dumps(ASSISTANT_BASH_CALL), encoding="utf-8")
    seen_assistant_env: dict[str, str] = {}
    reply_body: dict[str, Any] = {}
    before_cp = len([c for c in fake_podman.calls() if c[0] == "cp"])

    async def fake_assistant_run(self, instruction, env, context):
        variables = env._merge_env(None)
        seen_assistant_env.update(variables)
        async with httpx.AsyncClient(
            base_url=variables["OPENAI_BASE_URL"].replace("host.containers.internal", "127.0.0.1"),
            headers={"Authorization": "Bearer " + variables["OPENAI_API_KEY"]},
        ) as client:
            response = await client.post("/chat/completions", json={"model": "m", "messages": []})
        assert response.status_code == 200
        reply_body.update(response.json())

    monkeypatch.setattr(MiniSweAgent, "run", fake_assistant_run)
    with chat_server([]) as upstream:
        resumed_asst = make_environment(session_id="a__env", **source)
        await resumed_asst.start(force_build=False)
        try:
            mini = SproutMiniSweAgent(
                logs_dir=tmp_path / "a",
                model_name="openai/scripted",
                extra_env={"OPENAI_API_KEY": "provider-key", "OPENAI_BASE_URL": upstream.url + "/v1"},
                resume_message_file=assistant_file,
            )
            await mini.run("Solve.", resumed_asst, AgentContext())
            after_cp = len([c for c in fake_podman.calls() if c[0] == "cp"])
        finally:
            await resumed_asst.stop(delete=True)

    assert after_cp == before_cp
    assert seen_assistant_env["SPROUT_RESUME_MODE"] == "1"
    assert "SPROUT_RESUME_MESSAGE_FILE" not in seen_assistant_env
    assert upstream.requests == []
    assert reply_body["choices"][0]["message"] == ASSISTANT_BASH_CALL


@pytest.mark.parametrize("is_resume", [False, True], ids=["fresh-trial", "resumed-leaf"])
async def test_snapshots_false_takes_zero_snapshots_and_writes_no_checkpoint_records(
    tmp_path, monkeypatch, fake_podman, fake_btrfs, podman_store, is_resume
):
    """ADR-0014 C6 (UC-2, fast): ``snapshots=False`` completes, scores, and takes 0 btrfs snapshots."""
    monkeypatch.setattr(harbor_env, "_host_address", lambda: "127.0.0.1")
    seen_take_snapshot: list[Any] = []
    real_policy = StepCheckpointPolicy
    real_exec = PodmanEnvironment.exec

    def capture_policy(*args, **kwargs):
        seen_take_snapshot.append(kwargs.get("take_snapshot"))
        return real_policy(*args, **kwargs)

    async def no_install(self, env):
        pass

    async def fake_agent_run(self, instruction, env, context):
        variables = env._merge_env(None)
        async with httpx.AsyncClient(
            base_url=variables["OPENAI_BASE_URL"].replace("host.containers.internal", "127.0.0.1"),
            headers={"Authorization": "Bearer " + variables["OPENAI_API_KEY"]},
        ) as client:
            for step in range(2):
                response = await client.post(
                    "/chat/completions",
                    json={"model": "m", "messages": [{"role": "user", "content": f"turn-{step}"}]},
                )
                assert response.status_code == 200

    async def exec_with_verifier_reward(self, command, *args, **kwargs):
        if "/tests/test.sh" in command:
            self.trial_paths.reward_text_path.write_text("1\n")
        return await real_exec(self, command, *args, **kwargs)

    async def no_download_dir(self, source_dir, target_dir):
        pass

    monkeypatch.setattr(harbor_agent, "StepCheckpointPolicy", capture_policy)
    monkeypatch.setattr(MiniSweAgent, "install", no_install)
    monkeypatch.setattr(MiniSweAgent, "run", fake_agent_run)
    monkeypatch.setattr(PodmanEnvironment, "exec", exec_with_verifier_reward)
    monkeypatch.setattr(PodmanEnvironment, "download_dir", no_download_dir)

    env_kwargs: dict[str, Any] = {"store": str(podman_store)}
    if is_resume:
        env_kwargs |= _seed_snapshot(podman_store, step=2)

    snapshots_dir = podman_store / "snapshots"
    before_btrfs = len(fake_btrfs.calls())
    before_snapshots = sorted(p.name for p in snapshots_dir.iterdir()) if snapshots_dir.exists() else []
    with chat_server(
        [_bash_reply("echo hi"), _bash_reply("echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT")]
    ) as up:
        result = await _trial_result(
            tmp_path,
            HARBOR_SHELL_TASK,
            {"import_path": "sprout.harbor:PodmanEnvironment", "kwargs": env_kwargs},
            agent_kwargs={"snapshots": False},
            agent_env={"OPENAI_API_KEY": "provider-key", "OPENAI_BASE_URL": up.url + "/v1"},
        )

    records = read_journal(tmp_path / "trials" / "trial" / "agent" / "trajectory.jsonl")
    new_btrfs = fake_btrfs.calls()[before_btrfs:]
    assert result.exception_info is None
    assert result.verifier_result is not None
    assert result.verifier_result.rewards == {"reward": 1.0}
    assert seen_take_snapshot == [None]
    assert [r for r in records if r["type"] == "checkpoint.captured"] == []
    assert [r["status"] for r in records if r["type"] == "gateway.request"] == ["ok", "ok"]
    assert records[-1]["type"] == "run.finished" and records[-1]["status"] == "completed"
    assert [c for c in new_btrfs if c[:3] == ["subvolume", "snapshot", "-r"]] == []
    after_snapshots = sorted(p.name for p in snapshots_dir.iterdir()) if snapshots_dir.exists() else []
    assert after_snapshots == before_snapshots


async def test_final_step_with_assistant_message_fails_trial_without_verifier(
    tmp_path, monkeypatch, fake_podman, podman_store
):
    """ADR-0014 C9 (D7, fast): assistant message at ended final step fails with ValueError, no verifier."""
    source = _seed_snapshot(podman_store, step=4)
    reply_file = tmp_path / "assistant.json"
    reply_file.write_text(json.dumps(ASSISTANT_BASH_CALL), encoding="utf-8")

    async def no_install(self, env):
        pass

    async def exit_without_request(self, instruction, env, context):
        return None

    monkeypatch.setattr(harbor_env, "_host_address", lambda: "127.0.0.1")
    monkeypatch.setattr(MiniSweAgent, "install", no_install)
    monkeypatch.setattr(MiniSweAgent, "run", exit_without_request)

    with chat_server([]) as upstream:
        result = await _trial_result(
            tmp_path,
            HARBOR_SHELL_TASK,
            {
                "import_path": "sprout.harbor:PodmanEnvironment",
                "kwargs": {"store": str(podman_store), **source},
            },
            agent_kwargs={"resume_message_file": str(reply_file)},
            agent_env={"OPENAI_API_KEY": "provider-key", "OPENAI_BASE_URL": upstream.url + "/v1"},
        )

    records = read_journal(tmp_path / "trials" / "trial" / "agent" / "trajectory.jsonl")
    assert result.exception_info is not None
    assert result.exception_info.exception_type == "ValueError"
    assert "not inserted" in result.exception_info.exception_message
    assert result.verifier_result is None
    assert upstream.requests == []
    assert [r for r in records if r["type"] in ("gateway.request", "checkpoint.captured")] == []
    assert records[-1]["type"] == "run.finished" and records[-1]["status"] == "failed"


async def test_user_message_without_model_request_fails_trial_without_verifier(
    tmp_path, monkeypatch, fake_podman, podman_store
):
    """ADR-0014 C8 regression (fast): user message with 0 model requests raises ValueError, no verifier."""
    source = _seed_snapshot(podman_store, step=2)
    msg_file = tmp_path / "user.json"
    msg_file.write_text(json.dumps({"role": "user", "content": "Fix the answer."}), encoding="utf-8")

    async def no_install(self, env):
        pass

    async def exit_without_request(self, instruction, env, context):
        return None

    monkeypatch.setattr(harbor_env, "_host_address", lambda: "127.0.0.1")
    monkeypatch.setattr(MiniSweAgent, "install", no_install)
    monkeypatch.setattr(MiniSweAgent, "run", exit_without_request)

    with chat_server([]) as upstream:
        result = await _trial_result(
            tmp_path,
            HARBOR_SHELL_TASK,
            {
                "import_path": "sprout.harbor:PodmanEnvironment",
                "kwargs": {"store": str(podman_store), **source},
            },
            agent_kwargs={"resume_message_file": str(msg_file)},
            agent_env={"OPENAI_API_KEY": "provider-key", "OPENAI_BASE_URL": upstream.url + "/v1"},
        )

    records = read_journal(tmp_path / "trials" / "trial" / "agent" / "trajectory.jsonl")
    assert result.exception_info is not None
    assert result.exception_info.exception_type == "ValueError"
    assert "not delivered" in result.exception_info.exception_message
    assert result.verifier_result is None
    assert upstream.requests == []
    assert [r for r in records if r["type"] in ("gateway.request", "checkpoint.captured")] == []
    assert records[-1]["type"] == "run.finished" and records[-1]["status"] == "failed"


@pytest.mark.parametrize("source_trial_arg", ["parent-trial", None], ids=["with-source-trial", "none"])
async def test_fork_origin_records_source_trial(
    tmp_path, monkeypatch, make_environment, podman_store, source_trial_arg
):
    """ADR-0015 C9: shared ``agent.py`` records ``source_trial`` in ``fork.origin`` for mini-swe-agent."""
    source = _seed_snapshot(podman_store, step=2)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(harbor_env, "_host_address", lambda: "127.0.0.1")

    async def no_op_run(self, instruction, environment, context):
        return None

    monkeypatch.setattr(MiniSweAgent, "run", no_op_run)

    resumed = make_environment(**source, source_trial=source_trial_arg)
    await resumed.start(force_build=False)
    try:
        mini = SproutMiniSweAgent(
            logs_dir=tmp_path / "logs", model_name="openai/scripted", extra_env=CONNECTION
        )
        await mini.run("Solve the task.", resumed, AgentContext())
    finally:
        await resumed.stop(delete=True)

    origin = read_journal(tmp_path / "logs" / "trajectory.jsonl")[0]
    expected = str((tmp_path / "parent-trial").resolve()) if source_trial_arg is not None else None
    assert origin["type"] == "fork.origin"
    assert {
        key: origin[key]
        for key in ("snapshot_id", "source_run_id", "source_step", "branch_step", "source_trial")
    } == {
        "snapshot_id": source["snapshot"],
        "source_run_id": "run-1",
        "source_step": 2,
        "branch_step": 2,
        "source_trial": expected,
    }


# --- Fast unit tests of mini_swe_agent_runner.py (ADR-0014 C8 & prototype lessons) ---


class _FakeFormatError(Exception):
    def __init__(self, messages: list[dict[str, Any]]) -> None:
        self.messages = messages


class _FakeInterrupt(Exception):
    def __init__(self, messages: list[dict[str, Any]]) -> None:
        self.messages = messages


class _FakeMiniAgent:
    def __init__(
        self,
        output_path: Path,
        step_actions: list[Any],
        max_fmt_errors: int = 3,
        *,
        step_limit: int = 0,
        cost_limit: float = 0.0,
    ) -> None:
        self.config = SimpleNamespace(
            output_path=output_path,
            max_consecutive_format_errors=max_fmt_errors,
            step_limit=step_limit,
            cost_limit=cost_limit,
        )
        self.messages: list[dict[str, Any]] = []
        self.cost = 0.0
        self.n_calls = 0
        self.n_consecutive_format_errors = 0
        self.extra_template_vars: dict[str, Any] = {}
        self._actions = iter(step_actions)
        self.steps_called = 0
        self.saves = 0

    def add_messages(self, *msgs: dict[str, Any]) -> None:
        self.messages.extend(msgs)

    def save(self, path: Path | None, *extra_dicts: Any) -> dict[str, Any]:
        self.saves += 1
        data = {
            "messages": list(self.messages),
            "info": {
                "model_stats": {"instance_cost": self.cost, "api_calls": self.n_calls},
                "config": {
                    "agent": {
                        "step_limit": self.config.step_limit,
                        "cost_limit": self.config.cost_limit,
                    }
                },
            },
        }
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data), encoding="utf-8")
        return data

    def step(self) -> None:
        self.steps_called += 1
        action = next(self._actions)
        action(self)

    def handle_uncaught_exception(self, exc: Exception) -> None:
        self.messages.append({"role": "exit", "content": str(exc)})

    def run(self, task: str = "", **kwargs: Any) -> dict[str, Any]:
        raise AssertionError("original run should be replaced on resume")


@pytest.mark.parametrize("sample", MESSAGES, ids=MESSAGE_IDS)
def test_runner_persists_state_0644_and_delivers_exact_user_bytes_and_wakes_ended_step(
    tmp_path, monkeypatch, sample
):
    """ADR-0014 C8 (fast): state.json is mode 0644; user bytes arrive verbatim and pop trailing exit."""
    persist = tmp_path / "persist"
    out_traj = tmp_path / "traj.json"

    # (1) Fresh run save persists state.json with mode 0644.
    monkeypatch.setenv("SPROUT_PERSISTENCE_DIR", str(persist))
    monkeypatch.delenv("SPROUT_RESUME_MODE", raising=False)
    monkeypatch.delenv("SPROUT_RESUME_MESSAGE_FILE", raising=False)

    fresh = _FakeMiniAgent(out_traj, [])
    fresh.messages = [
        {"role": "system", "content": "sys"},
        {"role": "assistant", "content": "submit", "tool_calls": [{"id": "c1"}]},
        {"role": "tool", "tool_call_id": "c1", "content": "obs"},
        {"role": "exit", "content": "done", "extra": {"exit_status": "Submitted"}},
    ]
    fresh.cost = 0.25
    fresh.n_calls = 4
    fresh.n_consecutive_format_errors = 2
    mini_swe_agent_runner._install_hooks(fresh, format_error=_FakeFormatError, interrupt_flow=_FakeInterrupt)
    fresh.save(out_traj)

    state_file = persist / "state.json"
    assert state_file.stat().st_mode & 0o777 == 0o644
    saved = json.loads(state_file.read_text(encoding="utf-8"))
    assert saved["n_consecutive_format_errors"] == 2
    assert len(saved["trajectory"]["messages"]) == 4

    # (2) Resume with staged user bytes pops trailing exit, appends verbatim content, and wakes loop.
    staged = tmp_path / "resume_message.txt"
    staged.write_bytes(sample.encode("utf-8"))
    monkeypatch.setenv("SPROUT_RESUME_MODE", "1")
    monkeypatch.setenv("SPROUT_RESUME_MESSAGE_FILE", str(staged))

    seen_before_step: list[dict[str, Any]] = []

    def complete_step(a: _FakeMiniAgent) -> None:
        seen_before_step.extend(a.messages)
        a.n_calls += 1
        a.add_messages({"role": "exit", "content": "woken", "extra": {"exit_status": "Submitted"}})

    resumed = _FakeMiniAgent(tmp_path / "traj2.json", [complete_step])
    mini_swe_agent_runner._install_hooks(
        resumed, format_error=_FakeFormatError, interrupt_flow=_FakeInterrupt
    )
    extra = resumed.run(task="ignored")

    assert extra == {"exit_status": "Submitted"}
    assert resumed.steps_called == 1
    assert resumed.cost == 0.25
    assert resumed.n_calls == 5
    assert [m["role"] for m in seen_before_step] == ["system", "assistant", "tool", "user"]
    assert seen_before_step[-1] == {"role": "user", "content": sample}


def test_runner_exits_with_zero_steps_on_ended_state_and_handles_repeated_format_errors(
    tmp_path, monkeypatch
):
    """D5 & D7 (fast): ended state without user message runs 0 steps; 3 FormatErrors exit cleanly."""
    persist = tmp_path / "persist"
    persist.mkdir()
    monkeypatch.setenv("SPROUT_PERSISTENCE_DIR", str(persist))
    monkeypatch.setenv("SPROUT_RESUME_MODE", "1")
    monkeypatch.delenv("SPROUT_RESUME_MESSAGE_FILE", raising=False)

    # (1) Ended state with no user message -> 0 steps, saves trajectory, returns exit extra.
    (persist / "state.json").write_text(
        json.dumps(
            {
                "trajectory": {
                    "messages": [{"role": "exit", "content": "done", "extra": {"exit_status": "Submitted"}}],
                    "info": {"model_stats": {"instance_cost": 0.0, "api_calls": 4}},
                },
                "n_consecutive_format_errors": 0,
            }
        ),
        encoding="utf-8",
    )
    ended = _FakeMiniAgent(tmp_path / "ended.json", [])
    mini_swe_agent_runner._install_hooks(ended, format_error=_FakeFormatError, interrupt_flow=_FakeInterrupt)
    assert ended.run() == {"exit_status": "Submitted"}
    assert ended.steps_called == 0
    assert ended.saves == 1

    # (2) Three consecutive FormatErrors terminate with RepeatedFormatError (D5).
    (persist / "state.json").write_text(
        json.dumps(
            {
                "trajectory": {
                    "messages": [{"role": "user", "content": "start"}],
                    "info": {"model_stats": {"instance_cost": 0.0, "api_calls": 1}},
                },
                "n_consecutive_format_errors": 0,
            }
        ),
        encoding="utf-8",
    )

    def raise_fmt(_a: _FakeMiniAgent) -> None:
        raise _FakeFormatError([{"role": "user", "content": "format error", "extra": {"cost": 0.0}}])

    fmt_agent = _FakeMiniAgent(tmp_path / "fmt.json", [raise_fmt, raise_fmt, raise_fmt], max_fmt_errors=3)
    mini_swe_agent_runner._install_hooks(
        fmt_agent, format_error=_FakeFormatError, interrupt_flow=_FakeInterrupt
    )
    extra = fmt_agent.run()
    assert fmt_agent.steps_called == 3
    assert extra == {"exit_status": "RepeatedFormatError", "submission": ""}


def _limit_checked_step(agent: _FakeMiniAgent) -> None:
    """Mirror ``DefaultAgent.query`` limit checks and pre-request ``n_calls`` increment."""
    if 0 < agent.config.step_limit <= agent.n_calls or 0 < agent.config.cost_limit <= agent.cost:
        raise _FakeInterrupt(
            [
                {
                    "role": "exit",
                    "content": "LimitsExceeded",
                    "extra": {"exit_status": "LimitsExceeded", "submission": ""},
                }
            ]
        )
    agent.n_calls += 1
    agent.add_messages(
        {"role": "assistant", "content": f"step-{agent.n_calls}"},
        {"role": "tool", "tool_call_id": f"c-{agent.n_calls}", "content": "ok"},
    )


def _write_fake_state(
    persist: Path,
    *,
    messages: list[dict[str, Any]],
    api_calls: int,
    instance_cost: float = 0.0,
) -> None:
    persist.mkdir(parents=True, exist_ok=True)
    (persist / "state.json").write_text(
        json.dumps(
            {
                "trajectory": {
                    "messages": messages,
                    "info": {
                        "model_stats": {"instance_cost": instance_cost, "api_calls": api_calls},
                    },
                },
                "n_consecutive_format_errors": 0,
            }
        ),
        encoding="utf-8",
    )


def test_runner_raises_used_up_step_limit_by_5_and_keeps_other_limits(tmp_path, monkeypatch):
    """ADR-0018 C2 (fast): used-up step_limit becomes n_calls + 5; other limits stay unchanged."""
    persist = tmp_path / "persist"
    staged = tmp_path / "resume_message.txt"
    staged.write_bytes(b"Try one more fix.")
    monkeypatch.setenv("SPROUT_PERSISTENCE_DIR", str(persist))
    monkeypatch.setenv("SPROUT_RESUME_MODE", "1")
    monkeypatch.setenv("SPROUT_RESUME_MESSAGE_FILE", str(staged))

    # (1) Used-up step_limit (2 of 2) with user message -> 7, runs 5 requests, saves step_limit 7.
    for exit_status in ("LimitsExceeded", "Submitted"):
        _write_fake_state(
            persist,
            messages=[
                {"role": "tool", "tool_call_id": "c2", "content": "obs"},
                {"role": "exit", "content": exit_status, "extra": {"exit_status": exit_status}},
            ],
            api_calls=2,
        )
        traj_path = tmp_path / f"traj-{exit_status}.json"
        agent = _FakeMiniAgent(traj_path, [_limit_checked_step] * 6, step_limit=2)
        mini_swe_agent_runner._install_hooks(
            agent, format_error=_FakeFormatError, interrupt_flow=_FakeInterrupt
        )
        extra = agent.run()
        assert agent.config.step_limit == 7
        assert agent.n_calls == 7
        assert agent.steps_called == 6
        assert extra == {"exit_status": "LimitsExceeded", "submission": ""}
        saved_traj = json.loads(traj_path.read_text(encoding="utf-8"))
        assert saved_traj["info"]["config"]["agent"]["step_limit"] == 7
        assert saved_traj["info"]["model_stats"]["api_calls"] == 7

    # (2) Remaining budget (1 of 2) -> stays 2 and sends 1 request before LimitsExceeded.
    _write_fake_state(
        persist,
        messages=[{"role": "tool", "tool_call_id": "c1", "content": "obs"}],
        api_calls=1,
    )
    remaining_agent = _FakeMiniAgent(tmp_path / "traj-rem.json", [_limit_checked_step] * 2, step_limit=2)
    mini_swe_agent_runner._install_hooks(
        remaining_agent, format_error=_FakeFormatError, interrupt_flow=_FakeInterrupt
    )
    extra = remaining_agent.run()
    assert remaining_agent.config.step_limit == 2
    assert remaining_agent.n_calls == 2
    assert extra == {"exit_status": "LimitsExceeded", "submission": ""}

    # (3) Disabled limit (step_limit == 0) -> stays 0.
    _write_fake_state(
        persist,
        messages=[{"role": "tool", "tool_call_id": "c2", "content": "obs"}],
        api_calls=2,
    )

    def submit_step(a: _FakeMiniAgent) -> None:
        _limit_checked_step(a)
        a.add_messages({"role": "exit", "content": "done", "extra": {"exit_status": "Submitted"}})

    unlimited_agent = _FakeMiniAgent(tmp_path / "traj-zero.json", [submit_step], step_limit=0)
    mini_swe_agent_runner._install_hooks(
        unlimited_agent, format_error=_FakeFormatError, interrupt_flow=_FakeInterrupt
    )
    extra = unlimited_agent.run()
    assert unlimited_agent.config.step_limit == 0
    assert unlimited_agent.n_calls == 3
    assert extra == {"exit_status": "Submitted"}

    # (4) Ended state at n_calls == step_limit with no user message -> 0 steps and limit unchanged (C5).
    monkeypatch.delenv("SPROUT_RESUME_MESSAGE_FILE", raising=False)
    _write_fake_state(
        persist,
        messages=[{"role": "exit", "content": "LimitsExceeded", "extra": {"exit_status": "LimitsExceeded"}}],
        api_calls=2,
    )
    ended_traj = tmp_path / "traj-ended.json"
    ended_agent = _FakeMiniAgent(ended_traj, [], step_limit=2)
    mini_swe_agent_runner._install_hooks(
        ended_agent, format_error=_FakeFormatError, interrupt_flow=_FakeInterrupt
    )
    assert ended_agent.run() == {"exit_status": "LimitsExceeded"}
    assert ended_agent.config.step_limit == 2
    assert ended_agent.steps_called == 0
    assert json.loads(ended_traj.read_text(encoding="utf-8"))["info"]["config"]["agent"]["step_limit"] == 2


def test_runner_keeps_used_up_cost_limit(tmp_path, monkeypatch):
    """ADR-0018 C3 (D4, fast): used-up cost_limit stays unchanged and sends 0 requests even with user msg."""
    persist = tmp_path / "persist"
    staged = tmp_path / "resume_message.txt"
    staged.write_bytes(b"Continue.")
    monkeypatch.setenv("SPROUT_PERSISTENCE_DIR", str(persist))
    monkeypatch.setenv("SPROUT_RESUME_MODE", "1")
    monkeypatch.setenv("SPROUT_RESUME_MESSAGE_FILE", str(staged))

    for step_limit in (0, 2):
        _write_fake_state(
            persist,
            messages=[
                {"role": "tool", "tool_call_id": "c2", "content": "obs"},
                {"role": "exit", "content": "LimitsExceeded", "extra": {"exit_status": "LimitsExceeded"}},
            ],
            api_calls=2,
            instance_cost=1.0,
        )
        agent = _FakeMiniAgent(
            tmp_path / f"traj-cost-{step_limit}.json",
            [_limit_checked_step],
            step_limit=step_limit,
            cost_limit=1.0,
        )
        mini_swe_agent_runner._install_hooks(
            agent, format_error=_FakeFormatError, interrupt_flow=_FakeInterrupt
        )
        extra = agent.run()
        assert agent.config.cost_limit == 1.0
        assert agent.n_calls == 2
        assert agent.steps_called == 1
        assert extra == {"exit_status": "LimitsExceeded", "submission": ""}


def test_runner_direct_resume_past_inherited_step_limit_runs_at_most_5_steps(tmp_path, monkeypatch):
    """ADR-0018 C4 (D3 ii, fast): non-ended resume past inherited step_limit (5 > 2) becomes 10, runs 5."""
    persist = tmp_path / "persist"
    monkeypatch.setenv("SPROUT_PERSISTENCE_DIR", str(persist))
    monkeypatch.setenv("SPROUT_RESUME_MODE", "1")
    monkeypatch.delenv("SPROUT_RESUME_MESSAGE_FILE", raising=False)

    _write_fake_state(
        persist,
        messages=[{"role": "tool", "tool_call_id": "c5", "content": "obs"}],
        api_calls=5,
    )
    traj_path = tmp_path / "traj-chain.json"
    agent = _FakeMiniAgent(traj_path, [_limit_checked_step] * 6, step_limit=2)
    mini_swe_agent_runner._install_hooks(agent, format_error=_FakeFormatError, interrupt_flow=_FakeInterrupt)
    extra = agent.run()
    assert agent.config.step_limit == 10
    assert agent.n_calls == 10
    assert agent.steps_called == 6
    assert extra == {"exit_status": "LimitsExceeded", "submission": ""}
    saved_traj = json.loads(traj_path.read_text(encoding="utf-8"))
    assert saved_traj["info"]["config"]["agent"]["step_limit"] == 10
    assert saved_traj["info"]["model_stats"]["api_calls"] == 10


# --- Live Podman + btrfs + real mini-swe-agent==2.4.6 slow tests (ADR-0014 C5–C9) ---

_OWNED_PIDS: set[int] = set()
LIVE_PROVIDER_KEY = "provider-key-mini-swe-agent-test"
LIVE_USER_WAKE_SAMPLE = (
    '  Line one.\r\n检查 tests/test_app.py — {"role": "assistant", "content": "café"}\r\n  '
)
BASELINE_REPLIES = [
    _bash_reply("echo line-1 >> log.txt", ids=("call-1",)),
    _bash_reply("echo line-2 >> log.txt", ids=("call-2",)),
    _bash_reply(
        "mkdir -p /app && printf 'ready\\n' > /app/answer.txt && echo line-3 >> log.txt",
        ids=("call-3",),
    ),
    _bash_reply("echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT", ids=("call-4",)),
]


@dataclass(frozen=True)
class MiniSweTrial:
    """One finished live trial of ``SproutMiniSweAgent`` on ``HARBOR_SHELL_TASK``."""

    directory: Path
    store: Path
    requests: list[dict[str, Any]]

    @property
    def checkpoints(self) -> list[dict[str, Any]]:
        records = read_journal(self.directory / "agent" / "trajectory.jsonl")
        return [record for record in records if record["type"] == "checkpoint.captured"]

    def snapshot(self, step: int) -> Path:
        [snapshot_id] = [c["snapshot_id"] for c in self.checkpoints if c["step"] == step]
        return self.store / "snapshots" / snapshot_id


def _tree_hashes(root: Path) -> dict[str, str]:
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _snapshot_digest(snapshot: Path) -> dict[str, str]:
    targets = (
        snapshot / "log.txt",
        snapshot / "app" / "answer.txt",
        snapshot / mini_swe_agent.PERSISTENCE_DIR.lstrip("/") / "state.json",
    )
    return {
        str(path.relative_to(snapshot)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in targets
        if path.exists() and not path.is_symlink()
    }


def _snapshot_ro(snapshot_path: Path) -> str:
    proc = subprocess.run(
        ["btrfs", "property", "get", str(snapshot_path), "ro"], capture_output=True, text=True, check=True
    )
    return proc.stdout.strip()


def _run_sprout_cli(
    args: list[str], *, cwd: Path, extra_env: dict[str, str] | None = None, timeout: float = 900
) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, **(extra_env or {})}
    proc = subprocess.Popen(
        [sys.executable, "-m", "sprout", *args],
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    _OWNED_PIDS.add(proc.pid)
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        raise
    return subprocess.CompletedProcess(proc.args, proc.returncode, stdout, stderr)


def _run_mini_harbor_trial(
    output: Path,
    *,
    store: Path,
    replies: list[Any],
    trial_name: str = "mini-baseline",
    options: tuple[str, ...] = (),
) -> MiniSweTrial:
    output.mkdir(parents=True, exist_ok=True)
    with chat_server(replies) as model:
        command = [
            str(Path(sys.executable).with_name("harbor")),
            "trial",
            "start",
            "--path",
            str(HARBOR_SHELL_TASK),
            "--env",
            "sprout.harbor:PodmanEnvironment",
            "--environment-kwarg",
            f"store={store}",
            "--agent",
            "sprout.harbor:SproutMiniSweAgent",
            "--model",
            "openai/scripted",
            "--trial-name",
            trial_name,
            *options,
        ]
        env = {**os.environ, "OPENAI_API_KEY": LIVE_PROVIDER_KEY, "OPENAI_BASE_URL": model.url + "/v1"}
        proc = subprocess.Popen(
            command, cwd=output, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
        )
        _OWNED_PIDS.add(proc.pid)
        try:
            stdout, stderr = proc.communicate(timeout=900)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise
    assert proc.returncode == 0, stdout + stderr
    return MiniSweTrial(output / "trials" / trial_name, store, model.requests)


@pytest.fixture(scope="module")
def live_store() -> Iterator[Path]:
    """Exclusive live Podman + btrfs store for this module, cleaned up on teardown."""
    store = live_harbor_store()
    _OWNED_PIDS.clear()
    _OWNED_PIDS.add(os.getpid())
    before = Leftovers.now(store, pids=_OWNED_PIDS)
    yield store
    asyncio.run(remove_leftovers(store, before, pids=_OWNED_PIDS))


@pytest.fixture(scope="module")
def mini_baseline(live_store: Path, tmp_path_factory: pytest.TempPathFactory) -> MiniSweTrial:
    """Four-step ``SproutMiniSweAgent`` trial on real Podman + btrfs reused by resume tests."""
    return _run_mini_harbor_trial(
        tmp_path_factory.mktemp("mini-baseline"), store=live_store, replies=BASELINE_REPLIES
    )


@pytest.mark.slow
def test_each_step_is_captured_with_saved_state_and_sprout_snapshots_lists_it(
    mini_baseline: MiniSweTrial, tmp_path: Path
):
    """ADR-0014 UC-1 (C5): mini-swe-agent==2.4.6 snapshots each step and ``sprout snapshots`` lists it."""
    assert harbor_reward(mini_baseline.directory) == 1.0
    assert (mini_baseline.directory / "result.json").is_file()
    assert (mini_baseline.directory / "agent" / "mini-swe-agent.trajectory.json").is_file()
    assert (mini_baseline.directory / "agent" / "trajectory.json").is_file()

    journal = read_journal(mini_baseline.directory / "agent" / "trajectory.jsonl")
    [started] = [r for r in journal if r["type"] == "run.started"]
    assert (started["slot"], started["slot_version"]) == ("mini-swe-agent", mini_swe_agent.DEFAULT_VERSION)

    steps = [(c["step"], c["captured"], c["reason"], c["final"]) for c in mini_baseline.checkpoints]
    assert steps == [
        (1, True, "captured", False),
        (2, True, "captured", False),
        (3, True, "captured", False),
        (4, True, "captured", True),
    ]
    expected_logs = {
        1: ["line-1"],
        2: ["line-1", "line-2"],
        3: ["line-1", "line-2", "line-3"],
        4: ["line-1", "line-2", "line-3"],
    }
    for step, lines in expected_logs.items():
        snap = mini_baseline.snapshot(step)
        assert _snapshot_ro(snap) == "ro=true"
        assert (snap / "log.txt").read_text(encoding="utf-8").splitlines() == lines
        state = json.loads(
            (snap / mini_swe_agent.PERSISTENCE_DIR.lstrip("/") / "state.json").read_text(encoding="utf-8")
        )
        assert state["trajectory"]["info"]["model_stats"]["api_calls"] == step

    saved = [
        p
        for p in (mini_baseline.snapshot(4) / mini_swe_agent.PERSISTENCE_DIR.lstrip("/")).rglob("*")
        if p.is_file()
    ]
    recorded = [p for p in mini_baseline.directory.rglob("*") if p.is_file()]
    assert [str(p) for p in saved + recorded if LIVE_PROVIDER_KEY.encode() in p.read_bytes()] == []

    listed = _run_sprout_cli(["snapshots", str(mini_baseline.directory)], cwd=tmp_path)
    assert listed.returncode == 0, listed.stderr
    assert "SPROUT step != Harbor trajectory.json step_id" in listed.stdout
    assert "4/4 resumable" in listed.stdout
    for ckpt in mini_baseline.checkpoints:
        assert ckpt["snapshot_id"] in listed.stdout


@pytest.mark.slow
def test_snapshots_false_completes_with_zero_snapshots_and_sprout_snapshots_reports_none(
    mini_baseline: MiniSweTrial, tmp_path: Path
):
    """ADR-0014 UC-2 (C6): fresh ``snapshots=false`` and resumed ``--no-snapshots`` create 0 snapshots."""
    snapshots_dir = mini_baseline.store / "snapshots"
    step2_before = _snapshot_digest(mini_baseline.snapshot(2))
    count_before = len(list(snapshots_dir.iterdir()))

    # (a) Fresh trial via harbor trial start --agent-kwarg snapshots=false
    fresh = _run_mini_harbor_trial(
        tmp_path / "fresh",
        store=mini_baseline.store,
        replies=BASELINE_REPLIES,
        trial_name="mini-nosnap-fresh",
        options=("--agent-kwarg", "snapshots=false"),
    )
    assert harbor_reward(fresh.directory) == 1.0
    assert len(list(snapshots_dir.iterdir())) == count_before
    fresh_list = _run_sprout_cli(["snapshots", str(fresh.directory)], cwd=tmp_path)
    assert fresh_list.returncode == 0, fresh_list.stderr
    assert "No resumable snapshots recorded" in fresh_list.stdout

    # (b) Resumed leaf via sprout resume --no-snapshots
    trials_dir = tmp_path / "leaf-trials"
    with chat_server(BASELINE_REPLIES[2:]) as model:
        resumed = _run_sprout_cli(
            [
                "resume",
                str(mini_baseline.directory),
                "--step",
                "2",
                "--no-snapshots",
                "--trials-dir",
                str(trials_dir),
                "--trial-name",
                "mini-nosnap-leaf",
            ],
            cwd=tmp_path,
            extra_env={"OPENAI_API_KEY": LIVE_PROVIDER_KEY, "OPENAI_BASE_URL": model.url + "/v1"},
        )
    assert resumed.returncode == 0, resumed.stdout + resumed.stderr
    leaf_dir = trials_dir / "mini-nosnap-leaf"
    assert harbor_reward(leaf_dir) == 1.0
    assert len(list(snapshots_dir.iterdir())) == count_before
    leaf_list = _run_sprout_cli(["snapshots", str(leaf_dir)], cwd=tmp_path)
    assert leaf_list.returncode == 0, leaf_list.stderr
    assert "No resumable snapshots recorded" in leaf_list.stdout
    assert _snapshot_ro(mini_baseline.snapshot(2)) == "ro=true"
    assert _snapshot_digest(mini_baseline.snapshot(2)) == step2_before


@pytest.mark.slow
def test_resume_from_step_2_sends_identical_request_3_and_does_not_rerun_earlier_steps(
    mini_baseline: MiniSweTrial, tmp_path: Path
):
    """ADR-0014 UC-3 (C7): ``sprout resume --step 2`` matches source request 3, verifies, and sweeps."""
    source_before = _tree_hashes(mini_baseline.directory)
    step2_before = _snapshot_digest(mini_baseline.snapshot(2))
    trials_dir = tmp_path / "resume-plain"

    with chat_server(BASELINE_REPLIES[2:]) as model:
        resumed = _run_sprout_cli(
            [
                "resume",
                str(mini_baseline.directory),
                "--step",
                "2",
                "--trials-dir",
                str(trials_dir),
                "--trial-name",
                "mini-plain",
            ],
            cwd=tmp_path,
            extra_env={"OPENAI_API_KEY": LIVE_PROVIDER_KEY, "OPENAI_BASE_URL": model.url + "/v1"},
        )
    assert resumed.returncode == 0, resumed.stdout + resumed.stderr
    resumed_dir = trials_dir / "mini-plain"
    assert harbor_reward(resumed_dir) == 1.0
    assert len(model.requests) == 2
    assert model.requests[0]["messages"] == mini_baseline.requests[2]["messages"]
    assert model.requests[1]["messages"] == mini_baseline.requests[3]["messages"]

    records = read_journal(resumed_dir / "agent" / "trajectory.jsonl")
    ckpts = [r for r in records if r["type"] == "checkpoint.captured"]
    assert [(c["step"], c["captured"], c["final"]) for c in ckpts] == [(3, True, False), (4, True, True)]
    step4_snap = mini_baseline.store / "snapshots" / ckpts[1]["snapshot_id"]
    assert (step4_snap / "log.txt").read_text(encoding="utf-8").splitlines() == [
        "line-1",
        "line-2",
        "line-3",
    ]
    assert _tree_hashes(mini_baseline.directory) == source_before
    assert _snapshot_ro(mini_baseline.snapshot(2)) == "ro=true"
    assert _snapshot_digest(mini_baseline.snapshot(2)) == step2_before

    swept = _run_sprout_cli(["sweep", str(resumed_dir), "--yes"], cwd=tmp_path)
    assert swept.returncode == 0, swept.stderr
    assert "deleted 2, failed 0" in swept.stdout
    for ckpt in ckpts:
        assert not (mini_baseline.store / "snapshots" / ckpt["snapshot_id"]).exists()


@pytest.mark.slow
def test_resume_with_user_message_delivers_exact_bytes_at_step_2_and_wakes_final_step(
    mini_baseline: MiniSweTrial, tmp_path: Path
):
    """ADR-0014 UC-4 (C8) & ADR-0017: JSON user message arrives verbatim at step 2 and wakes step 4."""
    msg_file = tmp_path / "user.json"
    msg_file.write_bytes(
        json.dumps({"role": "user", "content": LIVE_USER_WAKE_SAMPLE}, ensure_ascii=False).encode("utf-8")
    )
    step2_before = _snapshot_digest(mini_baseline.snapshot(2))
    step4_before = _snapshot_digest(mini_baseline.snapshot(4))

    # (a) Resume at step 2
    trials_dir = tmp_path / "user-resumes"
    with chat_server(BASELINE_REPLIES[2:]) as model_step2:
        run2 = _run_sprout_cli(
            [
                "resume",
                str(mini_baseline.directory),
                "--step",
                "2",
                "--message-file",
                str(msg_file),
                "--trials-dir",
                str(trials_dir),
                "--trial-name",
                "mini-user-step2",
            ],
            cwd=tmp_path,
            extra_env={"OPENAI_API_KEY": LIVE_PROVIDER_KEY, "OPENAI_BASE_URL": model_step2.url + "/v1"},
        )
    assert run2.returncode == 0, run2.stdout + run2.stderr
    dir2 = trials_dir / "mini-user-step2"
    assert harbor_reward(dir2) == 1.0
    *hist2, added2 = model_step2.requests[0]["messages"]
    assert hist2 == mini_baseline.requests[2]["messages"]
    assert hist2[-1]["role"] == "tool"
    assert added2 == {"role": "user", "content": LIVE_USER_WAKE_SAMPLE}
    assert _snapshot_ro(mini_baseline.snapshot(2)) == "ro=true"
    assert _snapshot_digest(mini_baseline.snapshot(2)) == step2_before

    # (b) Resume at ended final step 4 -> pops exit, keeps tool obs, wakes loop
    wake_replies = [
        _bash_reply("echo woken >> log.txt", ids=("call-5",)),
        _bash_reply("echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT", ids=("call-6",)),
    ]
    with chat_server(wake_replies) as model_step4:
        run4 = _run_sprout_cli(
            [
                "resume",
                str(mini_baseline.directory),
                "--step",
                "4",
                "--message-file",
                str(msg_file),
                "--trials-dir",
                str(trials_dir),
                "--trial-name",
                "mini-user-step4",
            ],
            cwd=tmp_path,
            extra_env={"OPENAI_API_KEY": LIVE_PROVIDER_KEY, "OPENAI_BASE_URL": model_step4.url + "/v1"},
        )
    assert run4.returncode == 0, run4.stdout + run4.stderr
    dir4 = trials_dir / "mini-user-step4"
    assert harbor_reward(dir4) == 1.0
    msgs4 = model_step4.requests[0]["messages"]
    assert [m["role"] for m in msgs4[-3:]] == ["assistant", "tool", "user"]
    assert msgs4[-1] == {"role": "user", "content": LIVE_USER_WAKE_SAMPLE}
    ckpts4 = [
        r for r in read_journal(dir4 / "agent" / "trajectory.jsonl") if r["type"] == "checkpoint.captured"
    ]
    assert [c["step"] for c in ckpts4] == [5, 6]
    step5_snap = mini_baseline.store / "snapshots" / ckpts4[0]["snapshot_id"]
    assert (step5_snap / "log.txt").read_text(encoding="utf-8").splitlines() == [
        "line-1",
        "line-2",
        "line-3",
        "woken",
    ]
    assert _snapshot_ro(mini_baseline.snapshot(4)) == "ro=true"
    assert _snapshot_digest(mini_baseline.snapshot(4)) == step4_before

    for d in (dir2, dir4):
        assert _run_sprout_cli(["sweep", str(d), "--yes"], cwd=tmp_path).returncode == 0


@pytest.mark.slow
def test_resume_with_inserted_assistant_bash_tool_call_runs_it_as_step_3(
    mini_baseline: MiniSweTrial, tmp_path: Path
):
    """ADR-0014 UC-5 (C9) & ADR-0017: inserted ``bash`` tool call runs locally as step 3, 0 upstream calls."""
    msg_file = tmp_path / "assistant_bash.json"
    msg_file.write_text(json.dumps(ASSISTANT_BASH_CALL), encoding="utf-8")
    step2_before = _snapshot_digest(mini_baseline.snapshot(2))
    trials_dir = tmp_path / "assistant-bash"

    with chat_server(BASELINE_REPLIES[2:]) as model:
        resumed = _run_sprout_cli(
            [
                "resume",
                str(mini_baseline.directory),
                "--step",
                "2",
                "--message-file",
                str(msg_file),
                "--trials-dir",
                str(trials_dir),
                "--trial-name",
                "mini-asst-bash",
            ],
            cwd=tmp_path,
            extra_env={"OPENAI_API_KEY": LIVE_PROVIDER_KEY, "OPENAI_BASE_URL": model.url + "/v1"},
        )
    assert resumed.returncode == 0, resumed.stdout + resumed.stderr
    resumed_dir = trials_dir / "mini-asst-bash"
    assert harbor_reward(resumed_dir) == 1.0
    assert len(model.requests) == 2

    records = read_journal(resumed_dir / "agent" / "trajectory.jsonl")
    gw = [r for r in records if r["type"] == "gateway.request"]
    assert [r["status"] for r in gw] == ["inserted", "ok", "ok"]
    assert gw[0]["usage"] == Usage().as_dict()

    ckpts = [r for r in records if r["type"] == "checkpoint.captured"]
    assert [(c["step"], c["captured"], c["final"]) for c in ckpts] == [
        (3, True, False),
        (4, True, False),
        (5, True, True),
    ]
    step3_snap = mini_baseline.store / "snapshots" / ckpts[0]["snapshot_id"]
    assert _snapshot_ro(step3_snap) == "ro=true"
    assert (step3_snap / "log.txt").read_text(encoding="utf-8").splitlines() == [
        "line-1",
        "line-2",
        "inserted",
    ]
    *history, inserted_msg, tool_obs = model.requests[0]["messages"]
    assert history == mini_baseline.requests[2]["messages"]
    assert inserted_msg["role"] == "assistant"
    assert inserted_msg["tool_calls"][0]["id"] == "call_inserted_1"
    assert inserted_msg["tool_calls"][0]["function"]["name"] == "bash"
    assert (tool_obs["role"], tool_obs["tool_call_id"]) == ("tool", "call_inserted_1")
    assert _snapshot_ro(mini_baseline.snapshot(2)) == "ro=true"
    assert _snapshot_digest(mini_baseline.snapshot(2)) == step2_before

    assert _run_sprout_cli(["sweep", str(resumed_dir), "--yes"], cwd=tmp_path).returncode == 0


@pytest.mark.slow
def test_resume_with_text_only_assistant_message_triggers_format_error_and_continues(
    mini_baseline: MiniSweTrial, tmp_path: Path
):
    """ADR-0014 UC-5 (C9, D5): text-only assistant reply triggers FormatError and continues upstream."""
    msg_file = tmp_path / "assistant_text.json"
    msg_file.write_text(json.dumps({"role": "assistant", "content": "Done."}), encoding="utf-8")
    step2_before = _snapshot_digest(mini_baseline.snapshot(2))
    trials_dir = tmp_path / "assistant-text"

    with chat_server(BASELINE_REPLIES[2:]) as model:
        resumed = _run_sprout_cli(
            [
                "resume",
                str(mini_baseline.directory),
                "--step",
                "2",
                "--message-file",
                str(msg_file),
                "--trials-dir",
                str(trials_dir),
                "--trial-name",
                "mini-asst-text",
            ],
            cwd=tmp_path,
            extra_env={"OPENAI_API_KEY": LIVE_PROVIDER_KEY, "OPENAI_BASE_URL": model.url + "/v1"},
        )
    assert resumed.returncode == 0, resumed.stdout + resumed.stderr
    resumed_dir = trials_dir / "mini-asst-text"
    assert harbor_reward(resumed_dir) == 1.0
    assert len(model.requests) == 2

    records = read_journal(resumed_dir / "agent" / "trajectory.jsonl")
    gw = [r for r in records if r["type"] == "gateway.request"]
    assert [r["status"] for r in gw] == ["inserted", "ok", "ok"]
    assert gw[0]["usage"] == Usage().as_dict()

    ckpts = [r for r in records if r["type"] == "checkpoint.captured"]
    step3_snap = mini_baseline.store / "snapshots" / ckpts[0]["snapshot_id"]
    step3_state = json.loads(
        (step3_snap / mini_swe_agent.PERSISTENCE_DIR.lstrip("/") / "state.json").read_text(encoding="utf-8")
    )
    assert step3_state["n_consecutive_format_errors"] == 1
    assert model.requests[0]["messages"][-1]["role"] == "user"
    assert _snapshot_ro(mini_baseline.snapshot(2)) == "ro=true"
    assert _snapshot_digest(mini_baseline.snapshot(2)) == step2_before

    assert _run_sprout_cli(["sweep", str(resumed_dir), "--yes"], cwd=tmp_path).returncode == 0


@pytest.mark.slow
def test_resume_from_final_step_with_assistant_message_fails(mini_baseline: MiniSweTrial, tmp_path: Path):
    """ADR-0014 UC-5 (C9, D7): assistant message at ended step 4 exits 1 with ValueError and no score."""
    msg_file = tmp_path / "assistant_bash.json"
    msg_file.write_text(json.dumps(ASSISTANT_BASH_CALL), encoding="utf-8")
    step4_before = _snapshot_digest(mini_baseline.snapshot(4))
    trials_dir = tmp_path / "assistant-final-fail"

    with chat_server([]) as model:
        resumed = _run_sprout_cli(
            [
                "resume",
                str(mini_baseline.directory),
                "--step",
                "4",
                "--message-file",
                str(msg_file),
                "--trials-dir",
                str(trials_dir),
                "--trial-name",
                "mini-asst-final-fail",
            ],
            cwd=tmp_path,
            extra_env={"OPENAI_API_KEY": LIVE_PROVIDER_KEY, "OPENAI_BASE_URL": model.url + "/v1"},
        )
    assert resumed.returncode == 1
    assert "rewards: none" in resumed.stdout
    assert "ValueError" in resumed.stderr
    assert "not inserted" in resumed.stderr
    assert model.requests == []

    failed_dir = trials_dir / "mini-asst-final-fail"
    result = json.loads((failed_dir / "result.json").read_text(encoding="utf-8"))
    assert result["exception_info"]["exception_type"] == "ValueError"
    assert "not inserted" in result["exception_info"]["exception_message"]
    assert result["verifier_result"] is None
    records = read_journal(failed_dir / "agent" / "trajectory.jsonl")
    assert [r for r in records if r["type"] in ("gateway.request", "checkpoint.captured")] == []
    assert records[-1]["type"] == "run.finished" and records[-1]["status"] == "failed"
    assert _snapshot_ro(mini_baseline.snapshot(4)) == "ro=true"
    assert _snapshot_digest(mini_baseline.snapshot(4)) == step4_before


@pytest.mark.slow
def test_version_override_replaces_preinstalled_prefix_matching_version(live_store: Path, tmp_path: Path):
    """ADR-0014 C4 regression (slow): preinstalled 2.4.6 is replaced when version='2.4' is requested."""
    task = shutil.copytree(HARBOR_SHELL_TASK, tmp_path / "task")
    with (task / "environment" / "Dockerfile").open("a", encoding="utf-8") as handle:
        handle.write(
            "\nRUN pip install --no-cache-dir uv && "
            "uv tool install mini-swe-agent==2.4.6 --with litellm --with orjson --with fastapi\n"
        )
    replies = [
        _bash_reply("true", ids=("v-1",)),
        _bash_reply("mkdir -p /app && printf 'ready\\n' > /app/answer.txt", ids=("v-2",)),
        _bash_reply("echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT", ids=("v-3",)),
    ]
    with chat_server(replies) as model:
        run = asyncio.run(
            sprout.run(
                task,
                agent="mini-swe-agent",
                model="openai/scripted",
                agent_env={"OPENAI_API_KEY": LIVE_PROVIDER_KEY, "OPENAI_BASE_URL": model.url + "/v1"},
                agent_kwargs={"version": "2.4"},
                snapshots=False,
                store=live_store,
                trials_dir=tmp_path / "trials",
                trial_name="version-prefix-override",
            )
        )
    assert run.ok and run.reward == 1.0
    traj = json.loads(
        (run.trial_dir / "agent" / "mini-swe-agent.trajectory.json").read_text(encoding="utf-8")
    )
    assert traj["info"]["mini_version"] == "2.4.0"


@pytest.mark.slow
def test_resume_with_user_message_after_used_up_step_limit_runs_at_most_5_more_steps(
    live_store: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """ADR-0018 C1 / UC-1 (slow): user resume after used-up step_limit=2 relaxes to 7 and runs <= 5 steps."""
    trials_dir = tmp_path / "trials"
    source_replies = [
        _bash_reply("echo step-1 >> log.txt", ids=("lim-1",)),
        _bash_reply("echo step-2 >> log.txt", ids=("lim-2",)),
    ]
    capped_replies = [
        _bash_reply("mkdir -p /app && printf 'ready\\n' > /app/answer.txt", ids=("cap-3",)),
        *[_bash_reply(f"echo extra-{n} >> log.txt", ids=(f"cap-{n}",)) for n in range(4, 10)],
    ]
    early_replies = [
        _bash_reply("mkdir -p /app && printf 'ready\\n' > /app/answer.txt", ids=("sub-3",)),
        _bash_reply("echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT", ids=("sub-4",)),
    ]
    msg_file = tmp_path / "user.json"
    msg_file.write_text(json.dumps({"role": "user", "content": LIVE_USER_WAKE_SAMPLE}), encoding="utf-8")

    with chat_server(source_replies) as src_model:
        monkeypatch.setenv("OPENAI_API_KEY", LIVE_PROVIDER_KEY)
        monkeypatch.setenv("OPENAI_BASE_URL", src_model.url + "/v1")
        src = asyncio.run(
            sprout.run(
                HARBOR_SHELL_TASK,
                agent="mini-swe-agent",
                model="openai/scripted",
                agent_kwargs={"config": {"agent": {"step_limit": 2}}},
                store=live_store,
                trials_dir=trials_dir,
                trial_name="step-limit-source",
            )
        )
    try:
        assert src.ok and len(src_model.requests) == 2
        src_traj = json.loads(
            (src.trial_dir / "agent" / "mini-swe-agent.trajectory.json").read_text(encoding="utf-8")
        )
        assert src_traj["info"]["exit_status"] == "LimitsExceeded"
        assert src_traj["info"]["model_stats"]["api_calls"] == 2
        src_checkpoints = [
            r
            for r in read_journal(src.trial_dir / "agent" / "trajectory.jsonl")
            if r["type"] == "checkpoint.captured"
        ]
        [step2_snap_id] = [c["snapshot_id"] for c in src_checkpoints if c["step"] == 2]
        step2_snap = live_store / "snapshots" / step2_snap_id
        assert _snapshot_ro(step2_snap) == "ro=true"
        step2_before = _snapshot_digest(step2_snap)

        # (1) Resume with 7 available replies -> capped at 5 requests (step_limit 7), verifier runs.
        with chat_server(capped_replies) as capped_model:
            capped_cli = _run_sprout_cli(
                [
                    "resume",
                    str(src.trial_dir),
                    "--step",
                    "2",
                    "--message-file",
                    str(msg_file),
                    "--store",
                    str(live_store),
                    "--trials-dir",
                    str(trials_dir),
                    "--trial-name",
                    "step-limit-capped",
                ],
                cwd=tmp_path,
                extra_env={"OPENAI_API_KEY": LIVE_PROVIDER_KEY, "OPENAI_BASE_URL": capped_model.url + "/v1"},
            )
        capped_dir = trials_dir / "step-limit-capped"
        try:
            assert capped_cli.returncode == 0, capped_cli.stdout + capped_cli.stderr
            assert len(capped_model.requests) == 5
            first_msgs = capped_model.requests[0]["messages"]
            assert [m for m in first_msgs if m.get("role") == "exit"] == []
            assert [
                m for m in first_msgs if m.get("role") == "user" and m.get("content") == LIVE_USER_WAKE_SAMPLE
            ] == [{"role": "user", "content": LIVE_USER_WAKE_SAMPLE}]
            assert first_msgs[-2]["role"] == "tool"
            assert first_msgs[-1] == {"role": "user", "content": LIVE_USER_WAKE_SAMPLE}

            capped_traj = json.loads(
                (capped_dir / "agent" / "mini-swe-agent.trajectory.json").read_text(encoding="utf-8")
            )
            assert capped_traj["info"]["config"]["agent"]["step_limit"] == 7
            assert capped_traj["info"]["model_stats"]["api_calls"] == 7
            assert capped_traj["info"]["exit_status"] == "LimitsExceeded"
            assert capped_traj["messages"][-1]["role"] == "exit"

            capped_result = json.loads((capped_dir / "result.json").read_text(encoding="utf-8"))
            assert capped_result["exception_info"] is None
            assert capped_result["verifier_result"] is not None
            assert capped_result["verifier_result"]["rewards"]["reward"] == 1.0
            capped_records = read_journal(capped_dir / "agent" / "trajectory.jsonl")
            assert len([r for r in capped_records if r["type"] == "gateway.request"]) == 5
            assert (
                capped_records[-1]["type"] == "run.finished" and capped_records[-1]["status"] == "completed"
            )
            assert _snapshot_ro(step2_snap) == "ro=true"
            assert _snapshot_digest(step2_snap) == step2_before

            # (2) Second resume from the same step-2 snapshot that submits early (2 requests <= 5).
            with chat_server(early_replies) as early_model:
                early_cli = _run_sprout_cli(
                    [
                        "resume",
                        str(src.trial_dir),
                        "--step",
                        "2",
                        "--message-file",
                        str(msg_file),
                        "--store",
                        str(live_store),
                        "--trials-dir",
                        str(trials_dir),
                        "--trial-name",
                        "step-limit-submitted",
                    ],
                    cwd=tmp_path,
                    extra_env={
                        "OPENAI_API_KEY": LIVE_PROVIDER_KEY,
                        "OPENAI_BASE_URL": early_model.url + "/v1",
                    },
                )
            early_dir = trials_dir / "step-limit-submitted"
            try:
                assert early_cli.returncode == 0, early_cli.stdout + early_cli.stderr
                assert len(early_model.requests) == 2
                early_first = early_model.requests[0]["messages"]
                assert early_first[-2]["role"] == "tool"
                assert early_first[-1] == {"role": "user", "content": LIVE_USER_WAKE_SAMPLE}
                assert [
                    m
                    for m in early_first
                    if m.get("role") == "user" and m.get("content") == LIVE_USER_WAKE_SAMPLE
                ] == [{"role": "user", "content": LIVE_USER_WAKE_SAMPLE}]

                early_traj = json.loads(
                    (early_dir / "agent" / "mini-swe-agent.trajectory.json").read_text(encoding="utf-8")
                )
                assert early_traj["info"]["config"]["agent"]["step_limit"] == 7
                assert early_traj["info"]["model_stats"]["api_calls"] == 4
                assert early_traj["info"]["exit_status"] == "Submitted"
                assert early_traj["messages"][-1]["role"] == "exit"

                early_result = json.loads((early_dir / "result.json").read_text(encoding="utf-8"))
                assert early_result["exception_info"] is None
                assert early_result["verifier_result"] is not None
                assert early_result["verifier_result"]["rewards"]["reward"] == 1.0
                early_records = read_journal(early_dir / "agent" / "trajectory.jsonl")
                assert len([r for r in early_records if r["type"] == "gateway.request"]) == 2
                assert (
                    early_records[-1]["type"] == "run.finished" and early_records[-1]["status"] == "completed"
                )
                assert _snapshot_ro(step2_snap) == "ro=true"
                assert _snapshot_digest(step2_snap) == step2_before
            finally:
                if early_dir.exists():
                    asyncio.run(sprout.sweep(early_dir, store=live_store))
        finally:
            if capped_dir.exists():
                asyncio.run(sprout.sweep(capped_dir, store=live_store))
    finally:
        asyncio.run(sprout.sweep(src.trial_dir, store=live_store))
