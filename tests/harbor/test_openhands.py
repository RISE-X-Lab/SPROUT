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
import venv
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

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

from sprout.harbor import SproutOpenHandsSDK, openhands  # noqa: E402
from sprout.harbor.checkpoint import StepCheckpointPolicy  # noqa: E402
from sprout.worker.gateway.routing import DEFAULT_ROUTE, ModelRoute, RoutingTable  # noqa: E402
from sprout.worker.gateway.server import GatewayServer  # noqa: E402
from sprout.worker.run.journal import JournalWriter, read_journal  # noqa: E402
from tests.harbor.conftest import commands  # noqa: E402
from tests.harbor.model import OPENHANDS_VERSION, last_reply, terminal_reply  # noqa: E402
from tests.support.http import chat_server, silent_endpoint  # noqa: E402
from tests.support.paths import HARBOR_SHELL_TASK  # noqa: E402

pytestmark = pytest.mark.anyio

CONNECTION = {"LLM_API_KEY": "provider-key", "LLM_BASE_URL": "http://provider.example/v1"}


@pytest.fixture
def agent(tmp_path, monkeypatch) -> SproutOpenHandsSDK:
    monkeypatch.setattr(openhands, "_host_address", lambda: "127.0.0.1")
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


async def trial_result(directory: Path, task: Path, environment: dict[str, Any]) -> TrialResult:
    """The result of Harbor's trial of the agent on ``task``, as ``harbor trial start`` runs it."""
    config = {
        "task": {"path": str(task)},
        "trial_name": "trial",
        "trials_dir": str(directory / "trials"),
        "agent": {
            "name": "sprout.harbor:SproutOpenHandsSDK",
            "model_name": "openai/m",
            "env": CONNECTION,
        },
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
    tmp_path, fake_podman, podman_store, fake_runtime_bin, runtimes, is_resume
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
    options = {"store": str(podman_store), "runtime_bin": str(fake_runtime_bin)}
    if is_resume:
        snapshot = "sprout-0123456789ab-0001-step-1"
        (podman_store / "snapshots" / snapshot).mkdir(parents=True)
        (podman_store / "snapshots" / (snapshot + ".json")).write_text("{}")
        options |= {"snapshot": snapshot, "source_run_id": "run-1", "source_step": 1}

    result = await trial_result(
        tmp_path, task, {"import_path": "sprout.harbor:PodmanEnvironment", "kwargs": options}
    )

    [receipt] = (tmp_path / "trials" / "trial").glob("*.podman.json")
    bodies = runtimes.of(json.loads(receipt.read_text())["sandbox_id"]).bodies()
    assert result.exception_info.exception_type == "ValueError"
    assert (
        "does not support a multi-step task ([[steps]] in task.toml)"
        in result.exception_info.exception_message
    )
    assert (result.verifier_result, result.step_results) == (None, None)
    assert "openhands" not in json.dumps(bodies).replace(openhands.PERSISTENCE_DIR, "")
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


async def test_an_agent_that_times_out_leaves_no_open_request_and_a_complete_journal(
    environment, monkeypatch, tmp_path, capsys
):
    """The provider never answers. The journal has the request, and nothing is written after its end."""
    monkeypatch.setattr(openhands, "_host_address", lambda: "127.0.0.1")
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
    agent = SproutOpenHandsSDK(logs_dir=tmp_path, resume_message_file=tmp_path / "message.txt")

    for phase in (agent.setup(environment), agent.run("Solve the task.", environment, AgentContext())):
        with pytest.raises(ValueError, match="resume_message_file needs a resume"):
            await phase


@pytest.mark.parametrize("with_message", [False, True])
async def test_a_resume_tells_the_sandbox_and_names_its_source_first_in_the_journal(
    tmp_path, monkeypatch, make_environment, fake_podman, runtimes, podman_store, with_message
):
    source = {"snapshot": "sprout-0123456789ab-0002-step-2", "source_run_id": "run-1", "source_step": 2}
    (podman_store / "snapshots" / source["snapshot"]).mkdir(parents=True)
    (podman_store / "snapshots" / (source["snapshot"] + ".json")).write_text("{}")
    message = tmp_path / "message.txt"
    message.write_text("Go on.")
    seen = {}

    async def run(self, instruction, environment, context):
        seen.update(environment._merge_env(None))

    monkeypatch.setattr(OpenHandsSDK, "run", run)
    monkeypatch.setattr(openhands, "_host_address", lambda: "127.0.0.1")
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
    assert copies == [[str(message), f"{resumed.sandbox.sandbox_id}:{in_sandbox}"]] * with_message
    assert any("chmod a+r" in line for line in commands(runtimes, resumed)) is with_message
    assert origin["type"] == "fork.origin"
    assert {key: origin[key] for key in ("snapshot_id", "source_run_id", "source_step", "branch_step")} == {
        "snapshot_id": source["snapshot"],
        "source_run_id": "run-1",
        "source_step": 2,
        "branch_step": 2,
    }
    await resumed.stop(delete=True)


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
]


@dataclass(frozen=True)
class Run:
    """One finished run of the runner. ``snapshots`` holds a copy of the disk for each step."""

    requests: list[dict[str, Any]]
    trajectory: dict[str, Any]
    snapshots: Path
    log: list[str]


class Runner:
    """The runner in the place of a sandbox: on one disk of this host, behind the gateway of a trial."""

    def __init__(self, root: Path, python: Path) -> None:
        self._root, self._python = root, python
        shutil.copy(
            Path(openhands_sdk.__file__).with_name("openhands_sdk_runner.py"), root / "harbor_runner.py"
        )
        shutil.copy(Path(openhands.__file__).with_name("openhands_runner.py"), root / "run_agent.py")

    def run(self, replies: list[Any], *, snapshot: Path | None = None, message: str | None = None) -> Run:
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
        if message is not None:
            (output / "message.txt").write_bytes(message.encode())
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
            )
            with GatewayServer(table, journal=journal, request_policy=policy) as gateway:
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
        return Run(
            requests=model.requests,
            trajectory=json.loads((output / "trajectory.json").read_text()),
            snapshots=output / "snapshots",
            log=(disk / "workspace" / "log.txt").read_text().splitlines(),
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
@pytest.mark.parametrize("message", MESSAGES, ids=["sentence", "json", "spaces-and-newline", "crlf"])
@pytest.mark.parametrize("step", [2, 4], ids=["after-a-tool-result", "after-the-final-step"])
def test_a_message_arrives_once_and_unchanged_after_the_history_of_its_step(runner, first, step, message):
    """After step 4 the conversation was finished, and the message wakes it."""
    snapshot = first.snapshots / f"step-{step}"
    before = files_below(snapshot)

    resumed = runner.run([last_reply()], snapshot=snapshot, message=message)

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
    path = parse_kwargs(["resume_message_file=notes/message.txt"])

    assert [sent == message for sent, message in zip(inline, MESSAGES, strict=True)] == [
        True,
        False,
        False,
        False,
    ]
    assert path == {"resume_message_file": "notes/message.txt"}


@pytest.mark.parametrize("message", MESSAGES, ids=["sentence", "json", "spaces-and-newline", "crlf"])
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
