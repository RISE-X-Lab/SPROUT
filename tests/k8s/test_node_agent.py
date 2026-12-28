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
