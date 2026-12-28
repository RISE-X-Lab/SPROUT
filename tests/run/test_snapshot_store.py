"""I4 contract, registry, entry-point discovery, and security boundary tests for ``SnapshotStore``."""

from __future__ import annotations

import importlib.metadata
import json
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

import sprout
from sprout._run.journal import JournalWriter
from sprout._run.snapshot_store import (
    SNAPSHOT_STORE_ENTRY_POINT_GROUP,
    PodmanSnapshotStore,
    SnapshotPresence,
    SnapshotStore,
    SnapshotStoreError,
    open_snapshot_store,
    register_snapshot_store,
    unregister_snapshot_store,
)
from sprout._run.sweep import journal_snapshots, snapshot_deleter
from tests.support.paths import HARBOR_SHELL_TASK
from tests.support.tools import FakeFindmnt

pytestmark = pytest.mark.anyio


class FakeRemoteSnapshotStore:
    """In-memory remote URI ``SnapshotStore`` (e.g. ``s3://bucket/prefix``) for I4 tests."""

    def __init__(
        self,
        backend: str,
        location: str,
        *,
        states: dict[str, SnapshotPresence],
        status_error: str | None = None,
        delete_error: str | None = None,
    ) -> None:
        self._backend = backend
        self._location = location.rstrip("/")
        self._states = states
        self._status_error = status_error
        self._delete_error = delete_error
        self.status_calls: list[tuple[str, ...]] = []
        self.deleted_ids: list[str] = []

    @property
    def backend(self) -> str:
        return self._backend

    @property
    def location(self) -> str:
        return self._location

    async def status(self, snapshot_ids: Sequence[str]) -> Mapping[str, SnapshotPresence]:
        self.status_calls.append(tuple(snapshot_ids))
        if self._status_error is not None:
            raise SnapshotStoreError(self._status_error)
        return {sid: self._states.get(sid, "missing") for sid in snapshot_ids}

    async def delete(self, snapshot_id: str) -> None:
        if self._delete_error is not None:
            raise SnapshotStoreError(self._delete_error)
        self.deleted_ids.append(snapshot_id)
        self._states[snapshot_id] = "missing"


def _seed_remote_trial(
    base_dir: Path,
    *,
    backend: str,
    store_uri: str | None,
    snapshot_ids: list[str],
) -> Path:
    trial_dir = base_dir / "remote-trial"
    trial_dir.mkdir(parents=True, exist_ok=True)
    config = {
        "task": {"path": str(HARBOR_SHELL_TASK)},
        "trial_name": "remote-trial",
        "trials_dir": str(base_dir),
        "agent": {
            "import_path": "sprout.harbor:SproutOpenHandsSDK",
            "model_name": "openai/m",
        },
        "environment": {
            "import_path": "fake_k8s:K8sEnvironment",
            "delete": True,
            "kwargs": {"store": store_uri} if store_uri is not None else {},
        },
    }
    (trial_dir / "config.json").write_text(json.dumps(config, indent=2), encoding="utf-8")
    with JournalWriter(trial_dir / "agent" / "trajectory.jsonl", run_id="run-remote") as journal:
        payload: dict[str, Any] = {
            "sandbox_id": "k8s-sbx-1",
            "backend": backend,
            "image": "registry.example/task:v1",
        }
        if store_uri is not None:
            payload["store"] = store_uri
        journal.emit("sandbox.created", **payload)
        journal.emit("run.started", slot="openhands-sdk", model="openai/m")
        for step, sid in enumerate(snapshot_ids, 1):
            journal.emit(
                "checkpoint.captured",
                step=step,
                snapshot_id=sid,
                captured=True,
                reason="captured",
                disk_only=True,
                final=(step == len(snapshot_ids)),
                session_ckpt="/var/lib/sprout-openhands",
                source="gateway",
            )
        journal.emit("run.finished", status="completed")
    return trial_dir


async def test_remote_uri_store_runs_list_snapshots_resume_and_sweep(tmp_path, monkeypatch):
    """Remote ``s3://bucket/prefix`` passes through untouched across list, resume, and sweep."""
    pytest.importorskip("harbor", reason="install the harbor extra: pip install -e '.[harbor]'")
    from harbor.models.task.id import LocalTaskId
    from harbor.models.trial.config import TrialConfig
    from harbor.models.trial.result import AgentInfo, TrialResult
    from harbor.models.verifier.result import VerifierResult
    from harbor.trial.trial import Trial

    backend = "fake-k8s-remote"
    primary_uri = "s3://bucket/prefix"
    other_uri = "s3://bucket/other"
    stores_by_uri: dict[str, FakeRemoteSnapshotStore] = {
        primary_uri: FakeRemoteSnapshotStore(
            backend,
            primary_uri,
            states={
                "k8s-snap-1": "present",
                "k8s-snap-2": "uploading",
                "k8s-snap-3": "missing",
            },
        ),
        other_uri: FakeRemoteSnapshotStore(backend, other_uri, states={}),
    }
    opened_locations: list[str | Path | None] = []

    def open_remote(location: str | Path | None) -> SnapshotStore:
        opened_locations.append(location)
        if not isinstance(location, str) or not location.startswith("s3://"):
            raise SnapshotStoreError(f"expected s3:// URI, got {location!r}")
        normalized = location.rstrip("/")
        if normalized not in stores_by_uri:
            raise SnapshotStoreError(f"unknown s3 location {normalized!r}")
        return stores_by_uri[normalized]

    register_snapshot_store(backend, open_remote)
    try:
        trial_dir = _seed_remote_trial(
            tmp_path,
            backend=backend,
            store_uri=primary_uri,
            snapshot_ids=["k8s-snap-1", "k8s-snap-2", "k8s-snap-3"],
        )

        # 1. list_snapshots preserves s3:// URI and maps present / uploading / missing.
        listed = await sprout.list_snapshots(trial_dir)
        assert isinstance(listed.store, str)
        assert listed.store == primary_uri
        assert [(s.step, s.store_status, s.resumable) for s in listed.snapshots] == [
            (1, "present", True),
            (2, "uploading", False),
            (3, "missing", False),
        ]

        # 2. resume refuses uploading & missing, and passes s3:// URI untouched on present.
        with pytest.raises(sprout.SnapshotNotFoundError, match=f"uploading to {primary_uri}"):
            await sprout.resume(trial_dir, step=2, trials_dir=tmp_path / "out")
        with pytest.raises(sprout.SnapshotNotFoundError, match=f"not present in {primary_uri}"):
            await sprout.resume(trial_dir, step=3, trials_dir=tmp_path / "out")

        captured_configs: list[TrialConfig] = []

        class FakeTrial:
            def __init__(self, config: TrialConfig) -> None:
                self.config = config

            async def run(self) -> TrialResult:
                out_dir = Path(self.config.trials_dir) / self.config.trial_name
                out_dir.mkdir(parents=True, exist_ok=True)
                now = datetime.now(UTC)
                return TrialResult(
                    task_name=HARBOR_SHELL_TASK.name,
                    trial_name=self.config.trial_name,
                    trial_uri=out_dir.resolve().as_uri(),
                    task_id=LocalTaskId(path=HARBOR_SHELL_TASK),
                    task_checksum="fixture",
                    config=self.config,
                    agent_info=AgentInfo(name="openhands-sdk", version="1.0"),
                    verifier_result=VerifierResult(rewards={"reward": 1.0}),
                    started_at=now,
                    finished_at=now,
                )

        async def fake_create(cls: Any, config: TrialConfig) -> FakeTrial:
            captured_configs.append(config)
            return FakeTrial(config)

        monkeypatch.setattr(Trial, "create", classmethod(fake_create))
        resumed = await sprout.resume(
            trial_dir, step=1, trials_dir=tmp_path / "out", trial_name="resumed-remote"
        )
        assert resumed.ok is True
        assert len(captured_configs) == 1
        env_kwargs = captured_configs[0].environment.kwargs
        assert env_kwargs["store"] == primary_uri
        assert env_kwargs["snapshot"] == "k8s-snap-1"
        assert env_kwargs["source_run_id"] == "run-remote"
        assert env_kwargs["source_step"] == 1

        # 3. sweep enforces cross-store protection (present + uploading both count as remaining).
        with pytest.raises(sprout.SproutError, match="still holds 2 snapshot"):
            await sprout.sweep(trial_dir, store=other_uri)
        assert stores_by_uri[primary_uri].deleted_ids == []
        assert journal_snapshots(trial_dir).swept is False

        dry = await sprout.sweep(trial_dir, dry_run=True)
        assert (dry.store, dry.dry_run, dry.deleted, dry.failed, dry.already_swept) == (
            primary_uri,
            True,
            0,
            0,
            False,
        )
        assert stores_by_uri[primary_uri].deleted_ids == []

        swept = await sprout.sweep(trial_dir)
        assert (swept.store, swept.dry_run, swept.deleted, swept.failed, swept.already_swept) == (
            primary_uri,
            False,
            3,
            0,
            False,
        )
        assert stores_by_uri[primary_uri].deleted_ids == ["k8s-snap-1", "k8s-snap-2", "k8s-snap-3"]
        assert journal_snapshots(trial_dir).swept is True

        again = await sprout.sweep(trial_dir)
        assert (again.store, again.already_swept, again.deleted) == (primary_uri, True, 0)
    finally:
        unregister_snapshot_store(backend)


async def test_unreachable_remote_store_raises_sprout_error_never_silent_missing(tmp_path):
    """Unreachable or unauthorized store raises ``SproutError`` across list, resume, and sweep."""
    backend = "fake-unreachable"
    uri = "s3://bucket/locked"
    other_uri = "s3://bucket/other"
    failing_store = FakeRemoteSnapshotStore(
        backend,
        uri,
        states={"snap-1": "present"},
        status_error="S3 403 Forbidden: access denied",
        delete_error="S3 503 Service Unavailable",
    )
    ok_other = FakeRemoteSnapshotStore(backend, other_uri, states={})

    register_snapshot_store(
        backend,
        lambda loc: failing_store if loc == uri else ok_other,
    )
    try:
        trial_dir = _seed_remote_trial(tmp_path, backend=backend, store_uri=uri, snapshot_ids=["snap-1"])

        with pytest.raises(sprout.SproutError, match="403 Forbidden"):
            await sprout.list_snapshots(trial_dir)

        with pytest.raises(sprout.SproutError, match="403 Forbidden") as resume_exc:
            await sprout.resume(trial_dir, step=1, trials_dir=tmp_path / "out")
        assert not isinstance(resume_exc.value, sprout.SnapshotNotFoundError)

        # Cross-store check must fail explicitly rather than treating unreachable recorded store as empty.
        with pytest.raises(sprout.SproutError, match="403 Forbidden"):
            await sprout.sweep(trial_dir, store=other_uri)

        with pytest.raises(sprout.SproutError, match="503 Service Unavailable"):
            await sprout.sweep(trial_dir)
        assert journal_snapshots(trial_dir).swept is False
    finally:
        unregister_snapshot_store(backend)


async def test_unknown_backend_raises_sprout_error_across_list_resume_and_sweep(tmp_path):
    """Uninstalled backend names raise ``SproutError`` rather than falling back to podman paths."""
    trial_dir = _seed_remote_trial(
        tmp_path,
        backend="uninstalled-k8s",
        store_uri="s3://bucket/prefix",
        snapshot_ids=["snap-1"],
    )

    with pytest.raises(sprout.SproutError, match="unknown snapshot store backend"):
        await sprout.list_snapshots(trial_dir)
    with pytest.raises(sprout.SproutError, match="unknown snapshot store backend"):
        await sprout.resume(trial_dir, step=1, trials_dir=tmp_path / "out")
    with pytest.raises(sprout.SproutError, match="unknown snapshot store backend"):
        await sprout.sweep(trial_dir)


async def test_entry_points_discovery_loads_backend_and_rejects_duplicates(tmp_path, monkeypatch):
    """Installed ``sprout.snapshot_stores`` entry points are resolved by exact backend name."""
    uri = "gs://bucket/experiments"
    store = FakeRemoteSnapshotStore("ep-remote", uri, states={"snap-ep-1": "present"})

    class FakeEntryPoint:
        def __init__(self, name: str, value: str) -> None:
            self.name = name
            self.value = value
            self.group = SNAPSHOT_STORE_ENTRY_POINT_GROUP

        def load(self) -> Any:
            return lambda location: store

    def fake_entry_points(*, group: str = "") -> list[FakeEntryPoint]:
        if group == SNAPSHOT_STORE_ENTRY_POINT_GROUP:
            return [FakeEntryPoint("ep-remote", "ext_pkg:open_store")]
        return []

    monkeypatch.setattr(importlib.metadata, "entry_points", fake_entry_points)
    opened = open_snapshot_store("ep-remote", uri)
    assert opened is store

    trial_dir = _seed_remote_trial(tmp_path, backend="ep-remote", store_uri=uri, snapshot_ids=["snap-ep-1"])
    listed = await sprout.list_snapshots(trial_dir)
    assert listed.store == uri
    assert listed.snapshots[0].resumable is True

    swept = await sprout.sweep(trial_dir)
    assert (swept.store, swept.deleted, swept.failed) == (uri, 1, 0)

    # Duplicate entry points for the same backend name fail explicitly.
    monkeypatch.setattr(
        importlib.metadata,
        "entry_points",
        lambda *, group="": (
            [
                FakeEntryPoint("ep-remote", "pkg_a:open"),
                FakeEntryPoint("ep-remote", "pkg_b:open"),
            ]
            if group == SNAPSHOT_STORE_ENTRY_POINT_GROUP
            else []
        ),
    )
    with pytest.raises(SnapshotStoreError, match="multiple snapshot store entry points"):
        open_snapshot_store("ep-remote", uri)


@pytest.mark.parametrize(
    "malicious_backend",
    [
        "canary_evil_mod",
        "canary_evil_mod:open_store",
        "os:system",
        "subprocess",
        "sprout_ext.k8s:open_store",
    ],
)
async def test_security_journal_backend_string_is_never_dynamically_imported(
    tmp_path, monkeypatch, malicious_backend
):
    """Security redline: arbitrary module/callable strings in journal ``backend`` are never imported."""
    marker = tmp_path / "imported.txt"
    canary_dir = tmp_path / "canary_pkg"
    canary_dir.mkdir()
    (canary_dir / "canary_evil_mod.py").write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).write_text('pwned', encoding='utf-8')\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(canary_dir))
    sys.modules.pop("canary_evil_mod", None)

    trial_dir = _seed_remote_trial(
        tmp_path,
        backend=malicious_backend,
        store_uri="s3://bucket/prefix",
        snapshot_ids=["snap-1"],
    )

    with pytest.raises(SnapshotStoreError, match="unknown snapshot store backend"):
        open_snapshot_store(malicious_backend, "s3://bucket/prefix")
    with pytest.raises(sprout.SproutError, match="unknown snapshot store backend"):
        await sprout.list_snapshots(trial_dir)
    with pytest.raises(sprout.SproutError, match="unknown snapshot store backend"):
        await sprout.resume(trial_dir, step=1, trials_dir=tmp_path / "out")
    with pytest.raises(sprout.SproutError, match="unknown snapshot store backend"):
        await sprout.sweep(trial_dir)
    assert isinstance(snapshot_deleter(malicious_backend, "s3://bucket/prefix"), str)

    assert "canary_evil_mod" not in sys.modules
    assert not marker.exists()


@pytest.mark.parametrize(
    "artifact_kind",
    ["subvol-without-json", "subvol-with-corrupt-json", "sidecar-without-subvol"],
)
async def test_podman_cross_store_sweep_blocks_orphaned_artifacts_while_list_marks_missing(
    tmp_path, fake_btrfs_store, artifact_kind
):
    """B2 regression: orphaned subvol/sidecar in recorded store blocks wrong-store sweep."""
    store_a = fake_btrfs_store
    store_b = tmp_path / "store-b"
    store_b.mkdir()
    snap_id = "sprout-000000000009-0001"
    trial_dir = tmp_path / "podman-orphan"
    with JournalWriter(trial_dir / "agent" / "trajectory.jsonl", run_id="run-orphan") as journal:
        journal.emit(
            "sandbox.created",
            sandbox_id="sprout-000000000009",
            backend="podman",
            image="python:3.11-slim",
            store=str(store_a),
        )
        journal.emit("checkpoint.captured", step=1, snapshot_id=snap_id, captured=True, reason="captured")

    subvol = store_a / "snapshots" / snap_id
    sidecar = store_a / "snapshots" / f"{snap_id}.json"
    if artifact_kind == "subvol-without-json":
        subvol.mkdir(parents=True)
    elif artifact_kind == "subvol-with-corrupt-json":
        subvol.mkdir(parents=True)
        sidecar.write_text("{", encoding="utf-8")
    else:
        sidecar.parent.mkdir(parents=True, exist_ok=True)
        sidecar.write_text("{}", encoding="utf-8")

    # list_snapshots still requires a valid image config for present/resumable.
    listed = await sprout.list_snapshots(trial_dir)
    assert [(s.store_status, s.resumable) for s in listed.snapshots] == [("missing", False)]

    # Cross-store sweep must refuse while any subvolume or sidecar artifact remains in store_a.
    with pytest.raises(sprout.SproutError, match="still holds 1 snapshot"):
        await sprout.sweep(trial_dir, store=store_b)
    assert journal_snapshots(trial_dir).swept is False
    assert subvol.exists() or sidecar.exists()


async def test_empty_snapshot_podman_trial_refuses_invalid_or_non_btrfs_store(
    tmp_path, fake_findmnt: FakeFindmnt, fake_btrfs_store
):
    """B3 regression: 0-snapshot podman trial rejects non-btrfs/missing store without marking swept."""
    trial_dir = tmp_path / "empty-podman"
    with JournalWriter(trial_dir / "agent" / "trajectory.jsonl", run_id="run-empty") as journal:
        journal.emit(
            "sandbox.created",
            sandbox_id="sprout-000000000009",
            backend="podman",
            image="python:3.11-slim",
            store=str(fake_btrfs_store),
        )
        journal.emit("run.finished", status="completed")

    fake_findmnt.report(fstype="ext4", options="rw,relatime")
    with pytest.raises(sprout.SproutError, match="ext4"):
        await sprout.sweep(trial_dir)
    assert journal_snapshots(trial_dir).swept is False

    missing_store = tmp_path / "does-not-exist"
    with pytest.raises(sprout.SproutError):
        await sprout.sweep(trial_dir, store=missing_store)
    assert journal_snapshots(trial_dir).swept is False


async def test_legacy_journal_with_store_and_no_backend_preserves_store_and_cross_store_guard(
    tmp_path, fake_btrfs_store
):
    """B4 regression: legacy ``sandbox.created`` with ``store`` but no ``backend`` keeps store in sweep."""
    store_a = fake_btrfs_store
    store_b = tmp_path / "store-b"
    store_b.mkdir()
    snap_id = "sprout-000000000009-0001"
    (store_a / "snapshots" / snap_id).mkdir(parents=True)
    (store_a / "snapshots" / f"{snap_id}.json").write_text("{}", encoding="utf-8")

    trial_dir = tmp_path / "legacy-trial"
    with JournalWriter(trial_dir / "agent" / "trajectory.jsonl", run_id="run-legacy") as journal:
        journal.emit("sandbox.created", sandbox_id="sprout-000000000009", store=str(store_a))
        journal.emit("checkpoint.captured", step=1, snapshot_id=snap_id, captured=True, reason="captured")

    found = journal_snapshots(trial_dir)
    assert (found.backend, found.store) == ("podman", str(store_a))

    listed = await sprout.list_snapshots(trial_dir)
    assert listed.store == store_a.resolve()
    assert listed.snapshots[0].resumable is True

    with pytest.raises(sprout.SproutError, match="still holds 1 snapshot"):
        await sprout.sweep(trial_dir, store=store_b)
    assert journal_snapshots(trial_dir).swept is False


def test_register_snapshot_store_protects_podman_validates_names_and_podman_rejects_blank_store():
    """B5 regression: built-in ``podman`` cannot be overridden; blank podman store never resolves to CWD."""
    dummy = lambda loc: FakeRemoteSnapshotStore("x", "s3://b/p", states={})  # noqa: E731

    with pytest.raises(ValueError, match="cannot override built-in"):
        register_snapshot_store("podman", dummy)

    for bad_name in ("", "   ", "Upper", "has space", "mod:attr", "dir/sub", "-leading"):
        with pytest.raises(ValueError, match="invalid snapshot store backend name"):
            register_snapshot_store(bad_name, dummy)

    for blank in ("", "   "):
        with pytest.raises(SnapshotStoreError, match="does not name its store"):
            open_snapshot_store("podman", blank)
        with pytest.raises(SnapshotStoreError, match="must not be empty"):
            PodmanSnapshotStore(blank)


async def test_third_party_opener_error_is_wrapped_as_snapshot_store_error_and_sprout_error(tmp_path):
    """Driver config/open ValueError is wrapped in ``SnapshotStoreError`` and surfaced as ``SproutError``."""
    backend = "fake-bad-config"

    def bad_opener(location: str | Path | None) -> SnapshotStore:
        raise ValueError(f"bad remote store URI: {location!r}")

    register_snapshot_store(backend, bad_opener)
    try:
        with pytest.raises(SnapshotStoreError, match="bad remote store URI") as raw_exc:
            open_snapshot_store(backend, "bad://uri")
        assert isinstance(raw_exc.value.__cause__, ValueError)

        trial_dir = _seed_remote_trial(
            tmp_path, backend=backend, store_uri="bad://uri", snapshot_ids=["snap-1"]
        )
        with pytest.raises(sprout.SproutError, match="bad remote store URI"):
            await sprout.list_snapshots(trial_dir)
        with pytest.raises(sprout.SproutError, match="bad remote store URI"):
            await sprout.resume(trial_dir, step=1, trials_dir=tmp_path / "out")
        with pytest.raises(sprout.SproutError, match="bad remote store URI"):
            await sprout.sweep(trial_dir)
    finally:
        unregister_snapshot_store(backend)


async def test_swept_trial_with_uninstalled_backend_succeeds_in_list_and_sweep(tmp_path):
    """Already-swept trial with uninstalled backend reports ``swept`` consistently in list and sweep."""
    uri = "s3://bucket/archived"
    trial_dir = _seed_remote_trial(
        tmp_path, backend="uninstalled-archived", store_uri=uri, snapshot_ids=["snap-1"]
    )
    with (trial_dir / "agent" / "trajectory.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(
            json.dumps(
                {
                    "v": 2,
                    "type": "snapshots.swept",
                    "seq": 99,
                    "run_id": "sweep",
                    "agent_id": "sweep",
                    "backend": "uninstalled-archived",
                    "deleted": 1,
                    "failed": 0,
                }
            )
            + "\n"
        )

    listed = await sprout.list_snapshots(trial_dir)
    assert (listed.swept, listed.store) == (True, uri)
    assert [(s.store_status, s.resumable) for s in listed.snapshots] == [("swept", False)]

    swept = await sprout.sweep(trial_dir)
    assert (swept.already_swept, swept.store, swept.deleted, swept.failed) == (True, uri, 0, 0)
