"""``sprout.harbor`` on the real podman and btrfs store of this host, through Harbor's command line.

The OpenHands trial runs the real ``openhands-sdk`` in the sandbox against a scripted chat model on this
host. Its sandbox installs the SDK from PyPI. The trials of ``oracle`` and ``nop`` run no model. The tests
skip with a reason when the store or podman cannot be used. Run the file alone:

    pytest tests/harbor/test_live.py -m slow
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import subprocess
import sys
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("harbor", reason="install the harbor extra: pip install -e '.[harbor]'")

from harbor.models.task.config import EnvironmentConfig, NetworkMode, NetworkPolicy  # noqa: E402
from harbor.models.trial.paths import TrialPaths  # noqa: E402

from sprout._run.journal import read_journal  # noqa: E402
from sprout._run.sweep import journal_snapshots  # noqa: E402
from sprout.harbor import PodmanEnvironment  # noqa: E402
from sprout.harbor.environment import PERSISTENCE_DIR  # noqa: E402
from tests.harbor.model import OPENHANDS_VERSION, last_reply, terminal_reply  # noqa: E402
from tests.sprout_sandbox.harbor_trials import (  # noqa: E402
    harbor_reward,
    harbor_trial,
    live_harbor_store,
    receipt,
)
from tests.sprout_sandbox.live import LIVE_IMAGE, Leftovers, built_image, nothing, remove_leftovers  # noqa: E402
from tests.support.http import chat_server  # noqa: E402
from tests.support.paths import HARBOR_SHELL_TASK  # noqa: E402

pytestmark = [pytest.mark.slow, pytest.mark.anyio]

_OWNED_PIDS: set[int] = set()

PROVIDER_KEY = "provider-key-of-the-test"
#: Four replies, so four steps. The second reply makes two calls, and only the third solves the task.
REPLIES = [
    terminal_reply("mkdir -p /app && echo one > /app/one.txt"),
    terminal_reply("echo two > /app/two.txt", "echo three > /app/three.txt"),
    terminal_reply("printf 'ready\\n' > /app/answer.txt"),
    last_reply(),
]
#: What a trial that resumes from step 2 asks for: the third reply of ``REPLIES``, and the last one.
RESUMED_REPLIES = REPLIES[2:]
#: The files of ``/app`` in the snapshot of each step.
FILES_OF_STEP = {
    1: {"one.txt"},
    2: {"one.txt", "two.txt", "three.txt"},
    3: {"one.txt", "two.txt", "three.txt", "answer.txt"},
    4: {"one.txt", "two.txt", "three.txt", "answer.txt"},
}
#: An image whose User is not root and has a home directory of its own.
USER_DOCKERFILE = (
    "FROM %s\nRUN useradd --create-home --home-dir /srv/agent agent\nUSER agent\nWORKDIR /srv/agent\n"
    % LIVE_IMAGE
)
EGRESS = (
    "python3 -c \"import socket; socket.create_connection(('1.1.1.1', 443), timeout=5)\" 2>/dev/null "
    "&& echo online || echo offline"
)


@dataclass(frozen=True)
class OpenHandsTrial:
    """One finished trial of ``SproutOpenHandsSDK`` on the fixture task."""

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


def openhands_trial(
    output: Path, *, task: Path, store: Path, replies: list[Any] = REPLIES, options: tuple[str, ...] = ()
) -> OpenHandsTrial:
    """The trial that ``harbor trial start`` runs on ``task`` with a model that answers ``replies``.

    It runs in ``output`` without ``--trials-dir``, so Harbor's trial directory is the relative ``trials``."""
    output.mkdir(exist_ok=True)
    with chat_server(replies) as model:
        command = [
            str(Path(sys.executable).with_name("harbor")), "trial", "start",
            "--path", str(task),
            "--env", "sprout.harbor:PodmanEnvironment",
            "--environment-kwarg", "store=%s" % store,
            "--agent", "sprout.harbor:SproutOpenHandsSDK",
            "--agent-kwarg", "version=%s" % OPENHANDS_VERSION,
            "--model", "openai/scripted",
            "--trial-name", "openhands",
            *options,
        ]  # fmt: skip
        environment = {**os.environ, "LLM_API_KEY": PROVIDER_KEY, "LLM_BASE_URL": model.url + "/v1"}
        proc = subprocess.Popen(
            command, cwd=output, env=environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
        )
        _OWNED_PIDS.add(proc.pid)
        try:
            stdout, stderr = proc.communicate(timeout=900)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise
    assert proc.returncode == 0, stdout + stderr
    return OpenHandsTrial(output / "trials" / "openhands", store, model.requests)


@pytest.fixture(scope="module")
def live_store() -> Iterator[Path]:
    """The live store. What the tests of this module leave on it goes after the last one."""
    store = live_harbor_store()
    _OWNED_PIDS.clear()
    _OWNED_PIDS.add(os.getpid())
    before = Leftovers.now(store, pids=_OWNED_PIDS)
    yield store
    asyncio.run(remove_leftovers(store, before, pids=_OWNED_PIDS))


@pytest.fixture(scope="module")
def trial(live_store: Path, tmp_path_factory: pytest.TempPathFactory) -> OpenHandsTrial:
    return openhands_trial(tmp_path_factory.mktemp("openhands"), task=HARBOR_SHELL_TASK, store=live_store)


def separate_verifier_task(directory: Path) -> Path:
    """A copy of the fixture task whose verifier gets ``/app/answer.txt`` in a container of its own."""
    task = Path(shutil.copytree(HARBOR_SHELL_TASK, directory / "shell-task"))
    config = (task / "task.toml").read_text()
    config = config.replace("[verifier]", '[verifier]\nenvironment_mode = "separate"')
    (task / "task.toml").write_text('artifacts = ["/app/answer.txt"]\n' + config)
    dockerfile = "FROM python:3.11-slim\nCOPY test.sh /tests/\nRUN chmod +x /tests/test.sh\n"
    (task / "tests" / "Dockerfile").write_text(dockerfile)
    return task


@pytest.fixture(scope="module")
def resumed(trial: OpenHandsTrial, tmp_path_factory: pytest.TempPathFactory) -> dict[str, OpenHandsTrial]:
    """Two trials from the snapshot of step 2 of ``trial``, one for each way to run the verifier."""
    snapshot = trial.checkpoints[1]["snapshot_id"]
    run_id = read_journal(trial.directory / "agent" / "trajectory.jsonl")[0]["run_id"]
    options = [f"snapshot={snapshot}", f"source_run_id={run_id}", "source_step=2"]
    directory = tmp_path_factory.mktemp("resumed")
    tasks = {"shared": HARBOR_SHELL_TASK, "separate": separate_verifier_task(directory)}
    return {
        mode: openhands_trial(
            directory / mode,
            task=task,
            store=trial.store,
            replies=RESUMED_REPLIES,
            options=tuple(word for option in options for word in ("--environment-kwarg", option)),
        )
        for mode, task in tasks.items()
    }


@pytest.fixture
async def user_image(live_store: Path, tmp_path: Path) -> AsyncIterator[str]:
    tag = "localhost/sprout-test-harbor-user:latest"
    async with built_image(tag, USER_DOCKERFILE, context=tmp_path, store=live_store) as image:
        yield image


@asynccontextmanager
async def started(directory: Path, *, image: str, store: Path, **options: Any) -> AsyncIterator[Any]:
    """A running ``PodmanEnvironment`` on ``image``, destroyed after the block."""
    (directory / "environment").mkdir(parents=True)
    paths = TrialPaths(directory / "trial")
    paths.mkdir()
    environment = PodmanEnvironment(
        directory / "environment",
        "live",
        "live__env",
        paths,
        EnvironmentConfig(docker_image=image),
        store=store,
        **options,
    )
    try:
        await environment.start(force_build=False)
        yield environment
    finally:
        await environment.stop(delete=True)


async def output_of(environment: Any, command: str) -> str:
    result = await environment.exec(command)
    assert result.return_code == 0, result
    return result.stdout.strip()


def test_an_openhands_trial_ends_with_harbors_usual_outputs_and_the_verifiers_reward(trial):
    trajectory = json.loads((trial.directory / "agent" / "trajectory.json").read_text())

    assert harbor_reward(trial.directory) == 1.0
    assert (trajectory["agent"]["name"], trajectory["final_metrics"]["total_prompt_tokens"]) == (
        "openhands-sdk",
        11 * len(REPLIES),
    )


def test_each_model_reply_is_one_step_with_a_snapshot_of_its_own(trial):
    """The second reply makes two tool calls, and is still one step."""
    steps = [(c["step"], c["captured"], c["reason"], c["final"]) for c in trial.checkpoints]

    assert len(trial.requests) == len(REPLIES)
    assert steps == [
        (1, True, "captured", False),
        (2, True, "captured", False),
        (3, True, "captured", False),
        (4, True, "captured", True),
    ]
    assert len({c["snapshot_id"] for c in trial.checkpoints}) == 4


def test_each_snapshot_has_the_files_and_the_conversation_of_its_step(trial):
    """And none has the verifier's ``/tests``, which Harbor uploads after the last one."""
    files = {step: {p.name for p in (trial.snapshot(step) / "app").iterdir()} for step in FILES_OF_STEP}
    saved = [len(list(trial.snapshot(s).glob("%s/*/events/event-*" % PERSISTENCE_DIR[1:]))) for s in files]

    assert files == FILES_OF_STEP
    assert saved == sorted(set(saved)) and saved[0] > 0, "each step adds events to the conversation"
    assert not any((trial.snapshot(step) / "tests").exists() for step in files)


def test_the_providers_key_stays_out_of_the_sandbox_and_of_the_trial(trial):
    """The sandbox's conversation and every file of the trial: the gateway alone holds the key."""
    saved = [p for p in (trial.snapshot(4) / PERSISTENCE_DIR[1:]).rglob("*") if p.is_file()]
    recorded = [p for p in trial.directory.rglob("*") if p.is_file()]

    assert [str(p) for p in saved + recorded if PROVIDER_KEY.encode() in p.read_bytes()] == []


def test_the_journal_lists_the_snapshots_of_the_trial_in_the_store(trial):
    found = journal_snapshots(trial.directory)

    assert found.backend == "podman"
    assert found.ids == tuple(checkpoint["snapshot_id"] for checkpoint in trial.checkpoints)
    assert all((trial.store / "snapshots" / sid).is_dir() for sid in found.ids)


def test_an_openhands_trial_leaves_only_its_snapshots(trial):
    left = Leftovers.now(trial.store, pids=_OWNED_PIDS)
    kept = {c["snapshot_id"] for c in trial.checkpoints}

    assert receipt(trial.directory)["sandbox_id"] not in left.sandboxes | left.networks | left.runs
    assert kept <= left.snapshots


@pytest.mark.parametrize("mode", ["shared", "separate"])
def test_a_resumed_trial_goes_on_after_step_2_and_harbor_verifies_it_again(trial, resumed, mode):
    run = resumed[mode]
    steps = [(c["step"], c["captured"], c["final"]) for c in run.checkpoints]

    assert harbor_reward(run.directory) == 1.0
    assert len(run.requests) == len(RESUMED_REPLIES)
    assert run.requests[0]["messages"] == trial.requests[2]["messages"]
    assert steps == [(3, True, False), (4, True, True)]
    assert {path.name for path in (run.snapshot(4) / "app").iterdir()} == FILES_OF_STEP[4]


def test_only_the_agent_of_a_resumed_trial_starts_from_the_snapshot(trial, resumed):
    """The separate verifier starts from the image of the task, and its receipt says what it ignored."""
    snapshot = trial.checkpoints[1]["snapshot_id"]
    receipts = [json.loads(path.read_text()) for path in resumed["separate"].directory.glob("*.podman.json")]
    origin = read_journal(resumed["separate"].directory / "agent" / "trajectory.jsonl")[0]

    [agent] = [r for r in receipts if not r["is_separate_verifier"]]
    [verifier] = [r for r in receipts if r["is_separate_verifier"]]
    assert (agent["snapshot"], agent["source_step"], agent["ignored_snapshot"]) == (snapshot, 2, None)
    assert (verifier["snapshot"], verifier["source_step"], verifier["ignored_snapshot"]) == (
        None,
        None,
        snapshot,
    )
    assert verifier["image"] == "python:3.11-slim"
    assert (origin["type"], origin["snapshot_id"]) == ("fork.origin", snapshot)
    assert origin["source_run_id"] == agent["source_run_id"]


def test_two_resumes_leave_their_snapshot_read_only_and_as_it_was(trial, resumed):
    snapshot = trial.snapshot(2)
    read_only = subprocess.run(
        ["btrfs", "property", "get", str(snapshot), "ro"], capture_output=True, text=True, check=True
    )

    assert len(resumed) == 2
    assert read_only.stdout.strip() == "ro=true"
    assert {path.name for path in (snapshot / "app").iterdir()} == FILES_OF_STEP[2]


def test_trials_of_oracle_and_nop_score_1_and_0_and_leave_nothing(live_store, tmp_path):
    before = Leftovers.now(live_store)

    trials = [harbor_trial(tmp_path, a, task=HARBOR_SHELL_TASK, store=live_store) for a in ("oracle", "nop")]

    assert [harbor_reward(directory) for directory in trials] == [1.0, 0.0]
    assert Leftovers.now(live_store).appeared_since(before) == nothing()


async def test_commands_run_as_the_images_user_who_can_write_the_conversation(
    live_store, user_image, tmp_path
):
    async with started(tmp_path, image=user_image, store=live_store) as environment:
        identity = await output_of(environment, "id -un && pwd && echo $HOME")
        owner = await output_of(
            environment,
            f"mkdir {PERSISTENCE_DIR}/x && touch {PERSISTENCE_DIR}/x/y && stat -c %U {PERSISTENCE_DIR}/x/y",
        )
        root = await environment.exec("id -un", user="root")

    assert (identity, owner, root.stdout) == ("agent\n/srv/agent\n/srv/agent", "agent", "root\n")


async def test_the_network_policy_of_a_phase_applies_to_the_running_container(live_store, tmp_path):
    offline = NetworkPolicy(network_mode=NetworkMode.NO_NETWORK)
    async with started(tmp_path, image=LIVE_IMAGE, store=live_store, network_policy=offline) as environment:
        seen = [await output_of(environment, EGRESS)]
        for mode in (NetworkMode.PUBLIC, NetworkMode.NO_NETWORK):
            await environment.set_network_policy(NetworkPolicy(network_mode=mode))
            seen.append(await output_of(environment, EGRESS))

    assert seen == ["offline", "online", "offline"]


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


def _tree_hashes(root: Path) -> dict[str, str]:
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def test_sprout_snapshots_cli_lists_every_step_of_the_live_trial(trial, tmp_path):
    """ADR-0012 UC-2 (C8): ``sprout snapshots <trial_dir>`` lists every step and the Harbor step note."""
    text_run = _run_sprout_cli(["snapshots", str(trial.directory)], cwd=tmp_path)
    assert text_run.returncode == 0, text_run.stderr
    assert "SPROUT step != Harbor trajectory.json step_id" in text_run.stdout
    for ckpt in trial.checkpoints:
        assert ckpt["snapshot_id"] in text_run.stdout
    assert "4/4 resumable" in text_run.stdout

    json_run = _run_sprout_cli(["snapshots", str(trial.directory), "--json"], cwd=tmp_path)
    assert json_run.returncode == 0, json_run.stderr
    payload = json.loads(json_run.stdout)
    assert [item["step"] for item in payload["snapshots"]] == [1, 2, 3, 4]
    assert all(item["resumable"] for item in payload["snapshots"])


def test_sprout_resume_and_sweep_cli_round_trip_on_live_podman(trial, tmp_path):
    """ADR-0012 UC-3 (C9), C5, UC-5 (C11): ``sprout resume`` without manual IDs, then ``sprout sweep``."""
    before = _tree_hashes(trial.directory)
    trials_dir = tmp_path / "trials"
    with chat_server(RESUMED_REPLIES) as model:
        resumed = _run_sprout_cli(
            [
                "resume",
                str(trial.directory),
                "--step",
                "2",
                "--trials-dir",
                str(trials_dir),
                "--trial-name",
                "cli-plain",
            ],
            cwd=tmp_path,
            extra_env={"LLM_API_KEY": PROVIDER_KEY, "LLM_BASE_URL": model.url + "/v1"},
        )
    assert resumed.returncode == 0, resumed.stdout + resumed.stderr
    resumed_dir = trials_dir / "cli-plain"
    assert harbor_reward(resumed_dir) == 1.0
    assert len(model.requests) == len(RESUMED_REPLIES)
    assert model.requests[0]["messages"] == trial.requests[2]["messages"]
    assert _tree_hashes(trial.directory) == before

    ro = subprocess.run(
        ["btrfs", "property", "get", str(trial.snapshot(2)), "ro"], capture_output=True, text=True, check=True
    )
    assert ro.stdout.strip() == "ro=true"

    resumed_sids = [
        r["snapshot_id"]
        for r in read_journal(resumed_dir / "agent" / "trajectory.jsonl")
        if r["type"] == "checkpoint.captured"
    ]
    assert len(resumed_sids) == 2

    dry = _run_sprout_cli(["sweep", str(resumed_dir)], cwd=tmp_path)
    assert dry.returncode == 0, dry.stderr
    assert "would delete 2 snapshot(s)" in dry.stdout
    assert all((trial.store / "snapshots" / sid).is_dir() for sid in resumed_sids)

    deleted = _run_sprout_cli(["sweep", str(resumed_dir), "--yes"], cwd=tmp_path)
    assert deleted.returncode == 0, deleted.stderr
    assert "deleted 2, failed 0" in deleted.stdout
    assert all(not (trial.store / "snapshots" / sid).exists() for sid in resumed_sids)


def test_sprout_resume_cli_with_user_message_and_no_snapshots_creates_zero_snapshots(trial, tmp_path):
    """ADR-0012 UC-4 (C10) & UC-7 (C13): ``--message-file`` (role=user) + ``--no-snapshots`` live."""
    msg = tmp_path / "user.json"
    user_text = "Write /app/answer.txt with ready and finish."
    msg.write_text(json.dumps({"role": "user", "content": user_text}), encoding="utf-8")
    before_count = len(list((trial.store / "snapshots").iterdir()))
    trials_dir = tmp_path / "trials"

    with chat_server(RESUMED_REPLIES) as model:
        resumed = _run_sprout_cli(
            [
                "resume",
                str(trial.directory),
                "--step",
                "2",
                "--message-file",
                str(msg),
                "--no-snapshots",
                "--trials-dir",
                str(trials_dir),
                "--trial-name",
                "cli-user-nosnap",
            ],
            cwd=tmp_path,
            extra_env={"LLM_API_KEY": PROVIDER_KEY, "LLM_BASE_URL": model.url + "/v1"},
        )
    assert resumed.returncode == 0, resumed.stdout + resumed.stderr
    resumed_dir = trials_dir / "cli-user-nosnap"
    assert harbor_reward(resumed_dir) == 1.0
    assert len(list((trial.store / "snapshots").iterdir())) == before_count
    last_msg = model.requests[0]["messages"][-1]
    assert last_msg["role"] == "user" and user_text in json.dumps(last_msg["content"])

    listed = _run_sprout_cli(["snapshots", str(resumed_dir)], cwd=tmp_path)
    assert listed.returncode == 0, listed.stderr
    assert "No resumable snapshots recorded" in listed.stdout


def test_sprout_resume_cli_with_assistant_message_runs_tool_call_as_step_3(trial, tmp_path):
    """ADR-0012 UC-8 (C14) & ADR-0017: ``--message-file`` (role=assistant) inserts step 3 locally."""
    assistant_msg = {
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
    msg = tmp_path / "assistant.json"
    msg.write_text(json.dumps(assistant_msg), encoding="utf-8")
    trials_dir = tmp_path / "trials"

    with chat_server(RESUMED_REPLIES) as model:
        resumed = _run_sprout_cli(
            [
                "resume",
                str(trial.directory),
                "--step",
                "2",
                "--message-file",
                str(msg),
                "--trials-dir",
                str(trials_dir),
                "--trial-name",
                "cli-assistant",
            ],
            cwd=tmp_path,
            extra_env={"LLM_API_KEY": PROVIDER_KEY, "LLM_BASE_URL": model.url + "/v1"},
        )
    assert resumed.returncode == 0, resumed.stdout + resumed.stderr
    resumed_dir = trials_dir / "cli-assistant"
    assert harbor_reward(resumed_dir) == 1.0
    assert len(model.requests) == len(RESUMED_REPLIES)

    records = read_journal(resumed_dir / "agent" / "trajectory.jsonl")
    gateway_reqs = [r for r in records if r["type"] == "gateway.request"]
    assert gateway_reqs[0]["status"] == "inserted"
    assert gateway_reqs[0]["usage"]["input_tokens"] == 0
    assert gateway_reqs[0]["usage"]["output_tokens"] == 0
    assert all(value == 0 for value in gateway_reqs[0]["usage"].values())
    step3_id = [r["snapshot_id"] for r in records if r["type"] == "checkpoint.captured" and r["step"] == 3][0]
    assert "inserted" in (trial.store / "snapshots" / step3_id / "log.txt").read_text(encoding="utf-8")

    swept = _run_sprout_cli(["sweep", str(resumed_dir), "--yes"], cwd=tmp_path)
    assert swept.returncode == 0, swept.stderr
