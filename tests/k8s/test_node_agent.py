"""Unit tests for I3 ``NodeSnapshotAgent``, HTTP API, manifest transitions, and hardened Freezer."""

from __future__ import annotations

import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from ops.k8s_snapshots.s3sim import SimulatedS3
from sprout_ext.k8s.agent import DiskSession, NodeSnapshotAgent, NodeSnapshotServer
from sprout_ext.k8s.engine import freezer
from sprout_ext.k8s.engine.format import Root, digest
from sprout_ext.k8s.engine.freezer import FreezeFailed, Timing, WriteLost
from sprout_ext.k8s.engine.publisher import Published
from sprout_ext.k8s.engine.sandbox import Durable, StepResult
from sprout_ext.k8s.store import K8sSnapshotStore
from sprout_ext.k8s.transport import (
    NodeAgentClient,
    NodeAgentError,
    NodeAgentUnavailableError,
    NodeWriteLostError,
    Store,
)


class _FakeDiskSession:
    """Controllable in-memory ``DiskSession`` for testing NodeSnapshotAgent without root/XFS."""

    def __init__(
        self,
        *,
        rootfs: Path,
        store: Store,
        layers: tuple[str, ...],
        on_durable: Callable[[int, Durable], None],
        hold_uploads: bool = False,
        fail_with: BaseException | None = None,
    ) -> None:
        self._rootfs = rootfs
        self._store = store
        self._layers = layers
        self._on_durable = on_durable
        self.hold_uploads = hold_uploads
        self.fail_with = fail_with
        self.release_upload = threading.Event()
        self.steps_done: set[int] = set()
        self.all_steps: list[int] = []
        self.closed = False
        self._threads: list[threading.Thread] = []

    @property
    def rootfs(self) -> Path:
        return self._rootfs

    @property
    def layers(self) -> tuple[str, ...]:
        return self._layers

    def snapshot(self, step: int) -> StepResult:
        if self.fail_with is not None:
            raise self.fail_with
        self.all_steps.append(step)

        def _publish() -> None:
            if self.hold_uploads:
                if not self.release_upload.wait(timeout=5.0):
                    return
            encoded = Root(
                disk_size=4096, segments={}, layers=self._layers, labels={"step": str(step)}
            ).encode()
            root_hex = digest(encoded).hex()
            self._store.put(f"roots/{root_hex}", encoded)
            durable = Durable(
                published=Published(root_hex, 4096, 4096, 0, len(encoded), 1, 0.01),
                changed=4096,
                lag=0.01,
            )
            self._on_durable(step, durable)
            self.steps_done.add(step)

        t = threading.Thread(target=_publish, daemon=True)
        self._threads.append(t)
        t.start()
        return StepResult(Timing(1.0, 2.0, 0.5), waited=0.0, total=3.5)

    def flush(self, *, timeout: float) -> list[int]:
        for t in self._threads:
            t.join(timeout=timeout)
        return [step for step in self.all_steps if step not in self.steps_done]

    def close(self) -> None:
        self.closed = True
        self.release_upload.set()


@pytest.fixture
def s3_endpoint(tmp_path: Path) -> Iterator[tuple[SimulatedS3, str]]:
    directory = tmp_path / "s3"
    directory.mkdir()
    server = SimulatedS3(("127.0.0.1", 0), directory)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server, f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    thread.join()
    server.server_close()


def _start_agent_server(
    agent: NodeSnapshotAgent,
) -> tuple[NodeSnapshotServer, threading.Thread, NodeAgentClient]:
    server = NodeSnapshotServer(("127.0.0.1", 0), agent)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    client = NodeAgentClient(f"http://127.0.0.1:{server.server_address[1]}")
    return server, thread, client


@pytest.mark.anyio
async def test_node_agent_lifecycle_uploading_to_present_and_cross_node_prepare(
    s3_endpoint: tuple[SimulatedS3, str], tmp_path: Path
) -> None:
    _, endpoint = s3_endpoint
    store_uri = "s3://cluster-bucket/k8s"
    sessions: dict[str, _FakeDiskSession] = {}

    def make_session(
        sandbox_id: str,
        image: str,
        store: Store,
        snapshot_id: str | None,
        restored_root: str | None,
        on_durable: Callable[[int, Durable], None],
    ) -> DiskSession:
        rootfs = tmp_path / "roots" / sandbox_id
        rootfs.mkdir(parents=True, exist_ok=True)
        layers = (restored_root,) if restored_root else ("0" * 64,)
        sess = _FakeDiskSession(
            rootfs=rootfs, store=store, layers=layers, on_durable=on_durable, hold_uploads=True
        )
        sessions[sandbox_id] = sess
        return sess

    agent_a = NodeSnapshotAgent(
        tmp_path / "vol-a", node_name="node-a", endpoint_url=endpoint, session_factory=make_session
    )
    srv_a, thr_a, client_a = _start_agent_server(agent_a)
    agent_b = NodeSnapshotAgent(
        tmp_path / "vol-b", node_name="node-b", endpoint_url=endpoint, session_factory=make_session
    )
    srv_b, thr_b, client_b = _start_agent_server(agent_b)
    snap_store = K8sSnapshotStore(store_uri, endpoint_url=endpoint)
    try:
        assert client_a.health()["node"] == "node-a"
        prep_a = client_a.prepare(sandbox_id="sbx-node-a", image="alpine:3.22", store=store_uri)
        assert prep_a["node"] == "node-a"

        snap = client_a.snapshot("sbx-node-a", name="step-1")
        sid = snap["snapshot_id"]
        assert snap["step"] == 1

        # While background upload is held, I4 store sees "uploading" and Node B refuses restore (409).
        assert await snap_store.status([sid]) == {sid: "uploading"}
        with pytest.raises(NodeAgentError, match="not durable"):
            client_b.prepare(
                sandbox_id="sbx-node-b-early", image="alpine:3.22", store=store_uri, snapshot_id=sid
            )

        # Release upload and flush on Node A.
        sessions["sbx-node-a"].release_upload.set()
        flushed = client_a.flush("sbx-node-a", timeout=5.0)
        assert flushed["failed_snapshot_ids"] == []
        assert flushed["durable_count"] == 1
        assert await snap_store.status([sid]) == {sid: "present"}

        # Node B now restores from the durable manifest.
        prep_b = client_b.prepare(
            sandbox_id="sbx-node-b", image="alpine:3.22", store=store_uri, snapshot_id=sid
        )
        assert prep_b["node"] == "node-b"
        assert prep_b["restored_from"] == sid
        assert len(prep_b["restored_root"]) == 64

        # Deleting manifest prevents further restore on Node B (404).
        await snap_store.delete(sid)
        with pytest.raises(NodeAgentError, match="not found"):
            client_b.prepare(
                sandbox_id="sbx-node-b-deleted", image="alpine:3.22", store=store_uri, snapshot_id=sid
            )

        assert client_a.cleanup("sbx-node-a")["cleaned"] is True
        assert client_a.cleanup("sbx-node-a")["cleaned"] is False
        assert sessions["sbx-node-a"].closed is True
    finally:
        snap_store.close()
        srv_a.shutdown()
        thr_a.join()
        srv_a.server_close()
        agent_a.close()
        srv_b.shutdown()
        thr_b.join()
        srv_b.server_close()
        agent_b.close()


def test_node_agent_maps_write_lost_to_410_and_freeze_failed_to_500(
    s3_endpoint: tuple[SimulatedS3, str], tmp_path: Path
) -> None:
    _, endpoint = s3_endpoint
    store_uri = "s3://cluster-bucket/faults"
    sessions: dict[str, _FakeDiskSession] = {}

    def make_session(
        sandbox_id: str,
        image: str,
        store: Store,
        snapshot_id: str | None,
        restored_root: str | None,
        on_durable: Callable[[int, Durable], None],
    ) -> DiskSession:
        rootfs = tmp_path / "roots" / sandbox_id
        rootfs.mkdir(parents=True, exist_ok=True)
        sess = _FakeDiskSession(rootfs=rootfs, store=store, layers=("0" * 64,), on_durable=on_durable)
        sessions[sandbox_id] = sess
        return sess

    agent = NodeSnapshotAgent(
        tmp_path / "vol", node_name="node-a", endpoint_url=endpoint, session_factory=make_session
    )
    srv, thr, client = _start_agent_server(agent)
    try:
        client.prepare(sandbox_id="sbx-fault", image="alpine:3.22", store=store_uri)
        sessions["sbx-fault"].fail_with = FreezeFailed("temporary freeze timeout")
        with pytest.raises(NodeAgentUnavailableError, match="temporary freeze timeout"):
            client.snapshot("sbx-fault", name="step-1")

        sessions["sbx-fault"].fail_with = WriteLost("ext4 write-back EIO")
        with pytest.raises(NodeWriteLostError, match="ext4 write-back EIO"):
            client.snapshot("sbx-fault", name="step-2")
    finally:
        srv.shutdown()
        thr.join()
        srv.server_close()
        agent.close()


def test_hardened_freezer_bounds_hung_sync_phase_and_thaws(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    thaws: list[int] = []
    monkeypatch.setattr(freezer, "thaw", lambda fd: bool(thaws.append(fd)))
    hung_helper = tmp_path / "hung_sync_helper.py"
    hung_helper.write_text(
        "import sys, time\nprint('{}', flush=True)\nsys.stdin.readline()\ntime.sleep(30)\n",
        encoding="utf-8",
    )
    agent = freezer.Freezer(
        tmp_path,
        hung_helper,
        deadline=0.3,
        sync_deadline=0.3,
        helper=(sys.executable, str(hung_helper)),
        notes=tmp_path / "notes",
    )
    try:
        with pytest.raises(FreezeFailed, match="sync deadline"):
            agent.clone_to(tmp_path / "clone.img")
        assert thaws
        assert agent.helper_pid is None
    finally:
        agent.close()


def test_freezer_close_thaws_when_killing_hung_helper(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    thaws: list[int] = []
    monkeypatch.setattr(freezer, "thaw", lambda fd: bool(thaws.append(fd)))
    hung_close = tmp_path / "hung_close_helper.py"
    hung_close.write_text(
        "import sys, time\nprint('{}', flush=True)\ntime.sleep(30)\n",
        encoding="utf-8",
    )
    agent = freezer.Freezer(
        tmp_path,
        hung_close,
        deadline=5.0,
        helper=(sys.executable, str(hung_close)),
        notes=tmp_path / "notes",
    )
    agent._start()
    agent.close(timeout=0.1)
    assert len(thaws) >= 2


def test_guard_sweep_discards_abandoned_already_thawed_note(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from sprout_ext.k8s.engine import guard

    monkeypatch.setattr(guard.Freezer, "recover", lambda mount: False)
    guard.write_note(tmp_path / "stale.json", "/mnt/stale", -120.0)
    assert guard.sweep(tmp_path) == []
    assert list(tmp_path.iterdir()) == []


def test_guard_sweep_survives_malformed_and_missing_key_notes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from sprout_ext.k8s.engine import guard

    thawed_mounts: list[Path] = []
    monkeypatch.setattr(guard.Freezer, "recover", lambda mount: not thawed_mounts.append(mount))
    (tmp_path / "list.json").write_text("[1, 2, 3]", encoding="utf-8")
    (tmp_path / "no-until.json").write_text('{"mount": "/mnt/a"}', encoding="utf-8")
    (tmp_path / "no-mount.json").write_text('{"until": 0}', encoding="utf-8")
    (tmp_path / "bad-until.json").write_text('{"until": "oops", "mount": "/mnt/b"}', encoding="utf-8")
    (tmp_path / "bad-mount.json").write_text('{"until": 0, "mount": 123}', encoding="utf-8")
    guard.write_note(tmp_path / "valid.json", "/mnt/ok", -1.0)

    assert guard.sweep(tmp_path) == ["/mnt/ok"]
    assert thawed_mounts == [Path("/mnt/ok")]
    assert list(tmp_path.iterdir()) == []


def test_node_agent_serializes_concurrent_cold_template_and_base_image_setup(
    s3_endpoint: tuple[SimulatedS3, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from sprout_ext.k8s import agent as agent_mod

    _, endpoint = s3_endpoint
    store_uri = "s3://cluster-bucket/cold-race"
    base_disk = tmp_path / "base.img"
    base_disk.write_bytes(b"\x01" * (64 * 1024))
    node_agent = NodeSnapshotAgent(
        tmp_path / "vol", node_name="node-a", endpoint_url=endpoint, base_image_disk=base_disk
    )
    try:
        # 1. Concurrent _ensure_template creates template once without racing on tmp filename.
        format_calls: list[Path] = []

        def fake_format(path: Path, size: int) -> None:
            format_calls.append(path)
            path.write_bytes(b"tpl")

        monkeypatch.setattr(agent_mod, "format_disk", fake_format)
        tpl_results: list[Path] = []
        barrier = threading.Barrier(4)

        def call_tpl() -> None:
            barrier.wait(timeout=5.0)
            tpl_results.append(node_agent._ensure_template())

        threads = [threading.Thread(target=call_tpl) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5.0)
        assert len(format_calls) == 1
        assert tpl_results == [node_agent.template_path] * 4

        # 2. Concurrent _ensure_base_image mounts and publishes the image exactly once.
        mounted: set[Path] = set()
        mount_calls = 0

        def fake_mount(disk: Path, target: Path, options: str, *, read_only: bool = False) -> None:
            nonlocal mount_calls
            mount_calls += 1
            target.mkdir(parents=True, exist_ok=True)
            mounted.add(target)

        monkeypatch.setattr(agent_mod, "mount_disk_file", fake_mount)
        monkeypatch.setattr(agent_mod, "unmount", lambda target, *, lazy=False: mounted.discard(Path(target)))
        monkeypatch.setattr(agent_mod.os.path, "ismount", lambda p: Path(p) in mounted)
        store = node_agent._get_store(store_uri)
        img_results: list[tuple[str, Path, object]] = []
        img_barrier = threading.Barrier(4)

        def call_img() -> None:
            img_barrier.wait(timeout=5.0)
            img_results.append(node_agent._ensure_base_image("alpine:3.22", store))

        img_threads = [threading.Thread(target=call_img) for _ in range(4)]
        for t in img_threads:
            t.start()
        for t in img_threads:
            t.join(timeout=5.0)
        assert mount_calls == 1
        assert len(img_results) == 4
        assert len({r[0] for r in img_results}) == 1
    finally:
        node_agent.close()


def test_node_agent_isolates_chunk_index_across_stores_and_prevents_base_image_mount_races_and_leaks(
    s3_endpoint: tuple[SimulatedS3, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from sprout_ext.k8s import agent as agent_mod
    from sprout_ext.k8s.engine.publisher import DiskTable, load_root, load_table
    from sprout_ext.k8s.engine.reader import ChunkReader, check_packs
    from sprout_ext.k8s.transport import StoreUnavailable

    server, endpoint = s3_endpoint
    store_a_uri = "s3://bucket-a/e1"
    store_b_uri = "s3://bucket-b/e2"
    base_disk = tmp_path / "base.img"
    base_bytes = b"\x5a" * (64 * 1024)
    base_disk.write_bytes(base_bytes)
    step_disk = tmp_path / "step.img"
    step_bytes = b"\x3c" * (32 * 1024)
    step_disk.write_bytes(step_bytes)

    node_agent = NodeSnapshotAgent(
        tmp_path / "vol", node_name="node-a", endpoint_url=endpoint, base_image_disk=base_disk
    )
    mounted: set[Path] = set()
    mount_calls = 0

    def fake_mount(disk: Path, target: Path, options: str, *, read_only: bool = False) -> None:
        nonlocal mount_calls
        mount_calls += 1
        target.mkdir(parents=True, exist_ok=True)
        mounted.add(target)

    monkeypatch.setattr(agent_mod, "mount_disk_file", fake_mount)
    monkeypatch.setattr(agent_mod, "unmount", lambda target, *, lazy=False: mounted.discard(Path(target)))
    monkeypatch.setattr(agent_mod.os.path, "ismount", lambda p: Path(p) in mounted)

    try:
        # 1. S3 down during _ensure_base_image must fail without mounting (0 leaked mounts).
        server.controls["down"] = 1
        down_store = Store("s3://bucket-down/e0", endpoint_url=endpoint, retry_for=0.05, timeout=0.5)
        try:
            with pytest.raises(StoreUnavailable):
                node_agent._ensure_base_image("alpine:3.22", down_store)
            assert mount_calls == 0
            assert mounted == set()
        finally:
            down_store.close()
            server.controls["down"] = 0

        # 2. Cross-store concurrent _ensure_base_image mounts once and isolates ChunkIndex per store.
        sa = node_agent._get_store(store_a_uri)
        sb = node_agent._get_store(store_b_uri)
        results: dict[str, str] = {}
        barrier = threading.Barrier(2)

        def prep(label: str, st: Store) -> None:
            barrier.wait(timeout=5.0)
            root, _, _ = node_agent._ensure_base_image("alpine:3.22", st)
            results[label] = root

        t_a = threading.Thread(target=prep, args=("a", sa))
        t_b = threading.Thread(target=prep, args=("b", sb))
        t_a.start()
        t_b.start()
        t_a.join(timeout=5.0)
        t_b.join(timeout=5.0)
        assert mount_calls == 1
        assert set(results) == {"a", "b"}

        # Verify bucket-b holds all packs for its published base image root.
        loaded_b = load_root(sb, results["b"])
        table_b = load_table(sb, loaded_b)
        check_packs(sb, table_b)
        assert (
            ChunkReader(sb, table_b, loaded_b.chunk_size, tmp_path / "cache-img-b").read(
                0, loaded_b.disk_size
            )
            == base_bytes
        )

        # 3. Sandbox step Publisher also isolates ChunkIndex between bucket-a and bucket-b.
        pub_a = node_agent._get_publisher(sa)
        pub_b = node_agent._get_publisher(sb)
        assert pub_a.index is not pub_b.index
        step_a, _ = pub_a.publish(step_disk, [(0, len(step_bytes))], DiskTable())
        step_b, _ = pub_b.publish(step_disk, [(0, len(step_bytes))], DiskTable())
        assert step_a.root == step_b.root
        loaded_step_b = load_root(sb, step_b.root)
        table_step_b = load_table(sb, loaded_step_b)
        check_packs(sb, table_step_b)
        assert (
            ChunkReader(sb, table_step_b, loaded_step_b.chunk_size, tmp_path / "cache-step-b").read(
                0, loaded_step_b.disk_size
            )
            == step_bytes
        )
    finally:
        node_agent.close()
        assert mounted == set()


def test_node_agent_rejects_concurrent_prepare_and_post_cleanup_snapshot(
    s3_endpoint: tuple[SimulatedS3, str], tmp_path: Path
) -> None:
    _, endpoint = s3_endpoint
    store_uri = "s3://cluster-bucket/race"
    entered = threading.Event()
    release = threading.Event()

    def slow_session(
        sandbox_id: str,
        image: str,
        store: Store,
        snapshot_id: str | None,
        restored_root: str | None,
        on_durable: Callable[[int, Durable], None],
    ) -> DiskSession:
        entered.set()
        release.wait(timeout=5.0)
        rootfs = tmp_path / "roots" / sandbox_id
        rootfs.mkdir(parents=True, exist_ok=True)
        return _FakeDiskSession(rootfs=rootfs, store=store, layers=("0" * 64,), on_durable=on_durable)

    agent = NodeSnapshotAgent(
        tmp_path / "vol", node_name="node-a", endpoint_url=endpoint, session_factory=slow_session
    )
    srv, thr, client = _start_agent_server(agent)
    try:
        # 1. Path traversal rejected on client before HTTP call.
        for bad in ("..", "a/b", "id?x=1", "id#frag", "bad id"):
            with pytest.raises(ValueError):
                client.cleanup(bad)
            with pytest.raises(ValueError):
                client.snapshot(bad, name="step-1")

        # 2. Concurrent prepare with same sandbox_id returns 409 immediately.
        first_result: list[dict[str, object]] = []
        t1 = threading.Thread(
            target=lambda: first_result.append(
                client.prepare(sandbox_id="sbx-dup", image="alpine:3.22", store=store_uri)
            )
        )
        t1.start()
        assert entered.wait(timeout=5.0)
        with pytest.raises(NodeAgentError, match="already exists or is preparing"):
            client.prepare(sandbox_id="sbx-dup", image="alpine:3.22", store=store_uri)
        release.set()
        t1.join(timeout=5.0)
        assert len(first_result) == 1

        # 3. Cleanup blocks new snapshots and marks closed.
        client.cleanup("sbx-dup")
        with pytest.raises(NodeAgentError, match="unknown sandbox"):
            client.snapshot("sbx-dup", name="step-1")
    finally:
        release.set()
        srv.shutdown()
        thr.join()
        srv.server_close()
        agent.close()


def test_node_agent_partial_xfs_prepare_cleans_up_disk_and_rejects_bad_image_root(
    s3_endpoint: tuple[SimulatedS3, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from sprout_ext.k8s import agent as agent_mod
    from sprout_ext.k8s.engine.format import image_manifest_key

    _, endpoint = s3_endpoint
    store_uri = "s3://cluster-bucket/partial"
    raw = Store(store_uri, endpoint_url=endpoint)
    slug = agent_mod._image_slug("bad-img:v1")
    raw.put(image_manifest_key(slug), b'{"image": "bad-img:v1", "root": "../escape"}')
    raw.close()

    node_agent = NodeSnapshotAgent(tmp_path / "vol", node_name="node-a", endpoint_url=endpoint)
    try:
        # Bad image root digest rejected with 502.
        with pytest.raises(agent_mod.AgentRequestError) as exc_info:
            node_agent._ensure_base_image("bad-img:v1", node_agent._get_store(store_uri))
        assert exc_info.value.status == 502

        # Partial _create_xfs_session failure closes disk and removes directory.
        closed_disks: list[bool] = []

        class _FakeDisk:
            mount_point = tmp_path / "mnt"
            layers = ("0" * 64,)

            def close(self, *, unmount_disk: bool = True) -> None:
                closed_disks.append(unmount_disk)

        monkeypatch.setattr(node_agent, "_ensure_template", lambda: tmp_path / "empty.img")
        monkeypatch.setattr(node_agent, "_ensure_base_image", lambda img, st: ("0" * 64, tmp_path, None))
        monkeypatch.setattr(agent_mod.SandboxDisk, "create", classmethod(lambda cls, *a, **kw: _FakeDisk()))
        monkeypatch.setattr(
            agent_mod,
            "mount_overlay",
            lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("overlay boom")),
        )

        with pytest.raises(RuntimeError, match="overlay boom"):
            node_agent._create_xfs_session(
                "sbx-partial", "img:v1", node_agent._get_store(store_uri), None, None, lambda s, d: None
            )
        assert closed_disks == [True]
        assert not (node_agent.sandboxes_dir / "sbx-partial").exists()
    finally:
        node_agent.close()
