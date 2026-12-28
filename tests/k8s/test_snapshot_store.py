"""Unit tests for I4 ``K8sSnapshotStore``, entry-point registration, and Core API integration."""

from __future__ import annotations

import http.server
import json
import threading
import tomllib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

import sprout
from ops.k8s_snapshots.s3sim import SimulatedS3
from sprout._run.journal import JournalWriter
from sprout._run.snapshot_store import (
    SnapshotStore,
    SnapshotStoreError,
    open_snapshot_store,
)
from sprout_ext.k8s.engine.format import (
    Root,
    SnapshotManifest,
    digest,
    manifest_key,
    root_key,
)
from sprout_ext.k8s.store import K8sSnapshotStore
from sprout_ext.k8s.transport import Store
from tests.support.paths import HARBOR_SHELL_TASK, REPO

pytestmark = pytest.mark.anyio


@pytest.fixture
def s3_server(tmp_path: Path) -> Iterator[tuple[SimulatedS3, str]]:
    directory = tmp_path / "s3"
    directory.mkdir()
    server = SimulatedS3(("127.0.0.1", 0), directory)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    endpoint = f"http://127.0.0.1:{server.server_address[1]}"
    yield server, endpoint
    server.shutdown()
    thread.join()
    server.server_close()


def _put_present_snapshot(store: Store, snapshot_id: str) -> str:
    encoded_root = Root(disk_size=4096, segments={}, labels={"snapshot_id": snapshot_id}).encode()
    root_hex = digest(encoded_root).hex()
    store.put(root_key(root_hex), encoded_root)
    manifest = SnapshotManifest(
        snapshot_id=snapshot_id,
        status="present",
        root=root_hex,
        layers=(),
        image="alpine:3.22",
        sandbox_id="sbx-1",
        step=1,
    )
    store.put(manifest_key(snapshot_id), manifest.encode())
    return root_hex


async def test_entry_point_opens_k8s_store_and_normalizes_uri(
    s3_server: tuple[SimulatedS3, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, endpoint = s3_server
    monkeypatch.setenv("SPROUT_K8S_S3_ENDPOINT", endpoint)

    opened = open_snapshot_store("k8s", "s3://sprout-bucket/runs/exp1///")
    assert isinstance(opened, K8sSnapshotStore)
    assert isinstance(opened, SnapshotStore)
    assert opened.backend == "k8s"
    assert opened.location == "s3://sprout-bucket/runs/exp1"
    opened.close()


async def test_status_distinguishes_present_uploading_missing_and_delete_is_idempotent(
    s3_server: tuple[SimulatedS3, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    server, endpoint = s3_server
    monkeypatch.setenv("SPROUT_K8S_S3_ENDPOINT", endpoint)
    uri = "s3://bucket/prefix"
    raw_store = Store(uri, endpoint_url=endpoint)
    root_present = _put_present_snapshot(raw_store, "k8s-snap-present")
    root_orphan = _put_present_snapshot(raw_store, "k8s-snap-orphan-root")
    # Delete the root object while leaving the manifest to verify root existence is checked.
    server.damage("bucket/prefix/" + root_key(root_orphan), "delete")
    uploading = SnapshotManifest(
        snapshot_id="k8s-snap-uploading", status="uploading", root=None, sandbox_id="sbx-1", step=2
    )
    raw_store.put(manifest_key("k8s-snap-uploading"), uploading.encode())
    raw_store.close()

    store = K8sSnapshotStore(uri + "/", endpoint_url=endpoint, retry_for=0.2)
    try:
        assert store.location == uri
        statuses = await store.status(
            [
                "k8s-snap-present",
                "k8s-snap-uploading",
                "k8s-snap-missing",
                "k8s-snap-orphan-root",
                "../bad-id",
            ]
        )
        assert statuses == {
            "k8s-snap-present": "present",
            "k8s-snap-uploading": "uploading",
            "k8s-snap-missing": "missing",
            "k8s-snap-orphan-root": "missing",
            "../bad-id": "missing",
        }

        # Idempotent delete unbinds manifest while keeping shared root/pack objects intact.
        await store.delete("k8s-snap-present")
        await store.delete("k8s-snap-present")
        after = await store.status(["k8s-snap-present"])
        assert after == {"k8s-snap-present": "missing"}
        assert (server.directory / "bucket" / "prefix" / root_key(root_present)).is_file()
    finally:
        store.close()


async def test_unreachable_or_auth_failed_store_raises_snapshot_store_error(
    s3_server: tuple[SimulatedS3, str],
) -> None:
    server, endpoint = s3_server
    uri = "s3://bucket/prefix"
    server.controls["down"] = 1
    store = K8sSnapshotStore(uri, endpoint_url=endpoint, retry_for=0.1, timeout=1.0)
    try:
        with pytest.raises(SnapshotStoreError):
            await store.status(["k8s-snap-1"])
        with pytest.raises(SnapshotStoreError):
            await store.delete("k8s-snap-1")
    finally:
        store.close()

    class _AuthDenyHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            self.send_response(403)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_DELETE(self) -> None:
            self.send_response(401)
            self.send_header("Content-Length", "0")
            self.end_headers()

    auth_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _AuthDenyHandler)
    auth_thread = threading.Thread(target=auth_srv.serve_forever, daemon=True)
    auth_thread.start()
    try:
        auth_ep = f"http://127.0.0.1:{auth_srv.server_address[1]}"
        auth_store = K8sSnapshotStore(uri, endpoint_url=auth_ep, retry_for=0.1)
        try:
            with pytest.raises(SnapshotStoreError, match="authorization failed"):
                await auth_store.status(["k8s-snap-1"])
            with pytest.raises(SnapshotStoreError, match="authorization failed"):
                await auth_store.delete("k8s-snap-1")
        finally:
            auth_store.close()
    finally:
        auth_srv.shutdown()
        auth_thread.join()
        auth_srv.server_close()


async def test_core_list_snapshots_and_sweep_work_with_k8s_entry_point(
    s3_server: tuple[SimulatedS3, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, endpoint = s3_server
    monkeypatch.setenv("SPROUT_K8S_S3_ENDPOINT", endpoint)
    uri = "s3://sprout-e2e/k8s"
    raw_store = Store(uri, endpoint_url=endpoint)
    _put_present_snapshot(raw_store, "k8s-sbx-s1-aaaa1111")
    raw_store.put(
        manifest_key("k8s-sbx-s2-bbbb2222"),
        SnapshotManifest(snapshot_id="k8s-sbx-s2-bbbb2222", status="uploading", step=2).encode(),
    )
    raw_store.close()

    trial_dir = tmp_path / "k8s-trial"
    trial_dir.mkdir()
    (trial_dir / "config.json").write_text(
        json.dumps(
            {
                "task": {"path": str(HARBOR_SHELL_TASK)},
                "trial_name": "k8s-trial",
                "trials_dir": str(tmp_path),
                "agent": {"import_path": "sprout.harbor:SproutMiniSweAgent", "model_name": "openai/m"},
                "environment": {
                    "import_path": "sprout_ext.k8s:KubernetesEnvironment",
                    "delete": True,
                    "kwargs": {"store": uri},
                },
            }
        ),
        encoding="utf-8",
    )
    with JournalWriter(trial_dir / "agent" / "trajectory.jsonl", run_id="run-k8s-1") as journal:
        journal.emit("sandbox.created", sandbox_id="sbx-1", backend="k8s", image="alpine:3.22", store=uri)
        journal.emit("run.started", slot="mini-swe-agent", model="openai/m")
        journal.emit(
            "checkpoint.captured",
            step=1,
            snapshot_id="k8s-sbx-s1-aaaa1111",
            captured=True,
            reason="captured",
            disk_only=True,
            final=False,
            session_ckpt="/var/lib/sprout-mini-swe-agent",
            source="gateway",
        )
        journal.emit(
            "checkpoint.captured",
            step=2,
            snapshot_id="k8s-sbx-s2-bbbb2222",
            captured=True,
            reason="captured",
            disk_only=True,
            final=True,
            session_ckpt="/var/lib/sprout-mini-swe-agent",
            source="gateway",
        )
        journal.emit("run.finished", status="completed")

    listed = await sprout.list_snapshots(trial_dir)
    assert listed.store == uri
    assert [(s.step, s.store_status, s.resumable) for s in listed.snapshots] == [
        (1, "present", True),
        (2, "uploading", False),
    ]

    with pytest.raises(sprout.SnapshotNotFoundError, match="still uploading"):
        await sprout.resume(trial_dir, step=2)

    swept = await sprout.sweep(trial_dir, dry_run=False)
    assert swept.deleted == 2
    assert swept.failed == 0
    assert swept.store == uri

    after = await sprout.list_snapshots(trial_dir)
    assert after.swept is True
    assert all(s.store_status == "swept" and not s.resumable for s in after.snapshots)


def test_pyproject_registers_k8s_extra_without_psycopg() -> None:
    pyproject = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    extras = pyproject["project"]["optional-dependencies"]
    assert "k8s" in extras
    assert not any("psycopg" in dep.lower() for dep in extras["k8s"])
    entry_points = pyproject["project"]["entry-points"]["sprout.snapshot_stores"]
    assert entry_points["k8s"] == "sprout_ext.k8s.store:open_k8s_snapshot_store"


def test_cold_start_import_of_transport_and_engine_has_no_circular_import() -> None:
    import os
    import subprocess
    import sys

    import sprout_ext

    env = {**os.environ, "PYTHONPATH": str(Path(sprout_ext.__file__).resolve().parents[1])}
    for stmt in (
        "from sprout_ext.k8s.transport import Store",
        "from sprout_ext.k8s.engine.format import Root",
        "from sprout_ext.k8s.engine import SandboxDisk",
        "from sprout_ext.k8s.store import open_k8s_snapshot_store",
    ):
        run = subprocess.run(
            [sys.executable, "-c", stmt], env=env, capture_output=True, text=True, timeout=30
        )
        assert run.returncode == 0, f"{stmt} failed:\n{run.stderr}"


@pytest.mark.parametrize(
    "bad_uri",
    [
        "http://127.0.0.1:badport/bucket",
        "http:///bucket",
        "http://user:pass@127.0.0.1:9000/bucket",
        "s3://bucket/a b",
        "s3://bucket/../escape",
        "s3://../bucket",
        "s3://bucket:9000/prefix",
        "ftp://127.0.0.1/bucket",
    ],
)
def test_malformed_store_uris_raise_snapshot_store_error(bad_uri: str) -> None:
    with pytest.raises(SnapshotStoreError):
        K8sSnapshotStore(bad_uri)


def test_root_decode_rejects_non_hex_layers() -> None:
    import zlib

    from sprout_ext.k8s.engine.format import CorruptObject

    payload = zlib.compress(
        json.dumps(
            {
                "version": 1,
                "disk_size": 4096,
                "chunk_size": 4096,
                "layers": ["../escape"],
                "labels": {},
                "packs": [],
                "segments": [],
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode(),
        6,
    )
    with pytest.raises(CorruptObject, match="invalid layers"):
        Root.decode(payload, digest(payload).hex())


def test_store_discards_failed_connections_without_unbounded_growth() -> None:
    from sprout_ext.k8s.transport import StoreUnavailable

    store = Store("http://127.0.0.1:1/bucket", timeout=0.05, retry_for=0.0)
    try:
        for _ in range(3):
            with pytest.raises(StoreUnavailable):
                store.exists("missing")
        assert len(store._connections) == 0
    finally:
        store.close()


def test_ipv6_store_locations_and_endpoints_preserve_brackets() -> None:
    from sprout_ext.k8s.transport import normalize_store_location, resolve_http_endpoint

    assert normalize_store_location("http://[::1]:8080/bucket/") == "http://[::1]:8080/bucket"
    assert normalize_store_location("https://[::1]/bucket/") == "https://[::1]/bucket"
    canonical, http_url = resolve_http_endpoint("s3://my-bucket/p/", endpoint_url="http://[::1]:9000/")
    assert canonical == "s3://my-bucket/p"
    assert http_url == "http://[::1]:9000/my-bucket/p"
    store = Store("s3://my-bucket/p", endpoint_url="http://[::1]:9000")
    try:
        assert store.location == "s3://my-bucket/p"
        assert store.http_url == "http://[::1]:9000/my-bucket/p"
        assert store._host == "::1"
        assert store._port == 9000
    finally:
        store.close()


@pytest.mark.parametrize("raw_json", [b"[1,2,3]", b'"hello"', b"null", b"42"])
def test_root_decode_rejects_non_dict_json_as_corrupt_object(raw_json: bytes) -> None:
    import zlib

    from sprout_ext.k8s.engine.format import CorruptObject

    payload = zlib.compress(raw_json, 6)
    with pytest.raises(CorruptObject, match="JSON object"):
        Root.decode(payload, digest(payload).hex())
