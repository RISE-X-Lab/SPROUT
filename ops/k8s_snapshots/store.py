"""A client for the part of the S3 HTTP interface that snapshots need: PUT, GET with a range, HEAD.

A PUT carries ``x-amz-checksum-sha256``, so the store rejects a body that changed on the way.
Requests are not signed. The prototype talks only to the simulated store in ``s3sim``.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import random
import threading
import time
from urllib.parse import urlsplit

from .format import SnapshotError


class StoreUnavailable(SnapshotError):
    """The store did not answer within the retry budget."""


class ObjectMissing(SnapshotError):
    """The store answered that the object does not exist."""


class Store:
    """One bucket. An instance is safe to share between threads."""

    def __init__(self, url: str, *, timeout: float = 30, retry_for: float = 20) -> None:
        parts = urlsplit(url)
        if parts.scheme != "http" or not parts.hostname:
            raise ValueError(f"not an http URL: {url}")
        self._host, self._port = parts.hostname, parts.port or 80
        self._prefix = parts.path.rstrip("/")
        self._timeout, self._retry_for = timeout, retry_for
        self._local = threading.local()

    def _once(self, method: str, key: str, body: bytes | None, headers: dict[str, str]) -> tuple[int, bytes]:
        connection = getattr(self._local, "connection", None)
        if connection is None:
            connection = http.client.HTTPConnection(self._host, self._port, timeout=self._timeout)
            self._local.connection = connection
        try:
            connection.request(method, f"{self._prefix}/{key}", body=body, headers=headers)
            response = connection.getresponse()
            data = response.read()
        except (OSError, http.client.HTTPException):
            connection.close()
            self._local.connection = None
            raise
        if method == "HEAD":
            data = response.headers.get("Content-Length", "0").encode()
        return response.status, data

    def _request(self, method: str, key: str, body: bytes | None, headers: dict[str, str]) -> bytes:
        """Send one request. Retry a broken connection or a 5xx answer until the retry budget ends."""
        deadline = time.monotonic() + self._retry_for
        delay = 0.05
        while True:
            try:
                status, data = self._once(method, key, body, headers)
                problem = f"HTTP {status}"
            except (OSError, http.client.HTTPException) as error:
                status, data = 0, b""
                problem = f"{type(error).__name__}: {error}"
            if status in (200, 206):
                return data
            if status == 404:
                raise ObjectMissing(f"{key}: the object does not exist")
            if status and status < 500:
                raise SnapshotError(f"{method} {key}: {problem}")
            if time.monotonic() + delay > deadline:
                raise StoreUnavailable(f"{method} {key}: {problem}")
            time.sleep(delay * random.uniform(0.5, 1))
            delay = min(delay * 2, 2)

    def put(self, key: str, data: bytes) -> None:
        checksum = base64.b64encode(hashlib.sha256(data).digest()).decode()
        self._request("PUT", key, data, {"x-amz-checksum-sha256": checksum})

    def get(self, key: str, start: int = 0, length: int | None = None) -> bytes:
        """Read an object, or ``length`` bytes from ``start``. A short answer is an error."""
        if length is None:
            return self._request("GET", key, None, {})
        data = self._request("GET", key, None, {"Range": f"bytes={start}-{start + length - 1}"})
        if len(data) != length:
            raise SnapshotError(f"{key}: the store returned {len(data)} of {length} bytes")
        return data

    def size(self, key: str) -> int:
        return int(self._request("HEAD", key, None, {}))
