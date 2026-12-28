"""Centralized HTTP/HTTPS transport layer for the Kubernetes snapshot backend.

This is the single module in ``src/sprout_ext/k8s/`` permitted to import HTTP clients
(``http.client`` and ``httpx``). It provides:
- ``Store``: S3-compatible object storage client (``http://``, ``https://``, ``s3://``).
- ``NodeAgentClient``: bounded-timeout HTTP client for Node Snapshot Agent DaemonSet APIs.
- ``K8sApiClient``: lightweight Kubernetes REST API client (kubeconfig or in-cluster).
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import logging
import os
import random
import re
import ssl
import tempfile
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import httpx
import yaml

from sprout_ext.k8s.engine.format import SnapshotError

log = logging.getLogger("sprout_ext.k8s.transport")

S3_ENDPOINT_ENV_VARS = ("SPROUT_K8S_S3_ENDPOINT", "AWS_ENDPOINT_URL")
_IN_CLUSTER_TOKEN = Path("/var/run/secrets/kubernetes.io/serviceaccount/token")
_IN_CLUSTER_CA = Path("/var/run/secrets/kubernetes.io/serviceaccount/ca.crt")
_IN_CLUSTER_NS = Path("/var/run/secrets/kubernetes.io/serviceaccount/namespace")
_BUCKET_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,62}$")
_BAD_PATH_CHARS = frozenset("/\\?#%")


def _validate_path_segment(value: object, label: str) -> str:
    """Validate one URL path segment, rejecting traversal, separators, whitespace, and control chars."""
    if not isinstance(value, str) or not value or value in (".", ".."):
        raise ValueError(f"invalid {label}: {value!r}")
    if any(ch in _BAD_PATH_CHARS or ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError(f"invalid {label}: {value!r}")
    return value


def _cleanup_paths(paths: list[Path] | tuple[Path, ...]) -> None:
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            log.debug("failed to unlink temp kubeconfig PEM %s", path)


class StoreConfigError(SnapshotError):
    """The object store URI or endpoint configuration is invalid."""


class StoreUnavailable(SnapshotError):
    """The object store did not respond successfully within the retry budget."""


class StoreAuthError(SnapshotError):
    """The object store rejected the request with 401 or 403."""


class ObjectMissing(SnapshotError):
    """The object store reported 404 Not Found."""


class NodeAgentError(RuntimeError):
    """Error returned by a Node Snapshot Agent."""


class NodeAgentUnavailableError(NodeAgentError):
    """Node Snapshot Agent could not be reached or timed out."""


class NodeWriteLostError(NodeAgentError):
    """Node Snapshot Agent reported unrecoverable write-back loss on the sandbox disk."""


class K8sApiError(RuntimeError):
    """Error returned by the Kubernetes API server."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code


def _validate_uri_parts(raw: str, *, allow_s3: bool) -> tuple[str, str, int | None, str]:
    """Parse and strictly validate URI scheme, host/bucket, optional port, and normalized path."""
    if not isinstance(raw, str) or not raw.strip():
        raise StoreConfigError("snapshot store location must be a non-empty URI")
    stripped = raw.strip()
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in stripped):
        raise StoreConfigError(f"store URI must not contain whitespace or control chars: {raw!r}")
    parts = urlsplit(stripped)
    allowed = ("s3", "http", "https") if allow_s3 else ("http", "https")
    if parts.scheme not in allowed:
        raise StoreConfigError(f"unsupported store URI scheme {parts.scheme!r} in {raw!r}")
    if parts.username is not None or parts.password is not None:
        raise StoreConfigError(f"store URI must not contain userinfo credentials: {raw!r}")
    if parts.query or parts.fragment:
        raise StoreConfigError(f"store URI must not contain query or fragment: {raw!r}")
    try:
        port = parts.port
    except ValueError as error:
        raise StoreConfigError(f"invalid port in store URI {raw!r}: {error}") from error
    host = parts.hostname or ""
    if not host:
        raise StoreConfigError(f"store URI missing host/bucket: {raw!r}")
    if parts.scheme == "s3":
        if port is not None or ":" in parts.netloc:
            raise StoreConfigError(f"s3:// URI bucket must not include a port: {raw!r}")
        if not _BUCKET_RE.fullmatch(host) or ".." in host:
            raise StoreConfigError(f"invalid s3:// bucket name {host!r} in {raw!r}")
    path = parts.path.rstrip("/")
    for segment in path.split("/"):
        if segment in (".", ".."):
            raise StoreConfigError(f"store URI path must not contain traversal segment {segment!r}: {raw!r}")
    return parts.scheme, host, port, path


def format_netloc(host: str, port: int | None) -> str:
    """Format ``host`` (bracketing IPv6 literals) and optional ``port`` into a valid netloc."""
    bare = host.strip("[]")
    formatted_host = f"[{bare}]" if ":" in bare else bare
    return f"{formatted_host}:{port}" if port is not None else formatted_host


def normalize_store_location(location: str) -> str:
    """Validate and canonicalize an object store location URI (removing trailing slashes)."""
    scheme, host, port, path = _validate_uri_parts(location, allow_s3=True)
    netloc = format_netloc(host, port)
    return f"{scheme}://{netloc}{path}"


def resolve_http_endpoint(location: str, *, endpoint_url: str | None = None) -> tuple[str, str]:
    """Return ``(canonical_location, http_base_url)`` for ``s3://`` or ``http(s)://`` URIs."""
    canonical = normalize_store_location(location)
    scheme, host, _, path = _validate_uri_parts(canonical, allow_s3=True)
    if scheme in ("http", "https"):
        return canonical, canonical
    endpoint = endpoint_url
    if not endpoint:
        for env_name in S3_ENDPOINT_ENV_VARS:
            candidate = os.environ.get(env_name, "").strip()
            if candidate:
                endpoint = candidate
                break
    if not endpoint:
        raise StoreConfigError(
            f"cannot resolve {canonical!r} without an HTTP endpoint; set SPROUT_K8S_S3_ENDPOINT "
            f"or AWS_ENDPOINT_URL"
        )
    ep_scheme, ep_host, ep_port, ep_path = _validate_uri_parts(endpoint, allow_s3=False)
    ep_netloc = format_netloc(ep_host, ep_port)
    base = f"{ep_scheme}://{ep_netloc}{ep_path}"
    prefix = path.strip("/")
    http_url = f"{base}/{host}/{prefix}" if prefix else f"{base}/{host}"
    return canonical, http_url


class Store:
    """Thread-safe HTTP/HTTPS client for S3-compatible snapshot object storage."""

    def __init__(
        self,
        url: str,
        *,
        endpoint_url: str | None = None,
        timeout: float = 30.0,
        retry_for: float = 20.0,
        ca_bundle: str | Path | None = None,
    ) -> None:
        self.location, self.http_url = resolve_http_endpoint(url, endpoint_url=endpoint_url)
        parts = urlsplit(self.http_url)
        assert parts.hostname is not None
        self._scheme = parts.scheme
        self._host = parts.hostname
        self._port = parts.port or (443 if self._scheme == "https" else 80)
        self._prefix = parts.path.rstrip("/")
        self._timeout = timeout
        self._retry_for = retry_for
        self._ssl_context = (
            ssl.create_default_context(cafile=str(ca_bundle) if ca_bundle else None)
            if self._scheme == "https"
            else None
        )
        self._local = threading.local()
        self._connections: set[http.client.HTTPConnection] = set()
        self._conn_lock = threading.Lock()

    def _new_connection(self) -> http.client.HTTPConnection:
        if self._scheme == "https":
            conn: http.client.HTTPConnection = http.client.HTTPSConnection(
                self._host, self._port, timeout=self._timeout, context=self._ssl_context
            )
        else:
            conn = http.client.HTTPConnection(self._host, self._port, timeout=self._timeout)
        with self._conn_lock:
            self._connections.add(conn)
        return conn

    def _discard_connection(self, connection: http.client.HTTPConnection) -> None:
        connection.close()
        with self._conn_lock:
            self._connections.discard(connection)

    def _once(self, method: str, key: str, body: bytes | None, headers: dict[str, str]) -> tuple[int, bytes]:
        connection: http.client.HTTPConnection | None = getattr(self._local, "connection", None)
        if connection is None:
            connection = self._new_connection()
            self._local.connection = connection
        clean_key = key.lstrip("/")
        target = f"{self._prefix}/{clean_key}" if self._prefix else f"/{clean_key}"
        try:
            connection.request(method, target, body=body, headers=headers)
            response = connection.getresponse()
            data = response.read()
        except (OSError, http.client.HTTPException):
            self._discard_connection(connection)
            self._local.connection = None
            raise
        if method == "HEAD":
            data = response.headers.get("Content-Length", "0").encode()
        return response.status, data

    def _request(
        self,
        method: str,
        key: str,
        body: bytes | None,
        headers: dict[str, str],
        *,
        retry_for: float | None = None,
        ok_statuses: tuple[int, ...] = (200, 206),
    ) -> bytes:
        """Send one HTTP request, retrying transport errors and 5xx until ``retry_for`` expires."""
        budget = self._retry_for if retry_for is None else retry_for
        deadline = time.monotonic() + max(0.0, budget)
        delay = 0.05
        while True:
            try:
                status, data = self._once(method, key, body, headers)
                problem = f"HTTP {status}"
            except (OSError, http.client.HTTPException) as error:
                status, data = 0, b""
                problem = f"{type(error).__name__}: {error}"
            if status in ok_statuses:
                return data
            if status == 404:
                raise ObjectMissing(f"{key}: the object does not exist")
            if status in (401, 403):
                raise StoreAuthError(f"{method} {key}: authorization failed ({problem})")
            if status and status < 500:
                raise SnapshotError(f"{method} {key}: {problem}")
            if time.monotonic() + delay > deadline:
                raise StoreUnavailable(f"{method} {key}: {problem}")
            time.sleep(delay * random.uniform(0.5, 1.0))
            delay = min(delay * 2.0, 2.0)

    def put(self, key: str, data: bytes, *, retry_for: float | None = None) -> None:
        """Upload ``data`` under ``key`` with an ``x-amz-checksum-sha256`` header."""
        checksum = base64.b64encode(hashlib.sha256(data).digest()).decode("ascii")
        self._request("PUT", key, data, {"x-amz-checksum-sha256": checksum}, retry_for=retry_for)

    def get(self, key: str, start: int = 0, length: int | None = None) -> bytes:
        """Read an object or byte range; a short range reply raises ``SnapshotError``."""
        if length is None:
            return self._request("GET", key, None, {})
        data = self._request("GET", key, None, {"Range": f"bytes={start}-{start + length - 1}"})
        if len(data) != length:
            raise SnapshotError(f"{key}: the store returned {len(data)} of {length} bytes")
        return data

    def size(self, key: str) -> int:
        """Return byte length of ``key`` via ``HEAD``."""
        return int(self._request("HEAD", key, None, {}))

    def exists(self, key: str) -> bool:
        """Return True if ``key`` exists, False on 404; raises on auth/availability failures."""
        try:
            self._request("HEAD", key, None, {})
            return True
        except ObjectMissing:
            return False

    def delete(self, key: str) -> None:
        """Idempotently delete ``key``; 404 is treated as already absent."""
        try:
            self._request("DELETE", key, None, {}, ok_statuses=(200, 204))
        except ObjectMissing:
            return

    def close(self) -> None:
        """Close tracked HTTP connections."""
        with self._conn_lock:
            conns = list(self._connections)
            self._connections.clear()
        for conn in conns:
            conn.close()


class NodeAgentClient:
    """HTTP client for talking to a Node Snapshot Agent DaemonSet endpoint."""

    def __init__(self, base_url: str, *, timeout: float = 120.0, connect_timeout: float = 10.0) -> None:
        self.base_url = base_url.rstrip("/")
        self._timeout = httpx.Timeout(timeout, connect=connect_timeout)

    def _call(
        self,
        method: str,
        path: str,
        *,
        payload: Mapping[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        req_timeout = (
            httpx.Timeout(timeout, connect=min(10.0, timeout)) if timeout is not None else self._timeout
        )
        url = f"{self.base_url}{path}"
        try:
            with httpx.Client(timeout=req_timeout) as client:
                response = client.request(method, url, json=dict(payload) if payload is not None else None)
        except httpx.HTTPError as error:
            raise NodeAgentUnavailableError(f"node agent {method} {url} failed: {error}") from error
        body: dict[str, Any]
        try:
            parsed = response.json()
            body = parsed if isinstance(parsed, dict) else {"detail": parsed}
        except ValueError:
            body = {"error": response.text.strip()}
        if response.status_code >= 400:
            code = str(body.get("code") or "")
            msg = str(body.get("error") or body.get("detail") or f"HTTP {response.status_code}")
            if code == "write_lost" or response.status_code == 410:
                raise NodeWriteLostError(msg)
            if response.status_code >= 500:
                raise NodeAgentUnavailableError(f"node agent {method} {path}: {msg}")
            raise NodeAgentError(f"node agent {method} {path}: {msg}")
        return body

    def health(self, *, timeout: float = 5.0) -> dict[str, Any]:
        """Check node agent health and XFS readiness."""
        return self._call("GET", "/v1/health", timeout=timeout)

    def prepare(
        self,
        *,
        sandbox_id: str,
        image: str,
        store: str,
        snapshot_id: str | None = None,
        timeout: float = 180.0,
    ) -> dict[str, Any]:
        """Prepare a writable overlay rootfs for ``sandbox_id`` (fresh or restored)."""
        safe_id = _validate_path_segment(sandbox_id, "sandbox_id")
        payload: dict[str, Any] = {"sandbox_id": safe_id, "image": image, "store": store}
        if snapshot_id is not None:
            payload["snapshot_id"] = _validate_path_segment(snapshot_id, "snapshot_id")
        return self._call("POST", "/v1/sandboxes/prepare", payload=payload, timeout=timeout)

    def snapshot(self, sandbox_id: str, *, name: str, timeout: float = 90.0) -> dict[str, Any]:
        """Clone the sandbox writable disk and return its stable ``snapshot_id``."""
        safe_id = _validate_path_segment(sandbox_id, "sandbox_id")
        return self._call(
            "POST",
            f"/v1/sandboxes/{quote(safe_id, safe='')}/snapshot",
            payload={"name": name},
            timeout=timeout,
        )

    def flush(self, sandbox_id: str, *, timeout: float = 300.0) -> dict[str, Any]:
        """Wait for all background uploads of ``sandbox_id`` to become durable."""
        safe_id = _validate_path_segment(sandbox_id, "sandbox_id")
        return self._call(
            "POST",
            f"/v1/sandboxes/{quote(safe_id, safe='')}/flush",
            payload={"timeout": timeout},
            timeout=timeout + 15.0,
        )

    def cleanup(self, sandbox_id: str, *, timeout: float = 60.0) -> dict[str, Any]:
        """Unmount and delete local resources for ``sandbox_id``."""
        safe_id = _validate_path_segment(sandbox_id, "sandbox_id")
        return self._call("DELETE", f"/v1/sandboxes/{quote(safe_id, safe='')}", timeout=timeout)


@dataclass(frozen=True)
class K8sConnectionConfig:
    """Resolved connection parameters for the Kubernetes API server."""

    server: str
    namespace: str = "default"
    bearer_token: str | None = None
    ca_cert_path: str | None = None
    client_cert_path: str | None = None
    client_key_path: str | None = None
    verify_tls: bool = True
    temp_files: tuple[Path, ...] = ()


def _write_temp_pem(data_b64: str, suffix: str, scratch: list[Path]) -> str:
    raw = base64.b64decode(data_b64)
    fd, path = tempfile.mkstemp(prefix="sprout-k8s-", suffix=suffix)
    temp = Path(path)
    scratch.append(temp)
    try:
        try:
            os.chmod(path, 0o600)
            os.write(fd, raw)
        finally:
            os.close(fd)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise
    return str(temp)


def load_k8s_config(
    *, kubeconfig: str | Path | None = None, context: str | None = None, namespace: str | None = None
) -> K8sConnectionConfig:
    """Load Kubernetes API connection details from kubeconfig or in-cluster service account."""
    cfg_path: Path | None = None
    if kubeconfig is not None:
        cfg_path = Path(kubeconfig).expanduser()
    elif os.environ.get("KUBECONFIG"):
        first = os.environ["KUBECONFIG"].split(os.pathsep)[0].strip()
        if first:
            cfg_path = Path(first).expanduser()
    elif (Path.home() / ".kube" / "config").is_file():
        cfg_path = Path.home() / ".kube" / "config"

    if cfg_path is not None and cfg_path.is_file():
        return _parse_kubeconfig(cfg_path, context=context, namespace=namespace)
    if _IN_CLUSTER_TOKEN.is_file() and os.environ.get("KUBERNETES_SERVICE_HOST"):
        host = os.environ["KUBERNETES_SERVICE_HOST"].strip()
        port_raw = os.environ.get("KUBERNETES_SERVICE_PORT", "443").strip()
        try:
            port_num = int(port_raw)
        except ValueError as error:
            raise K8sApiError(0, f"invalid KUBERNETES_SERVICE_PORT: {port_raw!r}") from error
        ns = namespace or (
            _IN_CLUSTER_NS.read_text(encoding="utf-8").strip() if _IN_CLUSTER_NS.is_file() else "default"
        )
        return K8sConnectionConfig(
            server=f"https://{format_netloc(host, port_num)}",
            namespace=ns or "default",
            bearer_token=_IN_CLUSTER_TOKEN.read_text(encoding="utf-8").strip(),
            ca_cert_path=str(_IN_CLUSTER_CA) if _IN_CLUSTER_CA.is_file() else None,
            verify_tls=True,
        )
    raise K8sApiError(0, f"no kubeconfig found at {cfg_path} and not running in a Kubernetes cluster")


def _parse_kubeconfig(
    path: Path, *, context: str | None = None, namespace: str | None = None
) -> K8sConnectionConfig:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise K8sApiError(0, f"invalid kubeconfig at {path}")
    ctx_name = context or raw.get("current-context")
    contexts = {
        item["name"]: item.get("context", {}) for item in raw.get("contexts", []) if isinstance(item, dict)
    }
    if not ctx_name or ctx_name not in contexts:
        raise K8sApiError(0, f"kubeconfig context {ctx_name!r} not found in {path}")
    ctx = contexts[ctx_name]
    clusters = {
        item["name"]: item.get("cluster", {}) for item in raw.get("clusters", []) if isinstance(item, dict)
    }
    users = {item["name"]: item.get("user", {}) for item in raw.get("users", []) if isinstance(item, dict)}
    cluster = clusters.get(ctx.get("cluster"), {})
    user = users.get(ctx.get("user"), {})
    server = str(cluster.get("server") or "").rstrip("/")
    if not server:
        raise K8sApiError(0, f"kubeconfig cluster {ctx.get('cluster')!r} has no server URL")

    scratch: list[Path] = []
    try:
        verify_tls = not bool(cluster.get("insecure-skip-tls-verify", False))
        ca_path: str | None = None
        if cluster.get("certificate-authority-data"):
            ca_path = _write_temp_pem(str(cluster["certificate-authority-data"]), ".ca.pem", scratch)
        elif cluster.get("certificate-authority"):
            ca_path = str((path.parent / str(cluster["certificate-authority"])).resolve())

        cert_path: str | None = None
        key_path: str | None = None
        if user.get("client-certificate-data"):
            cert_path = _write_temp_pem(str(user["client-certificate-data"]), ".cert.pem", scratch)
        elif user.get("client-certificate"):
            cert_path = str((path.parent / str(user["client-certificate"])).resolve())
        if user.get("client-key-data"):
            key_path = _write_temp_pem(str(user["client-key-data"]), ".key.pem", scratch)
        elif user.get("client-key"):
            key_path = str((path.parent / str(user["client-key"])).resolve())

        token = str(user["token"]) if user.get("token") else None
        if token is None and user.get("tokenFile"):
            token = (path.parent / str(user["tokenFile"])).read_text(encoding="utf-8").strip()

        resolved_ns = namespace or str(ctx.get("namespace") or "default")
        return K8sConnectionConfig(
            server=server,
            namespace=resolved_ns,
            bearer_token=token,
            ca_cert_path=ca_path,
            client_cert_path=cert_path,
            client_key_path=key_path,
            verify_tls=verify_tls,
            temp_files=tuple(scratch),
        )
    except BaseException:
        _cleanup_paths(scratch)
        raise


class K8sApiClient:
    """Minimal synchronous/async-friendly Kubernetes REST API client built on ``httpx``."""

    def __init__(self, config: K8sConnectionConfig, *, timeout: float = 30.0) -> None:
        self.config = config
        try:
            headers: dict[str, str] = {"Accept": "application/json"}
            if config.bearer_token:
                headers["Authorization"] = f"Bearer {config.bearer_token}"
            verify: bool | ssl.SSLContext
            has_client_cert = bool(config.client_cert_path and config.client_key_path)
            if not config.verify_tls:
                if has_client_cert:
                    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                    ctx.check_hostname = False
                    ctx.verify_mode = ssl.CERT_NONE
                    assert config.client_cert_path is not None and config.client_key_path is not None
                    ctx.load_cert_chain(certfile=config.client_cert_path, keyfile=config.client_key_path)
                    verify = ctx
                else:
                    verify = False
            elif config.ca_cert_path or has_client_cert:
                ctx = ssl.create_default_context(cafile=config.ca_cert_path)
                if has_client_cert:
                    assert config.client_cert_path is not None and config.client_key_path is not None
                    ctx.load_cert_chain(certfile=config.client_cert_path, keyfile=config.client_key_path)
                verify = ctx
            else:
                verify = True
            self._client = httpx.Client(
                base_url=config.server,
                headers=headers,
                verify=verify,
                timeout=httpx.Timeout(timeout, connect=min(10.0, timeout)),
            )
        except BaseException:
            _cleanup_paths(config.temp_files)
            raise

    def _request(self, method: str, path: str, *, payload: Mapping[str, Any] | None = None) -> dict[str, Any]:
        try:
            response = self._client.request(method, path, json=dict(payload) if payload is not None else None)
        except httpx.HTTPError as error:
            raise K8sApiError(0, f"k8s {method} {path} failed: {error}") from error
        data: dict[str, Any]
        try:
            parsed = response.json()
            data = parsed if isinstance(parsed, dict) else {"raw": parsed}
        except ValueError:
            data = {"message": response.text.strip()}
        if response.status_code >= 400:
            msg = str(data.get("message") or f"HTTP {response.status_code}")
            raise K8sApiError(response.status_code, f"k8s {method} {path}: {msg}")
        return data

    def create_pod(self, namespace: str, manifest: Mapping[str, Any]) -> dict[str, Any]:
        """Create a Pod in ``namespace``."""
        ns = _validate_path_segment(namespace, "namespace")
        return self._request("POST", f"/api/v1/namespaces/{quote(ns, safe='')}/pods", payload=manifest)

    def get_pod(self, namespace: str, name: str) -> dict[str, Any]:
        """Fetch one Pod object."""
        ns = _validate_path_segment(namespace, "namespace")
        pod = _validate_path_segment(name, "pod_name")
        return self._request("GET", f"/api/v1/namespaces/{quote(ns, safe='')}/pods/{quote(pod, safe='')}")

    def delete_pod(self, namespace: str, name: str, *, grace_period_seconds: int = 0) -> None:
        """Delete a Pod idempotently (404 ignored)."""
        ns = _validate_path_segment(namespace, "namespace")
        pod = _validate_path_segment(name, "pod_name")
        try:
            self._request(
                "DELETE",
                f"/api/v1/namespaces/{quote(ns, safe='')}/pods/{quote(pod, safe='')}"
                f"?gracePeriodSeconds={grace_period_seconds}",
            )
        except K8sApiError as error:
            if error.status_code != 404:
                raise

    def get_node(self, name: str) -> dict[str, Any]:
        """Fetch one Node object."""
        node = _validate_path_segment(name, "node_name")
        return self._request("GET", f"/api/v1/nodes/{quote(node, safe='')}")

    def list_nodes(self) -> list[dict[str, Any]]:
        """List all cluster Nodes."""
        items = self._request("GET", "/api/v1/nodes").get("items", [])
        return [item for item in items if isinstance(item, dict)]

    def create_network_policy(self, namespace: str, manifest: Mapping[str, Any]) -> dict[str, Any]:
        """Create a NetworkPolicy in ``namespace``."""
        ns = _validate_path_segment(namespace, "namespace")
        return self._request(
            "POST",
            f"/apis/networking.k8s.io/v1/namespaces/{quote(ns, safe='')}/networkpolicies",
            payload=manifest,
        )

    def delete_network_policy(self, namespace: str, name: str) -> None:
        """Delete a NetworkPolicy idempotently (404 ignored)."""
        ns = _validate_path_segment(namespace, "namespace")
        pol = _validate_path_segment(name, "policy_name")
        try:
            self._request(
                "DELETE",
                f"/apis/networking.k8s.io/v1/namespaces/{quote(ns, safe='')}/"
                f"networkpolicies/{quote(pol, safe='')}",
            )
        except K8sApiError as error:
            if error.status_code != 404:
                raise

    def close(self) -> None:
        """Close the HTTP client and remove temporary PEM files extracted from kubeconfig."""
        self._client.close()
        _cleanup_paths(self.config.temp_files)
