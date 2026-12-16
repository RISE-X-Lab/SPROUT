"""ADR-0012 UC-5 (C11) & UC-5a: ``sprout doctor``, ``sprout sweep``, and ``sprout reap`` CLI tests."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

import sprout
from sprout._run.journal import JournalWriter
from sprout._run.reap import PodmanClient, reap_sandboxes
from sprout._run.sweep import journal_snapshots
from sprout.cli import main
from tests.support.tools import FakeBtrfs, FakeFindmnt, FakePodman, ManagedContainer, ManagedNetwork

DEAD_PID = 999_999_999
PODMAN_VERSION = "#!/bin/sh\necho 'podman version 9.9.9'\n"


def _podman_script(path: Path, body: str = PODMAN_VERSION) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)
    return path


def _seed_sweep_trial(base_dir: Path, store: Path, name: str, snapshot_ids: list[str]) -> Path:
    trial_dir = base_dir / name
    with JournalWriter(trial_dir / "agent" / "trajectory.jsonl", run_id=f"run-{name}") as journal:
        journal.emit(
            "sandbox.created",
            sandbox_id="sprout-000000000009",
            backend="podman",
            image="python:3.11-slim",
            store=str(store),
        )
        for step, sid in enumerate(snapshot_ids, 1):
            journal.emit("checkpoint.captured", step=step, snapshot_id=sid, captured=True, reason="captured")
            (store / "snapshots" / sid).mkdir(parents=True, exist_ok=True)
            (store / "snapshots" / (sid + ".json")).write_text("{}", encoding="utf-8")
    return trial_dir


def _seed_sandbox_traces(store: Path, name: str, *, mtime: float | None = None) -> None:
    rootfs = store / "sandboxes" / name
    rootfs.mkdir(parents=True, exist_ok=True)
    (store / "sandboxes" / (name + ".json")).write_text("{}", encoding="utf-8")
    (store / "run" / name).mkdir(parents=True, exist_ok=True)
    if mtime is not None:
        os.utime(rootfs, (mtime, mtime))


def test_doctor_passes_without_runtime_and_prints_json_or_text(tmp_path, fake_btrfs_store, capsys):
    """ADR-0012 UC-5 (C11): ``sprout doctor`` checks podman, store, and keyring without sprout-runtime."""
    podman = _podman_script(tmp_path / "opt" / "podman")

    code = main(["doctor", "--podman-bin", str(podman), "--store", str(fake_btrfs_store)])
    out = capsys.readouterr().out

    assert code == 0
    assert "podman" in out and "store" in out and "keyring" in out
    assert "runtime" not in out

    json_code = main(["doctor", "--json", "--podman-bin", str(podman), "--store", str(fake_btrfs_store)])
    payload = json.loads(capsys.readouterr().out)

    assert json_code == 0
    assert set(payload["checks"]) == {"podman", "store", "keyring"}
    assert payload["checks"]["podman"]["status"] == "ok"
    assert payload["checks"]["store"]["status"] == "ok"


def test_doctor_exits_1_when_a_check_fails(tmp_path, fake_btrfs_store, fake_findmnt: FakeFindmnt, capsys):
    fake_findmnt.report(fstype="ext4", options="rw,relatime")

    code = main(
        ["doctor", "--podman-bin", str(tmp_path / "missing-podman"), "--store", str(fake_btrfs_store)]
    )
    out = capsys.readouterr().out

    assert code == 1
    assert "fail" in out


def test_sweep_is_dry_run_by_default_and_deletes_with_yes(
    tmp_path, fake_btrfs: FakeBtrfs, fake_btrfs_store, capsys
):
    """ADR-0012 UC-5 (C11): ``sprout sweep`` defaults to dry run and deletes only with ``--yes``."""
    sids = ["sprout-000000000009-0001", "sprout-000000000009-0002"]
    trial_dir = _seed_sweep_trial(tmp_path, fake_btrfs_store, "t1", sids)

    dry_code = main(["sweep", str(trial_dir)])
    dry_out = capsys.readouterr().out

    assert dry_code == 0
    assert "would delete 2 snapshot(s)" in dry_out
    assert all((fake_btrfs_store / "snapshots" / sid).is_dir() for sid in sids)
    assert journal_snapshots(trial_dir).swept is False
    assert fake_btrfs.calls() == []

    yes_code = main(["sweep", str(trial_dir), "--yes"])
    yes_out = capsys.readouterr().out

    assert yes_code == 0
    assert "deleted 2, failed 0" in yes_out
    assert list((fake_btrfs_store / "snapshots").iterdir()) == []
    assert journal_snapshots(trial_dir).swept is True

    again_code = main(["sweep", str(trial_dir), "--yes"])
    assert again_code == 0
    assert "already swept" in capsys.readouterr().out


def test_sweep_missing_target_exits_2_and_delete_failure_exits_1(
    tmp_path, fake_btrfs: FakeBtrfs, fake_btrfs_store, capsys
):
    missing_code = main(["sweep", str(tmp_path / "missing")])
    assert missing_code == 2
    assert "trial journal not found" in capsys.readouterr().err

    trial_dir = _seed_sweep_trial(tmp_path, fake_btrfs_store, "t-fail", ["sprout-000000000009-0001"])
    fake_btrfs.fail("delete")

    fail_code = main(["sweep", str(trial_dir), "--yes"])
    captured = capsys.readouterr()

    assert fail_code == 1
    assert "deleted 0, failed 1" in captured.out
    assert journal_snapshots(trial_dir).swept is False


def test_reap_reclaims_only_dead_owner_sandboxes_and_preserves_live_unknown_and_snapshots(
    fake_podman: FakePodman, fake_btrfs_store, capsys
):
    """UC-5a & PR #8: reclaim dead-owner container and network+rootfs, keep live, unknown, and snapshots."""
    dead_ctr = "sprout-dead00000001"
    dead_net_only = "sprout-dead00000002"
    live_ctr = "sprout-live00000003"
    unknown_ctr = "sprout-unkn00000004"
    unknown_rootfs = "sprout-unkn00000005"
    created_ts = int(datetime.now(UTC).timestamp())
    created_iso = datetime.now(UTC).isoformat()

    for name in (dead_ctr, dead_net_only, live_ctr, unknown_ctr, unknown_rootfs):
        _seed_sandbox_traces(fake_btrfs_store, name)

    fake_podman.containers_exist(
        ManagedContainer(name=dead_ctr, store=fake_btrfs_store, created=created_ts, pid=DEAD_PID),
        ManagedContainer(name=live_ctr, store=fake_btrfs_store, created=created_ts, pid=os.getpid()),
        ManagedContainer(name=unknown_ctr, store=fake_btrfs_store, created=created_ts, pid=None),
    )
    fake_podman.networks_exist(
        ManagedNetwork(name=dead_ctr, store=fake_btrfs_store, created=created_iso, pid=DEAD_PID),
        ManagedNetwork(name=dead_net_only, store=fake_btrfs_store, created=created_iso, pid=DEAD_PID),
        ManagedNetwork(name=live_ctr, store=fake_btrfs_store, created=created_iso, pid=os.getpid()),
    )

    snapshot_dir = fake_btrfs_store / "snapshots" / "sprout-ac280c609e96-0001-step-1"
    snapshot_dir.mkdir(parents=True)
    snapshot_cfg = fake_btrfs_store / "snapshots" / "sprout-ac280c609e96-0001-step-1.json"
    snapshot_cfg.write_text("{}", encoding="utf-8")

    dry_code = main(["reap", "--dry-run", "--store", str(fake_btrfs_store)])
    dry_out = capsys.readouterr().out

    assert dry_code == 0
    assert f"would reclaim  {dead_ctr}" in dry_out
    assert f"would reclaim  {dead_net_only}" in dry_out
    assert f"kept           {live_ctr}" in dry_out
    assert f"kept           {unknown_ctr}" in dry_out
    assert f"kept           {unknown_rootfs}" in dry_out
    assert (fake_btrfs_store / "sandboxes" / dead_ctr).is_dir()
    assert (fake_btrfs_store / "sandboxes" / dead_net_only).is_dir()

    reap_code = main(["reap", "--store", str(fake_btrfs_store)])
    reap_out = capsys.readouterr().out

    assert reap_code == 0
    assert "Reaped 2, failed 0, kept 3." in reap_out
    assert not (fake_btrfs_store / "sandboxes" / dead_ctr).exists()
    assert not (fake_btrfs_store / "sandboxes" / dead_net_only).exists()
    assert not (fake_btrfs_store / "run" / dead_ctr).exists()
    assert not (fake_btrfs_store / "run" / dead_net_only).exists()
    assert (fake_btrfs_store / "sandboxes" / live_ctr).is_dir()
    assert (fake_btrfs_store / "sandboxes" / unknown_ctr).is_dir()
    assert (fake_btrfs_store / "sandboxes" / unknown_rootfs).is_dir()
    assert snapshot_dir.is_dir() and snapshot_cfg.is_file()


def test_reap_older_than_reclaims_old_unknown_but_keeps_young_unknown_and_old_live(
    fake_podman: FakePodman, fake_btrfs_store, capsys
):
    now = datetime.now(UTC)
    old_ts = int((now - timedelta(hours=3)).timestamp())
    young_ts = int((now - timedelta(minutes=5)).timestamp())

    old_unknown = "sprout-oldunkn00001"
    young_unknown = "sprout-newunkn00002"
    old_live = "sprout-oldlive00003"
    _seed_sandbox_traces(fake_btrfs_store, old_unknown, mtime=old_ts)
    _seed_sandbox_traces(fake_btrfs_store, young_unknown, mtime=young_ts)
    _seed_sandbox_traces(fake_btrfs_store, old_live, mtime=old_ts)
    fake_podman.containers_exist(
        ManagedContainer(name=old_live, store=fake_btrfs_store, created=old_ts, pid=os.getpid()),
    )

    code = main(["reap", "--older-than", "1h", "--store", str(fake_btrfs_store)])
    out = capsys.readouterr().out

    assert code == 0
    assert "Reaped 1, failed 0, kept 2." in out
    assert not (fake_btrfs_store / "sandboxes" / old_unknown).exists()
    assert (fake_btrfs_store / "sandboxes" / young_unknown).is_dir()
    assert (fake_btrfs_store / "sandboxes" / old_live).is_dir()


def test_reap_bad_duration_exits_2_and_delete_failure_exits_1(
    fake_podman: FakePodman, fake_btrfs_store, capsys
):
    bad_code = main(["reap", "--older-than", "forever", "--store", str(fake_btrfs_store)])
    assert bad_code == 2
    assert "bad duration" in capsys.readouterr().err

    dead_ctr = "sprout-fail00000001"
    _seed_sandbox_traces(fake_btrfs_store, dead_ctr)
    fake_podman.containers_exist(
        ManagedContainer(name=dead_ctr, store=fake_btrfs_store, created=1_700_000_000, pid=DEAD_PID)
    )
    fake_podman.fail("rm")

    fail_code = main(["reap", "--store", str(fake_btrfs_store)])
    out = capsys.readouterr().out

    assert fail_code == 1
    assert "Reaped 0, failed 1, kept 0." in out


def test_reap_keeps_live_sandbox_when_podman_listing_fails_and_when_inspect_shows_live_owner(
    tmp_path, fake_podman: FakePodman, fake_btrfs_store, monkeypatch, capsys
):
    """UC-5a / ADR-0012 E23 regression (A): failed listings or live inspect PID never force-remove owner."""
    sid = "sprout-000000000012"
    old_ts = 1_700_000_000
    _seed_sandbox_traces(fake_btrfs_store, sid, mtime=old_ts)
    snap = fake_btrfs_store / "snapshots" / f"{sid}-0001-step-1"
    snap.mkdir(parents=True)
    fake_podman.containers_exist(
        ManagedContainer(name=sid, store=fake_btrfs_store, created=old_ts, pid=os.getpid())
    )
    fake_podman.networks_exist(
        ManagedNetwork(name=sid, store=fake_btrfs_store, created="2023-11-14T22:13:20Z", pid=os.getpid())
    )
    proxy = _podman_script(
        tmp_path / "podman-list-fail",
        '#!/bin/sh\ncase "$1 $2" in ps*|"network ls") echo "lookup failed" >&2; exit 125;; esac\n'
        'exec podman "$@"\n',
    )

    code = main(["reap", "--store", str(fake_btrfs_store), "--older-than", "1h", "--podman-bin", str(proxy)])
    captured = capsys.readouterr()

    assert code == 1
    assert "inventory failed" in captured.err
    assert ["rm", "-f", sid] not in fake_podman.calls()
    assert "network" in PodmanClient(stores=[str(fake_btrfs_store)]).leftovers(sid)
    assert (fake_btrfs_store / "sandboxes" / sid).is_dir()
    assert snap.is_dir()

    # Even if a planned entry appears ownerless, inspect's live PID protects container, network, and rootfs.
    monkeypatch.setattr(
        PodmanClient,
        "list_sandboxes",
        lambda self: [{"id": sid, "created_at": "2023-11-14T22:13:20+00:00", "names": [], "pid": None}],
    )
    result = reap_sandboxes(store=fake_btrfs_store, older_than=timedelta(hours=1))

    assert result.deleted == ()
    assert result.failed == ()
    assert [(e.sandbox_id, e.pid) for e in result.kept] == [(sid, os.getpid())]
    assert ["rm", "-f", sid] not in fake_podman.calls()
    assert "network" in PodmanClient(stores=[str(fake_btrfs_store)]).leftovers(sid)
    assert (fake_btrfs_store / "sandboxes" / sid).is_dir()
    assert snap.is_dir()


def test_reap_reports_failure_and_exits_1_when_network_exists_probe_fails(
    tmp_path, fake_podman: FakePodman, fake_btrfs_store, capsys
):
    """UC-5 / UC-5a regression (B): non-absent ``network exists`` error marks cleanup failed and exits 1."""
    sid = "sprout-000000000012"
    old_ts = 1_700_000_000
    _seed_sandbox_traces(fake_btrfs_store, sid, mtime=old_ts)
    snap = fake_btrfs_store / "snapshots" / f"{sid}-0001-step-1"
    snap.mkdir(parents=True)
    fake_podman.containers_exist(
        ManagedContainer(name=sid, store=fake_btrfs_store, created=old_ts, pid=DEAD_PID)
    )
    fake_podman.networks_exist(
        ManagedNetwork(name=sid, store=fake_btrfs_store, created="2023-11-14T22:13:20Z", pid=DEAD_PID)
    )
    proxy = _podman_script(
        tmp_path / "podman-net-exists-fail",
        '#!/bin/sh\ncase "$1 $2" in "network exists") echo "lookup failed" >&2; exit 125;; esac\n'
        'exec podman "$@"\n',
    )

    code = main(["reap", "--store", str(fake_btrfs_store), "--podman-bin", str(proxy)])
    captured = capsys.readouterr()

    assert code == 1
    assert f"failed         {sid}" in captured.out
    assert "Reaped 0, failed 1, kept 0." in captured.out
    assert "lookup failed" in captured.err
    assert "network" in PodmanClient(stores=[str(fake_btrfs_store)]).leftovers(sid)
    assert snap.is_dir()


def test_sweep_wrong_store_keeps_journal_retryable_and_later_sweep_with_recorded_store_deletes(
    tmp_path, fake_btrfs: FakeBtrfs, fake_btrfs_store, capsys
):
    """UC-5 / ADR-0016 D6 regression (E): wrong ``--store`` refuses while snapshots stay in recorded store."""
    import asyncio

    store_a = fake_btrfs_store
    store_b = tmp_path / "store-b"
    store_b.mkdir()
    sids = ["sprout-000000000009-0001", "sprout-000000000009-0002", "sprout-000000000009-0003"]
    trial_dir = _seed_sweep_trial(tmp_path, store_a, "t-store", sids)

    with pytest.raises(sprout.SproutError, match="still holds 3 snapshot"):
        asyncio.run(sprout.sweep(trial_dir, store=store_b))

    wrong_code = main(["sweep", str(trial_dir), "--store", str(store_b), "--yes"])
    wrong_err = capsys.readouterr().err

    assert wrong_code == 2
    assert "still holds 3 snapshot" in wrong_err
    assert journal_snapshots(trial_dir).swept is False
    assert all((store_a / "snapshots" / sid).is_dir() for sid in sids)
    assert fake_btrfs.calls() == []

    # Partial failure on the recorded store keeps retries working and still blocks a wrong-store sweep.
    fake_btrfs.fail("delete")
    partial_code = main(["sweep", str(trial_dir), "--store", str(store_a), "--yes"])
    assert partial_code == 1
    capsys.readouterr()
    assert journal_snapshots(trial_dir).swept is False

    fake_btrfs.fail()
    retry_code = main(["sweep", str(trial_dir), "--store", str(store_a), "--yes"])
    retry_out = capsys.readouterr().out

    assert retry_code == 0
    assert "deleted 3, failed 0" in retry_out
    assert journal_snapshots(trial_dir).swept is True
    assert list((store_a / "snapshots").iterdir()) == []


def test_reap_explicit_store_limits_orphan_rootfs_scan_to_that_store(
    tmp_path, fake_podman: FakePodman, fake_btrfs_store, capsys
):
    """UC-5 / ADR-0012 E23 regression (F): explicit ``--store A`` never scans orphan rootfs in store B."""
    store_a = fake_btrfs_store
    store_b = tmp_path / "store-b"
    old_ts = 1_700_000_000
    orphan_a = "sprout-000000000013"
    orphan_b = "sprout-000000000012"
    live_b = "sprout-000000000011"
    _seed_sandbox_traces(store_a, orphan_a, mtime=old_ts)
    _seed_sandbox_traces(store_b, orphan_b, mtime=old_ts)
    fake_podman.containers_exist(
        ManagedContainer(name=live_b, store=store_b, created=old_ts, pid=os.getpid())
    )
    fake_podman.networks_exist(
        ManagedNetwork(name=live_b, store=store_b, created="2023-11-14T22:13:20Z", pid=os.getpid())
    )

    code = main(["reap", "--store", str(store_a), "--older-than", "1h"])
    out = capsys.readouterr().out

    assert code == 0
    assert "Reaped 1, failed 0, kept 0." in out
    assert live_b not in out
    assert not (store_a / "sandboxes" / orphan_a).exists()
    assert (store_b / "sandboxes" / orphan_b).is_dir()
    assert ["rm", "-f", live_b] not in fake_podman.calls()


def test_reap_explicit_store_skips_other_store_dead_containers_and_networks_in_preview_and_run(
    tmp_path, fake_podman: FakePodman, fake_btrfs_store, capsys
):
    """UC-5 / UC-5a regression (F): explicit ``--store A`` leaves store B's dead sandboxes untouched."""
    store_a = fake_btrfs_store
    store_b = tmp_path / "store-b"
    dead_ctr_b = "sprout-000000000014"
    dead_net_b = "sprout-000000000015"
    old_ts = 1_700_000_000
    for sid in (dead_ctr_b, dead_net_b):
        _seed_sandbox_traces(store_b, sid, mtime=old_ts)
    fake_podman.containers_exist(
        ManagedContainer(name=dead_ctr_b, store=store_b, created=old_ts, pid=DEAD_PID),
    )
    fake_podman.networks_exist(
        ManagedNetwork(name=dead_ctr_b, store=store_b, created="2023-11-14T22:13:20Z", pid=DEAD_PID),
        ManagedNetwork(name=dead_net_b, store=store_b, created="2023-11-14T22:13:20Z", pid=DEAD_PID),
    )

    # Empty store A: neither dry-run nor execution plans or deletes store B's sandboxes.
    for argv in (["reap", "--store", str(store_a), "--dry-run"], ["reap", "--store", str(store_a)]):
        code = main(argv)
        out = capsys.readouterr().out
        assert code == 0
        assert "No managed sandboxes found." in out
        assert dead_ctr_b not in out and dead_net_b not in out
        assert (store_b / "sandboxes" / dead_ctr_b).is_dir()
        assert (store_b / "sandboxes" / dead_net_b).is_dir()
        assert ["rm", "-f", dead_ctr_b] not in fake_podman.calls()
        assert ["network", "rm", dead_ctr_b] not in fake_podman.calls()
        assert ["network", "rm", dead_net_b] not in fake_podman.calls()

    # Verify via PodmanClient.leftovers that B's container, both networks, and both rootfs still exist.
    client_b = PodmanClient(stores=[str(store_b)])
    assert client_b.leftovers(dead_ctr_b) == ["container", "network", f"rootfs in {store_b.resolve()}"]
    assert client_b.leftovers(dead_net_b) == ["network", f"rootfs in {store_b.resolve()}"]

    # When store B itself is selected, both dead sandboxes in B are reclaimed cleanly.
    reap_b_code = main(["reap", "--store", str(store_b)])
    reap_b_out = capsys.readouterr().out
    assert reap_b_code == 0
    assert "Reaped 2, failed 0, kept 0." in reap_b_out
    assert client_b.leftovers(dead_ctr_b) == []
    assert client_b.leftovers(dead_net_b) == []
