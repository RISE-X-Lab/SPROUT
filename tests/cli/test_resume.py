"""``sprout resume`` CLI tests (ADR-0012, ADR-0014 C2, ADR-0017 C3/C6)."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("harbor", reason="install the harbor extra: pip install -e '.[harbor]'")

from harbor.models.task.id import LocalTaskId  # noqa: E402
from harbor.models.trial.config import TrialConfig  # noqa: E402
from harbor.models.trial.result import AgentInfo, ExceptionInfo, TrialResult  # noqa: E402
from harbor.models.verifier.result import VerifierResult  # noqa: E402
from harbor.trial.trial import Trial  # noqa: E402

from sprout._run.journal import JournalWriter  # noqa: E402
from sprout.cli import main  # noqa: E402
from tests.support.paths import HARBOR_SHELL_TASK, REPO  # noqa: E402

AGENT_SPECS = [
    pytest.param(
        (
            "sprout.harbor:SproutOpenHandsSDK",
            "openhands-sdk",
            "terminal",
            "LLM_API_KEY",
            {"LLM_API_KEY": "****", "LLM_BASE_URL": "http://127.0.0.1:9/v1"},
        ),
        id="openhands",
    ),
    pytest.param(
        (
            "sprout.harbor:SproutMiniSweAgent",
            "mini-swe-agent",
            "bash",
            "OPENAI_API_KEY",
            {"OPENAI_API_KEY": "****", "OPENAI_BASE_URL": "http://127.0.0.1:9/v1"},
        ),
        id="mini-swe-agent",
    ),
]


def _assistant_tool_call_json(tool_name: str = "terminal") -> str:
    return json.dumps(
        {
            "role": "assistant",
            "content": "Check the log first.",
            "tool_calls": [
                {
                    "id": "call_inserted_1",
                    "type": "function",
                    "function": {
                        "name": tool_name,
                        "arguments": json.dumps({"command": "echo inserted >> log.txt"}),
                    },
                }
            ],
        }
    )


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
    agent_import_path: str = "sprout.harbor:SproutOpenHandsSDK",
    agent_slot: str = "openhands-sdk",
    agent_env: dict[str, str] | None = None,
    checkpoints: list[dict[str, Any]] | None = None,
    swept: bool = False,
    create_snapshots: bool = True,
    inherited_agent_kwargs: dict[str, Any] | None = None,
) -> Path:
    trial_dir = base_dir / "source-trial"
    (trial_dir / "agent").mkdir(parents=True, exist_ok=True)
    agent_cfg: dict[str, Any] = {
        "import_path": agent_import_path,
        "model_name": "openai/scripted",
        "env": (
            {"LLM_API_KEY": "****", "LLM_BASE_URL": "http://127.0.0.1:9/v1"}
            if agent_env is None
            else dict(agent_env)
        ),
    }
    if inherited_agent_kwargs is not None:
        agent_cfg["kwargs"] = inherited_agent_kwargs
    config = {
        "task": {"path": str(HARBOR_SHELL_TASK)},
        "trial_name": "source-trial",
        "trials_dir": str(base_dir),
        "agent": agent_cfg,
        "environment": {
            "import_path": "sprout.harbor:PodmanEnvironment",
            "delete": True,
            "kwargs": {"store": str(store), "runtime_bin": "/old/runtime"},
        },
    }
    (trial_dir / "config.json").write_text(json.dumps(config, indent=2), encoding="utf-8")

    records = (
        [
            {"step": 1, "snapshot_id": "sprout-0123456789ab-0001-step-1", "captured": True, "final": False},
            {"step": 2, "snapshot_id": "sprout-0123456789ab-0002-step-2", "captured": True, "final": False},
            {"step": 3, "snapshot_id": "", "captured": False, "reason": "failed", "final": False},
            {"step": 4, "snapshot_id": "sprout-0123456789ab-0004-step-4", "captured": True, "final": True},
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
        journal.emit("run.started", slot=agent_slot, model="openai/scripted")
        for ckpt in records:
            journal.emit("checkpoint.captured", disk_only=True, source="gateway", **ckpt)
            if create_snapshots and ckpt.get("captured") and ckpt.get("snapshot_id"):
                snap = store / "snapshots" / ckpt["snapshot_id"]
                snap.mkdir(parents=True, exist_ok=True)
                (store / "snapshots" / (ckpt["snapshot_id"] + ".json")).write_text("{}", encoding="utf-8")
        journal.emit("run.finished", status="completed")
        if swept:
            journal.emit("snapshots.swept", backend="podman", deleted=len(records), failed=0)
    return trial_dir


def _stub_harbor_trial(
    monkeypatch: pytest.MonkeyPatch,
    *,
    agent_slot: str = "openhands-sdk",
    rewards: dict[str, float | int] | None = None,
    exception_info: ExceptionInfo | None = None,
) -> list[TrialConfig]:
    recorded: list[TrialConfig] = []

    class FakeTrial:
        def __init__(self, config: TrialConfig) -> None:
            self.config = config

        async def run(self) -> TrialResult:
            out_dir = Path(self.config.trials_dir) / self.config.trial_name
            out_dir.mkdir(parents=True, exist_ok=True)
            now = datetime.now(UTC)
            verifier = VerifierResult(rewards=rewards) if rewards is not None else None
            return TrialResult(
                task_name=self.config.task.path.name,
                task_checksum="0" * 64,
                trial_name=self.config.trial_name,
                trial_uri=out_dir.as_uri(),
                task_id=LocalTaskId(path=self.config.task.path),
                agent_info=AgentInfo(name=agent_slot, version="1.0"),
                config=self.config,
                verifier_result=verifier,
                exception_info=exception_info,
                started_at=now,
                finished_at=now,
            )

    async def fake_create(cls: type[Trial], config: TrialConfig) -> FakeTrial:
        recorded.append(config)
        return FakeTrial(config)

    monkeypatch.setattr(Trial, "create", classmethod(fake_create))
    return recorded


def test_cli_package_contains_no_agent_specific_code():
    """ADR-0014 C2: ``src/sprout/cli/`` has no per-agent branches or harness names."""
    forbidden = ("SproutOpenHandsSDK", "SproutMiniSweAgent", "openhands", "mini_swe_agent", "mini-swe-agent")
    cli_files = sorted((REPO / "src" / "sprout" / "cli").rglob("*.py"))
    assert cli_files != []
    matches = [
        f"{path.relative_to(REPO)}:{token}"
        for path in cli_files
        for token in forbidden
        if token in path.read_text(encoding="utf-8")
    ]
    assert matches == []


@pytest.mark.parametrize("agent_spec", AGENT_SPECS)
def test_resume_plain_uses_documented_harbor_config_and_leaves_source_unchanged(
    tmp_path, fake_btrfs_store, monkeypatch, capsys, agent_spec
):
    """ADR-0012 C5 & UC-3 (C9), ADR-0014 C2: plain resume forwards identical config for every agent."""
    import_path, slot, _tool, secret_key, env = agent_spec
    source_dir = _seed_source_trial(
        tmp_path / "src",
        fake_btrfs_store,
        agent_import_path=import_path,
        agent_slot=slot,
        agent_env=env,
        inherited_agent_kwargs={"snapshots": False, "resume_message_file": "/old/msg.json"},
    )
    before = _tree_hashes(source_dir)
    out_trials = tmp_path / "out"
    recorded = _stub_harbor_trial(monkeypatch, agent_slot=slot, rewards={"reward": 1.0})

    code = main(["resume", str(source_dir), "--step", "2", "--trials-dir", str(out_trials)])
    captured = capsys.readouterr()

    assert code == 0
    assert captured.err == ""
    assert len(recorded) == 1
    cfg = recorded[0]
    assert cfg.job_id is None
    assert cfg.trial_name and cfg.trial_name != "source-trial"
    assert Path(cfg.trials_dir) == out_trials.resolve()
    assert cfg.agent.import_path == import_path
    assert cfg.environment.kwargs == {
        "snapshot": "sprout-0123456789ab-0002-step-2",
        "source_run_id": "run-src",
        "source_step": 2,
        "source_trial": str(source_dir.resolve()),
        "store": str(fake_btrfs_store.resolve()),
    }
    assert "runtime_bin" not in cfg.environment.kwargs
    assert "resume_message_file" not in cfg.agent.kwargs
    assert "snapshots" not in cfg.agent.kwargs
    assert secret_key not in cfg.agent.env
    assert _tree_hashes(source_dir) == before
    assert f"trial_name: {cfg.trial_name}" in captured.out
    assert 'rewards: {"reward": 1.0}' in captured.out


@pytest.mark.parametrize("agent_spec", AGENT_SPECS)
def test_resume_user_message_file_forwards_path_unchanged(
    tmp_path, fake_btrfs_store, monkeypatch, capsys, agent_spec
):
    """ADR-0012 UC-4 (C10), ADR-0014 C2 & ADR-0017 C6: ``--message-file`` sets ``resume_message_file``."""
    import_path, slot, _tool, _secret, env = agent_spec
    source_dir = _seed_source_trial(
        tmp_path / "src", fake_btrfs_store, agent_import_path=import_path, agent_slot=slot, agent_env=env
    )
    before = _tree_hashes(source_dir)
    msg = tmp_path / "user.json"
    msg.write_text(
        json.dumps({"role": "user", "content": "  Keep leading spaces\r\nCheck tests.  "}),
        encoding="utf-8",
    )
    recorded = _stub_harbor_trial(monkeypatch, agent_slot=slot, rewards={"reward": 1.0})

    code = main(
        [
            "resume",
            str(source_dir),
            "--step",
            "2",
            "--message-file",
            str(msg),
            "--trials-dir",
            str(tmp_path / "out"),
        ]
    )

    assert code == 0
    assert capsys.readouterr().err == ""
    assert recorded[0].agent.import_path == import_path
    assert recorded[0].agent.kwargs == {"resume_message_file": str(msg.resolve())}
    assert _tree_hashes(source_dir) == before


@pytest.mark.parametrize("agent_spec", AGENT_SPECS)
@pytest.mark.parametrize("with_tools", [True, False], ids=["assistant-tool-calls", "assistant-text-only"])
def test_resume_assistant_role_message_forwards_path_unchanged(
    tmp_path, fake_btrfs_store, monkeypatch, capsys, agent_spec, with_tools
):
    """ADR-0012 UC-8 (C14), ADR-0014 C2 & ADR-0017 C6: ``--message-file`` (assistant) reaches agent."""
    import_path, slot, tool_name, _secret, env = agent_spec
    source_dir = _seed_source_trial(
        tmp_path / "src", fake_btrfs_store, agent_import_path=import_path, agent_slot=slot, agent_env=env
    )
    before = _tree_hashes(source_dir)
    msg = tmp_path / "assistant.json"
    payload = (
        _assistant_tool_call_json(tool_name) if with_tools else '{"role": "assistant", "content": "Done."}'
    )
    msg.write_text(payload, encoding="utf-8")
    recorded = _stub_harbor_trial(monkeypatch, agent_slot=slot, rewards={"reward": 1.0})

    code = main(
        [
            "resume",
            str(source_dir),
            "--step",
            "2",
            "--message-file",
            str(msg),
            "--trials-dir",
            str(tmp_path / "out"),
        ]
    )

    assert code == 0
    assert capsys.readouterr().err == ""
    assert recorded[0].agent.import_path == import_path
    assert recorded[0].agent.kwargs == {"resume_message_file": str(msg.resolve())}
    assert _tree_hashes(source_dir) == before


@pytest.mark.parametrize("agent_spec", AGENT_SPECS)
def test_resume_no_snapshots_and_optional_overrides_reach_trial_config(
    tmp_path, fake_btrfs_store, monkeypatch, capsys, agent_spec
):
    """ADR-0012 UC-7 (C13) & ADR-0014 C2: ``--no-snapshots`` sets ``snapshots=False`` for every agent."""
    import_path, slot, _tool, _secret, env = agent_spec
    source_dir = _seed_source_trial(
        tmp_path / "src", fake_btrfs_store, agent_import_path=import_path, agent_slot=slot, agent_env=env
    )
    before = _tree_hashes(source_dir)
    out_trials = tmp_path / "out"
    recorded = _stub_harbor_trial(monkeypatch, agent_slot=slot, rewards={"reward": 1.0})

    code = main(
        [
            "resume",
            str(source_dir),
            "--step",
            "2",
            "--no-snapshots",
            "--trial-name",
            "leaf-branch",
            "--trials-dir",
            str(out_trials),
            "--model",
            "openai/other",
            "--store",
            str(fake_btrfs_store),
            "--podman-bin",
            "/usr/bin/podman",
        ]
    )

    assert code == 0
    assert capsys.readouterr().err == ""
    cfg = recorded[0]
    assert cfg.trial_name == "leaf-branch"
    assert cfg.agent.import_path == import_path
    assert cfg.agent.model_name == "openai/other"
    assert cfg.agent.kwargs == {"snapshots": False}
    assert cfg.environment.kwargs["podman_bin"] == "/usr/bin/podman"
    assert _tree_hashes(source_dir) == before


@pytest.mark.parametrize("agent_spec", AGENT_SPECS)
def test_resume_post_start_trial_failure_exits_1(tmp_path, fake_btrfs_store, monkeypatch, capsys, agent_spec):
    """ADR-0016 D5 & ADR-0014 C2: a failed ``TrialRun`` exits 1 for both OpenHands and mini-swe-agent."""
    import_path, slot, tool_name, _secret, env = agent_spec
    source_dir = _seed_source_trial(
        tmp_path / "src", fake_btrfs_store, agent_import_path=import_path, agent_slot=slot, agent_env=env
    )
    msg = tmp_path / "assistant.json"
    msg.write_text(_assistant_tool_call_json(tool_name), encoding="utf-8")
    _stub_harbor_trial(
        monkeypatch,
        agent_slot=slot,
        rewards=None,
        exception_info=ExceptionInfo(
            exception_type="ValueError",
            exception_message="assistant message was not inserted",
            exception_traceback="",
            occurred_at=datetime.now(UTC),
        ),
    )

    code = main(
        [
            "resume",
            str(source_dir),
            "--step",
            "4",
            "--message-file",
            str(msg),
            "--trials-dir",
            str(tmp_path / "out"),
        ]
    )
    captured = capsys.readouterr()

    assert code == 1
    assert "rewards: none" in captured.out
    assert "ValueError" in captured.err
    assert "not inserted" in captured.err


@pytest.mark.parametrize(
    "raw",
    [
        pytest.param(None, id="missing-file"),
        pytest.param(b"\xff\xfe", id="invalid-utf8"),
        pytest.param(b"{bad json", id="bad-json"),
        pytest.param(b'{"role": "assistant", "content": "x", "p": NaN}', id="nan"),
        pytest.param(b'{"role": "assistant", "content": "x", "p": Infinity}', id="infinity"),
        pytest.param(b'{"role": "assistant", "content": "x", "p": -Infinity}', id="neg-infinity"),
        pytest.param(b'[{"role": "user", "content": "a"}]', id="json-array"),
        pytest.param(b'"hi"', id="bare-string"),
        pytest.param(b"plain text message", id="plain-text"),
        pytest.param(b'{"hint": true, "step": 2}', id="missing-role"),
        pytest.param(b'{"role": "system", "content": "hi"}', id="role-system"),
        pytest.param(b'{"role": "tool", "content": "hi"}', id="role-tool"),
        pytest.param(b'{"role": "Assistant", "content": "hi"}', id="role-capitalized"),
        pytest.param(b'{"role": "user"}', id="user-missing-content"),
        pytest.param(b'{"role": "user", "content": null}', id="user-null-content"),
        pytest.param(b'{"role": "user", "content": ["hi"]}', id="user-list-content"),
        pytest.param(b'{"role": "user", "content": 123}', id="user-number-content"),
        pytest.param(b'{"role": "user", "content": "\\ud800"}', id="user-lone-surrogate"),
        pytest.param(b'{"role": "assistant", "content": "x", "tool_calls": "bad"}', id="tc-not-list"),
        pytest.param(b'{"role": "assistant", "content": "x", "tool_calls": ["bad"]}', id="tc-item-not-obj"),
        pytest.param(
            b'{"role": "assistant", "tool_calls": [{"type": "function", "function": {"name": "t"}}]}',
            id="tc-missing-id",
        ),
        pytest.param(
            json.dumps(
                {
                    "role": "assistant",
                    "tool_calls": [{"id": "", "type": "function", "function": {"name": "t"}}],
                }
            ).encode("utf-8"),
            id="tc-empty-id",
        ),
        pytest.param(
            json.dumps(
                {
                    "role": "assistant",
                    "tool_calls": [{"id": "c1", "type": "other", "function": {"name": "t"}}],
                }
            ).encode("utf-8"),
            id="tc-bad-type",
        ),
        pytest.param(
            b'{"role": "assistant", "tool_calls": [{"id": "c1", "type": "function", "function": "t"}]}',
            id="tc-function-not-obj",
        ),
        pytest.param(
            json.dumps(
                {
                    "role": "assistant",
                    "tool_calls": [{"id": "c1", "type": "function", "function": {"name": ""}}],
                }
            ).encode("utf-8"),
            id="tc-empty-name",
        ),
    ],
)
def test_resume_refuses_invalid_message_file_before_start_with_exit_2(
    tmp_path, fake_podman, fake_btrfs_store, capsys, raw
):
    """ADR-0017 C3/C6: every invalid ``--message-file`` fails pre-flight with exit 2."""
    source_dir = _seed_source_trial(tmp_path / "src", fake_btrfs_store)
    before = _tree_hashes(source_dir)
    out_trials = tmp_path / "out"
    out_trials.mkdir()
    msg_path = tmp_path / "bad.json"
    if raw is not None:
        msg_path.write_bytes(raw)

    code = main(
        [
            "resume",
            str(source_dir),
            "--step",
            "2",
            "--message-file",
            str(msg_path),
            "--trials-dir",
            str(out_trials),
        ]
    )
    captured = capsys.readouterr()

    assert code == 2
    assert captured.out == ""
    assert "resume_message_file" in captured.err
    assert fake_podman.calls() == []
    assert list(out_trials.iterdir()) == []
    assert _tree_hashes(source_dir) == before


@pytest.mark.parametrize(
    ("setup_kwargs", "step"),
    [
        pytest.param({}, "0", id="step-zero"),
        pytest.param({}, "99", id="missing-step"),
        pytest.param({}, "3", id="uncaptured-step"),
        pytest.param({"swept": True}, "2", id="swept-trial"),
        pytest.param({"create_snapshots": False}, "2", id="missing-snapshot-on-disk"),
        pytest.param({"checkpoints": []}, "1", id="no-snapshot-source-trial"),
    ],
)
def test_resume_refuses_invalid_step_or_snapshot_state_with_exit_2(
    tmp_path, fake_podman, fake_btrfs_store, capsys, setup_kwargs, step
):
    """ADR-0016 C2 & C5: invalid step or unavailable snapshot fails pre-flight with exit 2."""
    source_dir = _seed_source_trial(tmp_path / "src", fake_btrfs_store, **setup_kwargs)
    before = _tree_hashes(source_dir)
    out_trials = tmp_path / "out"
    out_trials.mkdir()

    code = main(["resume", str(source_dir), "--step", step, "--trials-dir", str(out_trials)])
    captured = capsys.readouterr()

    assert code == 2
    assert captured.out == ""
    assert captured.err.startswith("sprout resume: ")
    assert fake_podman.calls() == []
    assert list(out_trials.iterdir()) == []
    assert _tree_hashes(source_dir) == before


@pytest.mark.parametrize("agent_spec", AGENT_SPECS)
def test_resume_records_absolute_source_trial_path(
    tmp_path, fake_btrfs_store, monkeypatch, capsys, agent_spec
):
    """ADR-0015 C9: relative parent path resolves to absolute; fork of a fork records its direct parent."""
    import_path, slot, _tool, _secret, env = agent_spec
    parent_dir = _seed_source_trial(
        tmp_path / "src",
        fake_btrfs_store,
        agent_import_path=import_path,
        agent_slot=slot,
        agent_env=env,
    )
    out_trials = tmp_path / "out"
    recorded = _stub_harbor_trial(monkeypatch, agent_slot=slot, rewards={"reward": 1.0})
    monkeypatch.chdir(tmp_path)

    code = main(["resume", "src/source-trial", "--step", "2", "--trials-dir", str(out_trials)])
    assert code == 0
    assert capsys.readouterr().err == ""
    assert recorded[-1].environment.kwargs["source_trial"] == str(parent_dir.resolve())

    # Fork of a fork: child's config.json carries an earlier grandparent source_trial;
    # resuming from child must record child's resolved absolute path, not grandparent's.
    child_dir = _seed_source_trial(
        tmp_path / "fork1",
        fake_btrfs_store,
        agent_import_path=import_path,
        agent_slot=slot,
        agent_env=env,
    )
    child_cfg = json.loads((child_dir / "config.json").read_text(encoding="utf-8"))
    child_cfg["environment"]["kwargs"].update(
        {
            "snapshot": "sprout-0123456789ab-0002-step-2",
            "source_run_id": "run-grandparent",
            "source_step": 2,
            "source_trial": str(parent_dir.resolve()),
        }
    )
    (child_dir / "config.json").write_text(json.dumps(child_cfg, indent=2), encoding="utf-8")

    code = main(["resume", "fork1/source-trial", "--step", "4", "--trials-dir", str(out_trials)])
    assert code == 0
    assert capsys.readouterr().err == ""
    assert recorded[-1].environment.kwargs["source_trial"] == str(child_dir.resolve())
    assert recorded[-1].environment.kwargs["source_trial"] != str(parent_dir.resolve())
