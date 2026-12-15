"""``sprout._run.sweep`` and ``sprout._run.reap`` helpers: Podman snapshot sweeps and duration/pid checks."""

from __future__ import annotations

import json
import os
from datetime import timedelta
from pathlib import Path

import pytest

import sprout
from sprout._run.journal import JournalWriter, journal_events
from sprout._run.reap import _pid_alive, parse_duration
from sprout._run.sweep import journal_snapshots, snapshot_deleter, sweep, sweep_async
from tests.support.tools import FakeBtrfs, FakeFindmnt

SANDBOX = "sprout-000000000009"
SNAPSHOTS = ["sprout-000000000009-0001", "sprout-000000000009-0002", "sprout-000000000009-0003-final"]
DEAD_PID = 999_999_999


def podman_journal(path: Path, *, store: Path | None, snapshot_ids: list[str]) -> Path:
    """The journal of a podman run in ``store``, or in no store it names, that recorded ``snapshot_ids``."""
    with JournalWriter(path, run_id="run-1") as journal:
        located = {"store": str(store)} if store else {}
        journal.emit("sandbox.created", sandbox_id=SANDBOX, backend="podman", image="image", **located)
        for step, snapshot_id in enumerate(snapshot_ids, 1):
            journal.emit("checkpoint.captured", step=step, snapshot_id=snapshot_id, reason="captured")
    return path


def snapshot_subvolumes(store: Path, *snapshot_ids: str) -> None:
    for snapshot_id in snapshot_ids:
        (store / "snapshots" / snapshot_id).mkdir(parents=True)
        (store / "snapshots" / (snapshot_id + ".json")).write_text("{}")


def snapshots_left(store: Path) -> list[str]:
    """The names in the store's ``snapshots`` directory: subvolumes and their configs."""
    return sorted(path.name for path in (store / "snapshots").iterdir())


def last_record(journal: Path) -> dict:
    return journal_events(journal)[-1]


def test_journal_snapshots_reads_a_trial_directory_or_a_jsonl_file(tmp_path, fake_btrfs_store):
    trial_dir = tmp_path / "trial-1"
    journal = podman_journal(
        trial_dir / "agent" / "trajectory.jsonl", store=fake_btrfs_store, snapshot_ids=SNAPSHOTS
    )

    from_dir = journal_snapshots(trial_dir)
    from_file = journal_snapshots(journal)

    assert from_dir == from_file
    assert (from_dir.path, from_dir.ids, from_dir.backend, from_dir.store, from_dir.swept) == (
        journal,
        tuple(SNAPSHOTS),
        "podman",
        str(fake_btrfs_store),
        False,
    )


def test_a_sweep_deletes_the_snapshots_of_a_podman_journal_from_its_store_and_marks_the_journal(
    tmp_path, fake_btrfs: FakeBtrfs, fake_btrfs_store
):
    """A snapshot that is already gone counts as deleted."""
    journal = podman_journal(tmp_path / "run.jsonl", store=fake_btrfs_store, snapshot_ids=SNAPSHOTS)
    snapshot_subvolumes(fake_btrfs_store, *SNAPSHOTS[:2])

    found = journal_snapshots(journal)
    delete = snapshot_deleter(found.backend, found.store)
    assert callable(delete)
    counts = sweep(found, delete)

    assert counts == (3, 0)
    assert snapshots_left(fake_btrfs_store) == []
    assert journal_snapshots(journal).swept is True
    assert last_record(journal) == {
        "v": 2, "type": "snapshots.swept", "seq": 5, "run_id": "sweep", "agent_id": "sweep",
        "backend": "podman", "deleted": 3, "failed": 0,
    }  # fmt: skip


def test_a_sweep_of_a_killed_runs_torn_journal_keeps_the_journal_a_file_of_whole_records(
    tmp_path, fake_btrfs_store
):
    """Glued to the torn tail, the marker would make one corrupt line. The marker carries the tail instead."""
    journal = podman_journal(tmp_path / "run.jsonl", store=fake_btrfs_store, snapshot_ids=SNAPSHOTS[:2])
    snapshot_subvolumes(fake_btrfs_store, *SNAPSHOTS[:2])
    with journal.open("a") as stream:
        stream.write('{"v": 2, "type": "tool.finished", "output": "cut off')

    found = journal_snapshots(journal)
    delete = snapshot_deleter(found.backend, found.store)
    assert callable(delete)
    sweep(found, delete)

    lines = journal.read_bytes().splitlines(keepends=True)
    assert [json.loads(line)["type"] for line in lines] == [
        "sandbox.created",
        "checkpoint.captured",
        "checkpoint.captured",
        "snapshots.swept",
    ]
    assert (
        lines[-1].endswith(b"\n"),
        json.loads(lines[-1])["torn_tail"],
        snapshots_left(fake_btrfs_store),
    ) == (
        True,
        '{"v": 2, "type": "tool.finished", "output": "cut off',
        [],
    )


def test_a_podman_journal_that_names_no_store_returns_the_reason():
    reason = snapshot_deleter("podman", None)

    assert reason == (
        "a podman run whose journal does not name its store; pass --store <dir> "
        "(the store its subvolumes live in)"
    )


def test_a_non_podman_backend_is_refused():
    assert snapshot_deleter("microvm", None) == "a microvm run; no way to delete its snapshots is known here"


def test_a_store_that_is_not_a_btrfs_store_is_refused(fake_findmnt: FakeFindmnt, fake_btrfs_store):
    fake_findmnt.report(fstype="ext4", options="rw,relatime")

    reason = snapshot_deleter("podman", str(fake_btrfs_store))

    assert reason == (
        "a podman run: store %s is on ext4 mounted with rw,relatime; the podman backend needs btrfs "
        "mounted with user_subvol_rm_allowed (sudo ops/btrfs_store.sh <mount point> <image file> <size>)"
        % fake_btrfs_store.resolve()
    )


def test_a_snapshot_that_fails_to_delete_is_counted(
    tmp_path, capsys, fake_btrfs: FakeBtrfs, fake_btrfs_store
):
    journal = podman_journal(tmp_path / "run.jsonl", store=fake_btrfs_store, snapshot_ids=SNAPSHOTS[:2])
    snapshot_subvolumes(fake_btrfs_store, *SNAPSHOTS[:2])
    fake_btrfs.fail("delete")

    found = journal_snapshots(journal)
    delete = snapshot_deleter(found.backend, found.store)
    assert callable(delete)
    counts = sweep(found, delete)

    assert counts == (0, 2)
    assert (last_record(journal)["deleted"], last_record(journal)["failed"]) == (0, 2)
    assert SNAPSHOTS[0] in capsys.readouterr().err


@pytest.mark.parametrize(
    "text, expected",
    [
        ("30s", timedelta(seconds=30)),
        ("15m", timedelta(minutes=15)),
        ("24h", timedelta(hours=24)),
        ("7d", timedelta(days=7)),
    ],
)
def test_parse_duration_parses_each_unit(text, expected):
    assert parse_duration(text) == expected


def test_parse_duration_refuses_unknown_text():
    with pytest.raises(ValueError, match="bad duration"):
        parse_duration("forever")


def test_pid_alive_distinguishes_live_dead_and_unknown_pids():
    assert _pid_alive(os.getpid()) is True
    assert _pid_alive(DEAD_PID) is False
    assert _pid_alive(None) is True


@pytest.mark.anyio
async def test_sweep_async_deletes_snapshots_inside_a_running_event_loop(
    tmp_path, fake_btrfs: FakeBtrfs, fake_btrfs_store
):
    """C8: ``sweep_async`` awaits btrfs deletion on the active loop and preserves torn journal tails."""
    journal = podman_journal(tmp_path / "run.jsonl", store=fake_btrfs_store, snapshot_ids=SNAPSHOTS)
    snapshot_subvolumes(fake_btrfs_store, *SNAPSHOTS[:2])
    with journal.open("a") as stream:
        stream.write('{"v": 2, "type": "tool.finished", "output": "cut')

    found = journal_snapshots(journal)
    counts = await sweep_async(found, fake_btrfs_store)

    assert counts == (3, 0)
    assert snapshots_left(fake_btrfs_store) == []
    assert journal_snapshots(journal).swept is True
    assert last_record(journal) == {
        "v": 2,
        "type": "snapshots.swept",
        "seq": 5,
        "run_id": "sweep",
        "agent_id": "sweep",
        "backend": "podman",
        "deleted": 3,
        "failed": 0,
        "torn_tail": '{"v": 2, "type": "tool.finished", "output": "cut',
    }
    assert any(call[:2] == ["subvolume", "delete"] for call in fake_btrfs.calls())


@pytest.mark.anyio
async def test_sweep_retry_deletes_remaining_snapshot_after_transient_failure(
    tmp_path, fake_btrfs: FakeBtrfs, fake_btrfs_store
):
    """UC-1/D6 regression: a failed async sweep does not mark the journal swept, so retry deletes it."""
    journal = podman_journal(tmp_path / "run.jsonl", store=fake_btrfs_store, snapshot_ids=SNAPSHOTS[:1])
    snapshot_subvolumes(fake_btrfs_store, SNAPSHOTS[0])

    fake_btrfs.fail("delete")
    first = await sprout.sweep(journal)
    assert (first.deleted, first.failed, first.already_swept) == (0, 1, False)
    assert (fake_btrfs_store / "snapshots" / SNAPSHOTS[0]).is_dir()
    assert journal_snapshots(journal).swept is False
    assert (await sprout.list_snapshots(journal)).swept is False

    fake_btrfs.fail()
    second = await sprout.sweep(journal)
    assert (second.deleted, second.failed, second.already_swept) == (1, 0, False)
    assert snapshots_left(fake_btrfs_store) == []
    assert journal_snapshots(journal).swept is True

    third = await sprout.sweep(journal)
    assert (third.deleted, third.failed, third.already_swept) == (0, 0, True)
    assert sum(call[:2] == ["subvolume", "delete"] for call in fake_btrfs.calls()) == 2


@pytest.mark.anyio
async def test_sweep_retry_deletes_remaining_image_config_after_unlink_failure(
    tmp_path, monkeypatch, fake_btrfs: FakeBtrfs, fake_btrfs_store
):
    """UC-1/D6 regression: retry after JSON unlink failure removes the JSON before marking swept."""
    journal = podman_journal(tmp_path / "run.jsonl", store=fake_btrfs_store, snapshot_ids=SNAPSHOTS[:1])
    snapshot_subvolumes(fake_btrfs_store, SNAPSHOTS[0])
    sub = fake_btrfs_store / "snapshots" / SNAPSHOTS[0]
    cfg = sub.with_name(sub.name + ".json")

    real_unlink = Path.unlink

    def fail_cfg_unlink(path: Path, *args, **kwargs):
        if path == cfg:
            raise PermissionError("temporary unlink failure")
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_cfg_unlink)
    first = await sprout.sweep(journal)
    assert (first.deleted, first.failed, first.already_swept) == (0, 1, False)
    assert not sub.exists()
    assert cfg.exists()
    assert journal_snapshots(journal).swept is False
    assert (await sprout.list_snapshots(journal)).swept is False

    monkeypatch.setattr(Path, "unlink", real_unlink)
    second = await sprout.sweep(journal)
    assert (second.deleted, second.failed, second.already_swept) == (1, 0, False)
    assert not sub.exists()
    assert not cfg.exists()
    assert snapshots_left(fake_btrfs_store) == []
    assert journal_snapshots(journal).swept is True
    assert (await sprout.list_snapshots(journal)).swept is True

    third = await sprout.sweep(journal)
    assert (third.deleted, third.failed, third.already_swept) == (0, 0, True)
    assert not sub.exists()
    assert not cfg.exists()
