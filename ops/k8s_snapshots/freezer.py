"""Freeze, clone and thaw, so that no single process death leaves a filesystem frozen.

A helper process per disk does the frozen part. It has one thread, so nothing in the agent
can stretch the freeze. The agent and the helper cover each other:

- The helper dies while frozen: the agent sees the closed pipe and thaws.
- The agent dies while frozen: the helper finishes the clone, thaws, and exits.
- The helper hangs: the agent thaws at the deadline and rejects the clone.
- Both die: the separate ``guard`` process thaws at the deadline, and ``Freezer.recover``
  thaws when the agent starts again.

A thaw that finds the filesystem already thawed means that writes may have entered the
clone. The helper reports this, and the caller must discard the clone.

The kernel reports a failed write-back only once per open file. The helper therefore uses the
file descriptor of the agent, so that a new helper does not miss an error. Such an error is
final: ``WriteLost`` means that the live disk lacks data that a program wrote.
"""

from __future__ import annotations

import errno
import hashlib
import json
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

REPO = Path(__file__).resolve().parents[2]
#: Notes for ``guard`` about freezes in progress. The directory is on a tmpfs.
NOTES = Path("/run/sprout-freeze")
HELPER = (sys.executable, "-m", "ops.k8s_snapshots.freezer")


class FreezeFailed(SnapshotError):
    """No valid clone exists. The filesystem is thawed."""


class WriteLost(SnapshotError):
    """The live disk lacks data that a program wrote. A new attempt cannot bring it back."""


@dataclass(frozen=True)
class Timing:
    """The parts of one snapshot call, in milliseconds. ``frozen`` includes the clone."""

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
    """Write out, freeze, clone the disk file to ``target``, and thaw on every path."""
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
    """Run ``syncfs`` or ``freeze``. Both write dirty data, and report a write that failed."""
    try:
        call(mount_fd)
    except OSError as error:
        if error.errno == errno.EBUSY:  # Something else holds a freeze.
            raise
        raise WriteLost(f"write-back failed: {error}") from error


def serve(copy: Callable[[int, int], None] = clone) -> None:
    """Run the helper: read one target path per line, and answer each with JSON lines.

    The line ``{}`` says that a freeze starts now. The next line holds the result.
    """
    from .guard import write_note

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
    """The agent side of the helper for one mounted disk."""

    def __init__(
        self,
        mount_point: Path,
        disk: Path,
        *,
        deadline: float = 10,
        helper: Sequence[str] = HELPER,
        notes: Path | None = None,
    ) -> None:
        notes = notes or NOTES
        notes.mkdir(parents=True, exist_ok=True)
        note = notes / f"{hashlib.sha256(str(mount_point).encode()).hexdigest()[:16]}.json"
        self._deadline = deadline
        self._mount_fd = os.open(mount_point, os.O_RDONLY)
        self._argv = [*helper, str(mount_point), str(disk), str(note), str(deadline), str(self._mount_fd)]
        self._helper: subprocess.Popen[bytes] | None = None
        self._received = b""

    @staticmethod
    def recover(mount_point: Path) -> bool:
        """Thaw a filesystem that a dead agent left frozen. Return whether it was frozen."""
        fd = os.open(mount_point, os.O_RDONLY)
        try:
            return thaw(fd)
        finally:
            os.close(fd)

    @property
    def helper_pid(self) -> int | None:
        return self._helper.pid if self._helper else None

    def _line(self, helper: subprocess.Popen[bytes], deadline: float | None) -> bytes | None:
        """Return the next line, or None when the helper closes its pipe or the deadline passes.

        This keeps its own buffer. A buffered reader could hide a second line from ``select``.
        """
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

    def _read(self, helper: subprocess.Popen[bytes], deadline: float | None) -> dict[str, float | str]:
        """Read one answer. Thaw and raise if the helper dies or passes the deadline in seconds."""
        line = self._line(helper, deadline)
        if line is not None:
            answer: dict[str, float | str] = json.loads(line)
            return answer
        late = helper.poll() is None
        thaw(self._mount_fd)
        helper.kill()
        helper.wait()
        # A helper that was killed after it woke up may have frozen the filesystem again.
        thaw(self._mount_fd)
        self._helper = None
        raise FreezeFailed("the helper passed its deadline" if late else "the helper died")

    def _start(self) -> subprocess.Popen[bytes]:
        self._received = b""
        helper = subprocess.Popen(
            self._argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            bufsize=0,
            cwd=REPO,
            pass_fds=(self._mount_fd,),
            start_new_session=True,
        )
        self._read(helper, None)
        self._helper = helper
        return helper

    def clone_to(self, target: Path) -> Timing:
        """Clone the disk to ``target``. When this raises, ``target`` may exist and is not valid."""
        helper = self._helper
        if helper is None or helper.poll() is not None:
            helper = self._start()
        assert helper.stdin is not None
        try:
            helper.stdin.write(json.dumps(str(target)).encode() + b"\n")
        except BrokenPipeError as error:
            self._helper = None
            thaw(self._mount_fd)
            raise FreezeFailed("the helper died") from error
        # The write-out before the freeze blocks nobody, and may be long on a slow disk.
        answer = self._read(helper, None)
        if not answer:
            answer = self._read(helper, self._deadline)
        if "lost" in answer:
            raise WriteLost(str(answer["lost"]))
        if "error" in answer:
            raise FreezeFailed(str(answer["error"]))
        return Timing(float(answer["sync"]), float(answer["frozen"]), float(answer["clone"]))

    def shut_down(self) -> None:
        """Stop the filesystem, so that neither the sandbox nor a new agent goes on with it."""
        shut_down(self._mount_fd)

    def close(self) -> None:
        if self._helper:
            assert self._helper.stdin is not None
            self._helper.stdin.close()
            self._helper.wait()
            self._helper = None
        os.close(self._mount_fd)


if __name__ == "__main__":
    serve()
