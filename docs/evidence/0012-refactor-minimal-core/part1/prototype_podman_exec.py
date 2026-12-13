#!/usr/bin/env python3
"""ADR-0012 Part 1 prototype: verify `podman exec` can replace Go `sprout-runtime`.

Runs all 7 checks from ADR-0012 E3 / Spec Section 4.1 on real rootless Podman + btrfs
against both Debian (`docker.io/library/python:3.11-slim`) and Alpine
(`docker.io/library/alpine:3.20`) images, with zero `sprout-runtime` binary or UDS mount.

Safety guarantees on the shared btrfs store (`~/sprout-btrfs`):
- Never modifies or deletes `<store>/bases/`.
- Never modifies or deletes pre-existing snapshots (e.g. `sprout-ac280c609e96-*`).
- Every container, network, sandbox rootfs, run dir, and snapshot created by this
  script uses the prefix `sprout-proto-` and is cleaned up in `finally` blocks.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import secrets
import shlex
import shutil
import statistics
import sys
import time
import tracemalloc
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# --- Constants matching SPROUT's existing Podman + BoundedLog semantics ---

IMAGES: dict[str, dict[str, str]] = {
    "debian": {
        "ref": "docker.io/library/python:3.11-slim",
        "shell": "/bin/bash",
    },
    "alpine": {
        "ref": "docker.io/library/alpine:3.20",
        "shell": "/bin/sh",
    },
}

KEEPALIVE_SCRIPT = "trap 'exit 0' TERM INT; while :; do sleep 3600 & wait $!; done"
MANAGED_LABEL = "sprout.managed=1"
STORE_LABEL = "sprout.store"
PID_LABEL = "sprout.pid"
NETWORK_OPTIONS = ("--disable-dns", "--opt", "isolate=true")
OOM_MARKER = "oom"
PROTO_PREFIX = "sprout-proto-"

DEFAULT_MAX_OUTPUT_BYTES = 15 << 20  # 15 MiB
MIN_MAX_OUTPUT_BYTES = 1024
MAX_MAX_OUTPUT_BYTES = 64 << 20  # 64 MiB
HEAD_WEIGHT = 2
TAIL_WEIGHT = 3
PIPE_WAIT_DELAY_S = 2.0


def default_podman_bin() -> str:
    chosen = os.environ.get("SPROUT_PODMAN_BIN")
    if chosen:
        return os.path.expanduser(chosen)
    installed = Path.home() / ".local" / "opt" / "podman" / "bin" / "podman"
    if installed.is_file() and os.access(installed, os.X_OK):
        return str(installed)
    return "podman"


# --- BoundedStream (exact 40/60 head/tail port of runtime/tools/boundedlog.go:9-166) ---


def normalize_max_output_bytes(max_bytes: int) -> int:
    if max_bytes <= 0:
        return DEFAULT_MAX_OUTPUT_BYTES
    if max_bytes < MIN_MAX_OUTPUT_BYTES:
        return MIN_MAX_OUTPUT_BYTES
    if max_bytes > MAX_MAX_OUTPUT_BYTES:
        return MAX_MAX_OUTPUT_BYTES
    return max_bytes


class BoundedStream:
    """Bounded byte accumulator preserving 40% head and 60% tail on overflow."""

    def __init__(self, max_bytes: int = DEFAULT_MAX_OUTPUT_BYTES) -> None:
        self.max_bytes = normalize_max_output_bytes(max_bytes)
        self.head_limit = self.max_bytes * HEAD_WEIGHT // (HEAD_WEIGHT + TAIL_WEIGHT)
        self.tail_limit = self.max_bytes - self.head_limit
        self._head = bytearray()
        self._tail = bytearray()
        self.total_bytes = 0

    def write(self, data: bytes) -> None:
        n = len(data)
        if n == 0:
            return
        self.total_bytes += n

        if len(self._head) < self.head_limit:
            remaining = self.head_limit - len(self._head)
            self._head.extend(data[:remaining])

        if n >= self.tail_limit:
            self._tail = bytearray(data[-self.tail_limit :])
        else:
            overflow = len(self._tail) + n - self.tail_limit
            if overflow > 0:
                del self._tail[:overflow]
            self._tail.extend(data)

    def render(self) -> tuple[str, bool]:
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
            f"\n... [output truncated: {self.total_bytes} bytes total, "
            f"showing first {len(head)} bytes and last {len(tail)} bytes] ...\n"
        )
        return (
            head.decode("utf-8", errors="replace")
            + marker
            + tail.decode("utf-8", errors="replace"),
            True,
        )


async def _drain_to_bounded(stream: asyncio.StreamReader | None, buf: BoundedStream) -> None:
    if stream is None:
        return
    while True:
        chunk = await stream.read(65536)
        if not chunk:
            break
        buf.write(chunk)


@dataclass
class ExecOutcome:
    stdout: str
    stderr: str
    exit_code: int
    timed_out: bool
    stdout_bytes: int
    stderr_bytes: int
    stdout_truncated: bool
    stderr_truncated: bool
    elapsed_s: float
    pgid: int | None = None


class ProtoError(RuntimeError):
    pass


# --- Low-level host helpers ---


async def run_host(
    argv: list[str], *, timeout: float = 120.0, cwd: Path | None = None, check: bool = True
) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=str(cwd) if cwd is not None else None,
    )
    try:
        out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        raise ProtoError(f"host command timed out after {timeout}s: {' '.join(argv[:4])}") from None
    out = out_b.decode("utf-8", errors="replace")
    err = err_b.decode("utf-8", errors="replace")
    rc = proc.returncode if proc.returncode is not None else 1
    if check and rc != 0:
        raise ProtoError(f"{' '.join(argv[:4])} failed (exit {rc}): {err.strip() or out.strip()}")
    return rc, out, err


def find_base_for_image(store: Path, image_ref: str) -> tuple[Path, dict[str, Any]]:
    bases = store / "bases"
    for cfg_file in sorted(bases.glob("*.json")):
        data = json.loads(cfg_file.read_text())
        if data.get("image") == image_ref:
            subvol = cfg_file.with_suffix("")
            if subvol.is_dir():
                return subvol, data.get("config") or {}
    raise ProtoError(
        f"base for {image_ref} not found in {bases}; extract it first with ensure_base"
    )


class ProtoSandbox:
    """One ephemeral container + isolated network + writable btrfs rootfs with NO runtime."""

    def __init__(
        self,
        *,
        podman_bin: str,
        store: Path,
        image_ref: str,
        shell: str,
        extra_env: dict[str, str] | None = None,
        resources: dict[str, Any] | None = None,
        online: bool = True,
    ) -> None:
        self.podman_bin = podman_bin
        self.store = store
        self.image_ref = image_ref
        self.shell = shell
        self.extra_env = dict(extra_env or {})
        self.resources = dict(resources or {})
        self.online = online
        self.sandbox_id = PROTO_PREFIX + secrets.token_hex(6)
        self.rootfs = store / "sandboxes" / self.sandbox_id
        self.run_dir = store / "run" / self.sandbox_id
        self.base_path, self.image_config = find_base_for_image(store, image_ref)
        self.snapshots: list[str] = []
        self._started = False

    async def start(self) -> float:
        t0 = time.monotonic()
        (self.store / "sandboxes").mkdir(exist_ok=True)
        (self.store / "run").mkdir(exist_ok=True)
        self.run_dir.mkdir(parents=True, exist_ok=True)
        await run_host(["btrfs", "subvolume", "snapshot", str(self.base_path), str(self.rootfs)])
        shutil.copyfile(
            self.base_path.with_name(self.base_path.name + ".json"),
            self.rootfs.with_name(self.rootfs.name + ".json"),
        )
        await run_host(
            [
                self.podman_bin,
                "network",
                "create",
                *NETWORK_OPTIONS,
                "--label",
                MANAGED_LABEL,
                "--label",
                f"{STORE_LABEL}={self.store}",
                "--label",
                f"{PID_LABEL}={os.getpid()}",
                self.sandbox_id,
            ],
            cwd=self.store,
        )
        argv = self._run_argv()
        if self.online:
            await run_host([self.podman_bin, "run", "-d", *argv], cwd=self.run_dir)
        else:
            await run_host([self.podman_bin, "create", *argv], cwd=self.run_dir)
            await run_host(
                [self.podman_bin, "network", "disconnect", self.sandbox_id, self.sandbox_id],
                cwd=self.store,
            )
            await run_host([self.podman_bin, "start", self.sandbox_id], cwd=self.run_dir)
        self._started = True
        return time.monotonic() - t0

    def _run_argv(self) -> list[str]:
        argv = [
            "--name",
            self.sandbox_id,
            "--network",
            self.sandbox_id,
            "--label",
            MANAGED_LABEL,
            "--label",
            f"{STORE_LABEL}={self.store}",
            "--label",
            f"{PID_LABEL}={os.getpid()}",
            "--entrypoint",
            "/bin/sh",
        ]
        for entry in self.image_config.get("Env") or []:
            argv += ["-e", entry]
        for k, v in self.extra_env.items():
            argv += ["-e", f"{k}={v}"]
        if self.image_config.get("WorkingDir"):
            argv += ["--workdir", self.image_config["WorkingDir"]]
        if "cpu" in self.resources:
            argv += ["--cpus", str(self.resources["cpu"])]
        if "memory_mb" in self.resources:
            argv += ["--memory", f"{int(self.resources['memory_mb'])}m"]
        if "memory_swap_mb" in self.resources:
            argv += ["--memory-swap", f"{int(self.resources['memory_swap_mb'])}m"]
        argv += ["--rootfs", str(self.rootfs), "-c", KEEPALIVE_SCRIPT]
        return argv

    async def inspect(self, fmt: str) -> str:
        _, out, _ = await run_host(
            [self.podman_bin, "inspect", "--type", "container", "--format", fmt, self.sandbox_id],
            cwd=self.store,
        )
        return out.strip()

    async def state(self) -> str:
        rc, out, err = await run_host(
            [
                self.podman_bin,
                "inspect",
                "--type",
                "container",
                "--format",
                "{{.State.Status}} {{.State.ExitCode}} {{.State.OOMKilled}}",
                self.sandbox_id,
            ],
            cwd=self.store,
            check=False,
        )
        if rc != 0:
            return f"unknown ({err.strip()})"
        return out.strip()

    async def set_network(self, allow: bool) -> float:
        t0 = time.monotonic()
        action = "connect" if allow else "disconnect"
        await run_host(
            [self.podman_bin, "network", action, self.sandbox_id, self.sandbox_id],
            cwd=self.store,
        )
        return time.monotonic() - t0

    async def take_snapshot(self, suffix: str) -> tuple[str, float]:
        t0 = time.monotonic()
        # Check nested subvolumes just like PodmanPool.snapshot
        _, raw, _ = await run_host(
            [self.podman_bin, "unshare", "find", str(self.rootfs), "-mindepth", "1", "-inum", "256"],
            cwd=self.store,
        )
        if raw.strip():
            raise ProtoError(f"nested subvolumes found: {raw.strip()}")
        snap_id = f"{self.sandbox_id}-{suffix}"
        assert snap_id.startswith(PROTO_PREFIX)
        target = self.store / "snapshots" / snap_id
        await run_host(["btrfs", "subvolume", "snapshot", "-r", str(self.rootfs), str(target)])
        shutil.copyfile(
            self.rootfs.with_name(self.rootfs.name + ".json"),
            target.with_name(target.name + ".json"),
        )
        self.snapshots.append(snap_id)
        return snap_id, time.monotonic() - t0

    async def delete_all_own_snapshots(self) -> None:
        for snap_id in list(self.snapshots):
            assert snap_id.startswith(PROTO_PREFIX), f"refusing to delete non-proto snapshot {snap_id}"
            snap_path = self.store / "snapshots" / snap_id
            if snap_path.is_dir():
                await run_host(["btrfs", "property", "set", str(snap_path), "ro", "false"], check=False)
                await run_host(["btrfs", "subvolume", "delete", str(snap_path)], check=False)
            snap_path.with_name(snap_path.name + ".json").unlink(missing_ok=True)
            self.snapshots.remove(snap_id)

    async def rm_force(self) -> float:
        t0 = time.monotonic()
        await run_host([self.podman_bin, "rm", "-f", self.sandbox_id], cwd=self.store, check=False)
        return time.monotonic() - t0

    async def cleanup(self) -> None:
        assert self.sandbox_id.startswith(PROTO_PREFIX)
        await self.delete_all_own_snapshots()
        await run_host([self.podman_bin, "rm", "-f", self.sandbox_id], cwd=self.store, check=False)
        await run_host([self.podman_bin, "network", "rm", self.sandbox_id], cwd=self.store, check=False)
        if self.rootfs.is_dir():
            await run_host(["btrfs", "property", "set", str(self.rootfs), "ro", "false"], check=False)
            await run_host(["btrfs", "subvolume", "delete", str(self.rootfs)], check=False)
        self.rootfs.with_name(self.rootfs.name + ".json").unlink(missing_ok=True)
        shutil.rmtree(self.run_dir, ignore_errors=True)

    async def exec(
        self,
        command: str,
        *,
        user: str | None = None,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        shell: str | None = None,
        timeout: float = 30.0,
        max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES,
        pgid_via_fd3: bool = False,
        kill_via_sh_builtin: bool = True,
    ) -> ExecOutcome:
        """Run `command` in this container via `podman exec` with bounded streams & timeout kill."""
        chosen_shell = shell or self.shell
        podman_args: list[str] = [self.podman_bin, "exec"]
        if user is not None:
            podman_args += ["-u", str(user)]
        if cwd is not None:
            podman_args += ["-w", cwd]
        for k, v in (env or {}).items():
            podman_args += ["-e", f"{k}={v}"]

        r_fd = w_fd = -1
        spawn_argv: list[str]
        pass_fds: tuple[int, ...] = ()

        if pgid_via_fd3:
            r_fd, w_fd = os.pipe()
            podman_args += ["--preserve-fds", "1", self.sandbox_id]
            # `runc exec` already starts the exec'd process in its own session and process group
            # (pid == pgrp == sid > 1). Calling `setsid` without `-w` forks and detaches, and
            # busybox `setsid` has no `-w`. Instead, report `$$` directly on FD 3, close FD 3 so
            # children never inherit it, and `exec` the target shell in-place (preserving PGID).
            inner = (
                f'printf "%s\\n" "$$" >&3; exec 3>&-; '
                f'exec {shlex.quote(chosen_shell)} -c {shlex.quote(command)}'
            )
            podman_args += ["/bin/sh", "-c", inner]
            if w_fd == 3:
                spawn_argv = podman_args
                pass_fds = (3,)
            else:
                # Host /bin/bash supports arbitrary FD numbers (>9) without fork/preexec_fn.
                spawn_argv = [
                    "/bin/bash",
                    "-c",
                    f'exec 3>&{w_fd} {w_fd}>&-; exec "$@"',
                    "bash",
                    *podman_args,
                ]
                pass_fds = (w_fd,)
        else:
            podman_args += [self.sandbox_id, chosen_shell, "-c", command]
            spawn_argv = podman_args

        t0 = time.monotonic()
        stdout_buf = BoundedStream(max_output_bytes)
        stderr_buf = BoundedStream(max_output_bytes)
        pgid: int | None = None
        timed_out = False

        proc = await asyncio.create_subprocess_exec(
            *spawn_argv,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(self.store),
            pass_fds=pass_fds,
        )
        if w_fd >= 0:
            os.close(w_fd)
            w_fd = -1

        pgid_task: asyncio.Task[int | None] | None = None
        if r_fd >= 0:
            pgid_task = asyncio.create_task(_read_pgid_from_fd(r_fd))

        out_task = asyncio.create_task(_drain_to_bounded(proc.stdout, stdout_buf))
        err_task = asyncio.create_task(_drain_to_bounded(proc.stderr, stderr_buf))

        try:
            await asyncio.wait_for(proc.wait(), timeout=timeout)
            await asyncio.wait_for(asyncio.gather(out_task, err_task), timeout=PIPE_WAIT_DELAY_S)
        except TimeoutError:
            timed_out = True
            if pgid_task is not None:
                try:
                    pgid = await asyncio.wait_for(pgid_task, timeout=0.5)
                except TimeoutError:
                    pgid_task.cancel()
            if pgid is not None and pgid > 1:
                if kill_via_sh_builtin:
                    kill_argv = [
                        self.podman_bin,
                        "exec",
                        "-u",
                        "root",
                        self.sandbox_id,
                        "/bin/sh",
                        "-c",
                        f"kill -KILL -{pgid}",
                    ]
                else:
                    kill_argv = [
                        self.podman_bin,
                        "exec",
                        "-u",
                        "root",
                        self.sandbox_id,
                        "kill",
                        "-KILL",
                        f"-{pgid}",
                    ]
                await run_host(kill_argv, cwd=self.store, timeout=10.0, check=False)
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.wait()
            try:
                await asyncio.wait_for(
                    asyncio.gather(out_task, err_task, return_exceptions=True),
                    timeout=PIPE_WAIT_DELAY_S,
                )
            except TimeoutError:
                out_task.cancel()
                err_task.cancel()
        finally:
            if pgid_task is not None:
                if not pgid_task.done():
                    pgid_task.cancel()
                    try:
                        await pgid_task
                    except (asyncio.CancelledError, OSError):
                        pass
                elif pgid is None:
                    try:
                        pgid = pgid_task.result()
                    except Exception:
                        pgid = None
            if w_fd >= 0:
                os.close(w_fd)
            if r_fd >= 0:
                try:
                    os.close(r_fd)
                except OSError:
                    pass

        elapsed = time.monotonic() - t0
        stdout_text, stdout_trunc = stdout_buf.render()
        stderr_text, stderr_trunc = stderr_buf.render()
        rc = proc.returncode if proc.returncode is not None else -1
        return ExecOutcome(
            stdout=stdout_text,
            stderr=stderr_text,
            exit_code=rc,
            timed_out=timed_out,
            stdout_bytes=stdout_buf.total_bytes,
            stderr_bytes=stderr_buf.total_bytes,
            stdout_truncated=stdout_trunc,
            stderr_truncated=stderr_trunc,
            elapsed_s=elapsed,
            pgid=pgid,
        )


async def _read_pgid_from_fd(r_fd: int) -> int | None:
    def _blocking_read() -> bytes:
        chunks = []
        while True:
            b = os.read(r_fd, 64)
            if not b:
                break
            chunks.append(b)
            if b"\n" in b:
                break
        return b"".join(chunks)

    raw = await asyncio.to_thread(_blocking_read)
    line = raw.decode("ascii", errors="ignore").strip().splitlines()
    if line and line[0].isdigit():
        return int(line[0])
    return None


# --- Individual checks (1..7) ---


async def check_1_keepalive(podman_bin: str, store: Path, image_key: str) -> tuple[bool, list[str]]:
    cfg = IMAGES[image_key]
    lines: list[str] = [f"--- Check 1: Keepalive & fast teardown [{image_key}: {cfg['ref']}] ---"]
    passed = True

    # Part A: Verify no runtime mount, PID 1 is /bin/sh, exec works, and `podman stop` < 2s
    sb1 = ProtoSandbox(podman_bin=podman_bin, store=store, image_ref=cfg["ref"], shell=cfg["shell"])
    try:
        start_s = await sb1.start()
        status = await sb1.inspect("{{.State.Status}} pid={{.State.Pid}}")
        mounts = await sb1.inspect("{{json .Mounts}}")
        pid1_cmd = await sb1.exec("tr '\\0' ' ' < /proc/1/cmdline; echo")
        alive = await sb1.exec("echo keepalive-ok")
        t_stop = time.monotonic()
        await run_host([podman_bin, "stop", sb1.sandbox_id], cwd=store)
        stop_s = time.monotonic() - t_stop
        stop_state = await sb1.state()

        lines.append(f"  start_elapsed_s={start_s:.3f} status={status}")
        lines.append(f"  mounts={mounts}")
        lines.append(f"  pid1_cmdline={pid1_cmd.stdout.strip()!r}")
        lines.append(f"  exec_probe=rc={alive.exit_code} stdout={alive.stdout.strip()!r}")
        lines.append(f"  podman_stop_elapsed_s={stop_s:.3f} post_stop_state={stop_state!r}")

        if "running" not in status or alive.exit_code != 0 or alive.stdout.strip() != "keepalive-ok":
            passed = False
            lines.append("  FAIL: container did not start or answer podman exec")
        if "sprout-runtime" in mounts or "/run/sprout" in mounts:
            passed = False
            lines.append("  FAIL: unexpected runtime/socket mount present")
        if stop_s >= 2.0:
            passed = False
            lines.append(f"  FAIL: podman stop took {stop_s:.3f}s (>= 2.0s)")
    finally:
        await sb1.cleanup()

    # Part B: Exact discard path `podman rm -f` < 2s
    sb2 = ProtoSandbox(podman_bin=podman_bin, store=store, image_ref=cfg["ref"], shell=cfg["shell"])
    try:
        await sb2.start()
        probe = await sb2.exec("echo ready-for-rm")
        rm_s = await sb2.rm_force()
        lines.append(
            f"  rm_f_probe=rc={probe.exit_code} stdout={probe.stdout.strip()!r} podman_rm_f_elapsed_s={rm_s:.3f}"
        )
        if probe.exit_code != 0 or rm_s >= 2.0:
            passed = False
            lines.append(f"  FAIL: podman rm -f took {rm_s:.3f}s (>= 2.0s)")
    finally:
        await sb2.cleanup()

    lines.append(f"  RESULT: {'PASS' if passed else 'FAIL'}")
    return passed, lines


async def check_2_user_env_home(podman_bin: str, store: Path, image_key: str) -> tuple[bool, list[str]]:
    cfg = IMAGES[image_key]
    lines: list[str] = [f"--- Check 2: User, group, workdir, env & HOME [{image_key}: {cfg['ref']}] ---"]
    passed = True

    setup_user_cmd = (
        "groupadd -g 1001 appuser && groupadd -g 1002 appgrp && "
        "useradd -u 1001 -g 1001 -d /home/appuser -m -s /bin/bash appuser && "
        "mkdir -p /tmp/worktest && chmod 777 /tmp/worktest"
        if image_key == "debian"
        else "addgroup -g 1001 appuser && addgroup -g 1002 appgrp && "
        "adduser -D -u 1001 -G appuser -h /home/appuser -s /bin/sh appuser && "
        "mkdir -p /tmp/worktest && chmod 777 /tmp/worktest"
    )
    probe_cmd = (
        'printf "un=%s uid=%s gid=%s pwd=%s home=%s path_set=%s custom=%s lang=%s pyver=%s\\n" '
        '"$(id -un)" "$(id -u)" "$(id -g)" "$(pwd)" "${HOME:-<unset>}" '
        '"$(test -n "$PATH" && echo yes || echo no)" "${SPROUT_TEST:-<unset>}" '
        '"${LANG:-<unset>}" "${PYTHON_VERSION:-<unset>}"'
    )

    # Part A: Standard image Env (no explicit HOME in image Env)
    sb = ProtoSandbox(podman_bin=podman_bin, store=store, image_ref=cfg["ref"], shell=cfg["shell"])
    try:
        await sb.start()
        setup_res = await sb.exec(setup_user_cmd, user="root")
        if setup_res.exit_code != 0:
            raise ProtoError(f"user setup failed: {setup_res.stderr}")

        # Check /bin/bash presence on this image
        bash_chk = await sb.exec("test -x /bin/bash && echo yes || echo no", shell="/bin/sh")
        getent_chk = await sb.exec("command -v getent || echo MISSING", shell="/bin/sh")
        lines.append(
            f"  image_tools: /bin/bash={bash_chk.stdout.strip()} getent={getent_chk.stdout.strip()}"
        )

        custom_val = "hello world 'quoted' $literal"
        cases = [
            ("root", "/", "root", "0", "0", "/"),
            ("nobody", "/tmp", "nobody", "65534", None, "/tmp"),
            ("appuser", "/tmp/worktest", "appuser", "1001", "1001", "/tmp/worktest"),
            ("1001", "/tmp/worktest", "appuser", "1001", "1001", "/tmp/worktest"),
            ("1001:1002", "/tmp/worktest", "appuser", "1001", "1002", "/tmp/worktest"),
        ]
        for user_arg, workdir, exp_un, exp_uid, exp_gid, exp_pwd in cases:
            res = await sb.exec(
                probe_cmd,
                user=user_arg,
                cwd=workdir,
                env={"SPROUT_TEST": custom_val},
            )
            out = res.stdout.strip()
            lines.append(f"  [default-env] -u {user_arg:<9} -w {workdir:<13} -> rc={res.exit_code} {out}")
            ok = (
                res.exit_code == 0
                and f"un={exp_un} " in out
                and f"uid={exp_uid} " in out
                and (exp_gid is None or f"gid={exp_gid} " in out)
                and f"pwd={exp_pwd} " in out
                and "path_set=yes " in out
                and f"custom={custom_val} " in out
            )
            if image_key == "debian":
                ok = ok and "lang=C.UTF-8 " in out and "pyver=3.11." in out
            if not ok:
                passed = False
                lines.append(f"  FAIL: mismatch for -u {user_arg}")
    finally:
        await sb.cleanup()

    # Part B: Image Env explicitly has HOME=/root (tests Spec 4.1(2) HOME question!)
    sb_home = ProtoSandbox(
        podman_bin=podman_bin,
        store=store,
        image_ref=cfg["ref"],
        shell=cfg["shell"],
        extra_env={"HOME": "/root"},
    )
    try:
        await sb_home.start()
        setup_res = await sb_home.exec(setup_user_cmd, user="root")
        if setup_res.exit_code != 0:
            raise ProtoError(f"user setup failed: {setup_res.stderr}")

        raw_named = await sb_home.exec('echo "HOME=$HOME"', user="appuser", cwd="/tmp/worktest")
        raw_uidgid = await sb_home.exec('echo "HOME=$HOME"', user="1001:1002", cwd="/tmp/worktest")
        export_cmd = 'export HOME="$(getent passwd "$(id -u)" | cut -d: -f6)"; echo "HOME=$HOME"'
        with_export = await sb_home.exec(export_cmd, user="appuser", cwd="/tmp/worktest")
        explicit_env = await sb_home.exec(
            'echo "HOME=$HOME"', user="appuser", cwd="/tmp/worktest", env={"HOME": "/custom/home"}
        )

        lines.append(
            f"  [image-HOME=/root] raw -u appuser        -> rc={raw_named.exit_code} {raw_named.stdout.strip()}"
        )
        lines.append(
            f"  [image-HOME=/root] raw -u 1001:1002      -> rc={raw_uidgid.exit_code} {raw_uidgid.stdout.strip()}"
        )
        lines.append(
            f"  [image-HOME=/root] with getent export    -> rc={with_export.exit_code} {with_export.stdout.strip()}"
        )
        lines.append(
            f"  [image-HOME=/root] explicit -e HOME=...  -> rc={explicit_env.exit_code} {explicit_env.stdout.strip()}"
        )

        if with_export.exit_code != 0 or with_export.stdout.strip() != "HOME=/home/appuser":
            passed = False
            lines.append("  FAIL: getent passwd HOME export did not resolve /home/appuser")
        if explicit_env.exit_code != 0 or explicit_env.stdout.strip() != "HOME=/custom/home":
            passed = False
            lines.append("  FAIL: explicit -e HOME override failed")
    finally:
        await sb_home.cleanup()

    lines.append(f"  RESULT: {'PASS' if passed else 'FAIL'}")
    return passed, lines


async def check_3_exit_streams(podman_bin: str, store: Path, image_key: str) -> tuple[bool, list[str]]:
    cfg = IMAGES[image_key]
    lines: list[str] = [f"--- Check 3: Exit codes, stream separation & dead/OOM disambiguation [{image_key}] ---"]
    passed = True

    sb = ProtoSandbox(podman_bin=podman_bin, store=store, image_ref=cfg["ref"], shell=cfg["shell"])
    try:
        await sb.start()

        # 3a: exit 0
        r0 = await sb.exec("echo zero-out")
        lines.append(f"  exit_0: rc={r0.exit_code} stdout={r0.stdout!r} stderr={r0.stderr!r}")
        if (r0.exit_code, r0.stdout, r0.stderr) != (0, "zero-out\n", ""):
            passed = False

        # 3b: exit 7
        r7 = await sb.exec("echo seven-out; echo seven-err >&2; exit 7")
        lines.append(f"  exit_7: rc={r7.exit_code} stdout={r7.stdout!r} stderr={r7.stderr!r}")
        if (r7.exit_code, r7.stdout, r7.stderr) != (7, "seven-out\n", "seven-err\n"):
            passed = False

        # 3c: signal exits (128+9=137, 128+15=143)
        r_kill = await sb.exec("kill -KILL $$")
        r_term = await sb.exec("kill -TERM $$")
        lines.append(f"  signal_KILL: rc={r_kill.exit_code} (expected 137)")
        lines.append(f"  signal_TERM: rc={r_term.exit_code} (expected 143)")
        if r_kill.exit_code != 137 or r_term.exit_code != 143:
            passed = False

        # 3d: strict stdout/stderr separation (interleaved, UTF-8, no CRLF mangling)
        sep_cmd = (
            'printf "out-1\\n"; printf "err-1\\n" >&2; '
            'printf "out-utf8-你好\\n"; printf "err-utf8-世界\\n" >&2; '
            'printf "out-2\\n"'
        )
        r_sep = await sb.exec(sep_cmd)
        lines.append(f"  stream_sep: rc={r_sep.exit_code} stdout={r_sep.stdout!r} stderr={r_sep.stderr!r}")
        if (r_sep.exit_code, r_sep.stdout, r_sep.stderr) != (
            0,
            "out-1\nout-utf8-你好\nout-2\n",
            "err-1\nerr-utf8-世界\n",
        ):
            passed = False

        # 3e: in-container commands returning 125 and 255 while container is running
        r_125_live = await sb.exec("echo cmd-125-err >&2; exit 125", pgid_via_fd3=True)
        r_255_live = await sb.exec("echo cmd-255-err >&2; exit 255", pgid_via_fd3=True)
        st_live = await sb.state()
        lines.append(
            f"  cmd_exit_125_live: rc={r_125_live.exit_code} stderr={r_125_live.stderr!r} container_state={st_live!r}"
        )
        lines.append(
            f"  cmd_exit_255_live: rc={r_255_live.exit_code} stderr={r_255_live.stderr!r} container_state={st_live!r}"
        )
        if r_125_live.exit_code != 125 or r_255_live.exit_code != 255 or not st_live.startswith("running "):
            passed = False

        # 3f: podman exec against a stopped/killed container (with pgid_via_fd3=True) -> no hang, disambiguated by inspect state!
        await run_host([podman_bin, "kill", sb.sandbox_id], cwd=store)
        r_dead = await sb.exec("echo should-not-run", pgid_via_fd3=True)
        st_dead = await sb.state()
        lines.append(
            f"  exec_on_dead_ctr: rc={r_dead.exit_code} elapsed_s={r_dead.elapsed_s:.3f} "
            f"stderr={r_dead.stderr.strip()!r} container_state={st_dead!r}"
        )
        # Disambiguation check: exit code is in (125, 255) AND container state is NOT running
        if r_dead.exit_code not in (125, 255) or st_dead.startswith("running "):
            passed = False
    finally:
        await sb.cleanup()

    # 3g: OOM-limited container test (16m limit + memory hog inside podman exec)
    sb_oom = ProtoSandbox(
        podman_bin=podman_bin,
        store=store,
        image_ref=cfg["ref"],
        shell=cfg["shell"],
        resources={"memory_mb": 16, "memory_swap_mb": 16},
    )
    try:
        await sb_oom.start()
        oom_cmd = (
            'python3 -c "x = bytearray(64 * 1024 * 1024); print(len(x))"'
            if image_key == "debian"
            else 'awk \'BEGIN { s = "A"; for (i = 0; i < 27; i++) s = s s; print length(s) }\''
        )
        r_oom = await sb_oom.exec(oom_cmd, timeout=15.0)
        st_oom = await sb_oom.state()
        marker_exists = (sb_oom.run_dir / OOM_MARKER).exists()
        lines.append(
            f"  oom_exec_test: rc={r_oom.exit_code} container_state={st_oom!r} "
            f"conmon_oom_marker={marker_exists} stderr={r_oom.stderr.strip()[:120]!r}"
        )
        if r_oom.exit_code != 137:
            lines.append(f"  NOTE: OOM test exited {r_oom.exit_code} (expected 137 if cgroup v2 memory limit active)")
    finally:
        await sb_oom.cleanup()

    lines.append(f"  RESULT: {'PASS' if passed else 'FAIL'}")
    return passed, lines


async def check_4_timeout_pgid(podman_bin: str, store: Path, image_key: str) -> tuple[bool, list[str]]:
    cfg = IMAGES[image_key]
    lines: list[str] = [
        f"--- Check 4: Timeout & process-group kill [{image_key}] (podman={podman_bin}) ---"
    ]
    passed = True

    sb = ProtoSandbox(podman_bin=podman_bin, store=store, image_ref=cfg["ref"], shell=cfg["shell"])
    try:
        await sb.start()

        # Diagnostic check 1: confirm native OCI exec process is its own PGID & SID leader (> 1)
        pgrp_chk = await sb.exec(
            'pid=$$; stat=$(cat /proc/self/stat); after=${stat#*) }; '
            'set -- $after; echo "shell_pid=$pid state=$1 ppid=$2 pgrp=$3 sid=$4"',
            shell="/bin/sh",
        )
        lines.append(f"  native_pgid_check: {pgrp_chk.stdout.strip()}")

        # Diagnostic check 2: does external `kill` binary exist in container?
        ext_kill = await sb.exec(
            "command -v kill && ls -l /bin/kill /usr/bin/kill 2>&1 || true", shell="/bin/sh"
        )
        lines.append(f"  kill_diagnostic: {ext_kill.stdout.strip()!r}")

        # Test 4a: Primary mechanism (native OCI session/PGID + --preserve-fds 1 FD 3 + /bin/sh -c "kill -KILL -<pgid>")
        # Workload A: Spec exact command `sleep 300 & echo $! > /tmp/bg.pid; wait`
        r_a = await sb.exec(
            "sleep 300 & echo $! > /tmp/bg.pid; wait",
            timeout=1.0,
            pgid_via_fd3=True,
            kill_via_sh_builtin=True,
        )
        bg_pid_res = await sb.exec("cat /tmp/bg.pid")
        bg_pid = bg_pid_res.stdout.strip()
        bg_alive = await sb.exec(
            f"test -d /proc/{shlex.quote(bg_pid)} && echo ALIVE || echo DEAD"
        )
        lines.append(
            f"  [primary/workload-A] timed_out={r_a.timed_out} elapsed_s={r_a.elapsed_s:.3f} "
            f"pgid={r_a.pgid} bg_pid={bg_pid!r} proc_state={bg_alive.stdout.strip()!r}"
        )
        if (
            not r_a.timed_out
            or r_a.elapsed_s > 3.0
            or r_a.pgid is None
            or r_a.pgid <= 1
            or not bg_pid.isdigit()
            or bg_alive.stdout.strip() != "DEAD"
        ):
            passed = False
            lines.append("  FAIL: primary mechanism failed Workload A")

        # Test 4b: Primary mechanism on Workload B (grandchild + trap '' TERM)
        r_b = await sb.exec(
            "trap '' TERM; (sleep 300 & echo $! > /tmp/gc.pid; wait) & echo $! > /tmp/ch.pid; wait",
            timeout=1.0,
            pgid_via_fd3=True,
            kill_via_sh_builtin=True,
        )
        ch_pid = (await sb.exec("cat /tmp/ch.pid")).stdout.strip()
        gc_pid = (await sb.exec("cat /tmp/gc.pid")).stdout.strip()
        ch_state = (await sb.exec(f"test -d /proc/{shlex.quote(ch_pid)} && echo ALIVE || echo DEAD")).stdout.strip()
        gc_state = (await sb.exec(f"test -d /proc/{shlex.quote(gc_pid)} && echo ALIVE || echo DEAD")).stdout.strip()
        lines.append(
            f"  [primary/workload-B] timed_out={r_b.timed_out} elapsed_s={r_b.elapsed_s:.3f} "
            f"pgid={r_b.pgid} ch_pid={ch_pid!r} gc_pid={gc_pid!r} ch={ch_state} gc={gc_state}"
        )
        if (
            not r_b.timed_out
            or r_b.elapsed_s > 3.0
            or r_b.pgid is None
            or r_b.pgid <= 1
            or ch_state != "DEAD"
            or gc_state != "DEAD"
        ):
            passed = False
            lines.append("  FAIL: primary mechanism failed Workload B (grandchild / SIGTERM trap)")

        # Test 4c: Primary mechanism with pipeline holding stdout open (`sleep 300 | cat`)
        r_c = await sb.exec(
            "(sleep 300 & echo $! > /tmp/pipe_sleep.pid; wait) | cat",
            timeout=1.0,
            pgid_via_fd3=True,
            kill_via_sh_builtin=True,
        )
        pipe_pid = (await sb.exec("cat /tmp/pipe_sleep.pid")).stdout.strip()
        pipe_state = (
            await sb.exec(f"test -d /proc/{shlex.quote(pipe_pid)} && echo ALIVE || echo DEAD")
        ).stdout.strip()
        lines.append(
            f"  [primary/workload-C-pipe] timed_out={r_c.timed_out} elapsed_s={r_c.elapsed_s:.3f} "
            f"pgid={r_c.pgid} pipe_pid={pipe_pid!r} proc_state={pipe_state!r}"
        )
        if (
            not r_c.timed_out
            or r_c.elapsed_s > 3.0
            or r_c.pgid is None
            or r_c.pgid <= 1
            or pipe_state != "DEAD"
        ):
            passed = False
            lines.append("  FAIL: primary mechanism failed Workload C (pipeline holding stdout)")

        # Test 4d: Primary mechanism under non-root user (`-u nobody`) + FD 3 isolation check
        r_fd3_closed = await sb.exec(
            "echo out-ok; (echo leak >&3) 2>/dev/null && echo FD3_OPEN || echo FD3_CLOSED",
            user="nobody",
            cwd="/tmp",
            timeout=5.0,
            pgid_via_fd3=True,
        )
        r_nonroot = await sb.exec(
            "sleep 300 & echo $! > /tmp/nr_bg.pid; wait",
            user="nobody",
            cwd="/tmp",
            timeout=1.0,
            pgid_via_fd3=True,
            kill_via_sh_builtin=True,
        )
        nr_pid = (await sb.exec("cat /tmp/nr_bg.pid")).stdout.strip()
        nr_state = (
            await sb.exec(f"test -d /proc/{shlex.quote(nr_pid)} && echo ALIVE || echo DEAD")
        ).stdout.strip()
        lines.append(
            f"  [primary/non-root-fd3-closed] rc={r_fd3_closed.exit_code} pgid={r_fd3_closed.pgid} "
            f"stdout={r_fd3_closed.stdout.strip()!r}"
        )
        lines.append(
            f"  [primary/non-root-timeout] timed_out={r_nonroot.timed_out} elapsed_s={r_nonroot.elapsed_s:.3f} "
            f"pgid={r_nonroot.pgid} nr_pid={nr_pid!r} proc_state={nr_state!r}"
        )
        if (
            r_fd3_closed.exit_code != 0
            or "FD3_CLOSED" not in r_fd3_closed.stdout
            or not r_nonroot.timed_out
            or r_nonroot.elapsed_s > 3.0
            or r_nonroot.pgid is None
            or r_nonroot.pgid <= 1
            or nr_state != "DEAD"
        ):
            passed = False
            lines.append("  FAIL: primary mechanism failed non-root user check")

        # Verify container still healthy after timeout kills
        healthy = await sb.exec("echo post-timeout-healthy")
        lines.append(f"  [post-timeout] rc={healthy.exit_code} stdout={healthy.stdout.strip()!r}")
        if healthy.exit_code != 0 or healthy.stdout.strip() != "post-timeout-healthy":
            passed = False

        # Test 4e (informational comparison): Fallback `timeout` utility behavior
        fb_cmd = (
            f"timeout -k 2 -s KILL 1 {cfg['shell']} -c 'sleep 300 & echo $! > /tmp/fb.pid; wait'"
            if image_key == "debian"
            else f"timeout -s KILL 1 {cfg['shell']} -c 'sleep 300 & echo $! > /tmp/fb.pid; wait'"
        )
        r_fb = await sb.exec(fb_cmd, timeout=5.0, pgid_via_fd3=False)
        fb_pid = (await sb.exec("cat /tmp/fb.pid")).stdout.strip()
        fb_state = (
            await sb.exec(f"test -d /proc/{shlex.quote(fb_pid)} && echo ALIVE || echo DEAD")
        ).stdout.strip()
        if fb_state == "ALIVE":
            # Clean up leaked sleep if fallback left it running
            await sb.exec(f"kill -KILL {shlex.quote(fb_pid)}", user="root", shell="/bin/sh")
        lines.append(
            f"  [fallback-comparison] rc={r_fb.exit_code} elapsed_s={r_fb.elapsed_s:.3f} "
            f"fb_pid={fb_pid!r} proc_state={fb_state!r}"
        )
    finally:
        await sb.cleanup()

    lines.append(f"  RESULT: {'PASS' if passed else 'FAIL'}")
    return passed, lines


def _verify_bounded_stream_units() -> list[str]:
    notes: list[str] = []
    # Clamping checks
    assert normalize_max_output_bytes(0) == DEFAULT_MAX_OUTPUT_BYTES
    assert normalize_max_output_bytes(10) == MIN_MAX_OUTPUT_BYTES
    assert normalize_max_output_bytes(100 << 20) == MAX_MAX_OUTPUT_BYTES

    # Boundary checks with max_bytes = 1024 (head=409, tail=615)
    for size in (0, 100, 409, 500, 615, 800, 1024):
        b = BoundedStream(1024)
        payload = bytes((i % 26) + 65 for i in range(size))
        for off in range(0, size, 37):
            b.write(payload[off : off + 37])
        rendered, truncated = b.render()
        assert not truncated, f"unexpected truncation at size={size}"
        assert rendered == payload.decode("ascii"), f"mismatch at size={size}"

    # Overflow by 1 byte (1025)
    b = BoundedStream(1024)
    payload = b"H" * 409 + b"M" + b"T" * 615
    b.write(payload)
    rendered, truncated = b.render()
    assert truncated
    expected_marker = "\n... [output truncated: 1025 bytes total, showing first 409 bytes and last 615 bytes] ...\n"
    assert rendered == ("H" * 409) + expected_marker + ("T" * 615)
    notes.append("  unit_boundaries: PASS (clamping [1024, 64MiB], exact <=max overlap, 40/60 marker at max+1)")
    return notes


async def check_5_bounded_streams(podman_bin: str, store: Path, image_key: str) -> tuple[bool, list[str]]:
    cfg = IMAGES[image_key]
    lines: list[str] = [f"--- Check 5: Per-stream 40/60 bounded truncation [{image_key}] ---"]
    passed = True
    lines.extend(_verify_bounded_stream_units())

    sb = ProtoSandbox(podman_bin=podman_bin, store=store, image_ref=cfg["ref"], shell=cfg["shell"])
    try:
        await sb.start()

        # 5a: Independent stream caps (stdout overflows 2048, stderr stays small)
        cmd_asym = (
            'printf "S_HEAD_"; dd if=/dev/zero bs=1024 count=8 2>/dev/null | tr "\\0" "X"; '
            'printf "_S_TAIL"; printf "small-err\\n" >&2'
        )
        r_asym = await sb.exec(cmd_asym, max_output_bytes=2048)
        ok_asym = (
            r_asym.exit_code == 0
            and r_asym.stdout_truncated is True
            and r_asym.stderr_truncated is False
            and r_asym.stderr == "small-err\n"
            and r_asym.stdout.startswith("S_HEAD_")
            and r_asym.stdout.endswith("_S_TAIL")
            and "... [output truncated: 8206 bytes total, showing first 819 bytes and last 1229 bytes] ..."
            in r_asym.stdout
        )
        lines.append(
            f"  [asymmetric] rc={r_asym.exit_code} stdout_bytes={r_asym.stdout_bytes} "
            f"stdout_trunc={r_asym.stdout_truncated} stderr_bytes={r_asym.stderr_bytes} "
            f"stderr_trunc={r_asym.stderr_truncated} ok={ok_asym}"
        )
        if not ok_asym:
            passed = False

        # 5b: >64 MiB writer on BOTH streams concurrently (70 MiB stdout + 70 MiB stderr = 140 MiB)
        # Measure Python heap peak with tracemalloc to prove O(max_output_bytes) bounded memory.
        cap = 1 << 20  # 1 MiB per stream
        big_cmd = (
            '(printf "OUT_HEAD:"; dd if=/dev/zero bs=1048576 count=70 2>/dev/null | tr "\\0" "A"; printf ":OUT_TAIL") & '
            '(printf "ERR_HEAD:" >&2; dd if=/dev/zero bs=1048576 count=70 2>/dev/null | tr "\\0" "B" >&2; printf ":ERR_TAIL" >&2) & '
            "wait"
        )
        tracemalloc.start()
        try:
            r_big = await sb.exec(big_cmd, timeout=60.0, max_output_bytes=cap)
            cur_mem, peak_mem = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()

        expected_each = 70 * 1048576 + len("OUT_HEAD:") + len(":OUT_TAIL")
        head_lim = cap * 2 // 5  # 419430
        tail_lim = cap - head_lim  # 629146
        ok_big = (
            r_big.exit_code == 0
            and r_big.stdout_bytes == expected_each
            and r_big.stderr_bytes == expected_each
            and r_big.stdout_truncated is True
            and r_big.stderr_truncated is True
            and r_big.stdout.startswith("OUT_HEAD:")
            and r_big.stdout.endswith(":OUT_TAIL")
            and r_big.stderr.startswith("ERR_HEAD:")
            and r_big.stderr.endswith(":ERR_TAIL")
            and f"showing first {head_lim} bytes and last {tail_lim} bytes" in r_big.stdout
            and f"showing first {head_lim} bytes and last {tail_lim} bytes" in r_big.stderr
            and peak_mem < 32 * 1024 * 1024  # << 140 MiB written
        )
        lines.append(
            f"  [>64MiB dual-stream] rc={r_big.exit_code} elapsed_s={r_big.elapsed_s:.3f} "
            f"stdout_bytes={r_big.stdout_bytes} ({r_big.stdout_bytes / (1024*1024):.2f} MiB) "
            f"stderr_bytes={r_big.stderr_bytes} ({r_big.stderr_bytes / (1024*1024):.2f} MiB) "
            f"peak_py_mem_mib={peak_mem / (1024*1024):.2f} cur_py_mem_mib={cur_mem / (1024*1024):.2f} ok={ok_big}"
        )
        if not ok_big:
            passed = False
    finally:
        await sb.cleanup()

    lines.append(f"  RESULT: {'PASS' if passed else 'FAIL'}")
    return passed, lines


async def check_6_offline_network(podman_bin: str, store: Path, image_key: str) -> tuple[bool, list[str]]:
    cfg = IMAGES[image_key]
    lines: list[str] = [f"--- Check 6: Offline container & live network toggle [{image_key}] ---"]
    passed = True

    egress_cmd = (
        "python3 -c \"import socket; socket.create_connection(('1.1.1.1', 443), timeout=5)\" 2>/dev/null "
        "&& echo online || echo offline"
        if image_key == "debian"
        else "nc -z -w 5 1.1.1.1 443 >/dev/null 2>&1 && echo online || echo offline"
    )

    # Start OFFLINE (create -> network disconnect -> start)
    sb = ProtoSandbox(
        podman_bin=podman_bin,
        store=store,
        image_ref=cfg["ref"],
        shell=cfg["shell"],
        online=False,
    )
    try:
        await sb.start()
        p_exec_off = await sb.exec("echo offline-exec-ok")
        p_egress_0 = await sb.exec(egress_cmd, timeout=15.0)
        lines.append(
            f"  [initial-offline] exec_rc={p_exec_off.exit_code} exec_out={p_exec_off.stdout.strip()!r} "
            f"egress={p_egress_0.stdout.strip()!r} ({p_egress_0.elapsed_s:.3f}s)"
        )

        # Toggle ON
        t_conn1 = await sb.set_network(True)
        p_exec_on1 = await sb.exec("echo online-exec-ok")
        p_egress_1 = await sb.exec(egress_cmd, timeout=15.0)
        lines.append(
            f"  [toggle-connect-1] toggle_s={t_conn1:.3f} exec_rc={p_exec_on1.exit_code} "
            f"egress={p_egress_1.stdout.strip()!r} ({p_egress_1.elapsed_s:.3f}s)"
        )

        # Toggle OFF
        t_disc = await sb.set_network(False)
        p_exec_off2 = await sb.exec("echo offline-after-toggle-ok")
        p_egress_2 = await sb.exec(egress_cmd, timeout=15.0)
        lines.append(
            f"  [toggle-disconnect] toggle_s={t_disc:.3f} exec_rc={p_exec_off2.exit_code} "
            f"egress={p_egress_2.stdout.strip()!r} ({p_egress_2.elapsed_s:.3f}s)"
        )

        # Toggle ON again
        t_conn2 = await sb.set_network(True)
        p_egress_3 = await sb.exec(egress_cmd, timeout=15.0)
        lines.append(
            f"  [toggle-connect-2] toggle_s={t_conn2:.3f} "
            f"egress={p_egress_3.stdout.strip()!r} ({p_egress_3.elapsed_s:.3f}s)"
        )

        seq = (
            p_exec_off.stdout.strip(),
            p_egress_0.stdout.strip(),
            p_exec_on1.stdout.strip(),
            p_egress_1.stdout.strip(),
            p_exec_off2.stdout.strip(),
            p_egress_2.stdout.strip(),
            p_egress_3.stdout.strip(),
        )
        expected = (
            "offline-exec-ok",
            "offline",
            "online-exec-ok",
            "online",
            "offline-after-toggle-ok",
            "offline",
            "online",
        )
        if seq != expected:
            passed = False
            lines.append(f"  FAIL: sequence={seq} != expected={expected}")
    finally:
        await sb.cleanup()

    lines.append(f"  RESULT: {'PASS' if passed else 'FAIL'}")
    return passed, lines


async def check_7_concurrent_snapshots(
    podman_bin: str, store: Path, image_key: str, count: int = 20
) -> tuple[bool, list[str]]:
    cfg = IMAGES[image_key]
    lines: list[str] = [
        f"--- Check 7: {count}/{count} concurrent btrfs snapshots during running podman exec [{image_key}] ---"
    ]
    passed = True

    synced_writes = (
        f"cd /tmp && for n in $(seq 1 {count}); do "
        'printf "content %s\\n" "$n" > "$n.txt" && '
        '(sync "$n.txt" . 2>/dev/null || sync) && '
        'touch "$n.synced"; '
        'until test -e "$n.go"; do sleep 0.02; done; '
        "done; echo finished"
    )

    sb = ProtoSandbox(podman_bin=podman_bin, store=store, image_ref=cfg["ref"], shell=cfg["shell"])
    try:
        await sb.start()
        writer = asyncio.create_task(sb.exec(synced_writes, timeout=120.0))
        taken: list[str] = []
        latencies_ms: list[float] = []

        for n in range(1, count + 1):
            wait_res = await sb.exec(
                f"until test -e /tmp/{n}.synced; do sleep 0.02; done",
                timeout=30.0,
            )
            if wait_res.exit_code != 0:
                raise ProtoError(f"wait for {n}.synced failed: {wait_res.stderr}")
            snap_id, snap_s = await sb.take_snapshot(f"step-{n:02d}")
            taken.append(snap_id)
            latencies_ms.append(snap_s * 1000.0)
            if writer.done():
                passed = False
                lines.append(f"  FAIL: writer exited early before step {n} release")
                break
            go_res = await sb.exec(f"touch /tmp/{n}.go", timeout=15.0)
            if go_res.exit_code != 0:
                raise ProtoError(f"touch {n}.go failed: {go_res.stderr}")

        writer_res = await writer
        st_after = await sb.state()

        # Verify every snapshot is ro=true, holds exact /tmp/n.txt, and lacks /tmp/(n+1).txt
        good = 0
        for n, snap_id in enumerate(taken, 1):
            snap_dir = store / "snapshots" / snap_id
            _, ro_out, _ = await run_host(["btrfs", "property", "get", str(snap_dir), "ro"])
            _, txt_out, _ = await run_host(
                [podman_bin, "unshare", "cat", str(snap_dir / "tmp" / f"{n}.txt")]
            )
            next_rc, _, _ = await run_host(
                [podman_bin, "unshare", "test", "-e", str(snap_dir / "tmp" / f"{n + 1}.txt")],
                check=False,
            )
            if ro_out.strip() == "ro=true" and txt_out == f"content {n}\n" and (n == count or next_rc != 0):
                good += 1
            else:
                passed = False
                lines.append(
                    f"  FAIL snapshot {snap_id}: ro={ro_out.strip()!r} txt={txt_out!r} next_rc={next_rc}"
                )

        if writer_res.exit_code != 0 or writer_res.stdout != "finished\n" or writer_res.stderr != "":
            passed = False
            lines.append(
                f"  FAIL writer: rc={writer_res.exit_code} stdout={writer_res.stdout!r} stderr={writer_res.stderr!r}"
            )
        if not st_after.startswith("running "):
            passed = False
            lines.append(f"  FAIL container state after snapshots: {st_after!r}")
        if good != count:
            passed = False

        lines.append(
            f"  snapshots_verified={good}/{count} writer_rc={writer_res.exit_code} "
            f"writer_stdout={writer_res.stdout.strip()!r} writer_elapsed_s={writer_res.elapsed_s:.3f} "
            f"post_state={st_after!r}"
        )
        if latencies_ms:
            lines.append(
                f"  snapshot_latency_ms: min={min(latencies_ms):.1f} "
                f"median={statistics.median(latencies_ms):.1f} max={max(latencies_ms):.1f}"
            )
    finally:
        await sb.cleanup()

    lines.append(f"  RESULT: {'PASS' if passed else 'FAIL'}")
    return passed, lines


CHECKS = {
    1: ("keepalive", check_1_keepalive),
    2: ("user_env_home", check_2_user_env_home),
    3: ("exit_streams", check_3_exit_streams),
    4: ("timeout_pgid", check_4_timeout_pgid),
    5: ("bounded_streams", check_5_bounded_streams),
    6: ("offline_network", check_6_offline_network),
    7: ("concurrent_snapshots", check_7_concurrent_snapshots),
}


async def snapshot_host_state(podman_bin: str, store: Path) -> dict[str, list[str]]:
    _, ctrs, _ = await run_host([podman_bin, "ps", "-a", "--format", "{{.Names}}"], cwd=store)
    _, nets, _ = await run_host([podman_bin, "network", "ls", "--format", "{{.Name}}"], cwd=store)
    return {
        "containers": sorted(x for x in ctrs.splitlines() if x.strip()),
        "networks": sorted(x for x in nets.splitlines() if x.strip()),
        "sandboxes": sorted(p.name for p in (store / "sandboxes").iterdir()) if (store / "sandboxes").is_dir() else [],
        "snapshots": sorted(p.name for p in (store / "snapshots").iterdir()) if (store / "snapshots").is_dir() else [],
        "bases": sorted(p.name for p in (store / "bases").iterdir()) if (store / "bases").is_dir() else [],
    }


async def main_async(args: argparse.Namespace) -> int:
    podman_bin = args.podman_bin or default_podman_bin()
    store = Path(args.store).expanduser().resolve()
    _, ver_out, _ = await run_host([podman_bin, "--version"])
    _, btrfs_out, _ = await run_host(["btrfs", "--version"])
    print(f"podman_bin={podman_bin} ({ver_out.strip()})")
    print(f"btrfs={btrfs_out.strip()} store={store}")

    before = await snapshot_host_state(podman_bin, store)
    selected_checks = sorted(CHECKS) if args.check == "all" else [int(c) for c in args.check.split(",")]
    selected_images = ["debian", "alpine"] if args.image == "both" else [args.image]

    results: dict[tuple[int, str], bool] = {}
    all_ok = True

    for check_num in selected_checks:
        _, fn = CHECKS[check_num]
        for img_key in selected_images:
            ok, log_lines = await fn(podman_bin, store, img_key)
            results[(check_num, img_key)] = ok
            if not ok:
                all_ok = False
            for line in log_lines:
                print(line)
            print()

    after = await snapshot_host_state(podman_bin, store)
    leaked = {k: sorted(set(after[k]) - set(before[k])) for k in after}
    missing = {k: sorted(set(before[k]) - set(after[k])) for k in before}
    print("--- Cleanup verification ---")
    print(f"  added_resources={leaked}")
    print(f"  removed_preexisting={missing}")
    if any(leaked.values()) or any(missing.values()):
        print("  FAIL: host state delta non-empty!")
        all_ok = False
    else:
        print("  cleanup_check=PASS (zero leftovers, pre-existing bases and snapshots untouched)")

    print("\n--- Summary ---")
    for (num, img), ok in results.items():
        name = CHECKS[num][0]
        print(f"  Check {num} ({name:<20}) [{img:<6}]: {'PASS' if ok else 'FAIL'}")
    print(f"OVERALL: {'PASS' if all_ok else 'FAIL'}")
    return 0 if all_ok else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="ADR-0012 Part 1 podman exec prototype checks")
    parser.add_argument("--check", default="all", help="Check number(s) e.g. 'all', '1', '1,4'")
    parser.add_argument("--image", default="both", choices=("debian", "alpine", "both"))
    parser.add_argument("--podman-bin", default=None)
    parser.add_argument("--store", default="~/sprout-btrfs")
    args = parser.parse_args()
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    sys.exit(main())
