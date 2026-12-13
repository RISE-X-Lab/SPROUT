"""Run commands in a Podman container with ``podman exec``, bounded streams, and process-group timeouts.

Each exec sends its container PID over FD 3 (``--preserve-fds 1``) before ``exec``-ing the target shell.
``runc exec`` already starts that process as its own process-group leader, so a timeout kills the whole
process group via ``/bin/sh -c "kill -KILL -<pgid>"`` without needing ``setsid`` or an external ``kill``.
Stdout and stderr are drained independently into 40% head / 60% tail ``BoundedStream`` buffers.
"""

from __future__ import annotations

import asyncio
import os
import shlex
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from .podman_cli import PodmanError

#: Default per-stream output cap (15 MiB), matching the former Go runtime's BoundedLog.
DEFAULT_MAX_OUTPUT_BYTES = 15 << 20
MIN_MAX_OUTPUT_BYTES = 1024
MAX_MAX_OUTPUT_BYTES = 64 << 20
_HEAD_WEIGHT = 2
_TAIL_WEIGHT = 3
_PIPE_WAIT_DELAY_S = 2.0
_PGID_WAIT_S = 0.5
_KILL_TIMEOUT_S = 10.0
_INSPECT_TIMEOUT_S = 30.0
_DEAD_CONTAINER_EXITS = frozenset({125, 255})


def normalize_max_output_bytes(max_bytes: int) -> int:
    """Clamp ``max_bytes`` to ``[1024, 64 MiB]``, defaulting non-positive values to 15 MiB."""
    if max_bytes <= 0:
        return DEFAULT_MAX_OUTPUT_BYTES
    if max_bytes < MIN_MAX_OUTPUT_BYTES:
        return MIN_MAX_OUTPUT_BYTES
    if max_bytes > MAX_MAX_OUTPUT_BYTES:
        return MAX_MAX_OUTPUT_BYTES
    return max_bytes


class BoundedStream:
    """Incremental byte accumulator preserving 40% head and 60% tail on overflow."""

    def __init__(self, max_bytes: int = DEFAULT_MAX_OUTPUT_BYTES) -> None:
        self.max_bytes = normalize_max_output_bytes(max_bytes)
        self.head_limit = self.max_bytes * _HEAD_WEIGHT // (_HEAD_WEIGHT + _TAIL_WEIGHT)
        self.tail_limit = self.max_bytes - self.head_limit
        self._head = bytearray()
        self._tail = bytearray()
        self.total_bytes = 0

    def write(self, data: bytes) -> None:
        """Append ``data`` while bounding retained bytes to ``head_limit + tail_limit``."""
        count = len(data)
        if count == 0:
            return
        self.total_bytes += count
        if len(self._head) < self.head_limit:
            remaining = self.head_limit - len(self._head)
            self._head.extend(data[:remaining])
        if count >= self.tail_limit:
            self._tail = bytearray(data[-self.tail_limit :])
        else:
            overflow = len(self._tail) + count - self.tail_limit
            if overflow > 0:
                del self._tail[:overflow]
            self._tail.extend(data)

    def render(self) -> tuple[str, bool]:
        """Decode the retained bytes as UTF-8 and report whether truncation occurred."""
        if self.total_bytes <= self.max_bytes:
            total = self.total_bytes
            if total <= self.head_limit:
                return self._head.decode("utf-8", errors="replace"), False
            if total <= self.tail_limit:
                return self._tail.decode("utf-8", errors="replace"), False
            overlap = max(0, min(len(self._tail), self.max_bytes - total))
            combined = bytes(self._head) + bytes(self._tail[overlap:])
            return combined.decode("utf-8", errors="replace"), False
        head = bytes(self._head[: self.head_limit])
        tail = bytes(self._tail[-self.tail_limit :])
        marker = (
            "\n... [output truncated: %d bytes total, showing first %d bytes and last %d bytes] ...\n"
            % (self.total_bytes, len(head), len(tail))
        )
        return (
            head.decode("utf-8", errors="replace") + marker + tail.decode("utf-8", errors="replace"),
            True,
        )


@dataclass(frozen=True)
class ExecOutcome:
    """Captured stdout, stderr, exit code, and truncation metadata of one ``podman exec`` call."""

    stdout: str
    stderr: str
    exit_code: int
    timed_out: bool
    stdout_bytes: int
    stderr_bytes: int
    stdout_truncated: bool
    stderr_truncated: bool


async def _drain_stream(stream: asyncio.StreamReader | None, buf: BoundedStream) -> None:
    if stream is None:
        return
    while True:
        chunk = await stream.read(65536)
        if not chunk:
            break
        buf.write(chunk)


async def _read_pgid(read_fd: int) -> int | None:
    """Read the decimal PGID written by the container's wrapper shell on FD 3."""
    os.set_blocking(read_fd, False)
    loop = asyncio.get_running_loop()
    buf = bytearray()
    done: asyncio.Future[bytes] = loop.create_future()

    def on_readable() -> None:
        try:
            chunk = os.read(read_fd, 64)
        except BlockingIOError:
            return
        except OSError:
            if not done.done():
                done.set_result(bytes(buf))
            return
        if not chunk:
            if not done.done():
                done.set_result(bytes(buf))
            return
        buf.extend(chunk)
        if b"\n" in chunk or len(buf) >= 32:
            if not done.done():
                done.set_result(bytes(buf))

    loop.add_reader(read_fd, on_readable)
    try:
        raw = await done
    finally:
        loop.remove_reader(read_fd)
    lines = raw.decode("ascii", errors="ignore").strip().splitlines()
    return int(lines[0]) if lines and lines[0].isdigit() else None


async def _kill_pgid(podman_bin: str, container: str, pgid: int, cwd_host: Path | None) -> None:
    """Send SIGKILL to process group ``pgid`` inside ``container`` using POSIX ``/bin/sh`` builtin."""
    if pgid <= 1:
        return
    # Slim images can lack /bin/kill; POSIX /bin/sh builtin kill works on both Debian and Alpine.
    proc = await asyncio.create_subprocess_exec(
        podman_bin,
        "exec",
        "-u",
        "root",
        container,
        "/bin/sh",
        "-c",
        "kill -KILL -%d" % pgid,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
        cwd=None if cwd_host is None else str(cwd_host),
    )
    try:
        await asyncio.wait_for(proc.wait(), timeout=_KILL_TIMEOUT_S)
    except TimeoutError:
        proc.kill()
        await proc.wait()


async def _container_state(podman_bin: str, container: str, cwd_host: Path | None) -> str:
    """Inspect ``container`` state as ``"<status> (exit <code>)"`` or ``"state unknown (...)"``."""
    proc = await asyncio.create_subprocess_exec(
        podman_bin,
        "inspect",
        "--type",
        "container",
        "--format",
        "{{.State.Status}} {{.State.ExitCode}}",
        container,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=None if cwd_host is None else str(cwd_host),
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=_INSPECT_TIMEOUT_S)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return "state unknown (inspect timed out)"
    if proc.returncode != 0:
        return "state unknown (%s)" % (err.decode(errors="replace").strip() or "exit %s" % proc.returncode)
    status, _, code = out.decode(errors="replace").strip().partition(" ")
    return "%s (exit %s)" % (status or "unknown", code or "?")


def _build_spawn_argv(
    podman_args: list[str], write_fd: int
) -> tuple[list[str], tuple[int, ...]]:
    """Map ``write_fd`` onto FD 3 so ``podman exec --preserve-fds 1`` passes it into the container."""
    if write_fd == 3:
        return podman_args, (3,)
    # Host dash rejects FD redirections >= 10, so use host /bin/bash to dup write_fd onto FD 3.
    return (
        ["/bin/bash", "-c", 'exec 3>&%d %d>&-; exec "$@"' % (write_fd, write_fd), "bash", *podman_args],
        (write_fd,),
    )


async def exec_in_container(
    podman_bin: str,
    container: str,
    command: str,
    *,
    cwd: str | None = None,
    env: dict[str, str] | None = None,
    user: str | int | None = None,
    shell: str = "/bin/sh",
    timeout: float = 120.0,
    max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES,
    cwd_host: Path | None = None,
    diagnose: Callable[[], Awaitable[str]] | None = None,
) -> ExecOutcome:
    """Run ``command`` in ``container`` via ``podman exec``, enforcing timeout and per-stream caps.

    Raises ``PodmanError`` if ``podman exec`` exits 125 or 255 against a non-running container.
    """
    podman_args: list[str] = [podman_bin, "exec"]
    if user not in (None, ""):
        podman_args += ["-u", str(user)]
    if cwd is not None:
        podman_args += ["-w", cwd]
    for key, value in (env or {}).items():
        podman_args += ["-e", "%s=%s" % (key, value)]
    inner = 'printf "%%s\\n" "$$" >&3; exec 3>&-; exec %s -c %s' % (
        shlex.quote(shell),
        shlex.quote(command),
    )
    podman_args += ["--preserve-fds", "1", container, "/bin/sh", "-c", inner]

    read_fd, write_fd = os.pipe()
    spawn_argv, pass_fds = _build_spawn_argv(podman_args, write_fd)
    stdout_buf = BoundedStream(max_output_bytes)
    stderr_buf = BoundedStream(max_output_bytes)
    timed_out = False
    proc: asyncio.subprocess.Process | None = None
    pgid_task: asyncio.Task[int | None] | None = None
    out_task: asyncio.Task[None] | None = None
    err_task: asyncio.Task[None] | None = None

    try:
        proc = await asyncio.create_subprocess_exec(
            *spawn_argv,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=None if cwd_host is None else str(cwd_host),
            pass_fds=pass_fds,
        )
        os.close(write_fd)
        write_fd = -1

        pgid_task = asyncio.create_task(_read_pgid(read_fd))
        out_task = asyncio.create_task(_drain_stream(proc.stdout, stdout_buf))
        err_task = asyncio.create_task(_drain_stream(proc.stderr, stderr_buf))

        try:
            await asyncio.wait_for(proc.wait(), timeout=timeout)
        except TimeoutError:
            timed_out = True
            pgid: int | None = None
            try:
                pgid = await asyncio.wait_for(pgid_task, timeout=_PGID_WAIT_S)
            except TimeoutError:
                pgid_task.cancel()
            if pgid is not None and pgid > 1:
                await _kill_pgid(podman_bin, container, pgid, cwd_host)
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.wait()

        try:
            await asyncio.wait_for(
                asyncio.gather(out_task, err_task, return_exceptions=True),
                timeout=_PIPE_WAIT_DELAY_S,
            )
        except TimeoutError:
            out_task.cancel()
            err_task.cancel()
            await asyncio.gather(out_task, err_task, return_exceptions=True)
    except BaseException:
        if proc is not None and proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()
        raise
    finally:
        for task in (pgid_task, out_task, err_task):
            if task is not None and not task.done():
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, OSError):
                    pass
        if write_fd >= 0:
            os.close(write_fd)
        if read_fd >= 0:
            try:
                os.close(read_fd)
            except OSError:
                pass

    rc = proc.returncode if proc.returncode is not None else -1
    if not timed_out and rc in _DEAD_CONTAINER_EXITS:
        state = await _container_state(podman_bin, container, cwd_host)
        if not state.startswith("running "):
            detail = await diagnose() if diagnose is not None else "container %s" % state
            raise PodmanError("podman exec in %s failed (exit %d); %s" % (container, rc, detail))

    stdout_text, stdout_trunc = stdout_buf.render()
    stderr_text, stderr_trunc = stderr_buf.render()
    return ExecOutcome(
        stdout=stdout_text,
        stderr=stderr_text,
        exit_code=rc,
        timed_out=timed_out,
        stdout_bytes=stdout_buf.total_bytes,
        stderr_bytes=stderr_buf.total_bytes,
        stdout_truncated=stdout_trunc,
        stderr_truncated=stderr_trunc,
    )
