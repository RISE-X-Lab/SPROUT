"""``SproutOpenHandsSDK`` on fakes, and its OpenHands runner on the real SDK with a scripted chat model.

The fakes show what the agent refuses, what the sandbox gets, and what the journal says. The runner's
tests are marked ``slow``: they install the SDK from PyPI. They run on this host without a sandbox, and
copy its directories where a trial takes a snapshot. ``test_live.py`` runs the agent in a real sandbox.
"""

from __future__ import annotations

import asyncio
import json
import os
import runpy
import shutil
import subprocess
import sys
import tempfile
import threading
import venv
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest

pytest.importorskip("harbor", reason="install the harbor extra: pip install -e '.[harbor]'")

from harbor.agents.installed import openhands_sdk  # noqa: E402
from harbor.agents.installed.openhands_sdk import OpenHandsSDK  # noqa: E402
from harbor.cli.utils import parse_kwargs  # noqa: E402
from harbor.environments.docker.docker import DockerEnvironment  # noqa: E402
from harbor.models.agent.context import AgentContext  # noqa: E402
from harbor.models.task.config import NetworkMode, NetworkPolicy  # noqa: E402
from harbor.models.trial.config import TrialConfig  # noqa: E402
from harbor.models.trial.result import TrialResult  # noqa: E402
from harbor.trial.trial import Trial  # noqa: E402

from sprout._run.events import Usage  # noqa: E402
from sprout._run.journal import JournalWriter, read_journal  # noqa: E402
from sprout.gateway.routing import DEFAULT_ROUTE, ModelRoute, RoutingTable  # noqa: E402
from sprout.gateway.server import GatewayServer  # noqa: E402
from sprout.harbor import PodmanEnvironment, SproutOpenHandsSDK, openhands  # noqa: E402
from sprout.harbor import agent as harbor_agent  # noqa: E402
from sprout.harbor import environment as harbor_env  # noqa: E402
from sprout.harbor.checkpoint import StepCheckpointPolicy  # noqa: E402
from tests.harbor.conftest import commands  # noqa: E402
from tests.harbor.model import OPENHANDS_VERSION, last_reply, terminal_reply  # noqa: E402
from tests.support.http import chat_server, silent_endpoint  # noqa: E402
from tests.support.paths import HARBOR_SHELL_TASK  # noqa: E402

pytestmark = pytest.mark.anyio

CONNECTION = {"LLM_API_KEY": "provider-key", "LLM_BASE_URL": "http://provider.example/v1"}


@pytest.fixture
def agent(tmp_path, monkeypatch) -> SproutOpenHandsSDK:
    monkeypatch.setattr(harbor_env, "_host_address", lambda: "127.0.0.1")
    return SproutOpenHandsSDK(
        logs_dir=tmp_path, model_name="openai/m", extra_env={**CONNECTION, "LANG": "C.UTF-8"}
    )


@pytest.fixture
async def environment(make_environment):
    """A started environment on the fakes."""
    started = make_environment()
    await started.start(force_build=False)
    yield started
    await started.stop(delete=True)


def test_the_commands_of_the_agent_get_its_variables_without_the_providers_connection(agent):
    assert agent.extra_env == {"LANG": "C.UTF-8"}


async def test_another_environment_is_refused(agent):
    with pytest.raises(ValueError, match="needs --env sprout.harbor:PodmanEnvironment"):
        await agent.run("Solve the task.", object(), AgentContext())


async def trial_result(
    directory: Path,
    task: Path,
    environment: dict[str, Any],
    *,
    agent_kwargs: dict[str, Any] | None = None,
    agent_env: dict[str, str] | None = None,
) -> TrialResult:
    """The result of Harbor's trial of the agent on ``task``, as ``harbor trial start`` runs it."""
    agent_config: dict[str, Any] = {
        "name": "sprout.harbor:SproutOpenHandsSDK",
        "model_name": "openai/m",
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


async def test_a_trial_in_harbors_docker_environment_is_refused_before_openhands_is_installed(
    tmp_path, monkeypatch
):
    """UC-11: the user names the agent, and leaves ``--env`` at Harbor's default."""
    calls: list[str] = []

    def recorded(name: str):
        async def call(self, *args, **kwargs):
            calls.append(f"{name} {args} {kwargs}")

        return call

    for name in ("start", "stop", "exec", "upload_file"):
        monkeypatch.setattr(DockerEnvironment, name, recorded(name))

    result = await trial_result(tmp_path, HARBOR_SHELL_TASK, {"type": "docker"})

    assert result.exception_info.exception_type == "ValueError"
    assert "needs --env sprout.harbor:PodmanEnvironment" in result.exception_info.exception_message
    assert result.verifier_result is None
    assert [call for call in calls if "openhands" in call or "installed-agent" in call] == []


@pytest.mark.parametrize("is_resume", [False, True], ids=["a-new-trial", "a-resume"])
async def test_a_task_with_steps_is_refused_before_openhands_is_installed(
    tmp_path, fake_podman, podman_store, is_resume
):
    """Harbor runs the agent one time for each of these steps, in one sandbox."""
    task = tmp_path / "task"
    (task / "environment").mkdir(parents=True)
    (task / "task.toml").write_text(
        '[environment]\ndocker_image = "python:3.11-slim"\n[[steps]]\nname = "a"\n[[steps]]\nname = "b"\n'
    )
    for step in ("a", "b"):
        (task / "steps" / step / "tests").mkdir(parents=True)
        (task / "steps" / step / "instruction.md").write_text(step)
        (task / "steps" / step / "tests" / "test.sh").write_text("true\n")
    options = {"store": str(podman_store)}
    if is_resume:
        snapshot = "sprout-0123456789ab-0001-step-1"
        (podman_store / "snapshots" / snapshot).mkdir(parents=True)
        (podman_store / "snapshots" / (snapshot + ".json")).write_text("{}")
        options |= {"snapshot": snapshot, "source_run_id": "run-1", "source_step": 1}

    result = await trial_result(
        tmp_path, task, {"import_path": "sprout.harbor:PodmanEnvironment", "kwargs": options}
    )

    [receipt] = (tmp_path / "trials" / "trial").glob("*.podman.json")
    sandbox_id = json.loads(receipt.read_text())["sandbox_id"]
    execs = [call for call in fake_podman.calls() if call[:1] == ["exec"] and sandbox_id in call]
    assert result.exception_info.exception_type == "ValueError"
    assert (
        "does not support a multi-step task ([[steps]] in task.toml)"
        in result.exception_info.exception_message
    )
    assert (result.verifier_result, result.step_results) == (None, None)
    assert "openhands" not in json.dumps(execs).replace(openhands.PERSISTENCE_DIR, "")
    assert not list((tmp_path / "trials").rglob("trajectory.jsonl")), "the agent phase never began"


async def test_a_task_without_a_network_is_refused(agent, make_environment):
    offline = make_environment(network_policy=NetworkPolicy(network_mode=NetworkMode.NO_NETWORK))

    with pytest.raises(ValueError, match="needs a network"):
        await agent.run("Solve the task.", offline, AgentContext())


async def test_a_run_without_a_base_url_is_refused(tmp_path, monkeypatch, environment):
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    agent = SproutOpenHandsSDK(logs_dir=tmp_path, model_name="openai/m")

    with pytest.raises(ValueError, match="set LLM_BASE_URL"):
        await agent.run("Solve the task.", environment, AgentContext())


async def test_the_sandbox_gets_a_token_of_the_gateway_in_the_place_of_the_providers_key(
    agent, environment, monkeypatch
):
    seen = {}

    async def run(self, instruction, environment, context):
        seen.update(environment._merge_env(None))

    monkeypatch.setattr(OpenHandsSDK, "run", run)

    await agent.run("Solve the task.", environment, AgentContext())

    assert seen["LLM_API_KEY"] not in ("", "provider-key")
    assert seen["LLM_BASE_URL"].startswith("http://host.containers.internal:")


async def test_a_run_that_fails_ends_its_journal_as_failed(agent, environment, monkeypatch, tmp_path):
    async def run(self, instruction, environment, context):
        raise TimeoutError("the agent phase is over")

    monkeypatch.setattr(OpenHandsSDK, "run", run)

    with pytest.raises(TimeoutError):
        await agent.run("Solve the task.", environment, AgentContext())

    records = read_journal(tmp_path / "trajectory.jsonl")
    assert [record["type"] for record in records] == ["sandbox.created", "run.started", "run.finished"]
    assert records[-1]["status"] == "failed"


@pytest.mark.parametrize("bad", ["no", "false", 0, 1, None], ids=repr)
def test_snapshots_option_rejects_non_bool(tmp_path, bad):
    """ADR-0012 UC-7: typos such as ``--agent-kwarg snapshots=no`` fail fast."""
    with pytest.raises(ValueError, match="snapshots must be a bool"):
        SproutOpenHandsSDK(logs_dir=tmp_path, model_name="openai/m", snapshots=bad)


async def test_snapshots_false_takes_no_btrfs_snapshots_and_writes_no_checkpoints(
    tmp_path, monkeypatch, environment, fake_btrfs
):
    """ADR-0012 UC-7: ``snapshots=False`` passes ``take_snapshot=None`` and emits no checkpoints."""
    monkeypatch.setattr(harbor_env, "_host_address", lambda: "127.0.0.1")
    seen_take_snapshot: list[Any] = []
    real_policy = StepCheckpointPolicy

    def capture_policy(*args, **kwargs):
        seen_take_snapshot.append(kwargs.get("take_snapshot"))
        return real_policy(*args, **kwargs)

    async def fake_agent_run(self, instruction, env, context):
        variables = env._merge_env(None)
        async with httpx.AsyncClient(
            base_url=variables["LLM_BASE_URL"].replace("host.containers.internal", "127.0.0.1"),
            headers={"Authorization": "Bearer " + variables["LLM_API_KEY"]},
        ) as client:
            for step in range(2):
                response = await client.post(
                    "/chat/completions",
                    json={"model": "m", "messages": [{"role": "user", "content": f"turn-{step}"}]},
                )
                assert response.status_code == 200

    monkeypatch.setattr(harbor_agent, "StepCheckpointPolicy", capture_policy)
    monkeypatch.setattr(OpenHandsSDK, "run", fake_agent_run)
    before_calls = len(fake_btrfs.calls())

    with chat_server([terminal_reply("echo hi"), last_reply()]) as upstream:
        agent = SproutOpenHandsSDK(
            logs_dir=tmp_path,
            model_name="openai/m",
            snapshots=False,
            extra_env={"LLM_API_KEY": "provider-key", "LLM_BASE_URL": upstream.url + "/v1"},
        )
        await agent.run("Solve the task.", environment, AgentContext())

    records = read_journal(tmp_path / "trajectory.jsonl")
    new_btrfs_calls = fake_btrfs.calls()[before_calls:]
    assert seen_take_snapshot == [None]
    assert [r for r in records if r["type"] == "checkpoint.captured"] == []
    assert [r["status"] for r in records if r["type"] == "gateway.request"] == ["ok", "ok"]
    assert records[-1]["type"] == "run.finished" and records[-1]["status"] == "completed"
    assert [c for c in new_btrfs_calls if c[:2] == ["subvolume", "snapshot"]] == []


async def test_an_agent_that_times_out_leaves_no_open_request_and_a_complete_journal(
    environment, monkeypatch, tmp_path, capsys
):
    """The provider never answers. The journal has the request, and nothing is written after its end."""
    monkeypatch.setattr(harbor_env, "_host_address", lambda: "127.0.0.1")
    answers: list[int] = []
    over = asyncio.Event()

    with silent_endpoint(1) as (url, opened):
        agent = SproutOpenHandsSDK(
            logs_dir=tmp_path,
            model_name="openai/m",
            extra_env={"LLM_API_KEY": "provider-key", "LLM_BASE_URL": url + "/v1"},
        )

        async def run(self, instruction, environment, context):
            variables = environment._merge_env(None)
            client = httpx.AsyncClient(
                base_url=variables["LLM_BASE_URL"].replace("host.containers.internal", "127.0.0.1"),
                headers={"Authorization": "Bearer " + variables["LLM_API_KEY"]},
            )

            async def ask() -> None:
                # A client in the sandbox sends a failed request again, on the same connection.
                for _ in range(2):
                    response = await client.post("/chat/completions", json={"messages": []}, timeout=10)
                    answers.append(response.status_code)
                    await over.wait()

            self.late_client = asyncio.create_task(ask())
            assert await asyncio.to_thread(opened.wait, 5)
            raise TimeoutError("the agent phase is over")

        monkeypatch.setattr(OpenHandsSDK, "run", run)
        with pytest.raises(TimeoutError):
            await agent.run("Solve the task.", environment, AgentContext())
        over.set()
        await agent.late_client

    records = read_journal(tmp_path / "trajectory.jsonl")
    assert [(r["type"], r.get("status")) for r in records[-2:]] == [
        ("gateway.request", "upstream_error"),
        ("run.finished", "failed"),
    ]
    assert (answers, capsys.readouterr().err) == ([502, 400], "")


# --- A resume ---


async def test_a_message_without_a_resume_is_refused(tmp_path, environment):
    agent = SproutOpenHandsSDK(logs_dir=tmp_path, resume_message_file=tmp_path / "message.json")

    for phase in (agent.setup(environment), agent.run("Solve the task.", environment, AgentContext())):
        with pytest.raises(ValueError, match="resume_message_file needs a resume"):
            await phase


@pytest.mark.parametrize("with_message", [False, True])
async def test_a_resume_tells_the_sandbox_and_names_its_source_first_in_the_journal(
    tmp_path, monkeypatch, make_environment, fake_podman, podman_store, with_message
):
    source = {"snapshot": "sprout-0123456789ab-0002-step-2", "source_run_id": "run-1", "source_step": 2}
    (podman_store / "snapshots" / source["snapshot"]).mkdir(parents=True)
    (podman_store / "snapshots" / (source["snapshot"] + ".json")).write_text("{}")
    message = tmp_path / "message.json"
    message.write_text(json.dumps({"role": "user", "content": "Go on."}), encoding="utf-8")
    seen = {}
    uploaded: list[tuple[Path, str, bytes]] = []
    real_upload = PodmanEnvironment.upload_file

    async def capture_upload(self, source_path, target_path):
        staged = Path(source_path)
        uploaded.append((staged, str(target_path), staged.read_bytes()))
        await real_upload(self, source_path, target_path)

    async def run(self, instruction, environment, context):
        seen.update(environment._merge_env(None))

    monkeypatch.setattr(PodmanEnvironment, "upload_file", capture_upload)
    monkeypatch.setattr(OpenHandsSDK, "run", run)
    monkeypatch.setattr(harbor_env, "_host_address", lambda: "127.0.0.1")
    agent = SproutOpenHandsSDK(
        logs_dir=tmp_path, extra_env=CONNECTION, resume_message_file=message if with_message else None
    )
    resumed = make_environment(**source)
    await resumed.start(force_build=False)

    await agent.run("Solve the task.", resumed, AgentContext())

    in_sandbox = "/installed-agent/resume_message.txt"
    copies = [call[1:] for call in fake_podman.calls() if call[0] == "cp"]
    origin = read_journal(tmp_path / "trajectory.jsonl")[0]
    assert seen["SPROUT_RESUME_MODE"] == "1"
    assert seen.get("SPROUT_RESUME_MESSAGE_FILE") == (in_sandbox if with_message else None)
    if with_message:
        assert len(copies) == 1
        assert copies[0][0] != str(message)
        assert copies[0][1] == f"{resumed.sandbox.sandbox_id}:{in_sandbox}"
        assert [(target, data) for _, target, data in uploaded] == [(in_sandbox, b"Go on.")]
        assert not uploaded[0][0].exists()
    else:
        assert copies == []
        assert uploaded == []
    assert any("chmod a+r" in line for line in commands(fake_podman, resumed)) is with_message
    assert origin["type"] == "fork.origin"
    assert {key: origin[key] for key in ("snapshot_id", "source_run_id", "source_step", "branch_step")} == {
        "snapshot_id": source["snapshot"],
        "source_run_id": "run-1",
        "source_step": 2,
        "branch_step": 2,
    }
    await resumed.stop(delete=True)


def _seed_snapshot(podman_store: Path, step: int = 2) -> dict[str, Any]:
    """Create a fake btrfs snapshot on disk and return the PodmanEnvironment resume kwargs for it."""
    snapshot = f"sprout-0123456789ab-000{step}-step-{step}"
    (podman_store / "snapshots" / snapshot).mkdir(parents=True)
    (podman_store / "snapshots" / (snapshot + ".json")).write_text("{}")
    return {"snapshot": snapshot, "source_run_id": "run-1", "source_step": step}


ASSISTANT_TOOL_CALL = {
    "role": "assistant",
    "content": "Check the log first.",
    "tool_calls": [
        {
            "id": "call_inserted_1",
            "type": "function",
            "function": {"name": "terminal", "arguments": '{"command": "echo inserted >> log.txt"}'},
        }
    ],
}


@pytest.mark.parametrize(
    ("raw", "is_resume", "match"),
    [
        (
            json.dumps({"role": "user", "content": "Go on."}).encode("utf-8"),
            False,
            "resume_message_file needs a resume",
        ),
        (None, True, "cannot read resume_message_file"),
        (b"\xff\xfe", True, "not valid UTF-8"),
        (b"{not json", True, "not valid JSON"),
        (b'{"role": "assistant", "content": "Done.", "confidence": NaN}', True, "not valid JSON"),
        (b'{"role": "assistant", "content": "Done.", "confidence": Infinity}', True, "not valid JSON"),
        (b'{"role": "assistant", "content": "Done.", "confidence": -Infinity}', True, "not valid JSON"),
        (b'[{"role": "user", "content": "a"}]', True, "one JSON object"),
        (b'"hi"', True, "one JSON object"),
        (b"Go on.", True, "not valid JSON"),
        (b'{"hint": true, "step": 2}', True, "role must be 'user' or 'assistant'"),
        (
            json.dumps({"role": "system", "content": "hi"}).encode("utf-8"),
            True,
            "role must be 'user' or 'assistant'",
        ),
        (
            json.dumps({"role": "tool", "content": "hi"}).encode("utf-8"),
            True,
            "role must be 'user' or 'assistant'",
        ),
        (
            json.dumps({"role": "Assistant", "content": "Done."}).encode("utf-8"),
            True,
            "role must be 'user' or 'assistant'",
        ),
        (json.dumps({"role": "user"}).encode("utf-8"), True, "string content"),
        (json.dumps({"role": "user", "content": None}).encode("utf-8"), True, "string content"),
        (
            json.dumps({"role": "user", "content": [{"type": "text", "text": "hi"}]}).encode("utf-8"),
            True,
            "string content",
        ),
        (json.dumps({"role": "user", "content": 42}).encode("utf-8"), True, "string content"),
        (b'{"role": "user", "content": "\\ud800"}', True, "not valid UTF-8"),
        (
            json.dumps({"role": "assistant", "content": "x", "tool_calls": "bad"}).encode("utf-8"),
            True,
            "tool_calls must be a list",
        ),
        (
            json.dumps({"role": "assistant", "content": "x", "tool_calls": ["bad"]}).encode("utf-8"),
            True,
            "must be an object",
        ),
        (
            json.dumps(
                {
                    "role": "assistant",
                    "content": "x",
                    "tool_calls": [{"type": "function", "function": {"name": "terminal"}}],
                }
            ).encode("utf-8"),
            True,
            "non-empty id",
        ),
        (
            json.dumps(
                {
                    "role": "assistant",
                    "content": "x",
                    "tool_calls": [{"id": "", "type": "function", "function": {"name": "terminal"}}],
                }
            ).encode("utf-8"),
            True,
            "non-empty id",
        ),
        (
            json.dumps(
                {
                    "role": "assistant",
                    "content": "x",
                    "tool_calls": [{"id": "c1", "type": "custom", "function": {"name": "terminal"}}],
                }
            ).encode("utf-8"),
            True,
            "type 'function'",
        ),
        (
            json.dumps(
                {
                    "role": "assistant",
                    "content": "x",
                    "tool_calls": [{"id": "c1", "type": "function", "function": {"arguments": "{}"}}],
                }
            ).encode("utf-8"),
            True,
            "function.name",
        ),
        (
            json.dumps(
                {
                    "role": "assistant",
                    "content": "x",
                    "tool_calls": [{"id": "c1", "type": "function", "function": {"name": ""}}],
                }
            ).encode("utf-8"),
            True,
            "function.name",
        ),
    ],
    ids=[
        "without-resume",
        "missing-file",
        "invalid-utf8",
        "invalid-json",
        "json-nan",
        "json-infinity",
        "json-neg-infinity",
        "json-array",
        "json-string",
        "plain-text",
        "missing-role",
        "role-system",
        "role-tool",
        "role-capital-assistant",
        "user-missing-content",
        "user-null-content",
        "user-list-content",
        "user-number-content",
        "user-lone-surrogate",
        "non-list-tool-calls",
        "tool-call-not-object",
        "tool-call-missing-id",
        "tool-call-empty-id",
        "tool-call-wrong-type",
        "tool-call-missing-function-name",
        "tool-call-empty-function-name",
    ],
)
async def test_an_invalid_message_file_is_refused_before_install(
    tmp_path, fake_podman, podman_store, raw, is_resume, match
):
    message_file = tmp_path / "message.json"
    if raw is not None:
        message_file.write_bytes(raw)
    options: dict[str, Any] = {"store": str(podman_store)}
    if is_resume:
        options |= _seed_snapshot(podman_store, step=2)

    result = await trial_result(
        tmp_path,
        HARBOR_SHELL_TASK,
        {"import_path": "sprout.harbor:PodmanEnvironment", "kwargs": options},
        agent_kwargs={"resume_message_file": str(message_file)},
    )

    [receipt] = (tmp_path / "trials" / "trial").glob("*.podman.json")
    sandbox_id = json.loads(receipt.read_text())["sandbox_id"]
    execs = [call for call in fake_podman.calls() if call[:1] == ["exec"] and sandbox_id in call]
    assert result.exception_info is not None
    assert result.exception_info.exception_type == "ValueError"
    assert "resume_message_file" in result.exception_info.exception_message
    assert match in result.exception_info.exception_message
    assert result.verifier_result is None
    assert "openhands" not in json.dumps(execs).replace(openhands.PERSISTENCE_DIR, "")
    assert not list((tmp_path / "trials").rglob("trajectory.jsonl"))


def test_load_resume_message_preserves_every_user_sample_and_assistant_shape(tmp_path):
    """UC-1 (C1, C2, D7): exact UTF-8 user bytes (extra keys ignored) and unchanged assistant dicts."""
    for index, sample in enumerate(MESSAGES):
        user_file = tmp_path / f"user-{index}.json"
        user_file.write_bytes(json.dumps({"role": "user", "content": sample}, ensure_ascii=False).encode())
        assert harbor_agent.load_resume_message(user_file) == sample.encode("utf-8")

    with_name = tmp_path / "user-with-name.json"
    extra = {"role": "user", "name": "researcher", "content": MESSAGES[4]}
    with_name.write_bytes(json.dumps(extra, ensure_ascii=False).encode("utf-8"))
    assert harbor_agent.load_resume_message(with_name) == MESSAGES[4].encode("utf-8")

    assistant_shapes: list[dict[str, Any]] = [
        ASSISTANT_TOOL_CALL,
        {"role": "assistant", "content": "Done."},
        {"role": "assistant", "content": None, "tool_calls": [], "extra": {"step": 3}},
    ]
    for index, shape in enumerate(assistant_shapes):
        assistant_file = tmp_path / f"assistant-{index}.json"
        assistant_file.write_text(json.dumps(shape), encoding="utf-8")
        assert harbor_agent.load_resume_message(assistant_file) == shape


async def test_the_assistant_message_file_stays_on_the_host_and_is_not_copied(
    tmp_path, monkeypatch, make_environment, fake_podman, podman_store
):
    source = _seed_snapshot(podman_store, step=2)
    reply_file = tmp_path / "assistant.json"
    reply_file.write_text(json.dumps(ASSISTANT_TOOL_CALL))
    seen: dict[str, str] = {}
    reply_body: dict[str, Any] = {}

    async def run(self, instruction, environment, context):
        variables = environment._merge_env(None)
        seen.update(variables)
        async with httpx.AsyncClient(
            base_url=variables["LLM_BASE_URL"].replace("host.containers.internal", "127.0.0.1"),
            headers={"Authorization": "Bearer " + variables["LLM_API_KEY"]},
        ) as client:
            response = await client.post("/chat/completions", json={"model": "m", "messages": []})
        assert response.status_code == 200
        reply_body.update(response.json())

    monkeypatch.setattr(OpenHandsSDK, "run", run)
    monkeypatch.setattr(harbor_env, "_host_address", lambda: "127.0.0.1")
    with chat_server([]) as upstream:
        agent = SproutOpenHandsSDK(
            logs_dir=tmp_path,
            extra_env={"LLM_API_KEY": "provider-key", "LLM_BASE_URL": upstream.url + "/v1"},
            resume_message_file=reply_file,
        )
        resumed = make_environment(**source)
        await resumed.start(force_build=False)
        try:
            await agent.run("Solve the task.", resumed, AgentContext())
            copies = [call for call in fake_podman.calls() if call[0] == "cp"]
            ran = commands(fake_podman, resumed)
        finally:
            await resumed.stop(delete=True)

    records = read_journal(tmp_path / "trajectory.jsonl")
    assert copies == []
    assert seen["SPROUT_RESUME_MODE"] == "1"
    assert "SPROUT_RESUME_MESSAGE_FILE" not in seen
    assert not any("chmod a+r" in line for line in ran)
    assert upstream.requests == []
    assert reply_body["choices"][0]["message"] == ASSISTANT_TOOL_CALL
    assert [r["status"] for r in records if r["type"] == "gateway.request"] == ["inserted"]


async def test_a_trial_with_a_text_only_assistant_message_finishes_and_runs_the_verifier(
    tmp_path, monkeypatch, fake_podman, podman_store
):
    source = _seed_snapshot(podman_store, step=2)
    reply_file = tmp_path / "assistant.json"
    text_only = {"role": "assistant", "content": "Done."}
    reply_file.write_text(json.dumps(text_only))
    real_exec = PodmanEnvironment.exec

    async def no_install(self, environment):
        pass

    async def fake_agent_run(self, instruction, environment, context):
        variables = environment._merge_env(None)
        async with httpx.AsyncClient(
            base_url=variables["LLM_BASE_URL"].replace("host.containers.internal", "127.0.0.1"),
            headers={"Authorization": "Bearer " + variables["LLM_API_KEY"]},
        ) as client:
            response = await client.post("/chat/completions", json={"model": "m", "messages": []})
        assert response.status_code == 200
        choice = response.json()["choices"][0]
        assert (choice["message"], choice["finish_reason"]) == (text_only, "stop")

    async def exec_with_verifier_reward(self, command, *args, **kwargs):
        if "/tests/test.sh" in command:
            self.trial_paths.reward_text_path.write_text("1\n")
        return await real_exec(self, command, *args, **kwargs)

    async def no_download_dir(self, source_dir, target_dir):
        pass

    monkeypatch.setattr(harbor_env, "_host_address", lambda: "127.0.0.1")
    monkeypatch.setattr(OpenHandsSDK, "install", no_install)
    monkeypatch.setattr(OpenHandsSDK, "run", fake_agent_run)
    monkeypatch.setattr(PodmanEnvironment, "exec", exec_with_verifier_reward)
    monkeypatch.setattr(PodmanEnvironment, "download_dir", no_download_dir)

    with chat_server([]) as upstream:
        result = await trial_result(
            tmp_path,
            HARBOR_SHELL_TASK,
            {
                "import_path": "sprout.harbor:PodmanEnvironment",
                "kwargs": {"store": str(podman_store), **source},
            },
            agent_kwargs={"resume_message_file": str(reply_file)},
            agent_env={"LLM_API_KEY": "provider-key", "LLM_BASE_URL": upstream.url + "/v1"},
        )

    records = read_journal(tmp_path / "trials" / "trial" / "agent" / "trajectory.jsonl")
    [gw] = [r for r in records if r["type"] == "gateway.request"]
    [ckpt] = [r for r in records if r["type"] == "checkpoint.captured"]
    assert result.exception_info is None
    assert result.verifier_result is not None
    assert result.verifier_result.rewards == {"reward": 1.0}
    assert upstream.requests == []
    assert (gw["status"], gw["usage"]) == ("inserted", Usage().as_dict())
    assert (ckpt["step"], ckpt["final"]) == (3, True)
    assert records[-1]["type"] == "run.finished" and records[-1]["status"] == "completed"


async def test_a_trial_from_the_final_step_with_an_assistant_message_fails_without_verifying(
    tmp_path, monkeypatch, fake_podman, podman_store
):
    source = _seed_snapshot(podman_store, step=4)
    reply_file = tmp_path / "assistant.json"
    reply_file.write_text(json.dumps(ASSISTANT_TOOL_CALL))

    async def no_install(self, environment):
        pass

    async def exit_without_request(self, instruction, environment, context):
        return None

    monkeypatch.setattr(harbor_env, "_host_address", lambda: "127.0.0.1")
    monkeypatch.setattr(OpenHandsSDK, "install", no_install)
    monkeypatch.setattr(OpenHandsSDK, "run", exit_without_request)

    with chat_server([]) as upstream:
        result = await trial_result(
            tmp_path,
            HARBOR_SHELL_TASK,
            {
                "import_path": "sprout.harbor:PodmanEnvironment",
                "kwargs": {"store": str(podman_store), **source},
            },
            agent_kwargs={"resume_message_file": str(reply_file)},
            agent_env={"LLM_API_KEY": "provider-key", "LLM_BASE_URL": upstream.url + "/v1"},
        )

    records = read_journal(tmp_path / "trials" / "trial" / "agent" / "trajectory.jsonl")
    assert result.exception_info is not None
    assert result.exception_info.exception_type == "ValueError"
    assert "not inserted" in result.exception_info.exception_message
    assert result.verifier_result is None
    assert upstream.requests == []
    assert [r for r in records if r["type"] in ("gateway.request", "checkpoint.captured")] == []
    assert records[-1]["type"] == "run.finished" and records[-1]["status"] == "failed"


@pytest.mark.parametrize("source_trial_arg", ["parent-trial", None], ids=["with-source-trial", "none"])
async def test_fork_origin_records_source_trial(
    tmp_path, monkeypatch, make_environment, podman_store, source_trial_arg
):
    """ADR-0015 C9: ``fork.origin`` records the resolved ``source_trial`` path (or ``None``)."""
    source = _seed_snapshot(podman_store, step=2)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(harbor_env, "_host_address", lambda: "127.0.0.1")

    async def no_op_run(self, instruction, environment, context):
        return None

    monkeypatch.setattr(OpenHandsSDK, "run", no_op_run)

    resumed = make_environment(**source, source_trial=source_trial_arg)
    await resumed.start(force_build=False)
    try:
        agent = SproutOpenHandsSDK(logs_dir=tmp_path / "logs", extra_env=CONNECTION)
        await agent.run("Solve the task.", resumed, AgentContext())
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


# --- The runner, on the real SDK ---

INSTRUCTION = "Write three lines to log.txt."
#: Three replies with a tool call and a last one, so four steps. Each call adds its own line to a file.
REPLIES = [*(terminal_reply(f"echo line-{n} >> log.txt") for n in (1, 2, 3)), last_reply()]
#: The messages that Harbor's command line would change: it strips a value, and parses it as JSON.
MESSAGES = [
    "Stop editing config; inspect tests/test_app.py and fix the failing assertion.",
    '{"hint": true, "step": 2}',
    "  Re-run pytest -q\nCheck exit code.",
    "One line.\r\nAnd one more.\r\n",
    "检查 tests/test_app.py 并修复断言 — café",
    '{"role": "assistant", "content": "x"}',
]
MESSAGE_IDS = ["sentence", "json", "spaces-and-newline", "crlf", "non-ascii", "assistant-like-text"]


@pytest.mark.parametrize("message", MESSAGES, ids=MESSAGE_IDS)
async def test_a_user_message_file_uploads_only_its_utf8_content_bytes(
    tmp_path, monkeypatch, make_environment, fake_podman, podman_store, message
):
    """C5: a user JSON file stages and uploads only UTF-8 content bytes and cleans up the temp file."""
    source = _seed_snapshot(podman_store, step=2)
    msg_file = tmp_path / "user.json"
    msg_file.write_bytes(json.dumps({"role": "user", "content": message}, ensure_ascii=False).encode("utf-8"))
    seen: dict[str, str] = {}
    uploaded: list[tuple[Path, str, bytes]] = []
    inserted_seen: list[dict[str, Any] | None] = []
    real_upload = PodmanEnvironment.upload_file
    real_policy = StepCheckpointPolicy

    async def capture_upload(self, source_path, target_path):
        staged = Path(source_path)
        uploaded.append((staged, str(target_path), staged.read_bytes()))
        await real_upload(self, source_path, target_path)

    def capture_policy(*args, **kwargs):
        inserted_seen.append(kwargs.get("inserted_message"))
        return real_policy(*args, **kwargs)

    async def run(self, instruction, environment, context):
        seen.update(environment._merge_env(None))

    monkeypatch.setattr(PodmanEnvironment, "upload_file", capture_upload)
    monkeypatch.setattr(harbor_agent, "StepCheckpointPolicy", capture_policy)
    monkeypatch.setattr(OpenHandsSDK, "run", run)
    monkeypatch.setattr(harbor_env, "_host_address", lambda: "127.0.0.1")

    agent = SproutOpenHandsSDK(logs_dir=tmp_path, extra_env=CONNECTION, resume_message_file=msg_file)
    resumed = make_environment(**source)
    await resumed.start(force_build=False)
    try:
        sandbox_id = resumed.sandbox.sandbox_id
        await agent.run("Solve the task.", resumed, AgentContext())
        copies = [call[1:] for call in fake_podman.calls() if call[0] == "cp"]
        ran = commands(fake_podman, resumed)
    finally:
        await resumed.stop(delete=True)

    in_sandbox = "/installed-agent/resume_message.txt"
    assert [(target, data) for _, target, data in uploaded] == [(in_sandbox, message.encode("utf-8"))]
    assert uploaded[0][0] != msg_file
    assert not uploaded[0][0].exists()
    assert len(copies) == 1 and copies[0][1] == f"{sandbox_id}:{in_sandbox}"
    assert any(f"chmod a+r {in_sandbox}" in line for line in ran)
    assert seen["SPROUT_RESUME_MODE"] == "1"
    assert seen["SPROUT_RESUME_MESSAGE_FILE"] == in_sandbox
    assert inserted_seen == [None]


@dataclass(frozen=True)
class Run:
    """One finished run of the runner. ``snapshots`` holds a copy of the disk for each step."""

    requests: list[dict[str, Any]]
    trajectory: dict[str, Any]
    snapshots: Path
    log: list[str]
    journal: list[dict[str, Any]]


class Runner:
    """The runner in the place of a sandbox: on one disk of this host, behind the gateway of a trial."""

    def __init__(self, root: Path, python: Path) -> None:
        self._root, self._python = root, python
        shutil.copy(
            Path(openhands_sdk.__file__).with_name("openhands_sdk_runner.py"), root / "harbor_runner.py"
        )
        shutil.copy(Path(openhands.__file__).with_name("openhands_runner.py"), root / "run_agent.py")

    def run(
        self,
        replies: list[Any],
        *,
        snapshot: Path | None = None,
        resume_message_file: Path | None = None,
    ) -> Run:
        """Run on an empty disk, or on ``snapshot`` at the path where it was taken, as a sandbox does."""
        output = Path(tempfile.mkdtemp(prefix="run-", dir=self._root))
        disk = self._root / "disk"
        shutil.rmtree(disk, ignore_errors=True)
        variables = {}
        if snapshot:
            shutil.copytree(snapshot, disk)
            variables["SPROUT_RESUME_MODE"] = "1"
        for name in ("workspace", "home"):
            (disk / name).mkdir(parents=True, exist_ok=True)
        loaded = harbor_agent.load_resume_message(resume_message_file) if resume_message_file else None
        if isinstance(loaded, bytes):
            (output / "message.txt").write_bytes(loaded)
            variables["SPROUT_RESUME_MESSAGE_FILE"] = str(output / "message.txt")

        def take_snapshot(name: str) -> str:
            shutil.copytree(disk, output / "snapshots" / name)
            return name

        with chat_server(replies) as model, JournalWriter(output / "trajectory.jsonl") as journal:
            table = RoutingTable({DEFAULT_ROUTE: ModelRoute(base_url=model.url, api_key="key")})
            policy = StepCheckpointPolicy(
                journal=journal,
                take_snapshot=take_snapshot,
                session_ckpt="conversation",
                first_step=int(snapshot.name.removeprefix("step-")) + 1 if snapshot else 1,
                inserted_message=loaded if isinstance(loaded, dict) else None,
            )
            with GatewayServer(table, journal=journal, request_policy=policy) as gateway:
                try:
                    environment = {
                        "PATH": os.environ["PATH"],
                        "HOME": str(disk / "home"),
                        "TMUX_TMPDIR": str(output),
                        "LLM_MODEL": "openai/scripted",
                        "LLM_API_KEY": table.mint("agent", run_id=journal.run_id).token,
                        "LLM_BASE_URL": gateway.base_url + "/v1",
                        "SPROUT_PERSISTENCE_DIR": str(disk / "conversation"),
                        **variables,
                    }
                    command = [
                        str(self._python), str(self._root / "run_agent.py"),
                        "--instruction", INSTRUCTION,
                        "--logs-dir", str(output),
                        "--trajectory-path", str(output / "trajectory.json"),
                    ]  # fmt: skip
                    done = subprocess.run(
                        command,
                        cwd=disk / "workspace",
                        env=environment,
                        capture_output=True,
                        text=True,
                        timeout=180,
                    )
                    assert done.returncode == 0, done.stdout + done.stderr
                    policy.capture_final()
                finally:
                    policy.close()
        return Run(
            requests=model.requests,
            trajectory=json.loads((output / "trajectory.json").read_text()),
            snapshots=output / "snapshots",
            log=(disk / "workspace" / "log.txt").read_text().splitlines(),
            journal=read_journal(output / "trajectory.jsonl"),
        )


@pytest.fixture(scope="module")
def runner(tmp_path_factory) -> Runner:
    """The runner on the Python of a new venv with the OpenHands SDK."""
    environment = tmp_path_factory.mktemp("openhands-venv")
    venv.create(environment, with_pip=True)
    python = environment / "bin" / "python"
    packages = [f"openhands-sdk=={OPENHANDS_VERSION}", f"openhands-tools=={OPENHANDS_VERSION}", "fastapi"]
    subprocess.run([python, "-m", "pip", "install", "-q", *packages], check=True, timeout=900)
    return Runner(tmp_path_factory.mktemp("host"), python)


@pytest.fixture(scope="module")
def first(runner) -> Run:
    """The run that each resume continues: ``REPLIES`` from an empty disk."""
    return runner.run(REPLIES)


def files_below(directory: Path) -> dict[str, bytes]:
    return {str(p.relative_to(directory)): p.read_bytes() for p in directory.rglob("*") if p.is_file()}


def called_tools(trajectory: dict[str, Any]) -> list[str]:
    return [call["tool_call_id"] for step in trajectory["steps"] for call in step.get("tool_calls", [])]


@pytest.mark.slow
def test_a_resume_from_step_2_sends_the_request_that_followed_it_and_runs_no_tool_again(runner, first):
    """The trajectory and the token counts go on from those of the first run."""
    resumed = runner.run(REPLIES[2:], snapshot=first.snapshots / "step-2")

    assert len(resumed.requests) == 2
    assert resumed.requests[0]["messages"] == first.requests[2]["messages"]
    assert resumed.log == ["line-1", "line-2", "line-3"]
    assert sorted(p.name for p in resumed.snapshots.iterdir()) == ["step-3", "step-4"]
    assert called_tools(resumed.trajectory)[:2] == called_tools(first.trajectory)[:2]
    assert len(called_tools(resumed.trajectory)) == 3
    assert resumed.trajectory["final_metrics"] == first.trajectory["final_metrics"]
    assert resumed.trajectory["final_metrics"]["total_prompt_tokens"] == 11 * len(REPLIES)


@pytest.mark.slow
def test_a_resume_from_the_final_step_asks_the_model_nothing_and_keeps_the_whole_history(runner, first):
    resumed = runner.run([], snapshot=first.snapshots / "step-4")

    assert (resumed.requests, resumed.log) == ([], ["line-1", "line-2", "line-3"])
    assert called_tools(resumed.trajectory) == called_tools(first.trajectory)
    assert resumed.trajectory["final_metrics"] == first.trajectory["final_metrics"]


@pytest.mark.slow
@pytest.mark.parametrize("message", MESSAGES, ids=MESSAGE_IDS)
@pytest.mark.parametrize("step", [2, 4], ids=["after-a-tool-result", "after-the-final-step"])
def test_a_message_arrives_once_and_unchanged_after_the_history_of_its_step(
    runner, first, tmp_path, step, message
):
    """After step 4 the conversation was finished, and the message wakes it."""
    snapshot = first.snapshots / f"step-{step}"
    before = files_below(snapshot)
    msg_file = tmp_path / "user.json"
    msg_file.write_bytes(json.dumps({"role": "user", "content": message}, ensure_ascii=False).encode("utf-8"))

    resumed = runner.run([last_reply()], snapshot=snapshot, resume_message_file=msg_file)

    [request] = resumed.requests
    *history, added = request["messages"]
    if step == 2:
        assert history == first.requests[2]["messages"]
        assert history[-1]["role"] == "tool"
    else:
        assert history[:-1] == first.requests[3]["messages"]
        assert history[-1]["role"] == "assistant"
    assert (added["role"], text_of(added)) == ("user", message)
    assert resumed.log == [f"line-{n}" for n in range(1, min(step, 3) + 1)]
    assert files_below(snapshot) == before


@pytest.mark.slow
def test_a_resume_with_an_inserted_assistant_tool_call_runs_it_as_the_next_step(runner, first, tmp_path):
    """UC-8 (C6): an inserted assistant tool call executes once as step 3 without calling the model."""
    snapshot = first.snapshots / "step-2"
    before = files_below(snapshot)
    msg_file = tmp_path / "assistant.json"
    msg_file.write_text(json.dumps(ASSISTANT_TOOL_CALL), encoding="utf-8")

    resumed = runner.run([last_reply()], snapshot=snapshot, resume_message_file=msg_file)

    [request] = resumed.requests
    *history, inserted_msg, tool_result = request["messages"]
    assert history == first.requests[2]["messages"]
    assert inserted_msg["role"] == "assistant"
    assert text_of(inserted_msg) == ASSISTANT_TOOL_CALL["content"]
    [call] = inserted_msg["tool_calls"]
    assert (call["id"], call["type"], call["function"]["name"]) == ("call_inserted_1", "function", "terminal")
    assert json.loads(call["function"]["arguments"]) == {"command": "echo inserted >> log.txt"}
    assert (tool_result["role"], tool_result["tool_call_id"]) == ("tool", "call_inserted_1")
    assert resumed.log == ["line-1", "line-2", "inserted"]
    assert called_tools(resumed.trajectory) == [*called_tools(first.trajectory)[:2], "call_inserted_1"]
    assert sorted(p.name for p in resumed.snapshots.iterdir()) == ["step-3", "step-4"]
    step3_log = (resumed.snapshots / "step-3" / "workspace" / "log.txt").read_text().splitlines()
    assert step3_log == ["line-1", "line-2", "inserted"]
    checkpoints = [r for r in resumed.journal if r["type"] == "checkpoint.captured"]
    assert [(c["step"], c["snapshot_id"], c["captured"], c["final"]) for c in checkpoints] == [
        (3, "step-3", True, False),
        (4, "step-4", True, True),
    ]
    gateway_records = [r for r in resumed.journal if r["type"] == "gateway.request"]
    assert len(gateway_records) == 2
    assert (gateway_records[0]["status"], gateway_records[0]["usage"]) == ("inserted", Usage().as_dict())
    assert gateway_records[1]["status"] == "ok"
    assert files_below(snapshot) == before


@contextmanager
def _drop_first_response(
    gateway_cls: type[GatewayServer], seen: list[list[dict[str, Any]]], *args: Any, **kwargs: Any
) -> Iterator[SimpleNamespace]:
    """Relay to a real ``GatewayServer`` and close the socket before delivering the first response."""
    with gateway_cls(*args, **kwargs) as gateway:
        lock = threading.Lock()

        class Relay(BaseHTTPRequestHandler):
            def log_message(self, *log_args: Any) -> None:
                pass

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length)
                upstream = httpx.post(
                    gateway.base_url + self.path,
                    content=body,
                    headers={
                        name: self.headers[name]
                        for name in ("Content-Type", "Authorization")
                        if name in self.headers
                    },
                    timeout=30,
                )
                messages = json.loads(body)["messages"]
                with lock:
                    seen.append(messages)
                    drop = len(seen) == 1
                if drop:
                    self.close_connection = True
                    return
                self.send_response(upstream.status_code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(upstream.content)))
                self.end_headers()
                self.wfile.write(upstream.content)

        host = str(urlsplit(gateway.base_url).hostname)
        with ThreadingHTTPServer((host, 0), Relay) as relay:
            relay.daemon_threads = True
            thread = threading.Thread(target=relay.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
            thread.start()
            try:
                yield SimpleNamespace(base_url=f"http://{host}:{relay.server_port}")
            finally:
                relay.shutdown()
                thread.join(timeout=5)


@pytest.mark.slow
def test_a_lost_local_response_still_inserts_the_assistant_tool_call_on_retry(
    runner, first, monkeypatch, tmp_path
):
    """UC-8 (C6): if the first local reply is lost in transit, the SDK retry still gets it locally."""
    snapshot = first.snapshots / "step-2"
    before = files_below(snapshot)
    msg_file = tmp_path / "assistant.json"
    msg_file.write_text(json.dumps(ASSISTANT_TOOL_CALL), encoding="utf-8")
    seen: list[list[dict[str, Any]]] = []
    real_gateway = GatewayServer
    monkeypatch.setattr(
        sys.modules[__name__],
        "GatewayServer",
        lambda *args, **kwargs: _drop_first_response(real_gateway, seen, *args, **kwargs),
    )

    resumed = runner.run([last_reply()], snapshot=snapshot, resume_message_file=msg_file)

    assert len(seen) >= 2
    assert seen[0] == seen[1] == first.requests[2]["messages"]
    [request] = resumed.requests
    *history, inserted_msg, tool_result = request["messages"]
    assert history == first.requests[2]["messages"]
    assert inserted_msg["role"] == "assistant"
    assert text_of(inserted_msg) == ASSISTANT_TOOL_CALL["content"]
    [call] = inserted_msg["tool_calls"]
    assert (call["id"], call["type"], call["function"]["name"]) == ("call_inserted_1", "function", "terminal")
    assert json.loads(call["function"]["arguments"]) == {"command": "echo inserted >> log.txt"}
    assert (tool_result["role"], tool_result["tool_call_id"]) == ("tool", "call_inserted_1")
    assert resumed.log == ["line-1", "line-2", "inserted"]
    assert called_tools(resumed.trajectory) == [*called_tools(first.trajectory)[:2], "call_inserted_1"]
    assert sorted(p.name for p in resumed.snapshots.iterdir()) == ["step-3", "step-4"]
    step3_log = (resumed.snapshots / "step-3" / "workspace" / "log.txt").read_text().splitlines()
    assert step3_log == ["line-1", "line-2", "inserted"]
    checkpoints = [r for r in resumed.journal if r["type"] == "checkpoint.captured"]
    assert [(c["step"], c["snapshot_id"], c["captured"], c["final"]) for c in checkpoints] == [
        (3, "step-3", True, False),
        (4, "step-4", True, True),
    ]
    gateway_records = [r for r in resumed.journal if r["type"] == "gateway.request"]
    assert [r["status"] for r in gateway_records] == ["inserted", "inserted", "ok"]
    assert all(r["usage"] == Usage().as_dict() for r in gateway_records[:2])
    assert files_below(snapshot) == before


@pytest.mark.slow
def test_a_resume_with_a_text_only_assistant_message_ends_at_step_3_without_a_model_call(
    runner, first, tmp_path
):
    """UC-8 (C7): a text-only assistant message ends the run at step 3 with zero upstream calls."""
    snapshot = first.snapshots / "step-2"
    before = files_below(snapshot)
    msg_file = tmp_path / "assistant.json"
    msg_file.write_text(json.dumps({"role": "assistant", "content": "Done."}), encoding="utf-8")

    resumed = runner.run([], snapshot=snapshot, resume_message_file=msg_file)

    assert resumed.requests == []
    assert resumed.log == ["line-1", "line-2"]
    assert called_tools(resumed.trajectory) == called_tools(first.trajectory)[:2]
    assert sorted(p.name for p in resumed.snapshots.iterdir()) == ["step-3"]
    [checkpoint] = [r for r in resumed.journal if r["type"] == "checkpoint.captured"]
    assert (checkpoint["step"], checkpoint["snapshot_id"], checkpoint["captured"], checkpoint["final"]) == (
        3,
        "step-3",
        True,
        True,
    )
    [gateway_record] = [r for r in resumed.journal if r["type"] == "gateway.request"]
    assert (gateway_record["status"], gateway_record["usage"]) == ("inserted", Usage().as_dict())
    assert files_below(snapshot) == before


@pytest.mark.slow
def test_a_resume_from_the_final_step_with_an_assistant_message_fails(runner, first, tmp_path):
    """UC-8 (C8): resuming a finished final step with an assistant message raises ValueError."""
    snapshot = first.snapshots / "step-4"
    before = files_below(snapshot)
    msg_file = tmp_path / "assistant.json"
    msg_file.write_text(json.dumps(ASSISTANT_TOOL_CALL), encoding="utf-8")

    with pytest.raises(ValueError, match="not inserted"):
        runner.run([], snapshot=snapshot, resume_message_file=msg_file)

    assert files_below(snapshot) == before


def text_of(message: dict[str, Any]) -> str:
    """The text of a chat message with one text part, or with a plain string."""
    content = message["content"]
    if isinstance(content, str):
        return content
    [part] = content
    return str(part["text"])


def test_harbors_command_line_would_change_a_message_but_not_the_path_of_its_file():
    """So the message is in a file. These are the samples of UC-3."""
    inline = [parse_kwargs([f"message={message}"])["message"] for message in MESSAGES]
    path = parse_kwargs(["resume_message_file=notes/message.json"])

    assert [sent == message for sent, message in zip(inline, MESSAGES, strict=True)] == [
        True,
        False,
        False,
        False,
        True,
        False,
    ]
    assert path == {"resume_message_file": "notes/message.json"}


@pytest.mark.parametrize("message", MESSAGES, ids=MESSAGE_IDS)
def test_the_runner_replaces_the_instruction_of_a_resume_by_the_exact_text_of_the_file(
    tmp_path, monkeypatch, message
):
    sent = run_with_a_stand_in(monkeypatch, tmp_path, SPROUT_RESUME_MODE="1", message=message)

    assert sent == [message]


def test_the_runner_sends_nothing_on_a_resume_without_a_message(tmp_path, monkeypatch):
    assert run_with_a_stand_in(monkeypatch, tmp_path, SPROUT_RESUME_MODE="1") == []


def test_the_runner_sends_the_instruction_of_a_new_trial(tmp_path, monkeypatch):
    assert run_with_a_stand_in(monkeypatch, tmp_path) == [INSTRUCTION]


def run_with_a_stand_in(
    monkeypatch, directory: Path, message: str | None = None, **variables: str
) -> list[str]:
    """What the runner sends to a conversation that only records it. The SDK is not installed here."""
    sent: list[str] = []
    stand_in = ModuleType("harbor_runner")
    stand_in.Conversation = lambda **options: SimpleNamespace(send_message=sent.append)
    stand_in.main = lambda: stand_in.Conversation(agent=None).send_message(INSTRUCTION)
    monkeypatch.setitem(sys.modules, "harbor_runner", stand_in)
    monkeypatch.setenv("SPROUT_PERSISTENCE_DIR", str(directory))
    if message is not None:
        (directory / "message.txt").write_bytes(message.encode())
        variables["SPROUT_RESUME_MESSAGE_FILE"] = str(directory / "message.txt")
    for name, value in variables.items():
        monkeypatch.setenv(name, value)
    runpy.run_path(str(Path(openhands.__file__).with_name("openhands_runner.py")), run_name="__main__")
    return sent
