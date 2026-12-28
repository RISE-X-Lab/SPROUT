"""A simulated S3 endpoint over a directory, with latency, bandwidth and fault controls.

- ``PUT``, ``GET`` with one ``Range``, and ``HEAD`` behave as in S3 for whole objects.
- An object appears only after its whole body arrives and its checksum matches.
- ``POST /_control`` sets the controls: ``{"latency_ms": 30, "mb_per_s": 80, "cut_puts": 2}``.
- ``POST /_damage`` changes one stored object: ``{"key": ..., "action": "delete" | "flip"}``.
- ``GET /_stats`` returns the counts of requests and bytes.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

BLOCK = 256 * 1024


class SimulatedS3(ThreadingHTTPServer):
    """The endpoint. ``controls`` and ``stats`` may be read and set directly in a test."""

    daemon_threads = True
    request_queue_size = 128

    def __init__(self, address: tuple[str, int], directory: Path) -> None:
        super().__init__(address, Handler)
        self.directory = directory
        self.lock = threading.Lock()
        #: ``cut_puts`` is how many of the next PUTs lose their connection halfway.
        self.controls: dict[str, float] = {"latency_ms": 0, "mb_per_s": 0, "cut_puts": 0, "down": 0}
        self.stats = {"put": 0, "get": 0, "head": 0, "delete": 0, "bytes_in": 0, "bytes_out": 0}

    def path_of(self, key: str) -> Path:
        path = (self.directory / key.lstrip("/")).resolve()
        if not path.is_relative_to(self.directory.resolve()):
            raise ValueError(f"key outside the bucket: {key}")
        return path

    def damage(self, key: str, action: str) -> None:
        path = self.path_of(key)
        if action == "delete":
            path.unlink()
            return
        data = bytearray(path.read_bytes())
        data[len(data) // 2] ^= 0xFF
        path.write_bytes(data)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: SimulatedS3

    def log_message(self, format: str, *args: Any) -> None:
        """Print no access log."""

    def _count(self, name: str, amount: int = 1) -> None:
        with self.server.lock:
            self.server.stats[name] += amount

    def _pace(self, started: float, moved: int) -> None:
        """Sleep until ``moved`` bytes would have passed at the set speed of one connection."""
        speed = self.server.controls["mb_per_s"]
        if speed:
            time.sleep(max(0.0, moved / (speed * 1e6) - (time.monotonic() - started)))

    def _begin(self) -> bool:
        """Wait for the set latency. Return False when the store is set to be down."""
        time.sleep(self.server.controls["latency_ms"] / 1e3)
        if self.server.controls["down"]:
            self.close_connection = True
            self._answer(503)
            return False
        return True

    def _answer(self, status: int, body: bytes = b"") -> None:
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_PUT(self) -> None:
        self._count("put")
        length = int(self.headers["Content-Length"])
        if self.server.controls["down"]:
            self.rfile.read(length)
        if not self._begin():
            return
        with self.server.lock:
            cut = self.server.controls["cut_puts"] > 0
            self.server.controls["cut_puts"] -= cut
        started, parts, got = time.monotonic(), [], 0
        while got < length:
            part = self.rfile.read(min(BLOCK, length - got))
            if not part or (cut and got + len(part) > length // 2):
                self.close_connection = True
                return
            parts.append(part)
            got += len(part)
            self._pace(started, got)
        data = b"".join(parts)
        self._count("bytes_in", length)
        checksum = self.headers.get("x-amz-checksum-sha256")
        if checksum and base64.b64decode(checksum) != hashlib.sha256(data).digest():
            self._answer(400, b"BadDigest")
            return
        path = self.server.path_of(self.path)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{threading.get_ident()}")
        temporary.write_bytes(data)
        os.replace(temporary, path)
        self._answer(200)

    def do_HEAD(self) -> None:
        self._count("head")
        if not self._begin():
            return
        path = self.server.path_of(self.path)
        found = path.is_file()
        self.send_response(200 if found else 404)
        self.send_header("Content-Length", str(path.stat().st_size if found else 0))
        self.end_headers()

    def do_GET(self) -> None:
        if self.path == "/_stats":
            self._answer(200, json.dumps(self.server.stats).encode())
            return
        self._count("get")
        if not self._begin():
            return
        path = self.server.path_of(self.path)
        if not path.is_file():
            self._answer(404)
            return
        size = path.stat().st_size
        start, end, status = 0, size, 200
        if wanted := self.headers.get("Range"):
            first, _, last = wanted.removeprefix("bytes=").partition("-")
            start, end, status = int(first), min(size, int(last) + 1), 206
            if start >= size:
                self._answer(416)
                return
        self.send_response(status)
        self.send_header("Content-Length", str(end - start))
        self.end_headers()
        started = time.monotonic()
        with path.open("rb") as file:
            file.seek(start)
            sent = 0
            while sent < end - start:
                part = file.read(min(BLOCK, end - start - sent))
                self.wfile.write(part)
                sent += len(part)
                self._pace(started, sent)
        self._count("bytes_out", sent)

    def do_DELETE(self) -> None:
        self._count("delete")
        if not self._begin():
            return
        path = self.server.path_of(self.path)
        path.unlink(missing_ok=True)
        self._answer(204)

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/_control":
            with self.server.lock:
                self.server.controls.update(body)
        elif self.path == "/_damage":
            self.server.damage(body["key"], body["action"])
        else:
            self._answer(404)
            return
        self._answer(200)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--port", type=int, default=9000)
    args = parser.parse_args()
    args.directory.mkdir(parents=True, exist_ok=True)
    SimulatedS3(("127.0.0.1", args.port), args.directory).serve_forever()


if __name__ == "__main__":
    main()
