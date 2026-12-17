"""ADR-0016 C3 & C4 fast tests: external packages outside ``src/`` importing only ``sprout``."""

from __future__ import annotations

import ast
import asyncio
import hashlib
import importlib.util
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

pytest.importorskip("harbor", reason="install the harbor extra: pip install -e '.[harbor]'")

from harbor.models.task.id import LocalTaskId  # noqa: E402
from harbor.models.trial.config import TrialConfig  # noqa: E402
from harbor.models.trial.result import AgentInfo, TrialResult  # noqa: E402
from harbor.models.verifier.result import VerifierResult  # noqa: E402
from harbor.trial.trial import Trial  # noqa: E402

import sprout  # noqa: E402
from sprout._run.journal import JournalWriter  # noqa: E402
from tests.support.paths import HARBOR_SHELL_TASK  # noqa: E402

pytestmark = pytest.mark.anyio

EXTERNAL_SEARCH_PLUGIN = """\
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import sprout


async def run_search_workflow(
    task: Path,
    *,
    trials_dir: Path,
    store: Path,
    message_dir: Path,
) -> dict[str, object]:
    baseline = await sprout.run(
        task,
        model="openai/scripted",
        trials_dir=trials_dir,
        store=store,
        agent_env={"LLM_API_KEY": "per-trial-secret-value", "LLM_BASE_URL": "http://127.0.0.1:9001/v1"},
    )
    listed = await sprout.list_snapshots(baseline.trial_dir)
    user_msg = message_dir / "user.json"
    user_msg.write_text(json.dumps({"role": "user", "content": "Try another edit."}), encoding="utf-8")
    branch_plain, branch_guided = await asyncio.gather(
        sprout.resume(
            baseline.trial_dir,
            step=2,
            trials_dir=trials_dir,
            agent_env={"LLM_API_KEY": "branch-1-secret"},
        ),
        sprout.resume(
            baseline.trial_dir,
            step=2,
            message_file=user_msg,
            trials_dir=trials_dir,
            agent_env={"LLM_API_KEY": "branch-2-secret"},
        ),
    )
    plain_export = await sprout.export(branch_plain.trial_dir)
    guided_export_path = message_dir / "guided.jsonl"
    guided_export = await sprout.export(branch_guided.trial_dir, output=guided_export_path)
    swept = await sprout.sweep(baseline.trial_dir)
    swept_again = await sprout.sweep(baseline.trial_dir)
    return {
        "baseline": baseline,
        "listed": listed,
        "branch_plain": branch_plain,
        "branch_guided": branch_guided,
        "plain_export": plain_export,
        "guided_export": guided_export,
        "guided_export_path": guided_export_path,
        "swept": swept,
        "swept_again": swept_again,
        "user_msg": user_msg,
    }
"""

EXTERNAL_RL_PLUGIN = """\
from __future__ import annotations

import asyncio
from pathlib import Path

import sprout


async def sample_leaf_rollouts(
    task: Path,
    source_trial: Path,
    *,
    trials_dir: Path,
    store: Path,
) -> tuple[
    sprout.TrialRun,
    sprout.TrialRun,
    sprout.SnapshotList,
    list[dict[str, object]],
    list[dict[str, object]],
]:
    fresh, resumed = await asyncio.gather(
        sprout.run(task, model="openai/scripted", snapshots=False, trials_dir=trials_dir, store=store),
        sprout.resume(source_trial, step=2, snapshots=False, trials_dir=trials_dir),
    )
    fresh_snapshots = await sprout.list_snapshots(fresh.trial_dir)
    fresh_export, resumed_export = await asyncio.gather(
        sprout.export(fresh.trial_dir),
        sprout.export(resumed.trial_dir),
    )
    return fresh, resumed, fresh_snapshots, fresh_export, resumed_export
"""


def _load_external_module(package_dir: Path, name: str, source: str) -> ModuleType:
    """Write ``source`` outside ``src/``, assert it imports only top-level ``sprout``, and load it."""
    package_dir.mkdir(parents=True, exist_ok=True)
    file_path = package_dir / f"{name}.py"
    file_path.write_text(source, encoding="utf-8")

    tree = ast.parse(source, filename=str(file_path))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module)
    assert "sprout" in imported
    assert [m for m in imported if m.startswith("sprout.")] == []
    assert [m for m in imported if m == "sprout_sandbox" or m.startswith("sprout_sandbox.")] == []
    assert [m for m in imported if m == "harbor" or m.startswith("harbor.")] == []

    spec = importlib.util.spec_from_file_location(name, file_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name, None)
    return module


def _tree_hashes(root: Path) -> dict[str, str]:
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


class _FakeTrialHarness:
    """In-process fake for ``Trial.create`` writing Harbor ``config.json``, journal, and snapshots."""

    def __init__(self, store: Path) -> None:
        self.store = store
        self.configs: list[TrialConfig] = []
        self.active = 0
        self.max_concurrent = 0
        self._counter = 0

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        harness = self

        class FakeTrial:
            def __init__(self, config: TrialConfig) -> None:
                self.config = config

            async def run(self) -> TrialResult:
                harness.active += 1
                harness.max_concurrent = max(harness.max_concurrent, harness.active)
                try:
                    await asyncio.sleep(0.02)
                    return harness._materialize(self.config)
                finally:
                    harness.active -= 1

        async def fake_create(cls: Any, config: TrialConfig) -> FakeTrial:
            assert isinstance(config, TrialConfig)
            harness.configs.append(config)
            return FakeTrial(config)

        monkeypatch.setattr(Trial, "create", classmethod(fake_create))

    def _materialize(self, config: TrialConfig) -> TrialResult:
        self._counter += 1
        trial_dir = Path(config.trials_dir) / config.trial_name
        (trial_dir / "agent").mkdir(parents=True, exist_ok=True)
        (trial_dir / "config.json").write_text(
            config.model_dump_json(indent=4, exclude_defaults=True), encoding="utf-8"
        )
        env_kwargs = config.environment.kwargs
        store = Path(env_kwargs.get("store") or self.store)
        source_step = int(env_kwargs.get("source_step") or 0)
        snapshots_enabled = config.agent.kwargs.get("snapshots", True)
        sandbox_id = f"sprout-{self._counter:012x}"

        with JournalWriter(
            trial_dir / "agent" / "trajectory.jsonl",
            run_id=f"run-{self._counter}",
            agent_id="openhands-sdk",
            sandbox_id=sandbox_id,
        ) as journal:
            if env_kwargs.get("snapshot"):
                journal.emit(
                    "fork.origin",
                    snapshot_id=env_kwargs["snapshot"],
                    source_run_id=env_kwargs["source_run_id"],
                    source_step=source_step,
                    branch_step=source_step,
                    source_trial=env_kwargs.get("source_trial"),
                )
            journal.emit(
                "sandbox.created",
                sandbox_id=sandbox_id,
                backend="podman",
                image="python:3.11-slim",
                store=str(store),
            )
            journal.emit("run.started", slot="openhands-sdk", model=config.agent.model_name)
            steps = range(source_step + 1, 5)
            for step in steps:
                journal.emit(
                    "gateway.raw",
                    step=step,
                    status="ok",
                    http_status=200,
                    request={
                        "model": config.agent.model_name,
                        "messages": [{"role": "user", "content": f"step-{step}"}],
                    },
                    response={
                        "id": f"chatcmpl-{self._counter}-{step}",
                        "choices": [{"index": 0, "message": {"role": "assistant", "content": f"ok-{step}"}}],
                    },
                )
                if snapshots_enabled:
                    snap_id = f"{sandbox_id}-{step:04d}-step-{step}"
                    (store / "snapshots" / snap_id).mkdir(parents=True, exist_ok=True)
                    (store / "snapshots" / f"{snap_id}.json").write_text("{}", encoding="utf-8")
                    journal.emit(
                        "checkpoint.captured",
                        step=step,
                        snapshot_id=snap_id,
                        captured=True,
                        reason="captured",
                        disk_only=True,
                        final=(step == 4),
                        session_ckpt="/var/lib/sprout-openhands",
                        source="gateway",
                    )
            journal.emit("run.finished", status="completed")

        now = datetime.now(UTC)
        result = TrialResult(
            task_name=HARBOR_SHELL_TASK.name,
            trial_name=config.trial_name,
            trial_uri=trial_dir.resolve().as_uri(),
            task_id=LocalTaskId(path=HARBOR_SHELL_TASK),
            task_checksum="fixture",
            config=config,
            agent_info=AgentInfo(name="openhands-sdk", version="1.68.0"),
            verifier_result=VerifierResult(rewards={"reward": 1.0}),
            started_at=now,
            finished_at=now,
        )
        (trial_dir / "result.json").write_text(result.model_dump_json(indent=2), encoding="utf-8")
        return result


async def test_uc1_external_package_runs_lists_parallel_resumes_and_sweeps(
    tmp_path, monkeypatch, fake_btrfs_store
):
    """UC-1 (C3) fast: external package imports only ``sprout`` and runs the full search workflow."""
    harness = _FakeTrialHarness(fake_btrfs_store)
    harness.install(monkeypatch)
    plugin = _load_external_module(
        tmp_path / "external_search_plugin", "search_plugin", EXTERNAL_SEARCH_PLUGIN
    )
    trials_dir = tmp_path / "trials"

    out = await plugin.run_search_workflow(
        HARBOR_SHELL_TASK, trials_dir=trials_dir, store=fake_btrfs_store, message_dir=tmp_path
    )

    baseline = out["baseline"]
    listed = out["listed"]
    branch_plain = out["branch_plain"]
    branch_guided = out["branch_guided"]
    plain_export = out["plain_export"]
    guided_export = out["guided_export"]
    guided_export_path = out["guided_export_path"]
    swept = out["swept"]
    swept_again = out["swept_again"]
    user_msg = out["user_msg"]

    expected_keys = {
        "step",
        "trial",
        "run_id",
        "parent",
        "parent_run_id",
        "source_step",
        "from_parent",
        "snapshot_id",
        "status",
        "http_status",
        "request",
        "response",
    }
    baseline_path = str(baseline.trial_dir.resolve())
    for branch, exported in ((branch_plain, plain_export), (branch_guided, guided_export)):
        assert [row["step"] for row in exported] == [1, 2, 3, 4]
        for row in exported:
            assert set(row) == expected_keys
            assert "reward" not in row
        assert all(
            row["trial"] == baseline_path
            and row["parent"] is None
            and row["source_step"] is None
            and row["from_parent"] is True
            for row in exported[:2]
        )
        assert all(
            row["trial"] == str(branch.trial_dir.resolve())
            and row["parent"] == baseline_path
            and row["source_step"] == 2
            and row["from_parent"] is False
            for row in exported[2:]
        )
    assert [
        json.loads(line) for line in guided_export_path.read_text(encoding="utf-8").splitlines()
    ] == guided_export

    assert isinstance(baseline, sprout.TrialRun) and baseline.ok and baseline.reward == 1.0
    assert isinstance(listed, sprout.SnapshotList)
    assert [s.step for s in listed.snapshots] == [1, 2, 3, 4]
    assert all(s.resumable and s.store_status == "present" for s in listed.snapshots)
    assert "step_id" in listed.step_numbering_note

    assert harness.max_concurrent == 2
    assert branch_plain.ok and branch_plain.reward == 1.0 and branch_plain.trial_dir.is_dir()
    assert branch_guided.ok and branch_guided.reward == 1.0 and branch_guided.trial_dir.is_dir()
    assert branch_plain.trial_name != branch_guided.trial_name != baseline.trial_name

    # Verify redacted secret from baseline config.json was stripped and per-branch env/message applied.
    baseline_saved = json.loads((baseline.trial_dir / "config.json").read_text(encoding="utf-8"))
    assert "****" in baseline_saved["agent"]["env"]["LLM_API_KEY"]
    plain_cfg, guided_cfg = harness.configs[1], harness.configs[2]
    assert plain_cfg.agent.env == {
        "LLM_BASE_URL": "http://127.0.0.1:9001/v1",
        "LLM_API_KEY": "branch-1-secret",
    }
    assert guided_cfg.agent.env == {
        "LLM_BASE_URL": "http://127.0.0.1:9001/v1",
        "LLM_API_KEY": "branch-2-secret",
    }
    assert "resume_message_file" not in plain_cfg.agent.kwargs
    assert guided_cfg.agent.kwargs["resume_message_file"] == str(user_msg.resolve())

    # Sweep deleted all 4 baseline snapshots in the active event loop.
    assert swept == sprout.SweepResult(
        journal_path=baseline.trial_dir / "agent" / "trajectory.jsonl",
        store=fake_btrfs_store.resolve(),
        snapshot_ids=tuple(s.snapshot_id for s in listed.snapshots),
        dry_run=False,
        already_swept=False,
        deleted=4,
        failed=0,
    )
    assert swept_again.already_swept is True and swept_again.deleted == 0
    remaining = {p.name for p in (fake_btrfs_store / "snapshots").iterdir()}
    assert not (remaining & set(swept.snapshot_ids))


async def test_uc2_no_snapshots_typed_result(tmp_path, monkeypatch, capsys, fake_btrfs_store):
    """UC-2 (C4) fast: external RL package runs concurrent ``snapshots=False`` trials with typed results."""
    harness = _FakeTrialHarness(fake_btrfs_store)
    harness.install(monkeypatch)
    trials_dir = tmp_path / "trials"
    source = await sprout.run(
        HARBOR_SHELL_TASK, model="openai/scripted", trials_dir=trials_dir, store=fake_btrfs_store
    )
    source_before = _tree_hashes(source.trial_dir)
    snapshots_before = sorted(p.name for p in (fake_btrfs_store / "snapshots").iterdir())
    plugin = _load_external_module(tmp_path / "external_rl_plugin", "rl_plugin", EXTERNAL_RL_PLUGIN)

    fresh, resumed, fresh_snapshots, fresh_export, resumed_export = await plugin.sample_leaf_rollouts(
        HARBOR_SHELL_TASK, source.trial_dir, trials_dir=trials_dir, store=fake_btrfs_store
    )

    assert harness.max_concurrent == 2
    assert capsys.readouterr().out == ""
    assert sorted(p.name for p in (fake_btrfs_store / "snapshots").iterdir()) == snapshots_before
    assert _tree_hashes(source.trial_dir) == source_before
    for run in (fresh, resumed):
        assert isinstance(run, sprout.TrialRun)
        assert run.ok is True
        assert run.trial_dir.is_dir()
        assert run.rewards == {"reward": 1.0}
        assert run.reward == 1.0
    assert harness.configs[1].agent.kwargs["snapshots"] is False
    assert harness.configs[2].agent.kwargs["snapshots"] is False
    assert fresh_snapshots.snapshots == ()
    assert fresh_snapshots.swept is False

    # ADR-0016 C4: raw export records carry parent/source_step and zero Core RL fields.
    assert [row["step"] for row in fresh_export] == [1, 2, 3, 4]
    assert all(
        row["parent"] is None
        and row["source_step"] is None
        and row["from_parent"] is False
        and row["snapshot_id"] is None
        and "reward" not in row
        for row in fresh_export
    )
    assert [row["step"] for row in resumed_export] == [1, 2, 3, 4]
    assert all(
        row["from_parent"] is True and row["snapshot_id"] is not None and "reward" not in row
        for row in resumed_export[:2]
    )
    assert all(
        row["parent"] == str(source.trial_dir.resolve())
        and row["source_step"] == 2
        and row["from_parent"] is False
        and row["snapshot_id"] is None
        and "reward" not in row
        for row in resumed_export[2:]
    )
    with pytest.raises(sprout.SnapshotNotFoundError):
        await sprout.resume(fresh.trial_dir, step=1, trials_dir=trials_dir)


async def test_resume_strips_redacted_sensitive_env_and_keeps_templates(
    tmp_path, monkeypatch, fake_btrfs_store
):
    """Redacted ``****`` sensitive values in source ``config.json`` are dropped while templates stay."""
    harness = _FakeTrialHarness(fake_btrfs_store)
    harness.install(monkeypatch)
    trials_dir = tmp_path / "trials"
    source = await sprout.run(
        HARBOR_SHELL_TASK,
        model="openai/scripted",
        trials_dir=trials_dir,
        store=fake_btrfs_store,
        agent_env={
            "LLM_API_KEY": "secret-not-in-env",
            "OTHER_TOKEN": "short",
            "API_SECRET": "${API_SECRET}",
            "LLM_BASE_URL": "http://127.0.0.1:9009/v1",
        },
    )
    saved = json.loads((source.trial_dir / "config.json").read_text(encoding="utf-8"))
    assert "****" in saved["agent"]["env"]["LLM_API_KEY"]
    assert saved["agent"]["env"]["OTHER_TOKEN"] == "****"
    assert saved["agent"]["env"]["API_SECRET"] == "${API_SECRET}"

    await sprout.resume(source.trial_dir, step=2, trials_dir=trials_dir)

    resumed_cfg = harness.configs[1]
    assert resumed_cfg.agent.env == {
        "API_SECRET": "${API_SECRET}",
        "LLM_BASE_URL": "http://127.0.0.1:9009/v1",
    }


async def test_resume_resolved_output_dir_isolates_source_even_when_reusing_name(
    tmp_path, monkeypatch, fake_btrfs_store
):
    """UC-1/UC-2/UC-7 regression: distinct target dirs succeed while reusing source name in-place fails."""
    harness = _FakeTrialHarness(fake_btrfs_store)
    harness.install(monkeypatch)
    trials_dir = tmp_path / "trials"
    source = await sprout.run(
        HARBOR_SHELL_TASK,
        model="openai/scripted",
        trials_dir=trials_dir,
        trial_name="base-trial",
        store=fake_btrfs_store,
    )
    source_before = _tree_hashes(source.trial_dir)

    distinct_name = await sprout.resume(source.trial_dir, step=2, snapshots=False, trial_name="separate-leaf")
    assert distinct_name.trial_dir == (trials_dir / "separate-leaf").resolve()
    assert distinct_name.trial_dir != source.trial_dir
    assert (await sprout.list_snapshots(distinct_name.trial_dir)).snapshots == ()
    assert _tree_hashes(source.trial_dir) == source_before

    other_trials_dir = tmp_path / "other-trials"
    reused_in_other_dir = await sprout.resume(
        source.trial_dir,
        step=2,
        snapshots=False,
        trials_dir=other_trials_dir,
        trial_name=source.trial_name,
    )
    assert reused_in_other_dir.trial_dir == (other_trials_dir / source.trial_name).resolve()
    assert reused_in_other_dir.trial_dir != source.trial_dir
    assert (await sprout.list_snapshots(reused_in_other_dir.trial_dir)).snapshots == ()
    with pytest.raises(sprout.SnapshotNotFoundError):
        await sprout.resume(reused_in_other_dir.trial_dir, step=2, trials_dir=tmp_path / "third")

    with pytest.raises(sprout.InvalidResumeError):
        await sprout.resume(source.trial_dir, step=2, snapshots=False, trial_name=source.trial_name)
    assert _tree_hashes(source.trial_dir) == source_before


async def test_run_top_level_snapshots_takes_precedence_over_agent_kwargs(
    tmp_path, monkeypatch, fake_btrfs_store
):
    """UC-2/UC-7 regression: top-level ``snapshots`` overrides any nested ``agent_kwargs['snapshots']``."""
    harness = _FakeTrialHarness(fake_btrfs_store)
    harness.install(monkeypatch)
    trials_dir = tmp_path / "trials"

    cases = [
        (True, {}, 4),
        (True, {"snapshots": False}, 4),
        (False, {"snapshots": True}, 0),
    ]
    for index, (flag, nested, expected_steps) in enumerate(cases):
        nested_copy = dict(nested)
        result = await sprout.run(
            HARBOR_SHELL_TASK,
            model="openai/scripted",
            trials_dir=trials_dir,
            store=fake_btrfs_store,
            snapshots=flag,
            agent_kwargs=nested,
        )
        assert nested == nested_copy
        listed = await sprout.list_snapshots(result.trial_dir)
        assert len(listed.snapshots) == expected_steps
        cfg_kwargs = harness.configs[index].agent.kwargs
        if flag:
            assert "snapshots" not in cfg_kwargs
        else:
            assert cfg_kwargs["snapshots"] is False


async def test_resume_does_not_infer_podman_environment_when_source_omits_environment(
    tmp_path, monkeypatch, fake_btrfs_store
):
    """Regression: ``resume`` does not infer ``PodmanEnvironment`` when source ``config.json`` lacks one."""
    harness = _FakeTrialHarness(fake_btrfs_store)
    harness.install(monkeypatch)
    trials_dir = tmp_path / "trials"
    source = await sprout.run(
        HARBOR_SHELL_TASK, model="openai/scripted", trials_dir=trials_dir, store=fake_btrfs_store
    )
    cfg_path = source.trial_dir / "config.json"
    raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    raw.pop("environment")
    cfg_path.write_text(json.dumps(raw, indent=2), encoding="utf-8")

    await sprout.resume(source.trial_dir, step=2, trials_dir=trials_dir)

    assert harness.configs[1].environment.import_path is None
