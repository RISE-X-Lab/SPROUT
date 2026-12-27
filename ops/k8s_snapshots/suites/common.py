"""What every suite needs: a volume, a sandbox to run commands in, statistics, and results."""

from __future__ import annotations

import gzip
import json
import shutil
import subprocess
import time
import urllib.request
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .. import sandbox as sandbox_module
from ..blockdev import attach_loop, detach_loop, mount, run, unmount
from ..branch import mount_overlay
from ..sandbox import SandboxDisk, format_disk
from ..store import Store

SERVER = "http://10.0.2.2:9000"
STORE_URL = f"{SERVER}/bucket"
VOLUME = Path("/data")
DISK_SIZE = 10 * 2**30
#: A modelled network path to S3: the wait before the first byte, and the speed of one connection.
MODELLED_S3 = {"latency_ms": 30, "mb_per_s": 80}


def control(**settings: float) -> None:
    post("/_control", settings)


def post(path: str, body: object) -> None:
    request = urllib.request.Request(SERVER + path, json.dumps(body).encode(), method="POST")
    with urllib.request.urlopen(request, timeout=30):
        pass


def save(name: str, value: object) -> None:
    """Save a result for the caller of the suite."""
    Store(SERVER).put(f"results/{name}.json", json.dumps(value, indent=1).encode())


def put_json(key: str, value: object) -> None:
    Store(SERVER).put(key, gzip.compress(json.dumps(value).encode(), 1))


def get_json(key: str) -> Any:
    return json.loads(gzip.decompress(Store(SERVER).get(key)))


def make_volume(device: str = "/dev/vda", target: Path = VOLUME, kind: str = "xfs") -> Path:
    if kind == "xfs":
        # The reverse map, on by default in new versions, makes rewrites of cloned blocks 2-3 times slower.
        run("mkfs.xfs", "-q", "-f", "-m", "reflink=1,rmapbt=0", device)
    else:
        run("mkfs.btrfs", "-q", "-f", device)
    mount(device, target, kind, "noatime")
    return target


def choose_variant(settings: dict[str, str]) -> None:
    """Apply ``journal=on|off`` and ``barrier=0|1``, to compare the options of the ext4 disk."""
    if "journal" in settings:
        sandbox_module.FORMAT_OPTIONS = () if settings["journal"] == "on" else ("-O", "^has_journal")
    if "barrier" in settings:
        sandbox_module.MOUNT_OPTIONS = f"noatime,discard,barrier={settings['barrier']}"


def make_template(volume: Path = VOLUME) -> Path:
    template = volume / "empty.img"
    format_disk(template, DISK_SIZE)
    return template


def mount_disk(image: Path, target: Path) -> None:
    """Mount a local disk file read-only."""
    device = attach_loop(image, read_only=True)
    mount(device, target, "ext4", "ro,noload,noatime")
    detach_loop(device)


def copy_image(volume: Path = VOLUME) -> tuple[Path, Path]:
    """Copy the sandbox image to the volume and mount it. Return the file and the mount point."""
    image, target = volume / "base.img", volume / "base"
    run("cp", "--sparse=always", "/dev/vdb", str(image))
    mount_disk(image, target)
    return image, target


class Failed(Exception):
    """A command in a sandbox did not exit with 0."""


class Sandbox:
    """A root directory to run commands in, in place of a Pod."""

    def __init__(self, root: Path) -> None:
        self.root = root
        for name in ("proc", "dev", "net"):
            run("mount", "--rbind", f"/{name}", str(root / name))
            run("mount", "--make-rslave", str(root / name))

    def run(self, command: str, timeout: float = 600) -> str:
        environment = {
            "HOME": "/root",
            "PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
            "LC_ALL": "C.UTF-8",
            "CI": "1",
            # Without this, "git commit" can leave a cleanup process that writes after the step.
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "gc.autoDetach",
            "GIT_CONFIG_VALUE_0": "false",
        }
        argv = ["chroot", str(self.root), "/bin/bash", "-ec", f"cd /work; {command}"]
        # A background process keeps the pipe open, so the output goes to a file.
        log = Path(f"/tmp/output-{id(self)}")
        with log.open("wb") as output:
            done = subprocess.run(
                argv, env=environment, stdin=subprocess.DEVNULL, stdout=output, stderr=output, timeout=timeout
            )
        text = log.read_text(errors="replace")
        if done.returncode:
            raise Failed(f"exit {done.returncode}: {command}: {text[-1500:]}")
        return text

    def close(self) -> None:
        for name in ("proc", "dev", "net"):
            run("umount", "-R", "-l", str(self.root / name))


def open_sandbox(disk: SandboxDisk, lowers: Sequence[Path]) -> Sandbox:
    target = disk.directory / "root"
    mount_overlay(lowers, disk.mount_point, target)
    return Sandbox(target)


def close_sandbox(sandbox: Sandbox, disk: SandboxDisk) -> None:
    sandbox.close()
    unmount(sandbox.root)
    disk.close()


def quantile(values: Sequence[float], share: float) -> float:
    """Return the smallest value that at least ``share`` of the values do not exceed."""
    ordered = sorted(values)
    return ordered[max(0, -(-len(ordered) * int(share * 1000) // 1000) - 1)]


def summary(values: Sequence[float]) -> dict[str, float]:
    return {
        "n": len(values),
        "p50": round(quantile(values, 0.5), 2),
        "p95": round(quantile(values, 0.95), 2),
        "max": round(max(values), 2),
    }


def say(*words: object) -> None:
    print(f"[{time.monotonic():7.1f}]", *words, flush=True)


def free(path: Path) -> None:
    """Delete a directory tree that a suite made."""
    shutil.rmtree(path)
