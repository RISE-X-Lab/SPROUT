"""Unit tests for I2 ``KubernetesEnvironment``, kubeconfig loading, and ``run_with_gateway``."""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import httpx
import pytest
from harbor.models.task.config import EnvironmentConfig, NetworkMode, NetworkPolicy
from harbor.models.trial.paths import EnvironmentPaths, TrialPaths

from sprout._run.journal import journal_events
from sprout.harbor.agent import SproutOptions, run_with_gateway
from sprout.harbor.contracts import CheckpointableEnvironment, SandboxLostError
from sprout_ext.k8s.environment import KubernetesEnvironment
from sprout_ext.k8s.exec import RawExecOutcome
from sprout_ext.k8s.store import K8sSnapshotStore
from sprout_ext.k8s.transport import (
    K8sApiClient,
    K8sApiError,
    NodeAgentClient,
    NodeAgentUnavailableError,
    NodeWriteLostError,
    load_k8s_config,
)

pytestmark = pytest.mark.anyio


class _FakeK8sApi:
    """In-memory stub of ``K8sApiClient`` recording Pods and NetworkPolicies."""

    def __init__(self, nodes: dict[str, str]) -> None:
        self.nodes = {
            name: {
                "metadata": {"name": name, "labels": {"kubernetes.io/hostname": name}},
                "spec": {},
                "status": {
                    "conditions": [{"type": "Ready", "status": "True"}],
                    "addresses": [{"type": "InternalIP", "address": ip}],
                },
            }
            for name, ip in nodes.items()
        }
        self.pods: dict[tuple[str, str], dict[str, Any]] = {}
        self.netpols: dict[tuple[str, str], dict[str, Any]] = {}
        self.deleted_pods: list[str] = []

    def get_node(self, name: str) -> dict[str, Any]:
        if name not in self.nodes:
            raise K8sApiError(404, f"node {name} not found")
        return self.nodes[name]

    def list_nodes(self) -> list[dict[str, Any]]:
        return list(self.nodes.values())

    def create_pod(self, namespace: str, manifest: Mapping[str, Any]) -> dict[str, Any]:
        name = str(manifest["metadata"]["name"])
        stored = {**dict(manifest), "status": {"phase": "Running"}}
        self.pods[(namespace, name)] = stored
        return stored

    def get_pod(self, namespace: str, name: str) -> dict[str, Any]:
        if (namespace, name) not in self.pods:
            raise K8sApiError(404, "not found")
        return self.pods[(namespace, name)]

    def delete_pod(self, namespace: str, name: str, *, grace_period_seconds: int = 0) -> None:
        self.deleted_pods.append(name)
        self.pods.pop((namespace, name), None)

    def create_network_policy(self, namespace: str, manifest: Mapping[str, Any]) -> dict[str, Any]:
        name = str(manifest["metadata"]["name"])
        self.netpols[(namespace, name)] = dict(manifest)
        return dict(manifest)

    def delete_network_policy(self, namespace: str, name: str) -> None:
        self.netpols.pop((namespace, name), None)

    def close(self) -> None:
        return


class _FakeAgentClient:
    """In-memory stub of ``NodeAgentClient``."""

    def __init__(self, url: str) -> None:
        self.url = url
        self.prepared: list[dict[str, Any]] = []
        self.snapshots: list[tuple[str, str]] = []
        self.flushed: list[str] = []
        self.cleaned: list[str] = []
        self.snapshot_error: BaseException | None = None
        self.failed_flush_ids: list[str] = []
        self._counter = 0

    def prepare(
        self,
        *,
        sandbox_id: str,
        image: str,
        store: str,
        snapshot_id: str | None = None,
        timeout: float = 180.0,
    ) -> dict[str, Any]:
        self.prepared.append(
            {"sandbox_id": sandbox_id, "image": image, "store": store, "snapshot_id": snapshot_id}
        )
        return {
            "sandbox_id": sandbox_id,
            "rootfs": f"/var/lib/sprout-k8s/sandboxes/{sandbox_id}/rootfs",
            "restored_root": "a" * 64 if snapshot_id else None,
        }

    def snapshot(self, sandbox_id: str, *, name: str, timeout: float = 90.0) -> dict[str, Any]:
        self.snapshots.append((sandbox_id, name))
        if self.snapshot_error is not None:
            raise self.snapshot_error
        self._counter += 1
        return {"snapshot_id": f"k8s-snap-{self._counter}"}

    def flush(self, sandbox_id: str, *, timeout: float = 300.0) -> dict[str, Any]:
        self.flushed.append(sandbox_id)
        return {"failed_snapshot_ids": list(self.failed_flush_ids), "durable_count": self._counter}

    def cleanup(self, sandbox_id: str, *, timeout: float = 60.0) -> dict[str, Any]:
        self.cleaned.append(sandbox_id)
        return {"cleaned": True}


class _FakePodExecutor:
    """Records exec invocations and simulates file upload/download."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, list[str], bytes | None]] = []
        self.files: dict[str, bytes] = {}

    async def exec_raw(
        self,
        *,
        namespace: str,
        pod_name: str,
        container: str,
        argv: list[str],
        stdin_bytes: bytes | None = None,
        timeout_sec: float | None = None,
        max_output_bytes: int | None = 16 * 1024 * 1024,
    ) -> RawExecOutcome:
        self.calls.append((pod_name, list(argv), stdin_bytes))
        joined = " ".join(argv)
        if "base64 -d > " in joined:
            import base64 as _b64

            b64_part = joined.split("printf %s ", 1)[1].split(" | base64 -d", 1)[0].strip("'\"")
            path = joined.split("mv -f -- ", 1)[1].split()[-1].strip("'\"")
            self.files[path] = _b64.b64decode(b64_part)
            return RawExecOutcome(b"", b"", 0)
        if "cat > " in joined and stdin_bytes is not None:
            path = (
                joined.split("mv -f -- ", 1)[1].split()[-1].strip("'\"")
                if "mv -f -- " in joined
                else joined.split("cat > ", 1)[1].strip("'\"")
            )
            self.files[path] = stdin_bytes
            return RawExecOutcome(b"", b"", 0)
        if "wc -c < " in joined and "[ -f " in joined:
            path = argv[-1].split("wc -c < ", 1)[1].strip("'\"")
            if path in self.files:
                return RawExecOutcome(f"{len(self.files[path])}\n".encode(), b"", 0)
            return RawExecOutcome(b"", b"missing", 1)
        if argv and argv[-1].startswith("cat -- "):
            path = argv[-1].split("cat -- ", 1)[1].strip("'\"")
            if path in self.files:
                data = self.files[path]
                if max_output_bytes is not None:
                    data = data[:max_output_bytes]
                return RawExecOutcome(data, b"", 0)
            return RawExecOutcome(b"", b"missing", 1)
        return RawExecOutcome(b"ok\n", b"", 0)


class _FakeSnapStore(K8sSnapshotStore):
    def __init__(self, location: str, states: dict[str, str]) -> None:
        super().__init__(location)
        self._states = states

    async def status(self, snapshot_ids: Any) -> Mapping[str, Any]:
        return {sid: self._states.get(sid, "missing") for sid in snapshot_ids}


def _make_env(
    tmp_path: Path,
    *,
    k8s: _FakeK8sApi,
    agents: dict[str, _FakeAgentClient],
    executor: _FakePodExecutor,
    snap_store: _FakeSnapStore | None = None,
    **extra: Any,
) -> KubernetesEnvironment:
    env_dir = tmp_path / "task" / "environment"
    env_dir.mkdir(parents=True, exist_ok=True)
    trial_dir = tmp_path / "trial"
    trial_dir.mkdir(parents=True, exist_ok=True)
    paths = TrialPaths(trial_dir=trial_dir)
    paths.mkdir()

    def agent_factory(url: str) -> NodeAgentClient:
        return agents.setdefault(url, _FakeAgentClient(url))  # type: ignore[return-value]

    env_paths = EnvironmentPaths()
    default_mounts = extra.pop("mounts", None)
    if default_mounts is None:
        from harbor.models.trial.config import ServiceVolumeConfig

        default_mounts = [
            ServiceVolumeConfig(source=str(paths.agent_dir), target=str(env_paths.agent_dir)),
        ]
    gateway_host = extra.pop("gateway_host", "10.0.2.2")
    return KubernetesEnvironment(
        environment_dir=env_dir,
        environment_name="demo",
        session_id="demo__trial1__env",
        trial_paths=paths,
        task_env_config=EnvironmentConfig(docker_image="alpine:3.22", cpus=2, memory_mb=512),
        mounts=default_mounts,
        store="s3://sprout-test/bucket/",
        gateway_host=gateway_host,
        k8s_client=k8s,  # type: ignore[arg-type]
        agent_client_factory=agent_factory,
        pod_executor=executor,
        snapshot_store=snap_store,
        **extra,
    )


async def test_k8s_environment_fresh_start_exec_files_netpol_and_stop(tmp_path: Path) -> None:
    k8s = _FakeK8sApi({"node-a": "10.200.0.1", "node-b": "10.200.0.2"})
    agents: dict[str, _FakeAgentClient] = {}
    executor = _FakePodExecutor()
    env = _make_env(tmp_path, k8s=k8s, agents=agents, executor=executor, node_name="node-a")

    assert isinstance(env, CheckpointableEnvironment)
    assert env.type() == "k8s"
    assert env.store == "s3://sprout-test/bucket"
    assert env.fork_origin is None

    await env.start(force_build=False)
    desc = env.describe_sandbox()
    assert desc.backend == "k8s"
    assert desc.store == "s3://sprout-test/bucket"
    assert env.node_name == "node-a"
    assert "http://10.200.0.1:9100" in agents

    # Verify Pod spec includes nodeName, CPU/memory limits, and hostPath rootfs mount.
    ((_, pod_manifest),) = k8s.pods.items()
    assert pod_manifest["spec"]["nodeName"] == "node-a"
    limits = pod_manifest["spec"]["containers"][0]["resources"]["limits"]
    assert limits == {"cpu": "2", "memory": "512Mi"}
    assert pod_manifest["spec"]["volumes"][0]["hostPath"]["path"].endswith("/rootfs")

    # Verify gateway exposure, file transfer, exec, and dynamic NetworkPolicy.
    assert env.gateway_bind_host() == "0.0.0.0"
    async with env.expose_gateway(18443) as url:
        assert url == "http://10.0.2.2:18443/v1"

    src = tmp_path / "payload.bin"
    src.write_bytes(b"\x00hello\xff")
    await env.upload_file(src, "/work/payload.bin")
    dst = tmp_path / "out.bin"
    await env.download_file("/work/payload.bin", dst)
    assert dst.read_bytes() == b"\x00hello\xff"

    res = await env.exec("echo hi", cwd="/work")
    assert res.return_code == 0

    await env._apply_network_policy(NetworkPolicy(network_mode=NetworkMode.NO_NETWORK))
    assert len(k8s.netpols) == 1
    await env._apply_network_policy(NetworkPolicy(network_mode=NetworkMode.PUBLIC))
    assert len(k8s.netpols) == 0

    # Verify receipt file exists and records node_name.
    receipt = json.loads((env.trial_paths.trial_dir / f"{env.session_id}.k8s.json").read_text())
    assert receipt["backend"] == "k8s"
    assert receipt["node_name"] == "node-a"

    await env.stop(delete=True)
    assert len(k8s.deleted_pods) == 1
    assert len(agents["http://10.200.0.1:9100"].cleaned) == 1


async def test_k8s_environment_cross_node_resume_and_snapshot_fault_handling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    k8s = _FakeK8sApi({"node-a": "10.200.0.1", "node-b": "10.200.0.2"})
    agents: dict[str, _FakeAgentClient] = {}
    executor = _FakePodExecutor()

    # Uploading snapshot is rejected before contacting node agent.
    uploading_store = _FakeSnapStore("s3://sprout-test/bucket", {"snap-up": "uploading"})
    env_up = _make_env(
        tmp_path / "up",
        k8s=k8s,
        agents=agents,
        executor=executor,
        snap_store=uploading_store,
        snapshot="snap-up",
        source_run_id="run-a",
        source_step=2,
        node_name="node-b",
    )
    with pytest.raises(ValueError, match="still uploading"):
        await env_up.start(force_build=False)
    assert agents == {}

    # Present snapshot restores onto Node B via SPROUT_K8S_FORCE_NODE_NAME override.
    monkeypatch.setenv("SPROUT_K8S_FORCE_NODE_NAME", "node-b")
    present_store = _FakeSnapStore("s3://sprout-test/bucket", {"snap-ok": "present"})
    env_b = _make_env(
        tmp_path / "resume",
        k8s=k8s,
        agents=agents,
        executor=executor,
        snap_store=present_store,
        snapshot="snap-ok",
        source_run_id="run-a",
        source_step=2,
        node_name="node-a",
    )
    assert env_b.fork_origin is not None
    assert env_b.fork_origin.snapshot_id == "snap-ok"
    await env_b.start(force_build=False)
    assert env_b.node_name == "node-b"
    agent_b = agents["http://10.200.0.2:9100"]
    assert agent_b.prepared[0]["snapshot_id"] == "snap-ok"

    # Transient agent error returns None; WriteLost raises SandboxLostError.
    agent_b.snapshot_error = NodeAgentUnavailableError("busy")
    assert await env_b.take_snapshot("step-3") is None

    agent_b.snapshot_error = NodeWriteLostError("disk write-back EIO")
    with pytest.raises(SandboxLostError, match="disk write-back EIO"):
        await env_b.take_snapshot("step-4")

    await env_b.stop(delete=True)


async def test_run_with_gateway_end_to_end_and_write_lost_abort(tmp_path: Path) -> None:
    import http.server
    import threading

    class _MockModelHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or "0")
            self.rfile.read(length)
            body = json.dumps(
                {
                    "id": "chatcmpl-1",
                    "object": "chat.completion",
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": "done"},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7},
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    llm_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _MockModelHandler)
    llm_thr = threading.Thread(target=llm_srv.serve_forever, daemon=True)
    llm_thr.start()
    llm_url = f"http://127.0.0.1:{llm_srv.server_address[1]}/v1"

    try:
        k8s = _FakeK8sApi({"node-a": "10.200.0.1"})
        agents: dict[str, _FakeAgentClient] = {}
        executor = _FakePodExecutor()
        env = _make_env(
            tmp_path / "loss",
            k8s=k8s,
            agents=agents,
            executor=executor,
            node_name="node-a",
            gateway_host="127.0.0.1",
            gateway_bind_address="127.0.0.1",
        )
        await env.start(force_build=False)
        agent_a = agents["http://10.200.0.1:9100"]

        async def invoke_two_turns(token: str, gateway_url: str) -> None:
            async with httpx.AsyncClient() as client:
                r1 = await client.post(
                    f"{gateway_url}/chat/completions",
                    headers={"Authorization": f"Bearer {token}"},
                    json={"model": "m", "messages": [{"role": "user", "content": "turn 1"}]},
                )
                assert r1.status_code == 200
                agent_a.snapshot_error = NodeWriteLostError("forced WriteLost")
                await client.post(
                    f"{gateway_url}/chat/completions",
                    headers={"Authorization": f"Bearer {token}"},
                    json={
                        "model": "m",
                        "messages": [
                            {"role": "user", "content": "turn 1"},
                            {"role": "assistant", "content": "done"},
                            {"role": "user", "content": "turn 2"},
                        ],
                    },
                )

        logs_dir = tmp_path / "loss" / "logs"
        logs_dir.mkdir(parents=True)
        with pytest.raises(SandboxLostError, match="forced WriteLost"):
            await run_with_gateway(
                sandbox=env,
                logs_dir=logs_dir,
                slot="mini-swe-agent",
                slot_version="2.4.6",
                model_name="openai/m",
                instruction="test",
                persistence_dir="/var/lib/sprout-mini-swe-agent",
                base_url=llm_url,
                api_key="test-key",
                options=SproutOptions(snapshots=True),
                gateway_env=lambda token, url: {"OPENAI_API_KEY": token, "OPENAI_BASE_URL": url},
                invoke=invoke_two_turns,
            )

        events = journal_events(logs_dir / "trajectory.jsonl")
        ckpt = [e for e in events if e["type"] == "checkpoint.captured"]
        assert len(ckpt) == 1
        assert ckpt[0]["captured"] is False
        assert ckpt[0]["reason"] == "sandbox_lost"
        finished = [e for e in events if e["type"] == "run.finished"]
        assert finished[-1]["status"] == "failed"
        await env.stop(delete=True)
    finally:
        llm_srv.shutdown()
        llm_thr.join()
        llm_srv.server_close()


def test_load_k8s_config_extracts_and_cleans_pem_tempfiles(tmp_path: Path) -> None:
    ca_b64 = base64.b64encode(b"FAKE-CA").decode()
    cert_b64 = base64.b64encode(b"FAKE-CERT").decode()
    key_b64 = base64.b64encode(b"FAKE-KEY").decode()
    kubeconfig = tmp_path / "kubeconfig.yaml"
    kubeconfig.write_text(
        json.dumps(
            {
                "apiVersion": "v1",
                "kind": "Config",
                "current-context": "local",
                "clusters": [
                    {
                        "name": "k3s",
                        "cluster": {
                            "server": "https://127.0.0.1:16443",
                            "certificate-authority-data": ca_b64,
                            "insecure-skip-tls-verify": True,
                        },
                    }
                ],
                "users": [
                    {
                        "name": "admin",
                        "user": {
                            "client-certificate-data": cert_b64,
                            "client-key-data": key_b64,
                            "token": "demo-token",
                        },
                    }
                ],
                "contexts": [
                    {
                        "name": "local",
                        "context": {"cluster": "k3s", "user": "admin", "namespace": "sprout-ns"},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    cfg = load_k8s_config(kubeconfig=kubeconfig)
    assert cfg.server == "https://127.0.0.1:16443"
    assert cfg.namespace == "sprout-ns"
    assert cfg.bearer_token == "demo-token"
    assert len(cfg.temp_files) == 3
    for path in cfg.temp_files:
        assert path.is_file()

    # Verify client cleanup unlinks temp PEM files (skip TLS verification since fake PEM).
    client = K8sApiClient(
        type(cfg)(
            server="http://127.0.0.1:16443",
            namespace=cfg.namespace,
            bearer_token=cfg.bearer_token,
            verify_tls=False,
            temp_files=cfg.temp_files,
        )
    )
    client.close()
    for path in cfg.temp_files:
        assert not path.exists()


async def test_download_file_over_16mib_not_truncated_and_short_download_fails(tmp_path: Path) -> None:
    from sprout_ext.k8s.exec import KubectlPodExecutor

    big_payload = b"A" * (17 * 1024 * 1024)
    big_file = tmp_path / "remote_big.bin"
    big_file.write_bytes(big_payload)
    fake_kubectl = tmp_path / "fake-kubectl.sh"
    fake_kubectl.write_text(
        f"#!/bin/sh\ncase \"$*\" in\n  *'wc -c'*) printf '%d\\n' {len(big_payload)} ;;\n"
        f"  *'cat --'*) cat {big_file} ;;\n  *) echo ok ;;\nesac\n",
        encoding="utf-8",
    )
    fake_kubectl.chmod(0o755)

    k8s = _FakeK8sApi({"node-a": "10.200.0.1"})
    agents: dict[str, _FakeAgentClient] = {}
    env = _make_env(
        tmp_path / "big",
        k8s=k8s,
        agents=agents,
        executor=KubectlPodExecutor(kubectl_bin=str(fake_kubectl)),
        node_name="node-a",
    )
    await env.start(force_build=False)
    out = tmp_path / "downloaded.bin"
    await env.download_file("/work/big.bin", out)
    assert out.stat().st_size == len(big_payload)
    await env.stop(delete=True)

    # Verify truncated download raises RuntimeError instead of writing partial file.
    class _TruncatingExec(_FakePodExecutor):
        async def exec_raw(self, **kwargs: Any) -> RawExecOutcome:
            res = await super().exec_raw(**kwargs)
            if kwargs["argv"][-1].startswith("cat -- "):
                return RawExecOutcome(res.stdout[:10], b"", 0)
            return res

    trunc_exec = _TruncatingExec()
    trunc_exec.files["/work/f.bin"] = b"x" * 100
    env2 = _make_env(tmp_path / "trunc", k8s=k8s, agents=agents, executor=trunc_exec, node_name="node-a")
    await env2.start(force_build=False)
    with pytest.raises(RuntimeError, match="truncated download"):
        await env2.download_file("/work/f.bin", tmp_path / "bad.bin")
    assert not (tmp_path / "bad.bin").exists()
    await env2.stop(delete=True)


async def test_chroot_argv_blocks_injection_and_supports_numeric_uid(tmp_path: Path) -> None:
    k8s = _FakeK8sApi({"node-a": "10.200.0.1"})
    agents: dict[str, _FakeAgentClient] = {}
    executor = _FakePodExecutor()
    env = _make_env(tmp_path, k8s=k8s, agents=agents, executor=executor, node_name="node-a")

    with pytest.raises(ValueError, match="invalid environment variable name"):
        env._chroot_argv("echo ok", env={"BAD;id": "1"})
    with pytest.raises(ValueError, match="invalid sandbox user"):
        env._chroot_argv("echo ok", user="-c evil")
    with pytest.raises(ValueError, match="invalid negative uid"):
        env._chroot_argv("echo ok", user=-1)

    num_argv = env._chroot_argv("id", cwd="/-weird", env={"OK_VAR": "1"}, user=1000)
    assert "cd -- /-weird" in num_argv[-1]
    assert "uid=1000;" in num_argv[-1]

    named_argv = env._chroot_argv("id", user="alice")
    assert "su -s /bin/bash alice -c" in named_argv[-1]


async def test_pem_tempfiles_cleaned_on_parse_ssl_and_start_errors(tmp_path: Path) -> None:
    ca_b64 = base64.b64encode(b"NOT-A-VALID-PEM").decode()
    kc_missing_token = tmp_path / "kc-missing-token.yaml"
    kc_missing_token.write_text(
        json.dumps(
            {
                "apiVersion": "v1",
                "kind": "Config",
                "current-context": "c",
                "clusters": [
                    {
                        "name": "cl",
                        "cluster": {"server": "https://127.0.0.1:6443", "certificate-authority-data": ca_b64},
                    }
                ],
                "users": [{"name": "u", "user": {"tokenFile": "does-not-exist.tok"}}],
                "contexts": [{"name": "c", "context": {"cluster": "cl", "user": "u"}}],
            }
        ),
        encoding="utf-8",
    )
    before = set(Path("/tmp").glob("sprout-k8s-*.pem"))
    with pytest.raises(OSError):
        load_k8s_config(kubeconfig=kc_missing_token)
    assert set(Path("/tmp").glob("sprout-k8s-*.pem")) == before

    # K8sApiClient.__init__ cleans temp PEMs on ssl.SSLError.
    kc_bad_pem = tmp_path / "kc-bad-pem.yaml"
    kc_bad_pem.write_text(
        json.dumps(
            {
                "apiVersion": "v1",
                "kind": "Config",
                "current-context": "c",
                "clusters": [
                    {
                        "name": "cl",
                        "cluster": {"server": "https://127.0.0.1:6443", "certificate-authority-data": ca_b64},
                    }
                ],
                "users": [{"name": "u", "user": {"token": "tok"}}],
                "contexts": [{"name": "c", "context": {"cluster": "cl", "user": "u"}}],
            }
        ),
        encoding="utf-8",
    )
    import ssl

    cfg = load_k8s_config(kubeconfig=kc_bad_pem)
    assert len(cfg.temp_files) == 1
    with pytest.raises(ssl.SSLError):
        K8sApiClient(cfg)
    assert all(not p.exists() for p in cfg.temp_files)

    # KubernetesEnvironment.start() cleans up self._k8s if node lookup fails.
    kc_valid_http = tmp_path / "kc-http.yaml"
    kc_valid_http.write_text(
        json.dumps(
            {
                "apiVersion": "v1",
                "kind": "Config",
                "current-context": "c",
                "clusters": [
                    {
                        "name": "cl",
                        "cluster": {
                            "server": "http://127.0.0.1:1",
                            "certificate-authority-data": ca_b64,
                            "insecure-skip-tls-verify": True,
                        },
                    }
                ],
                "users": [{"name": "u", "user": {"token": "tok"}}],
                "contexts": [{"name": "c", "context": {"cluster": "cl", "user": "u"}}],
            }
        ),
        encoding="utf-8",
    )
    env_fail = _make_env(
        tmp_path / "start-fail",
        k8s=None,  # type: ignore[arg-type]
        agents={},
        executor=_FakePodExecutor(),
        kubeconfig=kc_valid_http,
        node_name="missing-node",
    )
    with pytest.raises(K8sApiError):
        await env_fail.start(force_build=False)
    assert set(Path("/tmp").glob("sprout-k8s-*.pem")) == before


async def test_k8s_api_blocks_path_traversal_and_netpol_409_is_idempotent(tmp_path: Path) -> None:
    from sprout_ext.k8s.transport import K8sConnectionConfig

    client = K8sApiClient(K8sConnectionConfig(server="http://127.0.0.1:1", verify_tls=False))
    try:
        with pytest.raises(ValueError, match="invalid pod_name"):
            client.delete_pod("default", "..")
        with pytest.raises(ValueError, match="invalid namespace"):
            client.get_pod("../kube-system", "pod-1")
        with pytest.raises(ValueError, match="invalid node_name"):
            client.get_node("node/a")
        with pytest.raises(ValueError, match="invalid policy_name"):
            client.delete_network_policy("default", "pol?x=1")
    finally:
        client.close()

    class _ConflictNetpolK8s(_FakeK8sApi):
        def create_network_policy(self, namespace: str, manifest: Mapping[str, Any]) -> dict[str, Any]:
            raise K8sApiError(409, "already exists")

    k8s = _ConflictNetpolK8s({"node-a": "10.200.0.1"})
    env = _make_env(tmp_path / "np", k8s=k8s, agents={}, executor=_FakePodExecutor(), node_name="node-a")
    await env.start(force_build=False)
    await env._apply_network_policy(NetworkPolicy(network_mode=NetworkMode.NO_NETWORK))
    assert env._netpol_name is not None
    await env.stop(delete=True)


def test_write_temp_pem_unlinks_file_on_enospc(monkeypatch: pytest.MonkeyPatch) -> None:
    import errno
    import os

    from sprout_ext.k8s.transport import _write_temp_pem

    before = set(Path("/tmp").glob("sprout-k8s-*.pem"))
    scratch: list[Path] = []
    monkeypatch.setattr(
        os,
        "write",
        lambda fd, data: (_ for _ in ()).throw(OSError(errno.ENOSPC, "No space left on device")),
    )
    with pytest.raises(OSError, match="No space left on device"):
        _write_temp_pem(base64.b64encode(b"FAKE-KEY").decode(), ".key.pem", scratch)
    assert len(scratch) == 1
    assert not scratch[0].exists()
    assert set(Path("/tmp").glob("sprout-k8s-*.pem")) == before


async def test_ipv6_node_internal_ip_gateway_and_in_cluster_urls_are_bracketed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sprout_ext.k8s import transport as transport_mod

    k8s = _FakeK8sApi({"node-v6": "fd00::1"})
    agents: dict[str, _FakeAgentClient] = {}
    env = _make_env(
        tmp_path / "v6",
        k8s=k8s,
        agents=agents,
        executor=_FakePodExecutor(),
        node_name="node-v6",
        gateway_host="fd00::2",
    )
    await env.start(force_build=False)
    assert "http://[fd00::1]:9100" in agents
    async with env.expose_gateway(18443) as url:
        assert url == "http://[fd00::2]:18443/v1"
    await env.stop(delete=True)

    # In-cluster KUBERNETES_SERVICE_HOST IPv6 literal.
    tok = tmp_path / "token"
    tok.write_text("sa-token", encoding="utf-8")
    ns = tmp_path / "namespace"
    ns.write_text("sprout-ns", encoding="utf-8")
    monkeypatch.delenv("KUBECONFIG", raising=False)
    monkeypatch.setattr(transport_mod, "_IN_CLUSTER_TOKEN", tok)
    monkeypatch.setattr(transport_mod, "_IN_CLUSTER_CA", tmp_path / "missing-ca")
    monkeypatch.setattr(transport_mod, "_IN_CLUSTER_NS", ns)
    monkeypatch.setenv("KUBERNETES_SERVICE_HOST", "fd00::10")
    monkeypatch.setenv("KUBERNETES_SERVICE_PORT", "6443")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "empty-home"))
    cfg = load_k8s_config()
    assert cfg.server == "https://[fd00::10]:6443"
    assert cfg.namespace == "sprout-ns"
