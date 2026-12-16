"""ADR-0012 UC-2 (C8) & UC-7 (C13): ``sprout snapshots`` CLI tests."""

from __future__ import annotations

import json
from pathlib import Path

from sprout._run.journal import JournalWriter
from sprout.cli import main


def _seed_trial(
    base_dir: Path,
    store: Path,
    *,
    checkpoints: list[dict[str, object]],
    create_snapshots: set[str] | None = None,
    swept: bool = False,
) -> Path:
    trial_dir = base_dir / "trial-1"
    journal_file = trial_dir / "agent" / "trajectory.jsonl"
    with JournalWriter(journal_file, run_id="run-1") as journal:
        journal.emit(
            "sandbox.created",
            sandbox_id="sprout-0123456789ab",
            backend="podman",
            image="python:3.11-slim",
            store=str(store),
        )
        journal.emit("run.started", slot="openhands-sdk", model="openai/m")
        for ckpt in checkpoints:
            journal.emit("checkpoint.captured", disk_only=True, source="gateway", **ckpt)
            sid = str(ckpt.get("snapshot_id") or "")
            if sid and (create_snapshots is None or sid in create_snapshots):
                (store / "snapshots" / sid).mkdir(parents=True, exist_ok=True)
                (store / "snapshots" / (sid + ".json")).write_text("{}", encoding="utf-8")
        journal.emit("run.finished", status="completed")
        if swept:
            journal.emit("snapshots.swept", backend="podman", deleted=len(checkpoints), failed=0)
    return trial_dir


def test_snapshots_lists_steps_ids_resumability_and_step_numbering_note(tmp_path, fake_btrfs_store, capsys):
    """ADR-0012 UC-2 (C8): prints SPROUT step, snapshot ID, resumable status, and Harbor step note."""
    trial_dir = _seed_trial(
        tmp_path,
        fake_btrfs_store,
        checkpoints=[
            {"step": 1, "snapshot_id": "sprout-0123456789ab-0001-step-1", "captured": True, "final": False},
            {"step": 2, "snapshot_id": "sprout-0123456789ab-0002-step-2", "captured": True, "final": False},
            {"step": 3, "snapshot_id": "", "captured": False, "reason": "failed", "final": False},
            {"step": 4, "snapshot_id": "sprout-0123456789ab-0004-step-4", "captured": True, "final": True},
        ],
        create_snapshots={"sprout-0123456789ab-0001-step-1", "sprout-0123456789ab-0002-step-2"},
    )

    code = main(["snapshots", str(trial_dir)])
    captured = capsys.readouterr()

    assert code == 0
    assert captured.err == ""
    assert "SPROUT step != Harbor trajectory.json step_id" in captured.out
    assert "sprout-0123456789ab-0001-step-1" in captured.out
    assert "sprout-0123456789ab-0002-step-2" in captured.out
    assert "sprout-0123456789ab-0004-step-4" in captured.out
    assert "2/4 resumable" in captured.out
    assert "present" in captured.out
    assert "missing" in captured.out
    assert "failed" in captured.out


def test_snapshots_accepts_journal_path_store_override_and_json(tmp_path, fake_btrfs_store, capsys):
    other_store = tmp_path / "other-store"
    (other_store / "snapshots" / "sprout-0123456789ab-0001-step-1").mkdir(parents=True)
    (other_store / "snapshots" / "sprout-0123456789ab-0001-step-1.json").write_text("{}", encoding="utf-8")
    trial_dir = _seed_trial(
        tmp_path,
        fake_btrfs_store,
        checkpoints=[
            {"step": 1, "snapshot_id": "sprout-0123456789ab-0001-step-1", "captured": True, "final": True},
        ],
        create_snapshots=set(),
    )
    journal_file = trial_dir / "agent" / "trajectory.jsonl"

    code = main(["snapshots", str(journal_file), "--store", str(other_store), "--json"])
    payload = json.loads(capsys.readouterr().out)

    assert code == 0
    assert payload["trial_dir"] is None
    assert payload["journal_path"] == str(journal_file.resolve())
    assert payload["store"] == str(other_store.resolve())
    assert "SPROUT step != Harbor trajectory.json step_id" in payload["step_numbering_note"]
    assert payload["snapshots"] == [
        {
            "step": 1,
            "snapshot_id": "sprout-0123456789ab-0001-step-1",
            "resumable": True,
            "captured": True,
            "final": True,
            "store_status": "present",
            "reason": "captured",
        }
    ]


def test_snapshots_on_no_snapshot_trial_exits_zero_and_reports_none(tmp_path, fake_btrfs_store, capsys):
    """ADR-0012 UC-7 (C13): a trial run with snapshots disabled exits 0 and says no resumable snapshot."""
    trial_dir = _seed_trial(tmp_path, fake_btrfs_store, checkpoints=[])

    code = main(["snapshots", str(trial_dir)])
    captured = capsys.readouterr()

    assert code == 0
    assert captured.err == ""
    assert "SPROUT step != Harbor trajectory.json step_id" in captured.out
    assert "No resumable snapshots recorded" in captured.out


def test_snapshots_on_swept_trial_reports_swept_and_not_resumable(tmp_path, fake_btrfs_store, capsys):
    trial_dir = _seed_trial(
        tmp_path,
        fake_btrfs_store,
        checkpoints=[
            {"step": 1, "snapshot_id": "sprout-0123456789ab-0001-step-1", "captured": True, "final": True},
        ],
        swept=True,
    )

    code = main(["snapshots", str(trial_dir)])
    out = capsys.readouterr().out

    assert code == 0
    assert "0/1 resumable" in out
    assert "swept" in out


def test_snapshots_missing_target_exits_2(tmp_path, capsys):
    code = main(["snapshots", str(tmp_path / "no-such-trial")])
    captured = capsys.readouterr()

    assert code == 2
    assert captured.out == ""
    assert "trial journal not found" in captured.err
