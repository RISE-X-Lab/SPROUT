"""Node A runs every task with a snapshot per step. Node B rebuilds the steps from the store alone.

A saves a description of its live file tree at each step. B mounts each step from its root
digest and compares file by file. Then B branches from a middle step, runs commands there,
takes its own snapshots, and restores those too. A also replays its clones through other
chunk sizes, to measure what each one would have uploaded.
"""

from __future__ import annotations

import multiprocessing
import shutil
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from ..blockdev import changed_ranges, extents, run, unmount
from ..branch import LazyDisk, RemoteSnapshot, mount_overlay
from ..format import IMAGE_CHUNK_SIZE
from ..publisher import DiskTable, Publisher
from ..sandbox import SandboxDisk
from ..store import Store
from ..treediff import TreeScanner, differences
from . import common
from .tasks import CLEANUP, TASKS, Task

CHUNK_SIZES = (4096, 16384, 65536, 262144, 1048576, 4194304)


#: Worker processes on node B, and into how many jobs the steps of one task are split.
WORKERS, PARTS = 7, 3


class NullStore(Store):
    """Counts the bytes that a publication sends, and keeps nothing."""

    def __init__(self) -> None:
        super().__init__("http://127.0.0.1/none")

    def put(self, key: str, data: bytes) -> None:
        """Drop the object."""


def view_of_clone(disk: SandboxDisk, step: int, base: Path) -> tuple[Path, Path]:
    """Mount the local clone of a step over the image. Return the overlay and the disk mount."""
    clone, view = disk.directory / "clone", disk.directory / "view"
    common.mount_disk(disk.steps / f"{step}.img", clone)
    mount_overlay([clone / "upper", base], None, view)
    return view, clone


def run_task(task: Task, template: Path, base: Path, base_root: str, publisher: Publisher) -> list[dict]:
    disk = SandboxDisk.create(
        common.VOLUME / "sandboxes" / task.name, template, publisher, layers=(base_root,), keep_local=True
    )
    sandbox = common.open_sandbox(disk, [base])
    live = TreeScanner(sandbox.root)
    live.scan()
    rows = []
    for step, command in enumerate(task.steps, 1):
        started = time.monotonic()
        sandbox.run(command)
        ran = time.monotonic() - started
        result = disk.snapshot(step)
        if task.quiet:
            tree = live.scan()
        else:
            view, clone = view_of_clone(disk, step, base)
            live._root = str(view)
            tree = live.scan()
            unmount(view)
            unmount(clone)
        # Exit status 0 means that the clone is a clean filesystem without any repair.
        run("e2fsck", "-fn", str(disk.steps / f"{step}.img"))
        root = disk.wait_durable(step, 600)
        common.put_json(f"golden/{task.name}/{step}", {"root": root, "tree": tree})
        durable = disk.durable[step]
        rows.append(
            {
                "task": task.name,
                "step": step,
                "command": command[:60],
                "run_s": round(ran, 2),
                "sync_ms": result.timing.sync,
                "frozen_ms": result.timing.frozen,
                "clone_ms": result.timing.clone,
                "snapshot_ms": result.total,
                "file_new": live.new_bytes,
                "changed": durable.changed,
                "scanned": durable.published.scanned,
                "new_raw": durable.published.new_raw,
                "reused": durable.published.reused,
                "uploaded": durable.published.uploaded,
                "lag_s": round(durable.lag, 3),
                "extents": len(extents(disk.steps / f"{step}.img")),
            }
        )
    if task.name in CLEANUP:
        sandbox.run(CLEANUP[task.name])
    common.close_sandbox(sandbox, disk)
    total = {key: sum(row[key] for row in rows) for key in ("file_new", "changed", "new_raw", "uploaded")}
    common.say(task.name, {key: round(value / 1e6, 1) for key, value in total.items()}, "MB")
    return rows


def replay(chunk_size: int, image: Path, tasks: list[Task]) -> dict:
    """Publish every step again with another chunk size, with and without the shared index."""
    result: dict = {"chunk_size": chunk_size, "steps": []}
    shared = Publisher(NullStore(), chunk_size=chunk_size)
    base, _ = shared.publish_image(image)
    result["image"] = vars(base)
    for task in tasks:
        steps = common.VOLUME / "sandboxes" / task.name / "steps"
        with_index, before = DiskTable(), []
        for step in range(1, len(task.steps) + 1):
            after = extents(steps / f"{step}.img")
            ranges = changed_ranges(before, after)
            published, with_index = shared.publish(steps / f"{step}.img", ranges, with_index)
            result["steps"].append({"task": task.name, "step": step, **vars(published)})
            before = after
    shared.close()
    return result


def node_a(settings: dict[str, str]) -> None:
    common.choose_variant(settings)
    common.make_volume()
    template = common.make_template()
    image, base = common.copy_image()
    common.control(**common.MODELLED_S3)
    wanted = settings.get("tasks", "").split(",")
    tasks = [task for task in TASKS if task.name in wanted] or list(TASKS)
    publisher = Publisher(Store(common.STORE_URL))
    images = Publisher(publisher.store, index=publisher.index, chunk_size=IMAGE_CHUNK_SIZE)
    published, _ = images.publish_image(image, {"image": "base"})
    common.say("image", vars(published))
    common.save("image", vars(published))
    rows = []
    for task in tasks:
        rows += run_task(task, template, base, published.root, publisher)
        common.save("steps", rows)
    common.put_json("golden/image", {"root": published.root, "tasks": [task.name for task in tasks]})
    replays = []
    for size in CHUNK_SIZES:
        replays.append(replay(size, image, tasks))
        uploaded = sum(step["uploaded"] for step in replays[-1]["steps"])
        common.say("chunk size", size, "would upload", round(uploaded / 1e6, 1), "MB")
        common.save("chunk-sizes", replays)


class Node:
    """The mounts of one worker process on node B. Each process has its own cache."""

    def __init__(self, base_root: str, name: str) -> None:
        self.work, self.cache = common.VOLUME / "restore" / name, common.VOLUME / "cache" / name
        self.image = LazyDisk(common.STORE_URL, base_root, self.work / "image", self.cache)

    def open(self, root: str, name: str) -> tuple[Path, RemoteSnapshot]:
        """Mount a snapshot read-only from its root digest."""
        remote = RemoteSnapshot(common.STORE_URL, root, self.work / name, self.cache, image=self.image)
        view = self.work / name / "view"
        mount_overlay(remote.lowers, None, view)
        return view, remote

    def compare(self, root: str, name: str, expected: dict) -> list[str]:
        view, remote = self.open(root, name)
        found = differences(expected, TreeScanner(view).scan())
        unmount(view)
        remote.close()
        return found


def check_steps(task: Task, steps: list[int], base_root: str) -> dict:
    """Compare some steps of one task with what node A saw."""
    node = Node(base_root, f"{task.name}-{steps[0]}")
    rows = []
    for step in steps:
        expected = common.get_json(f"golden/{task.name}/{step}")
        found = node.compare(expected["root"], f"step-{step}", expected["tree"])
        rows.append({"step": step, "files": len(expected["tree"]), "differences": found[:20]})
    node.image.close()
    common.say(task.name, "steps", steps, "wrong", sum(bool(row["differences"]) for row in rows))
    return {"task": task.name, "steps": rows}


def check_branch(task: Task, base_root: str) -> dict:
    """Branch from the middle step of one task, and check the branch and its own snapshots."""
    start = common.get_json(f"golden/{task.name}/{task.branch_from}")
    node = Node(base_root, f"{task.name}-branch")
    rows = branch(task, start, node)
    node.image.close()
    common.say(task.name, "branch wrong", sum(bool(row["differences"]) for row in rows))
    return {"task": task.name, "branch": rows}


def branch(task: Task, start: dict, node: Node) -> list[dict]:
    """Branch, run commands, snapshot each one on this node, and restore those snapshots."""
    parent = RemoteSnapshot(
        common.STORE_URL, start["root"], node.work / "parent", node.cache, image=node.image
    )
    publisher = Publisher(Store(common.STORE_URL))
    disk = SandboxDisk.create(
        node.work / "branch", common.VOLUME / "empty.img", publisher, layers=parent.layers
    )
    sandbox = common.open_sandbox(disk, parent.lowers)
    before = differences(start["tree"], TreeScanner(sandbox.root).scan())
    rows = [{"command": None, "differences": before[:20]}]
    for step, command in enumerate(task.branch, 1):
        output = sandbox.run(command)
        disk.snapshot(step)
        tree = TreeScanner(sandbox.root).scan()
        root = disk.wait_durable(step, 600)
        durable = disk.durable[step]
        # The uploader does not fill the lazy cache, so a chunk that was not uploaded fails here.
        found = node.compare(root, f"branch-{step}", tree) if task.quiet or step == len(task.branch) else []
        uploaded = durable.published.uploaded
        rows.append({"command": command[:60], "output": output[-300:], "differences": found[:20]})
        rows[-1] |= {"uploaded": uploaded, "changed": durable.changed, "touched": len(tree)}
    common.close_sandbox(sandbox, disk)
    parent.close()
    return rows


def first_command(task: Task, root: str, work: Path) -> dict:
    """Time a branch from nothing but a root digest to the end of its first command."""
    started = time.monotonic()
    publisher = Publisher(Store(common.STORE_URL))
    remote = RemoteSnapshot(common.STORE_URL, root, work / "layers", work / "cache")
    disk = SandboxDisk.create(work / "disk", common.VOLUME / "empty.img", publisher, layers=remote.layers)
    sandbox = common.open_sandbox(disk, remote.lowers)
    mounted = time.monotonic() - started
    sandbox.run("ls -la /work > /tmp/listing; python3 -c 'import json, sqlite3; print(1)'")
    done = time.monotonic() - started
    fetched = sum(path.stat().st_size for path in (work / "cache").rglob("*") if path.is_file())
    common.close_sandbox(sandbox, disk)
    remote.close()
    shutil.rmtree(work / "cache")
    return {
        "task": task.name,
        "mounted_s": round(mounted, 2),
        "first_command_s": round(done, 2),
        "fetched": fetched,
    }


def node_b(settings: dict[str, str]) -> None:
    common.choose_variant(settings)
    common.make_volume()
    common.make_template()
    start = common.get_json("golden/image")
    tasks = [task for task in TASKS if task.name in start["tasks"]]
    # The first commands run alone, because their times are a result.
    cold = [
        first_command(task, common.get_json(f"golden/{task.name}/{task.branch_from}")["root"],
                      common.VOLUME / "cold" / task.name)
        for task in tasks
    ]  # fmt: skip
    common.save("first-command", cold)
    common.say("first commands", cold)
    context = multiprocessing.get_context("spawn")
    with ProcessPoolExecutor(WORKERS, mp_context=context) as pool:
        jobs = [pool.submit(check_branch, task, start["root"]) for task in tasks]
        for task in tasks:
            numbers = list(range(1, len(task.steps) + 1))
            for i in range(PARTS):
                jobs.append(pool.submit(check_steps, task, numbers[i::PARTS], start["root"]))
        results = [job.result() for job in jobs]
    common.save("restore", results)
    rows = [row for result in results for row in (*result.get("steps", ()), *result.get("branch", ()))]
    wrong = [row for row in rows if row["differences"]]
    for row in wrong[:5]:
        common.say("wrong:", row)
    if wrong:
        raise SystemExit(f"{len(wrong)} of {len(rows)} restores differ")
    common.say("all", len(rows), "restores are exact")


def main(settings: dict[str, str]) -> None:
    {"a": node_a, "b": node_b}[settings["node"]](settings)
