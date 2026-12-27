"""Break the store, the data and the processes. Every case must end in a correct restore or an error.

A restore is correct when each file matches the tree that was live at that step. A case
fails when a read returns other bytes, when a snapshot is lost, or when writes stay blocked.
"""

from __future__ import annotations

import errno
import json
import multiprocessing
import multiprocessing.pool
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from hashlib import blake2b
from pathlib import Path

from ..blockdev import run, used_bytes
from ..branch import LazyDisk
from ..format import SnapshotError, pack_key
from ..freezer import NOTES, FreezeFailed, WriteLost
from ..publisher import Publisher, load_root, load_table
from ..sandbox import SandboxDisk
from ..store import Store
from ..treediff import TreeScanner, differences
from . import common
from .agent import SLOW_HELPER, write_step

MB = 1000 * 1000
#: The deadline of the agent process, in seconds.
FREEZE_DEADLINE = 3
AGENT = [sys.executable, "-m", "ops.k8s_snapshots.suites.agent"]


def tick(path: str, beats: object) -> None:
    """Write and flush a file again and again, and keep the time of the last success."""
    fd = os.open(path, os.O_CREAT | os.O_WRONLY)
    while True:
        os.pwrite(fd, b"x" * 512, 0)
        os.fdatasync(fd)
        beats.value = time.monotonic()  # type: ignore[attr-defined]
        time.sleep(0.005)


class Writer:
    """A process in the sandbox that never stops writing. It shows whether writes are blocked."""

    def __init__(self, disk: SandboxDisk) -> None:
        self._beat = multiprocessing.Value("d", time.monotonic())
        path = str(disk.mount_point / "ticks")
        self._process = multiprocessing.Process(target=tick, args=(path, self._beat), daemon=True)
        self._process.start()

    @property
    def silent_for(self) -> float:
        return time.monotonic() - self._beat.value

    def wait_blocked(self) -> None:
        while self.silent_for < 0.3:
            time.sleep(0.01)

    def wait_running(self, limit: float) -> float:
        """Return how long writes were still blocked. Fail after ``limit`` seconds."""
        started = time.monotonic()
        while self.silent_for > 0.1:
            assert time.monotonic() - started < limit, "writes are still blocked"
            time.sleep(0.005)
        return round(time.monotonic() - started, 3)

    def stop(self) -> None:
        self._process.kill()
        self._process.join()


class Cases:
    """Each public method is one case. It returns what it measured."""

    def __init__(self, work: Path, template: Path) -> None:
        self._work, self._template, self._count = work, template, 0

    def _directory(self) -> Path:
        self._count += 1
        return self._work / f"case-{self._count}"

    def _disk(self, **options: object) -> SandboxDisk:
        publisher = Publisher(Store(common.STORE_URL, retry_for=1))
        return SandboxDisk.create(self._directory(), self._template, publisher, **options)

    @staticmethod
    def _step(disk: SandboxDisk, step: int, size: int = MB) -> dict:
        write_step(disk, step, size)
        disk.snapshot(step)
        return TreeScanner(disk.mount_point / "upper").scan()

    def _restore(self, root: str, *flags: str) -> LazyDisk:
        work = self._directory()
        return LazyDisk(common.STORE_URL, root, work, work / "cache", "--retry-for", "1", *flags)

    def _check(self, root: str, tree: dict) -> None:
        lazy = self._restore(root)
        found = differences(tree, TreeScanner(lazy.mount_point / "upper").scan())
        lazy.close()
        assert not found, found[:5]

    def _published(self, size: int = 40 * MB) -> tuple[str, dict]:
        disk = self._disk()
        tree = self._step(disk, 1, size)
        root = disk.wait_durable(1, 60)
        disk.close()
        return root, tree

    def upload_connection_cut(self) -> dict:
        disk = self._disk()
        common.control(cut_puts=4)
        tree = self._step(disk, 1, 30 * MB)
        self._check(disk.wait_durable(1, 60), tree)
        disk.close()
        return {}

    def store_down_then_back(self) -> dict:
        disk = self._disk()
        common.control(down=1)
        trees = {step: self._step(disk, step) for step in (1, 2, 3)}
        time.sleep(3)
        assert not any(disk.root_of(step) for step in trees), "a step is durable without a store"
        error = disk.last_error
        assert error, "the outage left no error"
        common.control(down=0)
        for step, tree in trees.items():
            self._check(disk.wait_durable(step, 60), tree)
        disk.close()
        return {"reported": error}

    def agent_killed_during_upload(self) -> dict:
        disk = self._disk()
        directory = disk.directory
        disk.close(unmount_disk=False)
        common.control(mb_per_s=4)
        agent = subprocess.Popen(
            [*AGENT, str(directory), "1", "3", str(30 * MB), "0"], stdout=subprocess.PIPE
        )
        assert agent.stdout is not None
        while agent.stdout.readline() != b"step 3\n":
            assert agent.poll() is None, "the agent stopped too early"
        time.sleep(0.5)
        agent.kill()
        agent.wait()
        common.control(mb_per_s=0)
        disk = SandboxDisk.reopen(directory, Publisher(Store(common.STORE_URL)))
        lost = [step for step in (1, 2, 3) if disk.root_of(step)]
        assert not lost, f"steps {lost} finished before the kill, so the case tested nothing"
        tree = TreeScanner(disk.mount_point / "upper").scan()
        self._check(disk.wait_durable(3, 60), tree)
        assert all(disk.root_of(step) for step in (1, 2, 3))
        disk.close()
        return {}

    def pack_missing_before_mount(self) -> dict:
        root, _ = self._published()
        self._damage_pack(root, "delete")
        return {"reported": self._refused(root)}

    def root_damaged(self) -> dict:
        root, _ = self._published()
        common.post("/_damage", {"key": f"bucket/roots/{root}", "action": "flip"})
        return {"reported": self._refused(root)}

    def pack_missing_after_mount(self) -> dict:
        root, tree = self._published()
        lazy = self._restore(root)
        self._damage_pack(root, "delete")
        return self._read_with_errors(lazy, tree)

    def chunk_damaged(self) -> dict:
        root, tree = self._published()
        self._damage_pack(root, "flip")
        return self._read_with_errors(self._restore(root), tree)

    def lazy_process_killed(self) -> dict:
        root, tree = self._published()
        lazy = self._restore(root)
        lazy.process.kill()
        lazy.process.wait()
        return self._read_with_errors(lazy, tree)

    def helper_killed_while_frozen(self) -> dict:
        os.environ["SLOW_CLONE"] = "1"
        disk = self._disk(helper=SLOW_HELPER)
        writer = Writer(disk)
        write_step(disk, 1, MB)
        with multiprocessing.pool.ThreadPool(1) as pool:
            result = pool.apply_async(disk.snapshot, (1,))
            writer.wait_blocked()
            pid = disk._freezer.helper_pid
            assert pid is not None
            os.kill(pid, signal.SIGKILL)
            blocked = writer.wait_running(1)
            # The snapshot call tries again by itself, so the step is not lost.
            result.get(30)
        tree = TreeScanner(disk.mount_point / "upper").scan()
        self._check(disk.wait_durable(1, 60), tree)
        writer.stop()
        disk.close()
        return {"blocked_after_kill_s": blocked}

    def helper_hangs_while_frozen(self) -> dict:
        os.environ["SLOW_CLONE"] = "3600"
        disk = self._disk(helper=SLOW_HELPER, freeze_deadline=1.5)
        writer = Writer(disk)
        write_step(disk, 1, MB)
        try:
            disk.snapshot(1)
        except FreezeFailed as error:
            reported = str(error)
        else:
            raise AssertionError("the snapshot did not fail")
        blocked = writer.wait_running(1)
        assert disk.local_steps() == [], "a rejected clone became a step"
        writer.stop()
        disk.close()
        return {"reported": reported, "blocked_after_error_s": blocked}

    def _kill_agent_while_frozen(self, *, helper_too: bool) -> tuple[Path, Writer]:
        os.environ["SLOW_CLONE"] = "2"
        disk = self._disk()
        directory, writer = disk.directory, Writer(disk)
        disk.close(unmount_disk=False)
        agent = subprocess.Popen([*AGENT, str(directory), "1", "1", str(MB), "1"])
        writer.wait_blocked()
        children = Path(f"/proc/{agent.pid}/task/{agent.pid}/children").read_text().split()
        agent.kill()
        for child in children if helper_too else []:
            os.kill(int(child), signal.SIGKILL)
        agent.wait()
        return directory, writer

    def agent_killed_while_frozen(self) -> dict:
        directory, writer = self._kill_agent_while_frozen(helper_too=False)
        blocked = writer.wait_running(5)
        return {"blocked_after_kill_s": blocked, **self._recover(directory, writer)}

    def agent_and_helper_killed_while_frozen(self) -> dict:
        directory, writer = self._kill_agent_while_frozen(helper_too=True)
        time.sleep(3)
        still_blocked = writer.silent_for > 2.5
        assert still_blocked, "the case did not leave the disk frozen"
        return {"blocked_until_agent_restart": True, **self._recover(directory, writer)}

    def everything_killed_while_frozen_with_guard(self) -> dict:
        guard = subprocess.Popen([sys.executable, "-m", "ops.k8s_snapshots.guard", str(NOTES)])
        directory, writer = self._kill_agent_while_frozen(helper_too=True)
        blocked = writer.wait_running(FREEZE_DEADLINE + 1)
        guard.kill()
        guard.wait()
        return {"blocked_after_kill_s": blocked, **self._recover(directory, writer)}

    def _recover(self, directory: Path, writer: Writer) -> dict:
        """Start a new agent on the disk, and check that it snapshots and restores."""
        started = time.monotonic()
        disk = SandboxDisk.reopen(directory, Publisher(Store(common.STORE_URL)))
        writer.wait_running(1)
        recovered = round(time.monotonic() - started, 3)
        assert disk.local_steps() == [], "the interrupted clone became a step"
        tree = self._step(disk, 1)
        self._check(disk.wait_durable(1, 60), tree)
        writer.stop()
        disk.close()
        return {"restart_to_writes_s": recovered}

    def node_restarted(self) -> dict:
        """Unmount the disk under the agent, change the live disk, and expect the last step back."""
        disk = self._disk()
        directory = disk.directory
        common.control(down=1)
        tree = self._step(disk, 1)
        write_step(disk, 2, MB)
        disk.close()
        common.control(down=0)
        disk = SandboxDisk.reopen(directory, Publisher(Store(common.STORE_URL)))
        found = differences(tree, TreeScanner(disk.mount_point / "upper").scan())
        assert not found, found[:5]
        self._check(disk.wait_durable(1, 60), tree)
        disk.close()
        return {}

    def local_disk_full(self) -> dict:
        limit = used_bytes(common.VOLUME) + 150 * MB
        disk = self._disk(volume_limit=limit)
        common.control(mb_per_s=20)
        trees, waited, used = {}, [], []
        for step in range(1, 16):
            write_step(disk, step, 20 * MB)
            if step > 2:
                for old in (disk.mount_point / "upper").glob(f"file-{step - 2}-*"):
                    old.unlink()
            waited.append(disk.snapshot(step).waited)
            used.append(used_bytes(common.VOLUME))
            trees[step] = TreeScanner(disk.mount_point / "upper").scan()
        common.control(mb_per_s=0)
        for step, tree in trees.items():
            self._check(disk.wait_durable(step, 60), tree)
        disk.close()
        assert sum(waited) > 1000, "the limit never made the sandbox wait"
        over = max(used) - limit
        assert over < 45 * MB, f"{over} bytes over the limit"
        return {
            "waited_ms": round(sum(waited)),
            "steps": len(trees),
            "most_over_limit_mb": round(over / MB, 1),
        }

    def volume_overfilled_by_others(self) -> dict:
        """Take all space on the volume, so that writes of the sandbox fail after they returned."""
        disk = self._disk()
        directory, tree = disk.directory, self._step(disk, 1)
        disk.wait_durable(1, 60)
        status, ballast = os.statvfs(common.VOLUME), common.VOLUME / "ballast"
        run("fallocate", "-l", str((status.f_bavail - 1024) * status.f_frsize), str(ballast))
        (disk.mount_point / "upper" / "too-large").write_bytes(os.urandom(200 * MB))
        errors = [self._write_lost(disk, step) for step in (2, 3)]
        disk.close(unmount_disk=False)
        # A new agent finds the disk still mounted. It must not accept it either.
        disk = SandboxDisk.reopen(directory, Publisher(Store(common.STORE_URL)))
        errors.append(self._write_lost(disk, 4))
        assert disk.local_steps() == [1], "a step without its data was kept"
        disk.close()
        ballast.unlink()
        disk = SandboxDisk.reopen(directory, Publisher(Store(common.STORE_URL)))
        found = differences(tree, TreeScanner(disk.mount_point / "upper").scan())
        assert not found, found[:5]
        self._check(disk.wait_durable(1, 60), tree)
        tree = self._step(disk, 5)
        self._check(disk.wait_durable(5, 60), tree)
        disk.close()
        return {"reported": errors[0], "back_at_step": 1}

    @staticmethod
    def _write_lost(disk: SandboxDisk, step: int) -> str:
        try:
            disk.snapshot(step)
        except WriteLost as error:
            return str(error)[-120:]
        raise AssertionError("a snapshot without all data was accepted")

    def _damage_pack(self, root: str, action: str) -> None:
        """Damage the pack that holds the most chunks of the snapshot."""
        store = Store(common.STORE_URL)
        table = load_table(store, load_root(store, root))
        packs = [ref.pack for chunks in table.chunks.values() for ref in chunks.values()]
        common.post(
            "/_damage", {"key": "bucket/" + pack_key(max(set(packs), key=packs.count)), "action": action}
        )

    def _refused(self, root: str) -> str:
        try:
            self._restore(root).close()
        except SnapshotError as error:
            return str(error)[-160:]
        raise AssertionError("the damaged snapshot was mounted")

    def _read_with_errors(self, lazy: LazyDisk, tree: dict) -> dict:
        """Read every file. Each must give its exact content or EIO, and at least one must give EIO."""
        good = failed = 0
        for name, entry in tree.items():
            path = lazy.mount_point / "upper" / name
            try:
                content = blake2b(path.read_bytes(), digest_size=20).hexdigest()
            except OSError as error:
                assert error.errno in (errno.EIO, errno.ENOTCONN), error
                failed += 1
                continue
            assert content == entry[7], f"{name}: wrong data"
            good += 1
        assert failed, "the damage caused no error"
        run("umount", "-l", str(lazy.mount_point))
        run("umount", "-l", str(lazy.mount_point.parent / "fuse"))
        lazy.process.kill()
        return {"files_ok": good, "files_eio": failed}


def main(settings: dict[str, str]) -> None:
    common.choose_variant(settings)
    common.make_volume()
    cases = Cases(common.VOLUME / "faults", common.make_template())
    names = [name for name in vars(Cases) if not name.startswith("_")]
    if wanted := settings.get("case"):
        names = [wanted]
    results: dict[str, dict] = {}
    for name in names:
        case: Callable[[], dict] = getattr(cases, name)
        common.control(latency_ms=0, mb_per_s=0, cut_puts=0, down=0)
        started = time.monotonic()
        try:
            results[name] = {"passed": True, **case()}
        except (AssertionError, SnapshotError, OSError, RuntimeError, TimeoutError) as error:
            results[name] = {"passed": False, "error": f"{type(error).__name__}: {error}"[:600]}
        results[name]["seconds"] = round(time.monotonic() - started, 1)
        common.say(name, json.dumps(results[name]))
    common.save("faults", results)
    failed = [name for name, result in results.items() if not result["passed"]]
    if failed:
        raise SystemExit(f"failed: {failed}")
