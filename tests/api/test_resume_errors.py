"""ADR-0016 C5 & D5 + ADR-0017 C3/C6: pre-flight resume errors and post-start final-step error."""

from __future__ import annotations

import hashlib
import json
import shutil
import warnings
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("harbor", reason="install the harbor extra: pip install -e '.[harbor]'")

from harbor.agents.installed.openhands_sdk import OpenHandsSDK  # noqa: E402

import sprout  # noqa: E402
from sprout._run.journal import JournalWriter  # noqa: E402
from sprout.harbor import agent as harbor_agent  # noqa: E402
from sprout.harbor import openhands  # noqa: E402
from tests.support.http import chat_server  # noqa: E402
from tests.support.paths import HARBOR_SHELL_TASK  # noqa: E402

pytestmark = pytest.mark.anyio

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


def _tree_hashes(root: Path) -> dict[str, str]:
    if not root.exists():
        return {}
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _seed_source_trial(
    base_dir: Path,
    store: Path,
    *,
    checkpoints: list[dict[str, Any]] | None = None,
    swept: bool = False,
    create_snapshot_dirs: bool = True,
    write_config: bool = True,
    corrupt_config: bool = False,
    write_journal: bool = True,
) -> Path:
    """Create a realistic source trial directory on ``store`` for resume pre-flight checks."""
    trial_dir = base_dir / "source-trial"
    (trial_dir / "agent").mkdir(parents=True, exist_ok=True)
    if write_config:
        if corrupt_config:
            (trial_dir / "config.json").write_text("{broken json", encoding="utf-8")
        else:
            config = {
                "task": {"path": str(HARBOR_SHELL_TASK)},
                "trial_name": "source-trial",
                "trials_dir": str(base_dir),
                "agent": {
                    "import_path": "sprout.harbor:SproutOpenHandsSDK",
                    "model_name": "openai/m",
                    "env": {"LLM_API_KEY": "provider-key", "LLM_BASE_URL": "http://127.0.0.1:1/v1"},
                },
                "environment": {
                    "import_path": "sprout.harbor:PodmanEnvironment",
                    "delete": True,
                    "kwargs": {"store": str(store)},
                },
            }
            (trial_dir / "config.json").write_text(json.dumps(config, indent=2), encoding="utf-8")
    if write_journal:
        records = (
            [
                {
                    "step": 1,
                    "snapshot_id": "sprout-0123456789ab-0001-step-1",
                    "captured": True,
                    "reason": "captured",
                    "final": False,
                },
                {
                    "step": 2,
                    "snapshot_id": "sprout-0123456789ab-0002-step-2",
                    "captured": True,
                    "reason": "captured",
                    "final": False,
                },
                {
                    "step": 3,
                    "snapshot_id": "",
                    "captured": False,
                    "reason": "failed",
                    "final": False,
                },
                {
                    "step": 4,
                    "snapshot_id": "sprout-0123456789ab-0004-step-4",
                    "captured": True,
                    "reason": "captured",
                    "final": True,
                },
            ]
            if checkpoints is None
            else checkpoints
        )
        with JournalWriter(trial_dir / "agent" / "trajectory.jsonl", run_id="run-src") as journal:
            journal.emit(
                "sandbox.created",
                sandbox_id="sprout-0123456789ab",
                backend="podman",
                image="python:3.11-slim",
                store=str(store),
            )
            journal.emit("run.started", slot="openhands-sdk", model="openai/m")
            for ckpt in records:
                journal.emit("checkpoint.captured", disk_only=True, source="gateway", **ckpt)
                if create_snapshot_dirs and ckpt.get("captured") and ckpt.get("snapshot_id"):
                    snap = store / "snapshots" / ckpt["snapshot_id"]
                    snap.mkdir(parents=True, exist_ok=True)
                    (store / "snapshots" / (ckpt["snapshot_id"] + ".json")).write_text("{}", encoding="utf-8")
            journal.emit("run.finished", status="completed")
            if swept:
                journal.emit("snapshots.swept", backend="podman", deleted=len(records), failed=0)
    return trial_dir


@pytest.mark.parametrize(
    ("setup_kwargs", "resume_kwargs", "expected_error"),
    [
        pytest.param({}, {"step": 0}, sprout.InvalidResumeError, id="step-zero"),
        pytest.param({}, {"step": -1}, sprout.InvalidResumeError, id="step-negative"),
        pytest.param({}, {"step": True}, sprout.InvalidResumeError, id="step-bool"),
        pytest.param({}, {"step": 2, "snapshots": "no"}, sprout.InvalidResumeError, id="snapshots-non-bool"),
        pytest.param({}, {"step": 99}, sprout.SnapshotNotFoundError, id="non-existent-step-99"),
        pytest.param({}, {"step": 3}, sprout.SnapshotNotFoundError, id="uncaptured-empty-snapshot-id"),
        pytest.param({"swept": True}, {"step": 2}, sprout.SnapshotNotFoundError, id="swept-trial"),
        pytest.param(
            {"create_snapshot_dirs": False},
            {"step": 2},
            sprout.SnapshotNotFoundError,
            id="snapshot-missing-from-store",
        ),
        pytest.param(
            {"checkpoints": []},
            {"step": 1},
            sprout.SnapshotNotFoundError,
            id="source-trial-with-snapshots-off",
        ),
        pytest.param({"write_config": False}, {"step": 2}, sprout.TrialNotFoundError, id="missing-config"),
        pytest.param({"corrupt_config": True}, {"step": 2}, sprout.TrialNotFoundError, id="corrupt-config"),
        pytest.param({"write_journal": False}, {"step": 2}, sprout.TrialNotFoundError, id="missing-journal"),
    ],
)
async def test_invalid_step_or_trial_state_raises_before_podman_trial_dir_or_model(
    tmp_path, fake_podman, fake_btrfs_store, setup_kwargs, resume_kwargs, expected_error
):
    """C5: invalid steps, swept/missing/no-snapshot trials, and missing source files fail pre-flight."""
    source_dir = _seed_source_trial(tmp_path / "src", fake_btrfs_store, **setup_kwargs)
    before = _tree_hashes(source_dir)
    trials_dir = tmp_path / "out-trials"
    trials_dir.mkdir()

    with chat_server([]) as upstream:
        with pytest.raises(expected_error) as raised:
            await sprout.resume(source_dir, trials_dir=trials_dir, **resume_kwargs)

    assert isinstance(raised.value, sprout.SproutError)
    assert fake_podman.calls() == []
    assert list(trials_dir.iterdir()) == []
    assert upstream.requests == []
    assert _tree_hashes(source_dir) == before


async def test_missing_source_trial_directory_raises_before_podman_or_trial_dir(tmp_path, fake_podman):
    """C5: a missing source trial directory raises ``TrialNotFoundError`` pre-flight."""
    trials_dir = tmp_path / "out-trials"
    trials_dir.mkdir()

    with pytest.raises(sprout.TrialNotFoundError) as raised:
        await sprout.resume(tmp_path / "does-not-exist", step=2, trials_dir=trials_dir)

    assert isinstance(raised.value, sprout.SproutError)
    assert fake_podman.calls() == []
    assert list(trials_dir.iterdir()) == []


@pytest.mark.parametrize(
    ("raw", "match"),
    [
        (None, "cannot read resume_message_file"),
        (b"\xff\xfe", "not valid UTF-8"),
        (b"{not json", "not valid JSON"),
        (b'{"role": "assistant", "content": "Done.", "confidence": NaN}', "not valid JSON"),
        (b'{"role": "assistant", "content": "Done.", "confidence": Infinity}', "not valid JSON"),
        (b'{"role": "assistant", "content": "Done.", "confidence": -Infinity}', "not valid JSON"),
        (b'[{"role": "user", "content": "a"}]', "one JSON object"),
        (b'"hi"', "one JSON object"),
        (b"Go on.", "not valid JSON"),
        (b'{"hint": true, "step": 2}', "role must be 'user' or 'assistant'"),
        (
            json.dumps({"role": "system", "content": "hi"}).encode("utf-8"),
            "role must be 'user' or 'assistant'",
        ),
        (json.dumps({"role": "tool", "content": "hi"}).encode("utf-8"), "role must be 'user' or 'assistant'"),
        (
            json.dumps({"role": "Assistant", "content": "Done."}).encode("utf-8"),
            "role must be 'user' or 'assistant'",
        ),
        (json.dumps({"role": "user"}).encode("utf-8"), "string content"),
        (json.dumps({"role": "user", "content": None}).encode("utf-8"), "string content"),
        (
            json.dumps({"role": "user", "content": [{"type": "text", "text": "hi"}]}).encode("utf-8"),
            "string content",
        ),
        (json.dumps({"role": "user", "content": 42}).encode("utf-8"), "string content"),
        (b'{"role": "user", "content": "\\ud800"}', "not valid UTF-8"),
        (
            json.dumps({"role": "assistant", "content": "x", "tool_calls": "bad"}).encode("utf-8"),
            "tool_calls must be a list",
        ),
        (
            json.dumps({"role": "assistant", "content": "x", "tool_calls": ["bad"]}).encode("utf-8"),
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
            "function.name",
        ),
    ],
    ids=[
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
async def test_invalid_message_file_raises_invalid_resume_error_before_start(
    tmp_path, fake_podman, fake_btrfs_store, raw, match
):
    """C5 + ADR-0017 C3/C6: every invalid message file fails with ``InvalidResumeError`` pre-flight."""
    source_dir = _seed_source_trial(tmp_path / "src", fake_btrfs_store)
    before = _tree_hashes(source_dir)
    trials_dir = tmp_path / "out-trials"
    trials_dir.mkdir()
    message_file = tmp_path / "message.json"
    if raw is not None:
        message_file.write_bytes(raw)

    with chat_server([]) as upstream:
        with pytest.raises(sprout.InvalidResumeError, match=match) as raised:
            await sprout.resume(source_dir, step=2, message_file=message_file, trials_dir=trials_dir)

    assert isinstance(raised.value, sprout.SproutError)
    assert fake_podman.calls() == []
    assert list(trials_dir.iterdir()) == []
    assert upstream.requests == []
    assert _tree_hashes(source_dir) == before


async def test_final_step_resume_with_assistant_message_returns_failed_trial_run(
    tmp_path, monkeypatch, fake_podman, fake_btrfs_store
):
    """D5 (ADR-0013 C8): assistant message at ended final step fails after start as ``TrialRun(ok=False)``."""
    source_dir = _seed_source_trial(tmp_path / "src", fake_btrfs_store)
    before = _tree_hashes(source_dir)
    trials_dir = tmp_path / "out-trials"
    trials_dir.mkdir()
    message_file = tmp_path / "assistant.json"
    message_file.write_text(json.dumps(ASSISTANT_TOOL_CALL), encoding="utf-8")

    async def no_install(self, environment):
        pass

    async def exit_without_request(self, instruction, environment, context):
        return None

    monkeypatch.setattr(harbor_agent, "_host_address", lambda: "127.0.0.1")
    monkeypatch.setattr(OpenHandsSDK, "install", no_install)
    monkeypatch.setattr(OpenHandsSDK, "run", exit_without_request)

    with chat_server([]) as upstream:
        result = await sprout.resume(
            source_dir,
            step=4,
            message_file=message_file,
            trials_dir=trials_dir,
            store=fake_btrfs_store,
            agent_env={"LLM_API_KEY": "provider-key", "LLM_BASE_URL": upstream.url + "/v1"},
        )

    assert isinstance(result, sprout.TrialRun)
    assert result.ok is False
    assert result.exception_type == "ValueError"
    assert "not inserted" in (result.exception_message or "")
    assert result.rewards is None and result.reward is None
    assert result.trial_dir.is_dir()
    assert upstream.requests == []
    assert _tree_hashes(source_dir) == before


@pytest.mark.parametrize(
    ("trials_dir_kind", "trial_name"),
    [
        pytest.param("inherited", "source-trial", id="same-name-inherited-trials-dir"),
        pytest.param("parent", "source-trial", id="same-name-explicit-parent-dir"),
        pytest.param("source", "leaf", id="target-inside-source-dir"),
        pytest.param("source", None, id="target-inside-source-dir-auto-name"),
        pytest.param("parent", ".", id="target-dot-overlaps-source-dir"),
        pytest.param("parent", "sub/../source-trial", id="target-traversal-to-source-dir"),
    ],
)
async def test_resume_refuses_target_directory_overlapping_source_trial(
    tmp_path, fake_podman, fake_btrfs_store, trials_dir_kind, trial_name
):
    """UC-1/UC-2/UC-7 regression: ``resume`` cannot write into or overlap its source trial directory."""
    source_dir = _seed_source_trial(tmp_path / "src", fake_btrfs_store)
    before = _tree_hashes(source_dir)
    trials_dir = {
        "inherited": None,
        "parent": source_dir.parent,
        "source": source_dir,
    }[trials_dir_kind]

    with chat_server([]) as upstream:
        with pytest.raises(sprout.InvalidResumeError, match="must not overlap source trial") as raised:
            await sprout.resume(
                source_dir, step=2, snapshots=False, trials_dir=trials_dir, trial_name=trial_name
            )

    assert isinstance(raised.value, sprout.SproutError)
    assert fake_podman.calls() == []
    assert upstream.requests == []
    assert _tree_hashes(source_dir) == before


async def test_resume_and_run_refuse_occupied_trial_destination_outside_source(
    tmp_path, fake_podman, fake_btrfs_store
):
    """ADR-0012 UC-7 regression: reusing an occupied trial directory is refused before writing."""
    source_dir = _seed_source_trial(tmp_path / "a", fake_btrfs_store)
    occupied_dir = _seed_source_trial(
        tmp_path / "b",
        fake_btrfs_store,
        checkpoints=[
            {
                "step": 3,
                "snapshot_id": "sprout-0123456789cd-0001-step-3",
                "captured": True,
                "reason": "captured",
                "final": False,
            }
        ],
    )
    source_before = _tree_hashes(source_dir)
    occupied_before = _tree_hashes(occupied_dir)

    with chat_server([]) as upstream:
        with pytest.raises(sprout.InvalidResumeError, match="already exists") as resume_err:
            await sprout.resume(
                source_dir,
                step=2,
                snapshots=False,
                trials_dir=occupied_dir.parent,
                trial_name=occupied_dir.name,
            )
        with pytest.raises(sprout.SproutError, match="already exists"):
            await sprout.run(
                HARBOR_SHELL_TASK,
                model="openai/scripted",
                snapshots=False,
                trials_dir=occupied_dir.parent,
                trial_name=occupied_dir.name,
                store=fake_btrfs_store,
            )

    assert isinstance(resume_err.value, sprout.SproutError)
    assert fake_podman.calls() == []
    assert upstream.requests == []
    assert _tree_hashes(source_dir) == source_before
    assert _tree_hashes(occupied_dir) == occupied_before


async def test_incomplete_snapshot_without_image_config_is_unresumable_and_refused_preflight(
    tmp_path, fake_podman, fake_btrfs_store
):
    """UC-3 regression: a snapshot directory missing its adjacent ``.json`` config fails pre-flight."""
    source_dir = _seed_source_trial(tmp_path / "src", fake_btrfs_store)
    before = _tree_hashes(source_dir)
    trials_dir = tmp_path / "out-trials"
    trials_dir.mkdir()

    listed_before = await sprout.list_snapshots(source_dir)
    step2_id = listed_before.snapshots[1].snapshot_id
    (fake_btrfs_store / "snapshots" / f"{step2_id}.json").unlink()

    listed_after = await sprout.list_snapshots(source_dir)
    assert listed_after.snapshots[0].resumable is True
    assert listed_after.snapshots[0].store_status == "present"
    assert listed_after.snapshots[1].resumable is False
    assert listed_after.snapshots[1].store_status == "missing"

    with chat_server([]) as upstream:
        with pytest.raises(sprout.SnapshotNotFoundError) as raised:
            await sprout.resume(source_dir, step=2, trials_dir=trials_dir)

    assert isinstance(raised.value, sprout.SproutError)
    assert fake_podman.calls() == []
    assert list(trials_dir.iterdir()) == []
    assert upstream.requests == []
    assert _tree_hashes(source_dir) == before


@pytest.mark.parametrize(
    "raw_config",
    [
        pytest.param("{", id="truncated-json"),
        pytest.param("[]", id="non-object-json"),
        pytest.param('{"config": "bad"}', id="non-object-config"),
    ],
)
async def test_corrupt_snapshot_image_config_is_unresumable_and_refused_preflight(
    tmp_path, fake_podman, fake_btrfs_store, raw_config
):
    """UC-3 (C5) regression: corrupt/truncated snapshot image JSON fails pre-flight via ``read_config``."""
    source_dir = _seed_source_trial(tmp_path / "src", fake_btrfs_store)
    before = _tree_hashes(source_dir)
    trials_dir = tmp_path / "out-trials"
    trials_dir.mkdir()

    listed_before = await sprout.list_snapshots(source_dir)
    step2_id = listed_before.snapshots[1].snapshot_id
    (fake_btrfs_store / "snapshots" / f"{step2_id}.json").write_text(raw_config, encoding="utf-8")

    listed_after = await sprout.list_snapshots(source_dir)
    assert listed_after.snapshots[0].resumable is True
    assert listed_after.snapshots[0].store_status == "present"
    assert listed_after.snapshots[1].resumable is False
    assert listed_after.snapshots[1].store_status == "missing"

    with chat_server([]) as upstream:
        with pytest.raises(sprout.SnapshotNotFoundError) as raised:
            await sprout.resume(source_dir, step=2, trials_dir=trials_dir)

    assert isinstance(raised.value, sprout.SproutError)
    assert fake_podman.calls() == []
    assert list(trials_dir.iterdir()) == []
    assert upstream.requests == []
    assert _tree_hashes(source_dir) == before


async def test_fresh_run_with_resume_message_file_raises_invalid_resume_error_before_start(
    tmp_path, fake_podman, fake_btrfs_store
):
    """UC-3 + ADR-0017 C3 regression: ``sprout.run`` rejects ``resume_message_file`` pre-flight."""
    message_file = tmp_path / "user.json"
    message_file.write_text(json.dumps({"role": "user", "content": "Try again."}), encoding="utf-8")
    trials_dir = tmp_path / "out-trials"
    trials_dir.mkdir()

    with chat_server([]) as upstream:
        with pytest.raises(sprout.InvalidResumeError, match="needs a resume") as raised:
            await sprout.run(
                HARBOR_SHELL_TASK,
                model="openai/scripted",
                store=fake_btrfs_store,
                trials_dir=trials_dir,
                agent_kwargs={"resume_message_file": str(message_file)},
            )

    assert isinstance(raised.value, sprout.SproutError)
    assert fake_podman.calls() == []
    assert list(trials_dir.iterdir()) == []
    assert upstream.requests == []


def test_resume_resolves_relative_local_task_and_refuses_wrong_or_unverifiable_task(
    tmp_path, monkeypatch, fake_podman, fake_btrfs_store, capsys
):
    """ADR-0012 UC-3 (C9) regression (C): relative local task never silently switches verifier across cwds."""
    import asyncio

    from harbor.models.task.task import Task
    from harbor.publisher.packager import Packager
    from harbor.trial.trial import Trial

    from sprout.cli import main as cli_main

    checkout_a, checkout_b, empty_dir = tmp_path / "a", tmp_path / "b", tmp_path / "empty"
    empty_dir.mkdir()
    for checkout in (checkout_a, checkout_b):
        shutil.copytree(HARBOR_SHELL_TASK, checkout / "task")
    (checkout_b / "task" / "tests" / "test.sh").write_text("echo 0 > /logs/verifier/reward.txt\n")

    digest_a = f"sha256:{Packager.compute_content_hash(checkout_a / 'task')[0]}"
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        checksum_a = str(Task(task_dir=checkout_a / "task").checksum)

    class _Observed(Exception):
        pass

    selected: list[Path] = []

    async def observe(self):
        selected.append((self.task.paths.tests_dir / "test.sh").resolve())
        raise _Observed

    monkeypatch.setattr(Trial, "run", observe)

    # 1) Real Harbor metadata (relative trials_dir + lock.json/result.json): resolves checkout A from any cwd.
    rel_src = _seed_source_trial(checkout_a / "trials", fake_btrfs_store)
    rel_cfg = json.loads((rel_src / "config.json").read_text(encoding="utf-8"))
    rel_cfg["task"] = {"path": "task"}
    rel_cfg["trials_dir"] = "trials"
    (rel_src / "config.json").write_text(json.dumps(rel_cfg, indent=2), encoding="utf-8")
    (rel_src / "lock.json").write_text(
        json.dumps({"task": {"type": "local", "digest": digest_a, "path": "task"}}), encoding="utf-8"
    )
    (rel_src / "result.json").write_text(json.dumps({"task_checksum": checksum_a}), encoding="utf-8")
    rel_before = _tree_hashes(rel_src)

    for cwd in (checkout_a, checkout_b, empty_dir):
        monkeypatch.chdir(cwd)
        with pytest.raises(_Observed):
            asyncio.run(sprout.resume(rel_src, step=2, trials_dir=tmp_path / f"out-rel-{cwd.name}"))
    assert [p.parents[2].name for p in selected] == ["a", "a", "a"]
    assert _tree_hashes(rel_src) == rel_before

    # 2) Absolute unrelated trials_dir + recorded digest: accepts A, refuses B (wrong verifier) and empty cwd.
    selected.clear()
    abs_src = _seed_source_trial(tmp_path / "shared-trials", fake_btrfs_store)
    abs_cfg = json.loads((abs_src / "config.json").read_text(encoding="utf-8"))
    abs_cfg["task"] = {"path": "task"}
    (abs_src / "config.json").write_text(json.dumps(abs_cfg, indent=2), encoding="utf-8")
    (abs_src / "lock.json").write_text(
        json.dumps({"task": {"type": "local", "digest": digest_a, "path": "task"}}), encoding="utf-8"
    )
    (abs_src / "result.json").write_text(json.dumps({"task_checksum": checksum_a}), encoding="utf-8")
    abs_before = _tree_hashes(abs_src)

    monkeypatch.chdir(checkout_a)
    with pytest.raises(_Observed):
        asyncio.run(sprout.resume(abs_src, step=2, trials_dir=tmp_path / "out-abs-a"))
    assert [p.parents[2].name for p in selected] == ["a"]

    for bad_cwd in (checkout_b, empty_dir):
        monkeypatch.chdir(bad_cwd)
        with pytest.raises(sprout.InvalidResumeError, match="cannot identify local task"):
            asyncio.run(sprout.resume(abs_src, step=2, trials_dir=tmp_path / f"out-abs-{bad_cwd.name}"))
        assert cli_main(["resume", str(abs_src), "--step", "2"]) == 2
        assert "cannot identify local task" in capsys.readouterr().err
    assert _tree_hashes(abs_src) == abs_before

    # 3) Unverifiable relative task (absolute trials_dir, no lock.json/result.json): refused pre-flight.
    selected.clear()
    unverifiable_src = _seed_source_trial(checkout_a / "unverifiable-trials", fake_btrfs_store)
    unverifiable_cfg = json.loads((unverifiable_src / "config.json").read_text(encoding="utf-8"))
    unverifiable_cfg["task"] = {"path": "task"}
    (unverifiable_src / "config.json").write_text(json.dumps(unverifiable_cfg, indent=2), encoding="utf-8")
    unverifiable_before = _tree_hashes(unverifiable_src)

    for cwd in (checkout_a, checkout_b, empty_dir):
        monkeypatch.chdir(cwd)
        with pytest.raises(sprout.InvalidResumeError, match="cannot identify local task"):
            asyncio.run(sprout.resume(unverifiable_src, step=2, trials_dir=tmp_path / f"out-unv-{cwd.name}"))
        assert cli_main(["resume", str(unverifiable_src), "--step", "2"]) == 2
        assert "cannot identify local task" in capsys.readouterr().err

    assert selected == []
    assert fake_podman.calls() == []
    assert _tree_hashes(unverifiable_src) == unverifiable_before

    # 4) Modifying tracked tests/test.sh in checkout A: relative trials_dir keeps using checkout A
    # (from A or B), while non-derivable absolute trials_dir rejects the mismatched digest pre-flight.
    (checkout_a / "task" / "tests" / "test.sh").write_text("echo 0.5 > /logs/verifier/reward.txt\n")
    assert f"sha256:{Packager.compute_content_hash(checkout_a / 'task')[0]}" != digest_a
    selected.clear()
    for cwd in (checkout_a, checkout_b):
        monkeypatch.chdir(cwd)
        with pytest.raises(_Observed):
            asyncio.run(sprout.resume(rel_src, step=2, trials_dir=tmp_path / f"out-rel-mod-{cwd.name}"))
    assert [p.parents[2].name for p in selected] == ["a", "a"]
    assert _tree_hashes(rel_src) == rel_before

    selected.clear()
    monkeypatch.chdir(checkout_a)
    with pytest.raises(sprout.InvalidResumeError, match="cannot identify local task"):
        asyncio.run(sprout.resume(abs_src, step=2, trials_dir=tmp_path / "out-abs-a-mod"))
    assert cli_main(["resume", str(abs_src), "--step", "2"]) == 2
    assert "cannot identify local task" in capsys.readouterr().err
    assert selected == []
    assert fake_podman.calls() == []
    assert _tree_hashes(abs_src) == abs_before


@pytest.mark.parametrize(
    ("launch_in_task", "task_arg", "trials_arg"),
    [
        pytest.param(True, Path("."), Path("trials"), id="dot-path-default-trials-dir"),
        pytest.param(False, Path("task"), Path("task/trials"), id="task-path-trials-inside-task"),
    ],
)
def test_resume_from_trial_inside_task_dir_continues_at_step_3_and_rejects_modified_verifier(
    tmp_path, monkeypatch, fake_podman, fake_btrfs_store, launch_in_task, task_arg, trials_arg
):
    """ADR-0012 UC-3 (C9) regression (C): trial inside task dir resumes and uses on-disk verifier edits."""
    import asyncio
    from subprocess import run
    from urllib.parse import urlsplit

    from harbor.models.task.task import Task
    from harbor.models.trial.config import TrialConfig
    from harbor.publisher.packager import Packager
    from harbor.trial.trial import Trial

    from sprout.cli import main as cli_main
    from sprout.harbor import PodmanEnvironment
    from tests.harbor import test_openhands as h
    from tests.harbor.test_checkpointing import Agent, Sandbox

    task = shutil.copytree(HARBOR_SHELL_TASK, tmp_path / "task")
    monkeypatch.chdir(task if launch_in_task else tmp_path)
    src = (task if launch_in_task else tmp_path) / trials_arg / "source-trial"
    answer_file = tmp_path / "answer.txt"
    ran_steps: list[list[int]] = []
    uploaded_verifier_dirs: list[Path] = []
    orig_upload_dir = PodmanEnvironment.upload_dir

    async def skip_install(self, environment):
        pass

    async def play(self, instruction, environment, context):
        env_vars = environment._merge_env(None)
        agent = Agent(env_vars[openhands._BASE_URL].rsplit("/", 1)[0], env_vars[openhands._KEY], Sandbox())
        steps = list(range((environment.source_step or 0) + 1, 5))
        ran_steps.append(steps)
        for step_num in steps:
            await asyncio.to_thread(agent.turn)
            if step_num == 3:
                answer_file.write_text("ready\n", encoding="utf-8")

    async def record_upload(self, source_dir, target_dir):
        if str(target_dir) == "/tests":
            uploaded_verifier_dirs.append(Path(source_dir).resolve())
        await orig_upload_dir(self, source_dir, target_dir)

    async def collect(self, source_dir, target_dir):
        if str(source_dir) != "/logs/verifier":
            return
        script = (uploaded_verifier_dirs[-1] / "test.sh").read_text(encoding="utf-8")
        rendered = script.replace("/app/", f"{tmp_path}/").replace(
            "/logs/verifier", str(self.trial_paths.verifier_dir)
        )
        run(["bash", "-c", rendered], check=True)

    monkeypatch.setattr(OpenHandsSDK, "install", skip_install)
    monkeypatch.setattr(OpenHandsSDK, "run", play)
    monkeypatch.setattr(PodmanEnvironment, "upload_dir", record_upload)
    monkeypatch.setattr(PodmanEnvironment, "download_dir", collect)
    monkeypatch.setenv("LLM_API_KEY", "provider-key")

    async def run_source(cfg: TrialConfig):
        trial = await Trial.create(cfg)
        return await trial.run()

    env_cfg = {
        "import_path": "sprout.harbor:PodmanEnvironment",
        "delete": True,
        "kwargs": {"store": str(fake_btrfs_store)},
    }
    with h.chat_server([h.last_reply(str(i)) for i in range(10)]) as local:
        host = urlsplit(local.url).hostname or "127.0.0.1"
        monkeypatch.setattr(harbor_agent, "_host_address", lambda: host)
        monkeypatch.setattr(harbor_agent, "_HOST_NAME", host)
        config = TrialConfig.model_validate(
            {
                "task": {"path": str(task_arg)},
                "trial_name": "source-trial",
                "trials_dir": str(trials_arg),
                "agent": {
                    "import_path": "sprout.harbor:SproutOpenHandsSDK",
                    "model_name": "openai/m",
                    "env": {openhands._BASE_URL: local.url, openhands._KEY: "provider-key"},
                },
                "environment": env_cfg,
            }
        )
        source_result = asyncio.run(run_source(config))
        assert source_result.exception_info is None
        assert source_result.verifier_result is not None
        assert source_result.verifier_result.rewards == {"reward": 1.0}

        # Writing trials inside the task directory changes Task.checksum while lock.json digest stays valid.
        digest = json.loads((src / "lock.json").read_text(encoding="utf-8"))["task"]["digest"]
        assert digest == f"sha256:{Packager.compute_content_hash(task)[0]}"
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            assert source_result.task_checksum != str(Task(task_dir=task).checksum)

        source_before = _tree_hashes(src)
        answer_file.unlink()
        resumed = asyncio.run(
            sprout.resume(
                src,
                step=2,
                trials_dir=tmp_path / "out",
                trial_name="resumed-step2",
                agent_env={openhands._BASE_URL: local.url, openhands._KEY: "provider-key"},
            )
        )
        assert resumed.ok is True
        assert resumed.rewards == {"reward": 1.0}
        assert ran_steps == [[1, 2, 3, 4], [3, 4]]
        assert uploaded_verifier_dirs[-1] == (task / "tests").resolve()
        assert _tree_hashes(src) == source_before

        # Editing the tracked verifier on disk is used when scoring subsequent resumes.
        (task / "tests" / "test.sh").write_text("echo 0.5 > /logs/verifier/reward.txt\n", encoding="utf-8")
        assert digest != f"sha256:{Packager.compute_content_hash(task)[0]}"
        answer_file.unlink()
        resumed_updated = asyncio.run(
            sprout.resume(
                src,
                step=2,
                trials_dir=tmp_path / "out-updated",
                trial_name="resumed-updated",
                agent_env={openhands._BASE_URL: local.url, openhands._KEY: "provider-key"},
            )
        )
        assert resumed_updated.ok is True
        assert resumed_updated.rewards == {"reward": 0.5}
        assert uploaded_verifier_dirs[-1] == (task / "tests").resolve()

        answer_file.unlink()
        cli_out = tmp_path / "out-cli"
        assert (
            cli_main(
                [
                    "resume",
                    str(src),
                    "--step",
                    "2",
                    "--trials-dir",
                    str(cli_out),
                    "--trial-name",
                    "resumed-cli",
                ]
            )
            == 0
        )
        cli_result = json.loads((cli_out / "resumed-cli" / "result.json").read_text(encoding="utf-8"))
        assert cli_result["verifier_result"]["rewards"] == {"reward": 0.5}
        assert ran_steps == [[1, 2, 3, 4], [3, 4], [3, 4], [3, 4]]
        assert _tree_hashes(src) == source_before


def test_resume_relative_task_default_trials_uses_modified_origin_verifier(
    tmp_path, monkeypatch, fake_podman, fake_btrfs_store
):
    """ADR-0012 UC-3 (C9) regression: relative task + default trials/ uses edited origin verifier."""
    import asyncio
    from subprocess import run
    from urllib.parse import urlsplit

    from harbor.models.trial.config import TrialConfig
    from harbor.publisher.packager import Packager
    from harbor.trial.trial import Trial

    from sprout.cli import main as cli_main
    from sprout.harbor import PodmanEnvironment
    from tests.harbor import test_openhands as h
    from tests.harbor.test_checkpointing import Agent, Sandbox

    checkout_a, checkout_b = tmp_path / "checkout-a", tmp_path / "checkout-b"
    task_a = shutil.copytree(HARBOR_SHELL_TASK, checkout_a / "task")
    task_b = shutil.copytree(HARBOR_SHELL_TASK, checkout_b / "task")
    original_script = (task_a / "tests" / "test.sh").read_text(encoding="utf-8")
    # Start with a buggy verifier in checkout A and a conflicting verifier in checkout B (both 0.0).
    (task_a / "tests" / "test.sh").write_text("echo 0 > /logs/verifier/reward.txt\n", encoding="utf-8")
    (task_b / "tests" / "test.sh").write_text("echo 0 > /logs/verifier/reward.txt\n", encoding="utf-8")

    monkeypatch.chdir(checkout_a)
    src = checkout_a / "trials" / "source-trial"
    answer_file = tmp_path / "answer.txt"
    ran_steps: list[list[int]] = []
    uploaded_verifier_dirs: list[Path] = []
    orig_upload_dir = PodmanEnvironment.upload_dir

    async def skip_install(self, environment):
        pass

    async def play(self, instruction, environment, context):
        env_vars = environment._merge_env(None)
        agent = Agent(env_vars[openhands._BASE_URL].rsplit("/", 1)[0], env_vars[openhands._KEY], Sandbox())
        steps = list(range((environment.source_step or 0) + 1, 5))
        ran_steps.append(steps)
        for step_num in steps:
            await asyncio.to_thread(agent.turn)
            if step_num == 3:
                answer_file.write_text("ready\n", encoding="utf-8")

    async def record_upload(self, source_dir, target_dir):
        if str(target_dir) == "/tests":
            uploaded_verifier_dirs.append(Path(source_dir).resolve())
        await orig_upload_dir(self, source_dir, target_dir)

    async def collect(self, source_dir, target_dir):
        if str(source_dir) != "/logs/verifier":
            return
        script = (uploaded_verifier_dirs[-1] / "test.sh").read_text(encoding="utf-8")
        rendered = script.replace("/app/", f"{tmp_path}/").replace(
            "/logs/verifier", str(self.trial_paths.verifier_dir)
        )
        run(["bash", "-c", rendered], check=True)

    monkeypatch.setattr(OpenHandsSDK, "install", skip_install)
    monkeypatch.setattr(OpenHandsSDK, "run", play)
    monkeypatch.setattr(PodmanEnvironment, "upload_dir", record_upload)
    monkeypatch.setattr(PodmanEnvironment, "download_dir", collect)
    monkeypatch.setenv("LLM_API_KEY", "provider-key")

    async def run_source(cfg: TrialConfig):
        trial = await Trial.create(cfg)
        return await trial.run()

    env_cfg = {
        "import_path": "sprout.harbor:PodmanEnvironment",
        "delete": True,
        "kwargs": {"store": str(fake_btrfs_store)},
    }
    with h.chat_server([h.last_reply(str(i)) for i in range(8)]) as local:
        host = urlsplit(local.url).hostname or "127.0.0.1"
        monkeypatch.setattr(harbor_agent, "_host_address", lambda: host)
        monkeypatch.setattr(harbor_agent, "_HOST_NAME", host)
        config = TrialConfig.model_validate(
            {
                "task": {"path": "task"},
                "trial_name": "source-trial",
                "trials_dir": "trials",
                "agent": {
                    "import_path": "sprout.harbor:SproutOpenHandsSDK",
                    "model_name": "openai/m",
                    "env": {openhands._BASE_URL: local.url, openhands._KEY: "provider-key"},
                },
                "environment": env_cfg,
            }
        )
        source_result = asyncio.run(run_source(config))
        assert source_result.exception_info is None
        assert source_result.verifier_result is not None
        assert source_result.verifier_result.rewards == {"reward": 0.0}

        source_before = _tree_hashes(src)
        recorded_digest = json.loads((src / "lock.json").read_text(encoding="utf-8"))["task"]["digest"]

        # Maintainer fixes tracked tests/test.sh in checkout A so resume re-scores with the new verifier.
        (task_a / "tests" / "test.sh").write_text(original_script, encoding="utf-8")
        assert recorded_digest != f"sha256:{Packager.compute_content_hash(task_a)[0]}"

        # (a) Resume from origin checkout A uses the fixed verifier (reward 1.0).
        answer_file.unlink()
        resumed_a = asyncio.run(
            sprout.resume(
                src,
                step=2,
                trials_dir=tmp_path / "out-a",
                trial_name="resumed-a",
                agent_env={openhands._BASE_URL: local.url, openhands._KEY: "provider-key"},
            )
        )
        assert resumed_a.ok is True
        assert resumed_a.rewards == {"reward": 1.0}
        assert uploaded_verifier_dirs[-1] == (task_a / "tests").resolve()

        # (b) Resume from checkout B (which has a conflicting task/) still uses checkout A's fixed verifier.
        monkeypatch.chdir(checkout_b)
        answer_file.unlink()
        out_b = tmp_path / "out-b"
        assert (
            cli_main(
                ["resume", str(src), "--step", "2", "--trials-dir", str(out_b), "--trial-name", "resumed-b"]
            )
            == 0
        )
        result_b = json.loads((out_b / "resumed-b" / "result.json").read_text(encoding="utf-8"))
        assert result_b["verifier_result"]["rewards"] == {"reward": 1.0}
        assert uploaded_verifier_dirs[-1] == (task_a / "tests").resolve()
        assert ran_steps == [[1, 2, 3, 4], [3, 4], [3, 4]]
        assert _tree_hashes(src) == source_before
