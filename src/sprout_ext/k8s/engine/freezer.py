"""Freeze, clone, and thaw so no single process death or hang leaves a disk frozen.

A single-threaded helper process per disk performs the frozen section while sharing the
agent's open mount descriptor (preserving single-delivery kernel write-back errors).
Hardened with bounded startup, sync, freeze, and shutdown timeouts plus diagnostic logging.
"""

from __future__ import annotations

import errno
import hashlib
import json
import logging
import os
import selectors
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from .blockdev import clone, freeze, shut_down, syncfs, thaw
from .format import SnapshotError

#: Directory on tmpfs holding active freeze deadline notes for ``guard``.
NOTES = Path("/run/sprout-freeze")
HELPER = (sys.executable, "-m", "sprout_ext.k8s.engine.freezer")
DEFAULT_FREEZE_DEADLINE = 10.0
DEFAULT_SYNC_DEADLINE = 60.0
DEFAULT_START_DEADLINE = 15.0
DEFAULT_CLOSE_TIMEOUT = 5.0

log = logging.getLogger("sprout_ext.k8s.freezer")


class FreezeFailed(SnapshotError):
    """No valid clone exists; the filesystem has been thawed."""


class WriteLost(SnapshotError):
    """The live disk lost write-back data; retrying cannot recover it."""


@dataclass(frozen=True)
class Timing:
    """Elapsed milliseconds for sync, frozen window (including clone), and clone."""

    sync: float
    frozen: float
    clone: float


def frozen_clone(
    mount_fd: int,
    disk_fd: int,
    target: str,
    copy: Callable[[int, int], None] = clone,
    before_freeze: Callable[[], None] = lambda: None,
) -> Timing:
    """Flush, freeze, clone ``disk_fd`` into ``target``, and unconditionally thaw."""
    target_fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        started = time.perf_counter()
        write_out(syncfs, mount_fd)
        before_freeze()
        synced = time.perf_counter()
        try:
            write_out(freeze, mount_fd)
            copy_started = time.perf_counter()
            copy(disk_fd, target_fd)
            copied = time.perf_counter()
        finally:
            was_frozen = thaw(mount_fd)
        thawed = time.perf_counter()
    finally:
        os.close(target_fd)
    if not was_frozen:
        raise FreezeFailed("the filesystem was thawed before the clone ended")
    return Timing((synced - started) * 1e3, (thawed - synced) * 1e3, (copied - copy_started) * 1e3)


def write_out(call: Callable[[int], None], mount_fd: int) -> None:
    """Run ``syncfs`` or ``freeze`` and classify write-back errors as ``WriteLost``."""
    try:
        call(mount_fd)
    except OSError as error:
        if error.errno == errno.EBUSY:
            raise
        raise WriteLost(f"write-back failed: {error}") from error


def write_note(note: Path, mount_point: str, deadline: float) -> None:
    """Atomically record that a freeze of ``mount_point`` is starting."""
    temporary = note.with_suffix(".new")
    temporary.write_text(json.dumps({"mount": mount_point, "until": time.monotonic() + deadline}))
    temporary.rename(note)


def serve(copy: Callable[[int, int], None] = clone) -> None:
    """Run the helper process: read one JSON target path per line and reply with JSON lines."""
    mount_point, disk, note, deadline = sys.argv[1], sys.argv[2], Path(sys.argv[3]), float(sys.argv[4])
    mount_fd = int(sys.argv[5])
    disk_fd = os.open(disk, os.O_RDONLY)
    print("{}", flush=True)

    def announce() -> None:
        write_note(note, mount_point, deadline)
        print("{}", flush=True)

    for line in sys.stdin:
        try:
            timing = frozen_clone(mount_fd, disk_fd, json.loads(line), copy, announce)
            answer: dict[str, float | str] = {
                "sync": timing.sync,
                "frozen": timing.frozen,
                "clone": timing.clone,
            }
        except BrokenPipeError:
            os._exit(0)
        except WriteLost as error:
            answer = {"lost": str(error)}
        except (OSError, SnapshotError) as error:
            answer = {"error": f"{type(error).__name__}: {error}"}
        note.unlink(missing_ok=True)
        try:
            print(json.dumps(answer), flush=True)
        except BrokenPipeError:
            os._exit(0)


class Freezer:
    """Agent-side controller for one disk's freeze/clone helper process."""

    def __init__(
        self,
        mount_point: Path,
        disk: Path,
        *,
        deadline: float = DEFAULT_FREEZE_DEADLINE,
        sync_deadline: float = DEFAULT_SYNC_DEADLINE,
        start_deadline: float = DEFAULT_START_DEADLINE,
        helper: Sequence[str] = HELPER,
        notes: Path | None = None,
    ) -> None:
        notes = notes or NOTES
        notes.mkdir(parents=True, exist_ok=True)
        note = notes / f"{hashlib.sha256(str(mount_point).encode()).hexdigest()[:16]}.json"
        self._mount_point = mount_point
        self._deadline = deadline
        self._sync_deadline = sync_deadline
        self._start_deadline = start_deadline
        self._mount_fd = os.open(mount_point, os.O_RDONLY)
        self._argv = [*helper, str(mount_point), str(disk), str(note), str(deadline), str(self._mount_fd)]
        self._helper: subprocess.Popen[bytes] | None = None
        self._received = b""
        self._closed = False

    @staticmethod
    def recover(mount_point: Path) -> bool:
        """Thaw a filesystem left frozen by a crashed agent; return whether it was frozen."""
        fd = os.open(mount_point, os.O_RDONLY)
        try:
            return thaw(fd)
        finally:
            os.close(fd)

    @property
    def helper_pid(self) -> int | None:
        return self._helper.pid if self._helper else None

    def _line(self, helper: subprocess.Popen[bytes], deadline: float | None) -> bytes | None:
        """Read one newline-terminated line before ``deadline`` seconds, or return None."""
        assert helper.stdout is not None
        until = None if deadline is None else time.monotonic() + deadline
        with selectors.DefaultSelector() as selector:
            selector.register(helper.stdout, selectors.EVENT_READ)
            while b"\n" not in self._received:
                left = None if until is None else max(0.0, until - time.monotonic())
                if not selector.select(left):
                    return None
                data = os.read(helper.stdout.fileno(), 4096)
                if not data:
                    return None
                self._received += data
        line, _, self._received = self._received.partition(b"\n")
        return line

    def _read(
        self, helper: subprocess.Popen[bytes], deadline: float | None, *, phase: str
    ) -> dict[str, float | str]:
        """Read one JSON answer; thaw and kill the helper on EOF or deadline expiry."""
        line = self._line(helper, deadline)
        if line is not None:
            try:
                answer: dict[str, float | str] = json.loads(line)
                return answer
            except ValueError as error:
                log.error("freezer %s (%s): invalid JSON from helper: %s", self._mount_point, phase, error)
        late = helper.poll() is None
        log.warning(
            "freezer %s (%s): helper %s (pid=%s, deadline=%s); thawing and killing",
            self._mount_point,
            phase,
            "timed out" if late else "died",
            helper.pid,
            deadline,
        )
        thaw(self._mount_fd)
        helper.kill()
        try:
            helper.wait(timeout=DEFAULT_CLOSE_TIMEOUT)
        except subprocess.TimeoutExpired:
            log.error("freezer %s: killed helper pid=%s did not reap promptly", self._mount_point, helper.pid)
        # A helper killed right after waking may have issued FIFREEZE; thaw a second time.
        thaw(self._mount_fd)
        self._helper = None
        raise FreezeFailed(
            f"the helper passed its {phase} deadline ({deadline}s)" if late else f"the helper died ({phase})"
        )

    def _start(self) -> subprocess.Popen[bytes]:
        self._received = b""
        helper = subprocess.Popen(
            self._argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            bufsize=0,
            pass_fds=(self._mount_fd,),
            start_new_session=True,
        )
        self._read(helper, self._start_deadline, phase="start")
        self._helper = helper
        return helper

    def clone_to(self, target: Path) -> Timing:
        """Clone the mounted disk to ``target``; raises ``FreezeFailed`` or ``WriteLost``."""
        helper = self._helper
        if helper is None or helper.poll() is not None:
            helper = self._start()
        assert helper.stdin is not None
        try:
            helper.stdin.write(json.dumps(str(target)).encode() + b"\n")
        except BrokenPipeError as error:
            self._helper = None
            thaw(self._mount_fd)
            raise FreezeFailed("the helper died before reading target") from error
        answer = self._read(helper, self._sync_deadline, phase="sync")
        if not answer:
            answer = self._read(helper, self._deadline, phase="freeze")
        if "lost" in answer:
            log.error("freezer %s: WriteLost reported: %s", self._mount_point, answer["lost"])
            raise WriteLost(str(answer["lost"]))
        if "error" in answer:
            raise FreezeFailed(str(answer["error"]))
        return Timing(float(answer["sync"]), float(answer["frozen"]), float(answer["clone"]))

    def shut_down(self) -> None:
        """Stop the filesystem so neither the sandbox nor a restarted agent continues using it."""
        shut_down(self._mount_fd)

    def close(self, *, timeout: float = DEFAULT_CLOSE_TIMEOUT) -> None:
        """Stop the helper process with a bounded wait and close the mount descriptor."""
        if self._closed:
            return
        self._closed = True
        if self._helper:
            helper, self._helper = self._helper, None
            if helper.stdin is not None:
                try:
                    helper.stdin.close()
                except OSError:
                    log.debug("freezer %s: helper stdin already closed", self._mount_point)
            try:
                helper.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                log.warning(
                    "freezer %s: helper pid=%s hung on close; thawing and killing",
                    self._mount_point,
                    helper.pid,
                )
                try:
                    thaw(self._mount_fd)
                except OSError as error:
                    log.warning("freezer %s: thaw before kill failed: %s", self._mount_point, error)
                helper.kill()
                try:
                    helper.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    log.error("freezer %s: killed helper pid=%s did not exit", self._mount_point, helper.pid)
                try:
                    thaw(self._mount_fd)
                except OSError as error:
                    log.warning("freezer %s: thaw after kill failed: %s", self._mount_point, error)
        os.close(self._mount_fd)


if __name__ == "__main__":
    serve()
