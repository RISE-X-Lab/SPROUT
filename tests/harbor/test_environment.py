"""``PodmanEnvironment`` on the fake podman and btrfs.

The fakes record each command. ``test_live.py`` runs the environment on the real tools.
"""

from __future__ import annotations

import json

import pytest

pytest.importorskip("harbor", reason="install the harbor extra: pip install -e '.[harbor]'")

from harbor.cli.utils import parse_kwargs  # noqa: E402

from sprout.harbor.environment import PERSISTENCE_DIR  # noqa: E402
from sprout_sandbox.podman_cli import PodmanError  # noqa: E402
from tests.harbor.conftest import (  # noqa: E402
    AGENT_MOUNTS,
    IMAGE,
    VERIFIER_MOUNTS,
    commands,
    exec_calls,
    log_mounts,
)

pytestmark = pytest.mark.anyio

SNAPSHOT = "sprout-0123456789ab-0002-step-2"
RESUME = {"snapshot": SNAPSHOT, "source_run_id": "run-1", "source_step": 2}


def container_starts(fake_podman) -> list[list[str]]:
    return [call for call in fake_podman.calls() if call[0] in ("run", "create", "start", "build", "pull")]


# --- Refusals before a container exists ---


@pytest.mark.parametrize(
    "case, reason",
    [
        pytest.param({"files": {"docker-compose.yaml": "services: {}"}}, "docker-compose.yaml", id="compose"),
        pytest.param(
            {"config": {"docker_image": IMAGE, "mcp_servers": [{"name": "db", "url": "http://db/mcp"}]}},
            "MCP servers",
            id="task-side-mcp",
        ),
        pytest.param(
            {"mounts": [*AGENT_MOUNTS, {"type": "bind", "source": "/path/to/data", "target": "/data"}]},
            "asks for /data",
            id="host-mount",
        ),
        pytest.param(
            {"files": {"Dockerfile": f"FROM {IMAGE}\nENV A=1\n"}, "config": {}},
            "needs an image build",
            id="dockerfile-that-needs-a-build",
        ),
        pytest.param({"config": {}}, "needs an image build", id="no-image-and-no-dockerfile"),
    ],
)
def test_a_task_that_the_sandbox_cannot_run_is_refused_before_a_container_exists(
    make_environment, fake_podman, case, reason
):
    with pytest.raises(ValueError, match=reason):
        make_environment(**case)

    assert container_starts(fake_podman) == []


async def test_a_forced_build_is_refused_before_a_container_exists(make_environment, fake_podman):
    environment = make_environment()

    with pytest.raises(ValueError, match="never builds an image"):
        await environment.start(force_build=True)

    assert container_starts(fake_podman) == []


def test_harbors_own_log_mounts_are_accepted(make_environment):
    environment = make_environment(mounts=log_mounts("agent", "user-agent", "verifier", "artifacts"))

    assert environment.is_separate_verifier is False


@pytest.mark.parametrize(
    "change",
    [
        {"source_run_id": None},
        {"source_step": None},
        {"snapshot": None},
        {"snapshot": ""},
        {"source_run_id": ""},
        {"source_step": 0},
        {"source_step": "2"},
        {"source_step": True},
    ],
    ids=str,
)
def test_a_resume_needs_its_snapshot_its_source_run_and_its_source_step(make_environment, change):
    with pytest.raises(ValueError, match="a resume needs"):
        make_environment(**{**RESUME, **change})


def test_a_resume_with_all_three_options_is_accepted(make_environment):
    assert make_environment(**RESUME).snapshot == SNAPSHOT


def test_harbors_command_line_gives_the_options_of_a_resume_their_types(make_environment):
    options = parse_kwargs([f"{name}={value}" for name, value in RESUME.items()])

    environment = make_environment(**options)

    assert (environment.snapshot, environment.source_run_id, environment.source_step) == (
        SNAPSHOT,
        "run-1",
        2,
    )


# --- The start from a snapshot ---


@pytest.fixture
def saved_snapshot(podman_store) -> dict[str, str]:
    """``SNAPSHOT`` in the store. The value is the text of each of its files, by path."""
    directory = podman_store / "snapshots" / SNAPSHOT
    (directory / "app").mkdir(parents=True)
    (directory / "app" / "work.txt").write_text("step 2\n")
    config = directory.with_name(SNAPSHOT + ".json")
    config.write_text(json.dumps({"config": {"WorkingDir": "/testbed", "User": "appuser"}}))
    return files_below(podman_store / "snapshots")


def files_below(directory) -> dict[str, str]:
    return {str(p.relative_to(directory)): p.read_text() for p in directory.rglob("*") if p.is_file()}


@pytest.mark.parametrize("source_step", [2, 4], ids=["an-earlier-step", "the-final-step"])
async def test_a_resumed_agent_starts_from_the_snapshot_and_gets_no_file_of_the_task(
    make_environment, fake_podman, podman_store, saved_snapshot, source_step
):
    """The task's overlay is in the snapshot already. A second replay would undo the agent's work."""
    dockerfile = f"FROM {IMAGE}\nCOPY seed.txt /app/\nRUN touch /app/built\n"
    environment = make_environment(
        files={"Dockerfile": dockerfile, "seed.txt": "seed\n"},
        config={},
        **{**RESUME, "source_step": source_step},
    )

    await environment.start(force_build=False)

    rootfs = podman_store / "sandboxes" / environment.sandbox.sandbox_id
    started = [call[0] for call in fake_podman.calls()]
    assert (rootfs / "app" / "work.txt").read_text() == "step 2\n"
    assert not {"pull", "build", "cp"} & set(started)
    assert len(commands(fake_podman, environment)) == 1, "only the log directories are made"
    assert environment.run_user == "appuser"
    assert files_below(podman_store / "snapshots") == saved_snapshot
    await environment.stop(delete=True)
    assert files_below(podman_store / "snapshots") == saved_snapshot


async def test_the_receipt_of_a_resumed_agent_names_its_source(make_environment, saved_snapshot, tmp_path):
    environment = make_environment(**RESUME)
    await environment.start(force_build=False)

    receipt = json.loads((tmp_path / "trial" / "trial__env.podman.json").read_text())

    assert {key: receipt[key] for key in (*RESUME, "image", "overlay", "ignored_snapshot")} == {
        **RESUME,
        "image": SNAPSHOT,
        "overlay": None,
        "ignored_snapshot": None,
    }
    await environment.stop(delete=True)


@pytest.mark.parametrize(
    "snapshot", ["sprout-0123456789ab-0009-step-9", SNAPSHOT + ".json", f"../snapshots/{SNAPSHOT}", IMAGE]
)
async def test_a_snapshot_that_the_store_does_not_hold_is_refused_before_a_container_exists(
    make_environment, fake_podman, saved_snapshot, snapshot
):
    """Podman would pull such a name as an image."""
    environment = make_environment(**{**RESUME, "snapshot": snapshot})

    with pytest.raises(ValueError, match="holds no snapshot"):
        await environment.start(force_build=False)

    assert container_starts(fake_podman) == []


# --- The separate verifier ---


@pytest.mark.parametrize(
    "session_id, mounts, separate",
    [
        pytest.param("a-long-task-name__1a2b3c4d", VERIFIER_MOUNTS, True, id="a-shortened-verifier-id"),
        pytest.param("task__verifier__trial", AGENT_MOUNTS, False, id="an-agent-named-like-a-verifier"),
        pytest.param("trial__env", [], True, id="no-mounts"),
    ],
)
def test_only_the_mounts_tell_a_separate_verifier(make_environment, session_id, mounts, separate):
    environment = make_environment(session_id=session_id, mounts=mounts)

    assert environment.is_separate_verifier is separate


async def test_a_separate_verifier_starts_from_the_replayed_dockerfile(
    make_environment, fake_podman, tmp_path
):
    """Harbor gives every environment of a trial the same options, so a verifier gets the agent's too."""
    dockerfile = f"FROM {IMAGE}\nCOPY test.sh /tests/\nRUN chmod +x /tests/test.sh\n"
    environment = make_environment(
        files={"Dockerfile": dockerfile, "test.sh": "true\n"}, config={}, mounts=VERIFIER_MOUNTS, **RESUME
    )

    await environment.start(force_build=False)

    sandbox_id = environment.sandbox.sandbox_id
    copied = [call[1:] for call in fake_podman.calls() if call[0] == "cp"]
    receipt = json.loads((tmp_path / "trial" / "trial__env.podman.json").read_text())
    assert environment.image == IMAGE
    assert {key: receipt[key] for key in (*RESUME, "is_separate_verifier", "ignored_snapshot")} == {
        **dict.fromkeys(RESUME),
        "is_separate_verifier": True,
        "ignored_snapshot": SNAPSHOT,
    }
    assert copied == [[str(tmp_path / "environment" / "test.sh"), f"{sandbox_id}:/tests/test.sh"]]
    last = exec_calls(fake_podman, sandbox_id)[-1]
    assert (last["user"], last["cwd"], last["shell"], last["command"]) == (
        "root",
        "/testbed",
        "/bin/bash",
        "chmod +x /tests/test.sh",
    )
    await environment.stop(delete=True)


# --- Commands ---


async def test_a_command_runs_as_the_images_user_who_can_write_the_saved_conversation(
    make_environment, fake_podman
):
    """The directories are made by root, and open to every user."""
    fake_podman.image_user("appuser")
    environment = make_environment()
    await environment.start(force_build=False)
    prepared = exec_calls(fake_podman, environment.sandbox.sandbox_id)

    await environment.exec("whoami")

    last = exec_calls(fake_podman, environment.sandbox.sandbox_id)[-1]
    assert environment.run_user == "appuser"
    assert len(prepared) == 1 and prepared[0]["user"] == "root"
    assert f"chmod 777 /logs/verifier /logs/agent /logs/artifacts {PERSISTENCE_DIR}" in prepared[0]["command"]
    assert last["user"] == "appuser"
    assert last["shell"] == "/bin/bash"
    assert last["command"].startswith('export HOME="$(getent passwd "$(id -u)" | cut -d: -f6)"\nwhoami')
    await environment.stop(delete=True)


@pytest.mark.parametrize("user", ["root", "other"])
async def test_a_user_that_harbor_names_wins_over_the_images_user(make_environment, fake_podman, user):
    fake_podman.image_user("appuser")
    environment = make_environment()
    await environment.start(force_build=False)

    with environment.with_default_user(user):
        await environment.exec("whoami")

    last = exec_calls(fake_podman, environment.sandbox.sandbox_id)[-1]
    assert (last["user"], "getent passwd" in last["command"]) == (user, user != "root")
    await environment.stop(delete=True)


async def test_a_plain_success_is_exit_0_with_the_commands_output(make_environment):
    environment = make_environment()
    await environment.start(force_build=False)

    result = await environment.exec("echo ok")

    assert (result.return_code, result.stdout, result.stderr) == (0, "ok", "")
    await environment.stop(delete=True)


async def test_a_failed_command_returns_its_exit_code_and_both_streams(make_environment, fake_podman):
    environment = make_environment()
    await environment.start(force_build=False)
    fake_podman.exec_result(exit_code=3, stdout="a", stderr="b")

    result = await environment.exec("false")

    assert (result.return_code, result.stdout, result.stderr) == (3, "a", "b")
    await environment.stop(delete=True)


async def test_a_timed_out_command_raises_timeout_error(make_environment, fake_podman):
    environment = make_environment()
    await environment.start(force_build=False)
    fake_podman.exec_sleep(5.0, pgid=42)

    with pytest.raises(TimeoutError):
        await environment.exec("sleep 9", timeout_sec=1)

    await environment.stop(delete=True)


async def test_exec_against_a_dead_container_raises_podman_error(make_environment, fake_podman):
    environment = make_environment()
    await environment.start(force_build=False)
    fake_podman.exec_result(exit_code=255, stderr="container is not running")
    fake_podman.container_state("exited 137")

    with pytest.raises(PodmanError):
        await environment.exec("echo hi")

    await environment.stop(delete=True)


# --- Files ---


async def test_a_relative_path_on_this_host_is_relative_to_the_callers_directory(
    make_environment, fake_podman, tmp_path, monkeypatch
):
    """Harbor's default trial directory is ``trials``. Podman runs in the directory of the store."""
    (tmp_path / "message.txt").write_text("Go on.")
    monkeypatch.chdir(tmp_path)
    environment = make_environment()
    await environment.start(force_build=False)
    sandbox_id = environment.sandbox.sandbox_id

    await environment.upload_file("message.txt", "/in/message.txt")
    await environment.download_file("/logs/agent/oracle.txt", "trials/agent/oracle.txt")

    copies = [call[1:] for call in fake_podman.calls() if call[0] == "cp"]
    assert copies == [
        [str(tmp_path / "message.txt"), f"{sandbox_id}:/in/message.txt"],
        [f"{sandbox_id}:/logs/agent/oracle.txt", str(tmp_path / "trials/agent/oracle.txt")],
    ]
    await environment.stop(delete=True)


# --- Lifecycle ---


async def test_the_receipt_names_the_sandbox_its_store_and_its_image(
    make_environment, podman_store, tmp_path
):
    environment = make_environment()
    await environment.start(force_build=False)

    receipt = json.loads((tmp_path / "trial" / "trial__env.podman.json").read_text())

    assert receipt == {
        "backend": "podman",
        "sandbox_id": environment.sandbox.sandbox_id,
        "store": str(podman_store),
        "image": IMAGE,
        "overlay": None,
        "snapshot": None,
        "source_run_id": None,
        "source_step": None,
        "source_trial": None,
        "is_separate_verifier": False,
        "ignored_snapshot": None,
    }
    await environment.stop(delete=True)


@pytest.mark.parametrize("delete, removed", [(True, 1), (False, 0)])
async def test_a_stop_removes_the_container_only_when_harbor_asks(
    make_environment, fake_podman, delete, removed
):
    environment = make_environment()
    await environment.start(force_build=False)
    sandbox_id = environment.sandbox.sandbox_id

    await environment.stop(delete=delete)
    await environment.stop(delete=delete)

    assert fake_podman.calls().count(["rm", "-f", sandbox_id]) == removed


async def test_a_failed_snapshot_is_none_and_the_sandbox_stays(make_environment, fake_btrfs):
    environment = make_environment()
    await environment.start(force_build=False)
    fake_btrfs.fail("snapshot")

    failed = await environment.take_snapshot("step-1")

    assert (failed, (await environment.exec("echo ok")).stdout) == (None, "ok")
    await environment.stop(delete=True)


async def test_source_trial_is_validated_and_written_to_receipt(
    make_environment, saved_snapshot, tmp_path, monkeypatch
):
    """ADR-0015 C9: ``source_trial`` needs a resume, resolves in receipt, and verifier ignores it."""
    with pytest.raises(ValueError, match="source_trial needs a resume"):
        make_environment(source_trial=tmp_path / "parent-trial")

    for bad in ("", "   ", 123):
        with pytest.raises(ValueError, match="source_trial must be a non-empty path"):
            make_environment(**RESUME, source_trial=bad)

    manual = make_environment(session_id="manual__env", **RESUME)
    await manual.start(force_build=False)
    manual_receipt = json.loads((tmp_path / "trial" / "manual__env.podman.json").read_text())
    assert (manual.source_trial, manual_receipt["source_trial"]) == (None, None)
    await manual.stop(delete=True)

    monkeypatch.chdir(tmp_path)
    expected = str((tmp_path / "parent-trial").resolve())
    for idx, value in enumerate(("parent-trial", tmp_path / "parent-trial")):
        resumed = make_environment(session_id=f"resumed_{idx}__env", **RESUME, source_trial=value)
        await resumed.start(force_build=False)
        receipt = json.loads((tmp_path / "trial" / f"resumed_{idx}__env.podman.json").read_text())
        assert (resumed.source_trial, receipt["source_trial"]) == (expected, expected)
        await resumed.stop(delete=True)

    verifier = make_environment(
        session_id="verifier__env",
        mounts=VERIFIER_MOUNTS,
        **RESUME,
        source_trial=tmp_path / "parent-trial",
    )
    await verifier.start(force_build=False)
    verifier_receipt = json.loads((tmp_path / "trial" / "verifier__env.podman.json").read_text())
    assert (
        verifier.is_separate_verifier,
        verifier.source_trial,
        verifier_receipt["source_trial"],
        verifier_receipt["ignored_snapshot"],
    ) == (True, None, None, SNAPSHOT)
    await verifier.stop(delete=True)
