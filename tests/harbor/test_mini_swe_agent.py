"""``SproutMiniSweAgent`` on fakes, runner unit checks, and live Podman/btrfs ``slow`` tests (ADR-0014)."""

from __future__ import annotations

import json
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

from sprout._run.journal import read_journal  # noqa: E402
from sprout.api.trials import _resolve_agent  # noqa: E402
from sprout.harbor import PodmanEnvironment, SproutMiniSweAgent, mini_swe_agent, mini_swe_agent_runner  # noqa: E402
from sprout.harbor import agent as harbor_agent  # noqa: E402
from sprout.harbor.checkpoint import StepCheckpointPolicy  # noqa: E402
from tests.harbor.conftest import commands  # noqa: E402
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


def _bash_reply(*commands_list: str, content: str = "Running command.") -> dict[str, Any]:
    calls = [
        {
            "id": None,
            "type": "function",
            "function": {"name": "bash", "arguments": json.dumps({"command": cmd})},
        }
        for cmd in commands_list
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
    monkeypatch.setattr(harbor_agent, "_host_address", lambda: "127.0.0.1")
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
    """ADR-0014 C4 (D6): default installs ``mini-swe-agent==2.4.6``; ``version="2.5.0"`` installs 2.5.0."""
    for version_kwarg, expected in ((None, "2.4.6"), ("2.5.0", "2.5.0")):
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
    monkeypatch.setattr(harbor_agent, "_host_address", lambda: "127.0.0.1")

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
        seen_user_env.update(env._merge_env(None))

    monkeypatch.setattr(PodmanEnvironment, "upload_file", capture_upload)
    monkeypatch.setattr(MiniSweAgent, "run", fake_user_run)

    resumed_user = make_environment(session_id="u__env", **source)
    await resumed_user.start(force_build=False)
    try:
        mini = SproutMiniSweAgent(
            logs_dir=tmp_path / "u",
            model_name="openai/scripted",
            extra_env=CONNECTION,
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
    monkeypatch.setattr(harbor_agent, "_host_address", lambda: "127.0.0.1")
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

    monkeypatch.setattr(harbor_agent, "_host_address", lambda: "127.0.0.1")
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


# --- Fast unit tests of mini_swe_agent_runner.py (ADR-0014 C8 & prototype lessons) ---


class _FakeFormatError(Exception):
    def __init__(self, messages: list[dict[str, Any]]) -> None:
        self.messages = messages


class _FakeInterrupt(Exception):
    def __init__(self, messages: list[dict[str, Any]]) -> None:
        self.messages = messages


class _FakeMiniAgent:
    def __init__(self, output_path: Path, step_actions: list[Any], max_fmt_errors: int = 3) -> None:
        self.config = SimpleNamespace(output_path=output_path, max_consecutive_format_errors=max_fmt_errors)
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
            "info": {"model_stats": {"instance_cost": self.cost, "api_calls": self.n_calls}},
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
