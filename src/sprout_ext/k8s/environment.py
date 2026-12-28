"""``KubernetesEnvironment``: Harbor ``BaseEnvironment`` + I2 ``CheckpointableEnvironment`` on K8s.

Runs one sandbox per Kubernetes Pod with its rootfs mounted from the co-located Node Snapshot
Agent's XFS/overlayfs volume. Supports CPU/memory limits, NetworkPolicy enforcement, explicit
node scheduling for cross-node resume/branching, per-step XFS snapshots, background S3 upload
flush, and ``SandboxLostError`` propagation on ``WriteLost``.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import re
import shlex
import socket
import tarfile
import time
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import uuid4

from harbor.environments.base import BaseEnvironment, ExecResult
from harbor.environments.capabilities import EnvironmentCapabilities, EnvironmentResourceCapabilities
from harbor.environments.definition import COMPOSE_FILE_NAME
from harbor.models.task.config import NetworkMode, NetworkPolicy
from harbor.models.trial.paths import EnvironmentPaths

from sprout.harbor.contracts import ForkOrigin, SandboxDescriptor, SandboxLostError
from sprout.harbor.environment import PERSISTENCE_DIR
from sprout.harbor.overlay import ImageOverlay, overlay_for
from sprout_ext.k8s.exec import KubectlPodExecutor, PodExecutor
from sprout_ext.k8s.store import K8sSnapshotStore
from sprout_ext.k8s.transport import (
    K8sApiClient,
    K8sApiError,
    NodeAgentClient,
    NodeAgentError,
    NodeWriteLostError,
    StoreConfigError,
    format_netloc,
    load_k8s_config,
    normalize_store_location,
)

_PATHS = EnvironmentPaths()
_LOG_DIRS = frozenset(
    str(path) for path in (_PATHS.agent_dir, _PATHS.user_agent_dir, _PATHS.verifier_dir, _PATHS.artifacts_dir)
)
_ROOTFS_MOUNT = "/sprout-rootfs"
_CONTAINER_NAME = "sandbox"
_NO_LIMIT_S = 24 * 3600
_DNS_INVALID_RE = re.compile(r"[^a-z0-9-]+")
_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_NUMERIC_USER_RE = re.compile(r"^\d+(?::\d+)?$")
_NAMED_USER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*\$?$")

_POD_INIT_SCRIPT = (
    "set -eu; "
    "for d in proc dev sys; do "
    f"mkdir -p {_ROOTFS_MOUNT}/$d; "
    f"mount --rbind /$d {_ROOTFS_MOUNT}/$d; "
    f"mount --make-rslave {_ROOTFS_MOUNT}/$d; "
    "done; "
    f"if [ -f /etc/resolv.conf ] && [ -d {_ROOTFS_MOUNT}/etc ]; then "
    f"touch {_ROOTFS_MOUNT}/etc/resolv.conf; "
    f"mount --bind /etc/resolv.conf {_ROOTFS_MOUNT}/etc/resolv.conf || true; "
    "fi; "
    "touch /tmp/sprout-pod-ready; "
    "trap 'exit 0' TERM INT; "
    "while :; do sleep 3600 & wait $!; done"
)


def _dns_label(raw: str, suffix: str) -> str:
    cleaned = _DNS_INVALID_RE.sub("-", raw.lower()).strip("-")
    prefix = cleaned[: max(1, 52 - len(suffix))].strip("-") or "sbx"
    return f"sprout-{prefix}-{suffix}"[:63].strip("-")


def _host_address() -> str:
    """Select this host's outbound IPv4 address without transmitting packets."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect(("1.1.1.1", 53))
        return str(probe.getsockname()[0])


def _parse_agent_endpoints(raw: Mapping[str, str] | None) -> dict[str, str]:
    if raw is not None:
        return {str(k): str(v).rstrip("/") for k, v in raw.items()}
    env_val = os.environ.get("SPROUT_K8S_AGENT_ENDPOINTS", "").strip()
    if not env_val:
        return {}
    parsed = json.loads(env_val)
    if not isinstance(parsed, dict):
        raise ValueError("SPROUT_K8S_AGENT_ENDPOINTS must be a JSON object mapping node_name -> url")
    return {str(k): str(v).rstrip("/") for k, v in parsed.items()}


def _check_source(snapshot: object, run_id: object, step: object, source_trial: object = None) -> None:
    """Validate resume arguments: either all absent or all valid."""
    if snapshot is None and run_id is None and step is None:
        if source_trial is not None:
            raise ValueError(f"source_trial needs a resume, got source_trial={source_trial!r}")
        return
    if not isinstance(snapshot, str) or not snapshot:
        raise ValueError(f"a resume needs the id of a snapshot, got snapshot={snapshot!r}")
    if not isinstance(run_id, str) or not run_id:
        raise ValueError(f"a resume needs the run that made the snapshot, got source_run_id={run_id!r}")
    if type(step) is not int or step < 1:
        raise ValueError(f"a resume needs the step of the snapshot, 1 or more, got source_step={step!r}")
    if source_trial is not None and (
        not isinstance(source_trial, (str, Path)) or not str(source_trial).strip()
    ):
        raise ValueError(
            f"source_trial must be a non-empty path when given, got source_trial={source_trial!r}"
        )


def _node_is_ready(node: Mapping[str, Any]) -> bool:
    spec = node.get("spec")
    if isinstance(spec, Mapping) and spec.get("unschedulable"):
        return False
    status = node.get("status")
    conditions = status.get("conditions", []) if isinstance(status, Mapping) else []
    return any(
        isinstance(cond, Mapping) and cond.get("type") == "Ready" and cond.get("status") == "True"
        for cond in conditions
    )


def _node_internal_ip(node: Mapping[str, Any]) -> str | None:
    status = node.get("status")
    addresses = status.get("addresses", []) if isinstance(status, Mapping) else []
    for entry in addresses:
        if isinstance(entry, Mapping) and entry.get("type") == "InternalIP" and entry.get("address"):
            return str(entry["address"])
    return None


class KubernetesEnvironment(BaseEnvironment):  # type: ignore[misc]
    """Harbor ``BaseEnvironment`` running one sandbox Pod backed by XFS snapshots and FUSE restore."""

    def __init__(
        self,
        *args: Any,
        store: str | None = None,
        namespace: str | None = None,
        kubeconfig: str | Path | None = None,
        context: str | None = None,
        node_name: str | None = None,
        node_selector: Mapping[str, str] | None = None,
        agent_port: int = 9100,
        node_agent_endpoints: Mapping[str, str] | None = None,
        runner_image: str | None = None,
        image_pull_policy: str = "IfNotPresent",
        gateway_host: str | None = None,
        gateway_bind_address: str | None = None,
        kubectl_bin: str | None = None,
        s3_endpoint: str | None = None,
        pod_ready_timeout: float = 120.0,
        snapshot_timeout: float = 90.0,
        flush_timeout: float = 300.0,
        pod_privileged: bool = False,
        snapshot: str | None = None,
        source_run_id: str | None = None,
        source_step: int | None = None,
        source_trial: str | Path | None = None,
        k8s_client: K8sApiClient | None = None,
        agent_client_factory: Callable[[str], NodeAgentClient] | None = None,
        pod_executor: PodExecutor | None = None,
        snapshot_store: K8sSnapshotStore | None = None,
        **kwargs: Any,
    ) -> None:
        """Validate task and Kubernetes backend options before touching the cluster."""
        super().__init__(*args, **kwargs)
        self._ignored_snapshot = snapshot if self.is_separate_verifier else None
        if self.is_separate_verifier:
            snapshot = source_run_id = source_step = source_trial = None
        _check_source(snapshot, source_run_id, source_step, source_trial)
        self.snapshot, self.source_run_id, self.source_step = snapshot, source_run_id, source_step
        self.source_trial: str | None = (
            str(Path(source_trial).expanduser().resolve()) if source_trial is not None else None
        )

        raw_store = store or os.environ.get("SPROUT_K8S_STORE")
        if not raw_store:
            raise ValueError(
                "KubernetesEnvironment requires store=<s3://bucket/prefix> (or SPROUT_K8S_STORE)"
            )
        try:
            self._store_uri = normalize_store_location(raw_store)
        except StoreConfigError as error:
            raise ValueError(str(error)) from error

        self._namespace_opt = namespace or os.environ.get("SPROUT_K8S_NAMESPACE")
        self._kubeconfig = kubeconfig
        self._context = context
        forced_node = os.environ.get("SPROUT_K8S_FORCE_NODE_NAME", "").strip()
        self._requested_node = forced_node or node_name or os.environ.get("SPROUT_K8S_NODE_NAME") or None
        self._node_selector = dict(node_selector or {})
        self._agent_port = int(agent_port)
        self._node_agent_endpoints = _parse_agent_endpoints(node_agent_endpoints)
        self._runner_image = runner_image or os.environ.get("SPROUT_K8S_RUNNER_IMAGE")
        self._image_pull_policy = image_pull_policy
        self._gateway_host = gateway_host or os.environ.get("SPROUT_K8S_GATEWAY_HOST")
        self._gateway_bind = gateway_bind_address or os.environ.get("SPROUT_K8S_GATEWAY_BIND")
        self._kubectl_bin = kubectl_bin or os.environ.get("SPROUT_K8S_KUBECTL") or "kubectl"
        self._s3_endpoint = s3_endpoint or os.environ.get("SPROUT_K8S_S3_ENDPOINT")
        self._pod_ready_timeout = float(pod_ready_timeout)
        self._snapshot_timeout = float(snapshot_timeout)
        self._flush_timeout = float(flush_timeout)
        self._pod_privileged = bool(pod_privileged)

        self._injected_k8s = k8s_client
        self._k8s: K8sApiClient | None = k8s_client
        self._agent_factory = agent_client_factory or (
            lambda url: NodeAgentClient(url, timeout=max(self._snapshot_timeout, 120.0))
        )
        self._executor: PodExecutor | None = pod_executor
        self._injected_store = snapshot_store
        self._snapshot_store: K8sSnapshotStore | None = snapshot_store

        self._sandbox_id: str | None = None
        self._pod_name: str | None = None
        self._namespace: str = self._namespace_opt or "default"
        self._node_name: str | None = None
        self._agent_client: NodeAgentClient | None = None
        self._rootfs_path: str | None = None
        self._restored_root: str | None = None
        self._netpol_name: str | None = None

    # --- Harbor capabilities & validation ---

    @staticmethod
    def type() -> str:
        return "k8s"

    @property
    def capabilities(self) -> EnvironmentCapabilities:
        return EnvironmentCapabilities(disable_internet=True, dynamic_network_policy=True)

    @classmethod
    def resource_capabilities(cls) -> EnvironmentResourceCapabilities:
        return EnvironmentResourceCapabilities(cpu_limit=True, memory_limit=True)

    @property
    def is_separate_verifier(self) -> bool:
        """True when Harbor created this environment for a separate verifier without agent log dir."""
        return str(_PATHS.agent_dir) not in self._mount_targets()

    def _validate_definition(self) -> None:
        if (self.environment_dir / COMPOSE_FILE_NAME).exists():
            raise ValueError(f"{self.environment_dir} has a {COMPOSE_FILE_NAME}; Sprout runs one Pod")
        if self.task_env_config.mcp_servers:
            raise ValueError("the task declares MCP servers; Sprout does not start them")
        extra = sorted(set(self._mount_targets()) - _LOG_DIRS)
        if extra:
            raise ValueError(f"a Sprout sandbox has no host mounts; the trial asks for {', '.join(extra)}")
        self._overlay: ImageOverlay | None = overlay_for(
            self.environment_dir, self.task_env_config.docker_image
        )
        if not self.task_env_config.docker_image and self._overlay is None:
            raise ValueError(
                f"{self.environment_dir} needs an image build: the task has no docker_image, and no "
                f"Dockerfile of only FROM, COPY and RUN. Sprout never builds an image"
            )

    # --- I2 CheckpointableEnvironment contract ---

    @property
    def store(self) -> str:
        """Canonical remote object-store URI holding this sandbox's snapshots."""
        return self._store_uri

    @property
    def image(self) -> str:
        """Base OCI image name for this sandbox."""
        return self._overlay.base if self._overlay else str(self.task_env_config.docker_image)

    @property
    def run_user(self) -> str:
        """Default user for commands inside the sandbox."""
        return str(self._resolve_user(None) or "root")

    @property
    def sandbox_id(self) -> str:
        """Active sandbox ID; raises ``RuntimeError`` before ``start`` or after ``stop``."""
        if self._sandbox_id is None:
            raise RuntimeError(f"the sandbox of {self.session_id} is not running")
        return self._sandbox_id

    @property
    def node_name(self) -> str | None:
        """Kubernetes node currently hosting this sandbox Pod."""
        return self._node_name

    @property
    def pod_name(self) -> str | None:
        """Kubernetes Pod name currently hosting this sandbox."""
        return self._pod_name

    @property
    def fork_origin(self) -> ForkOrigin | None:
        """Resume origin of a forked sandbox, or None for a fresh run."""
        if self.snapshot is None or self.source_run_id is None or self.source_step is None:
            return None
        return ForkOrigin(
            snapshot_id=self.snapshot,
            source_run_id=self.source_run_id,
            source_step=self.source_step,
            source_trial=self.source_trial,
        )

    def describe_sandbox(self) -> SandboxDescriptor:
        """Runtime metadata recorded in the trial journal."""
        return SandboxDescriptor(
            backend="k8s",
            sandbox_id=self.sandbox_id,
            image=self.image,
            store=self._store_uri,
            run_user=self.run_user,
        )

    def gateway_bind_host(self) -> str:
        """Host address where Sprout's local gateway binds for Pod access."""
        if self._gateway_bind:
            return self._gateway_bind
        if self._gateway_host:
            return "0.0.0.0"
        return _host_address()

    @asynccontextmanager
    async def expose_gateway(self, port: int) -> AsyncIterator[str]:
        """Yield the gateway ``/v1`` base URL reachable from inside the sandbox Pod."""
        host = self._gateway_host or _host_address()
        yield f"http://{format_netloc(host, port)}/v1"

    # --- Cluster & node agent wiring ---

    def _ensure_clients(self) -> tuple[K8sApiClient, PodExecutor]:
        if self._k8s is None:
            cfg = load_k8s_config(
                kubeconfig=self._kubeconfig, context=self._context, namespace=self._namespace_opt
            )
            self._namespace = self._namespace_opt or cfg.namespace
            self._k8s = K8sApiClient(cfg)
        elif self._namespace_opt:
            self._namespace = self._namespace_opt
        if self._executor is None:
            self._executor = KubectlPodExecutor(
                kubectl_bin=self._kubectl_bin,
                kubeconfig=self._kubeconfig,
                context=self._context,
            )
        return self._k8s, self._executor

    def _select_node(self, k8s: K8sApiClient) -> tuple[str, dict[str, Any] | None]:
        if self._requested_node:
            try:
                node_obj = k8s.get_node(self._requested_node)
            except K8sApiError as error:
                if error.status_code == 404:
                    raise ValueError(
                        f"requested Kubernetes node {self._requested_node!r} not found"
                    ) from error
                raise
            return self._requested_node, node_obj
        nodes = k8s.list_nodes()
        candidates: list[dict[str, Any]] = []
        for node in nodes:
            if not _node_is_ready(node):
                continue
            labels = (node.get("metadata") or {}).get("labels") or {}
            if all(labels.get(k) == v for k, v in self._node_selector.items()):
                candidates.append(node)
        if not candidates:
            raise RuntimeError(f"no Ready Kubernetes node matches selector {self._node_selector!r}")
        chosen = candidates[0]
        return str((chosen.get("metadata") or {})["name"]), chosen

    def _resolve_agent_url(self, node_name: str, node_obj: Mapping[str, Any] | None) -> str:
        if node_name in self._node_agent_endpoints:
            return self._node_agent_endpoints[node_name]
        ip = _node_internal_ip(node_obj) if node_obj is not None else None
        if not ip:
            raise RuntimeError(
                f"cannot determine Node Snapshot Agent URL for node {node_name!r}; "
                "set node_agent_endpoints or ensure the node reports an InternalIP"
            )
        return f"http://{format_netloc(ip, self._agent_port)}"

    def _build_pod_manifest(
        self, *, pod_name: str, sandbox_id: str, node_name: str, rootfs_path: str
    ) -> dict[str, Any]:
        resources: dict[str, dict[str, str]] = {}
        limits: dict[str, str] = {}
        if self._effective_cpus is not None:
            limits["cpu"] = str(self._effective_cpus)
        if self._effective_memory_mb is not None:
            limits["memory"] = f"{self._effective_memory_mb}Mi"
        if limits:
            resources["limits"] = limits

        if self._pod_privileged:
            security_context: dict[str, Any] = {"privileged": True}
        else:
            security_context = {
                "capabilities": {"add": ["SYS_CHROOT", "SYS_ADMIN"]},
                "seccompProfile": {"type": "Unconfined"},
            }

        container: dict[str, Any] = {
            "name": _CONTAINER_NAME,
            "image": self._runner_image or self.image,
            "imagePullPolicy": self._image_pull_policy,
            "command": ["/bin/sh", "-ec", _POD_INIT_SCRIPT],
            "securityContext": security_context,
            "volumeMounts": [{"name": "sprout-rootfs", "mountPath": _ROOTFS_MOUNT}],
        }
        if resources:
            container["resources"] = resources

        spec: dict[str, Any] = {
            "nodeName": node_name,
            "restartPolicy": "Never",
            "automountServiceAccountToken": False,
            "containers": [container],
            "volumes": [{"name": "sprout-rootfs", "hostPath": {"path": rootfs_path, "type": "Directory"}}],
        }
        if self._node_selector:
            spec["nodeSelector"] = dict(self._node_selector)

        return {
            "apiVersion": "v1",
            "kind": "Pod",
            "metadata": {
                "name": pod_name,
                "namespace": self._namespace,
                "labels": {
                    "app.kubernetes.io/managed-by": "sprout",
                    "sprout.dev/sandbox-id": sandbox_id,
                },
            },
            "spec": spec,
        }

    async def _wait_pod_ready(self, k8s: K8sApiClient, executor: PodExecutor, pod_name: str) -> None:
        deadline = time.monotonic() + self._pod_ready_timeout
        while True:
            pod = await asyncio.to_thread(k8s.get_pod, self._namespace, pod_name)
            status = pod.get("status") or {}
            phase = str(status.get("phase") or "")
            if phase in ("Failed", "Succeeded"):
                raise RuntimeError(f"sandbox pod {pod_name} exited early in phase {phase}: {status}")
            if phase == "Running":
                check = await executor.exec_raw(
                    namespace=self._namespace,
                    pod_name=pod_name,
                    container=_CONTAINER_NAME,
                    argv=["/bin/sh", "-c", "test -f /tmp/sprout-pod-ready"],
                    timeout_sec=10.0,
                )
                if check.return_code == 0:
                    return
            if time.monotonic() > deadline:
                raise TimeoutError(
                    f"sandbox pod {pod_name} did not become ready within {self._pod_ready_timeout} s "
                    f"(phase={phase!r})"
                )
            await asyncio.sleep(0.25)

    # --- Lifecycle ---

    async def start(self, force_build: bool) -> None:
        """Prepare XFS/FUSE rootfs on the target node, start the Pod, and stage task files."""
        if force_build:
            raise ValueError("Sprout never builds an image; run the trial without force_build")
        try:
            if self.snapshot is not None:
                store_client = self._snapshot_store or K8sSnapshotStore(
                    self._store_uri, endpoint_url=self._s3_endpoint
                )
                self._snapshot_store = store_client
                statuses = await store_client.status([self.snapshot])
                state = statuses.get(self.snapshot)
                if state == "uploading":
                    raise ValueError(f"snapshot {self.snapshot!r} is still uploading to {self._store_uri}")
                if state != "present":
                    raise ValueError(
                        f"{self._store_uri} holds no snapshot {self.snapshot!r} (status={state!r})"
                    )

            k8s, executor = self._ensure_clients()
            node_name, node_obj = await asyncio.to_thread(self._select_node, k8s)
            agent_url = self._resolve_agent_url(node_name, node_obj)
            agent_client = self._agent_factory(agent_url)

            suffix = uuid4().hex[:10]
            sandbox_id = _dns_label(self.session_id, suffix)
            pod_name = sandbox_id

            prepared = await asyncio.to_thread(
                agent_client.prepare,
                sandbox_id=sandbox_id,
                image=self.image,
                store=self._store_uri,
                snapshot_id=self.snapshot,
            )
            rootfs_path = str(prepared["rootfs"])
            restored_root = prepared.get("restored_root")

            self._sandbox_id = sandbox_id
            self._pod_name = pod_name
            self._node_name = node_name
            self._agent_client = agent_client
            self._rootfs_path = rootfs_path
            self._restored_root = str(restored_root) if restored_root else None

            if self._network_disabled:
                await self._set_deny_egress(True)
            manifest = self._build_pod_manifest(
                pod_name=pod_name, sandbox_id=sandbox_id, node_name=node_name, rootfs_path=rootfs_path
            )
            await asyncio.to_thread(k8s.create_pod, self._namespace, manifest)
            await self._wait_pod_ready(k8s, executor, pod_name)
            self._write_receipt()
            directories = [*self._mount_targets(), PERSISTENCE_DIR]
            await self._as_root(self._ensure_dirs_command(directories))
            if self.snapshot is None:
                if self._overlay:
                    await self._replay(self._overlay)
                await self._upload_environment_dir_after_start()
        except BaseException:
            await self.stop(delete=True)
            raise

    async def stop(self, delete: bool) -> None:
        """Delete the Pod, NetworkPolicy, and local node disk resources when ``delete=True``."""
        pod_name, self._pod_name = self._pod_name, None
        sandbox_id, self._sandbox_id = self._sandbox_id, None
        agent_client, self._agent_client = self._agent_client, None
        netpol_name, self._netpol_name = self._netpol_name, None

        if delete:
            if pod_name is not None and self._k8s is not None:
                try:
                    await asyncio.to_thread(
                        self._k8s.delete_pod, self._namespace, pod_name, grace_period_seconds=0
                    )
                    deadline = time.monotonic() + 5.0
                    while time.monotonic() < deadline:
                        try:
                            await asyncio.to_thread(self._k8s.get_pod, self._namespace, pod_name)
                        except K8sApiError as error:
                            if error.status_code == 404:
                                break
                            break
                        await asyncio.sleep(0.1)
                except K8sApiError as error:
                    self.logger.warning(f"failed to delete pod {pod_name}: {error}")
            if netpol_name is not None and self._k8s is not None:
                try:
                    await asyncio.to_thread(self._k8s.delete_network_policy, self._namespace, netpol_name)
                except K8sApiError as error:
                    self.logger.warning(f"failed to delete network policy {netpol_name}: {error}")
            if sandbox_id is not None and agent_client is not None:
                try:
                    await asyncio.to_thread(agent_client.cleanup, sandbox_id)
                except NodeAgentError as error:
                    self.logger.warning(f"failed to clean up node sandbox {sandbox_id}: {error}")

        if self._k8s is not None and self._injected_k8s is None:
            self._k8s.close()
            self._k8s = None
        if self._snapshot_store is not None and self._injected_store is None:
            self._snapshot_store.close()
            self._snapshot_store = None

    def _write_receipt(self) -> None:
        """Record Pod, node, store, image, and resume origin under the trial directory."""
        overlay = None if self.snapshot else self._overlay
        receipt = {
            "backend": "k8s",
            "sandbox_id": self._sandbox_id,
            "pod_name": self._pod_name,
            "namespace": self._namespace,
            "node_name": self._node_name,
            "store": self._store_uri,
            "image": self.image,
            "overlay": overlay and {"base": overlay.base, "runs": list(overlay.runs)},
            "snapshot": self.snapshot,
            "restored_root": self._restored_root,
            "source_run_id": self.source_run_id,
            "source_step": self.source_step,
            "source_trial": self.source_trial,
            "is_separate_verifier": self.is_separate_verifier,
            "ignored_snapshot": self._ignored_snapshot,
        }
        path = self.trial_paths.trial_dir / f"{self.session_id}.k8s.json"
        path.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")

    async def _replay(self, overlay: ImageOverlay) -> None:
        workdir = PurePosixPath(self.task_env_config.workdir or "/")
        for source, destination in overlay.copies:
            target = str(workdir / destination)
            if source.is_dir():
                await self.upload_dir(source, target)
            else:
                await self.upload_file(
                    source, f"{target}/{source.name}" if destination.endswith("/") else target
                )
        for command in overlay.runs:
            await self._as_root(command, cwd=str(workdir), timeout_sec=self.task_env_config.build_timeout_sec)

    # --- Command execution and file transfers ---

    def _require_running(self) -> tuple[str, PodExecutor]:
        if self._pod_name is None or self._executor is None:
            raise RuntimeError(f"the sandbox of {self.session_id} is not running")
        return self._pod_name, self._executor

    def _chroot_argv(
        self,
        shell_cmd: str,
        *,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        user: str | int | None = None,
    ) -> list[str]:
        parts: list[str] = []
        for key, value in (env or {}).items():
            if not isinstance(key, str) or not _ENV_KEY_RE.fullmatch(key):
                raise ValueError(f"invalid environment variable name: {key!r}")
            parts.append(f"export {key}={shlex.quote(value)}")
        if cwd:
            parts.append(f"cd -- {shlex.quote(cwd)}")
        parts.append(shell_cmd)
        script = "\n".join(parts)

        raw_user: str | int = self.run_user if user is None else user
        if isinstance(raw_user, bool):
            raise ValueError(f"invalid sandbox user: {raw_user!r}")
        if isinstance(raw_user, int):
            if raw_user < 0:
                raise ValueError(f"invalid negative uid: {raw_user!r}")
            account = str(raw_user)
        else:
            account = str(raw_user)

        if account in ("root", "0", "0:0"):
            return ["chroot", _ROOTFS_MOUNT, "/bin/bash", "-c", script]
        if _NUMERIC_USER_RE.fullmatch(account):
            uid_str, _, gid_str = account.partition(":")
            gid_expr = gid_str if gid_str else f"$(getent passwd {uid_str} | cut -d: -f4 || true)"
            q_script = shlex.quote(script)
            inner = (
                f'uid={uid_str}; gid="{gid_expr}"; [ -n "$gid" ] || gid="$uid"; '
                'if setpriv --reuid "$uid" --regid "$gid" --clear-groups -- true 2>/dev/null; then '
                f'exec setpriv --reuid "$uid" --regid "$gid" --clear-groups -- /bin/bash -c {q_script}; '
                "elif command -v python3 >/dev/null 2>&1; then "
                "exec python3 -c 'import os,sys; os.setgroups([]); os.setgid(int(sys.argv[2])); "
                'os.setuid(int(sys.argv[1])); os.execv("/bin/bash", ["/bin/bash", "-c", sys.argv[3]])\' '
                f'"$uid" "$gid" {q_script}; '
                "else "
                f'u="$(getent passwd "$uid" | cut -d: -f1)"; [ -n "$u" ] && '
                f'exec su -s /bin/bash "$u" -c {q_script}; '
                "exit 126; fi"
            )
            return ["chroot", _ROOTFS_MOUNT, "/bin/sh", "-ec", inner]
        if _NAMED_USER_RE.fullmatch(account):
            inner = f"exec su -s /bin/bash {shlex.quote(account)} -c {shlex.quote(script)}"
            return ["chroot", _ROOTFS_MOUNT, "/bin/sh", "-ec", inner]
        raise ValueError(f"invalid sandbox user specification: {account!r}")

    async def exec(
        self,
        command: str,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        timeout_sec: int | None = None,
        user: str | int | None = None,
    ) -> ExecResult:
        """Run ``command`` inside the Pod's chrooted XFS/overlayfs rootfs."""
        pod_name, executor = self._require_running()
        account = user if user is not None else self.run_user
        variables = self._merge_env(env) or {}
        if account not in ("root", "0", "0:0", 0) and "HOME" not in variables:
            command = (
                '_sprout_home="$(getent passwd "$(id -u)" | cut -d: -f6 || true)"; '
                '[ -n "$_sprout_home" ] && export HOME="$_sprout_home"\n'
                f"{command}"
            )
        directory = cwd or self.task_env_config.workdir or "/"
        limit = float(timeout_sec or _NO_LIMIT_S)
        argv = self._chroot_argv(command, cwd=directory, env=variables, user=account)
        outcome = await executor.exec_raw(
            namespace=self._namespace,
            pod_name=pod_name,
            container=_CONTAINER_NAME,
            argv=argv,
            timeout_sec=limit,
        )
        return ExecResult(
            stdout=outcome.stdout.decode("utf-8", errors="replace"),
            stderr=outcome.stderr.decode("utf-8", errors="replace"),
            return_code=outcome.return_code,
        )

    async def _as_root(self, command: str, *, cwd: str = "/", timeout_sec: float | None = None) -> None:
        limit = None if timeout_sec is None else int(timeout_sec)
        result = await self.exec(command, cwd=cwd, timeout_sec=limit, user="root")
        if result.return_code != 0:
            output = result.stderr or result.stdout
            raise RuntimeError(f"exit {result.return_code} from {command!r}: {output}")

    async def upload_file(self, source_path: Path | str, target_path: str) -> None:
        """Atomically copy one local file into ``target_path`` inside the sandbox rootfs."""
        import base64

        pod_name, executor = self._require_running()
        parent = shlex.quote(str(PurePosixPath(target_path).parent))
        dest = shlex.quote(str(target_path))
        tmp_dest = shlex.quote(f"{target_path}.sprout-tmp-{uuid4().hex[:8]}")
        data = Path(source_path).read_bytes()
        expected = len(data)
        if expected <= 32 * 1024:
            encoded = base64.b64encode(data).decode("ascii")
            script = (
                f"mkdir -p -- {parent} && printf %s {shlex.quote(encoded)} | base64 -d > {tmp_dest} && "
                f"mv -f -- {tmp_dest} {dest}"
            )
            outcome = await executor.exec_raw(
                namespace=self._namespace,
                pod_name=pod_name,
                container=_CONTAINER_NAME,
                argv=["chroot", _ROOTFS_MOUNT, "/bin/sh", "-ec", script],
                timeout_sec=120.0,
            )
        else:
            script = (
                f"mkdir -p -- {parent} && cat > {tmp_dest} && "
                f'[ "$(wc -c < {tmp_dest})" -eq {expected} ] && mv -f -- {tmp_dest} {dest}'
            )
            outcome = await executor.exec_raw(
                namespace=self._namespace,
                pod_name=pod_name,
                container=_CONTAINER_NAME,
                argv=["chroot", _ROOTFS_MOUNT, "/bin/sh", "-ec", script],
                stdin_bytes=data,
                timeout_sec=120.0,
            )
        if outcome.return_code != 0:
            raise RuntimeError(
                f"upload_file {target_path} failed (exit {outcome.return_code}): "
                f"{outcome.stderr.decode('utf-8', errors='replace')}"
            )

    async def upload_dir(self, source_dir: Path | str, target_dir: str) -> None:
        """Archive ``source_dir`` and extract into ``target_dir`` inside the sandbox rootfs."""
        import base64

        pod_name, executor = self._require_running()
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            tar.add(source_dir, arcname=".")
        archive_bytes = buf.getvalue()
        safe_dir = f"./{target_dir}" if str(target_dir).startswith("-") else str(target_dir)
        target = shlex.quote(safe_dir)
        if len(archive_bytes) <= 32 * 1024:
            encoded = base64.b64encode(archive_bytes).decode("ascii")
            script = (
                f"mkdir -p -- {target} && printf %s {shlex.quote(encoded)} | base64 -d | "
                f"tar -xzf - --no-same-owner -C {target}"
            )
            outcome = await executor.exec_raw(
                namespace=self._namespace,
                pod_name=pod_name,
                container=_CONTAINER_NAME,
                argv=["chroot", _ROOTFS_MOUNT, "/bin/sh", "-ec", script],
                timeout_sec=180.0,
            )
        else:
            outcome = await executor.exec_raw(
                namespace=self._namespace,
                pod_name=pod_name,
                container=_CONTAINER_NAME,
                argv=[
                    "chroot",
                    _ROOTFS_MOUNT,
                    "/bin/sh",
                    "-ec",
                    f"mkdir -p -- {target} && tar -xzf - --no-same-owner -C {target}",
                ],
                stdin_bytes=archive_bytes,
                timeout_sec=180.0,
            )
        if outcome.return_code != 0:
            raise RuntimeError(
                f"upload_dir {target_dir} failed (exit {outcome.return_code}): "
                f"{outcome.stderr.decode('utf-8', errors='replace')}"
            )

    async def download_file(self, source_path: str, target_path: Path | str) -> None:
        """Read ``source_path`` from the sandbox rootfs without truncation and verify byte length."""
        pod_name, executor = self._require_running()
        src = shlex.quote(str(source_path))
        size_outcome = await executor.exec_raw(
            namespace=self._namespace,
            pod_name=pod_name,
            container=_CONTAINER_NAME,
            argv=["chroot", _ROOTFS_MOUNT, "/bin/sh", "-ec", f"[ -f {src} ] && wc -c < {src}"],
            timeout_sec=30.0,
        )
        if size_outcome.return_code != 0:
            raise RuntimeError(
                f"download_file {source_path} stat failed (exit {size_outcome.return_code}): "
                f"{size_outcome.stderr.decode('utf-8', errors='replace')}"
            )
        try:
            expected_size = int(size_outcome.stdout.decode("utf-8", errors="replace").strip())
        except ValueError as error:
            raise RuntimeError(
                f"download_file {source_path}: invalid size output {size_outcome.stdout!r}"
            ) from error
        outcome = await executor.exec_raw(
            namespace=self._namespace,
            pod_name=pod_name,
            container=_CONTAINER_NAME,
            argv=["chroot", _ROOTFS_MOUNT, "/bin/sh", "-ec", f"cat -- {src}"],
            timeout_sec=120.0,
            max_output_bytes=None,
        )
        if outcome.return_code != 0:
            raise RuntimeError(
                f"download_file {source_path} failed (exit {outcome.return_code}): "
                f"{outcome.stderr.decode('utf-8', errors='replace')}"
            )
        if len(outcome.stdout) != expected_size:
            raise RuntimeError(
                f"download_file {source_path}: truncated download "
                f"({len(outcome.stdout)} of {expected_size} bytes)"
            )
        target = Path(target_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(outcome.stdout)

    async def download_dir(self, source_dir: str, target_dir: Path | str) -> None:
        """Copy ``source_dir`` from the sandbox rootfs into ``target_dir``."""
        await self.download_dir_with_exclusions(source_dir=source_dir, target_dir=target_dir, exclude=[])

    # --- Network policy & snapshots ---

    async def _set_deny_egress(self, deny: bool) -> None:
        if self._k8s is None or self._sandbox_id is None:
            return
        policy_name = f"{self._sandbox_id}-deny-egress"[:63].strip("-")
        if deny:
            manifest = {
                "apiVersion": "networking.k8s.io/v1",
                "kind": "NetworkPolicy",
                "metadata": {"name": policy_name, "namespace": self._namespace},
                "spec": {
                    "podSelector": {"matchLabels": {"sprout.dev/sandbox-id": self._sandbox_id}},
                    "policyTypes": ["Egress"],
                    "egress": [],
                },
            }
            try:
                await asyncio.to_thread(self._k8s.create_network_policy, self._namespace, manifest)
            except K8sApiError as error:
                if error.status_code != 409:
                    raise
            self._netpol_name = policy_name
        elif self._netpol_name is not None:
            name, self._netpol_name = self._netpol_name, None
            await asyncio.to_thread(self._k8s.delete_network_policy, self._namespace, name)

    async def _apply_network_policy(self, network_policy: NetworkPolicy) -> None:
        await self._set_deny_egress(network_policy.network_mode == NetworkMode.NO_NETWORK)

    async def take_snapshot(self, name: str) -> str | None:
        """Trigger a per-step XFS snapshot on the Node Agent; raise ``SandboxLostError`` on ``WriteLost``."""
        if self._agent_client is None or self._sandbox_id is None:
            raise RuntimeError(f"the sandbox of {self.session_id} is not running")
        try:
            result = await asyncio.to_thread(
                self._agent_client.snapshot,
                self._sandbox_id,
                name=name,
                timeout=self._snapshot_timeout,
            )
        except NodeWriteLostError as error:
            raise SandboxLostError(str(error)) from error
        except (NodeAgentError, OSError) as error:
            self.logger.warning(f"k8s snapshot {name} of {self.session_id} failed: {error}")
            return None
        snapshot_id = result.get("snapshot_id")
        return str(snapshot_id) if snapshot_id else None

    async def flush_snapshots(self) -> frozenset[str]:
        """Wait for all pending snapshots of this sandbox to become durable in remote storage."""
        if self._agent_client is None or self._sandbox_id is None:
            return frozenset()
        result = await asyncio.to_thread(
            self._agent_client.flush, self._sandbox_id, timeout=self._flush_timeout
        )
        failed = result.get("failed_snapshot_ids") or ()
        return frozenset(str(sid) for sid in failed if sid)
