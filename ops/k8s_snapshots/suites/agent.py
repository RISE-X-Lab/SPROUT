"""An agent process that a suite can kill: write a file and take a snapshot for each step."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from ..publisher import Publisher
from ..sandbox import SandboxDisk
from ..store import Store
from . import common

#: A step writes its bytes as this many files, so that damage can hit some and spare others.
FILES = 10
SLOW_HELPER = (sys.executable, "-m", "ops.k8s_snapshots.suites.slow_helper")


def write_step(disk: SandboxDisk, step: int, size: int) -> None:
    (disk.mount_point / "upper").mkdir(exist_ok=True)
    for part in range(FILES):
        (disk.mount_point / "upper" / f"file-{step}-{part}").write_bytes(os.urandom(size // FILES))


def main() -> None:
    directory, first, last, size, slow = Path(sys.argv[1]), *map(int, sys.argv[2:6])
    helper = {"helper": SLOW_HELPER, "freeze_deadline": 3} if slow else {}
    disk = SandboxDisk.reopen(directory, Publisher(Store(common.STORE_URL)), **helper)
    for step in range(first, last + 1):
        write_step(disk, step, size)
        disk.snapshot(step)
        print(f"step {step}", flush=True)
    disk.wait_durable(last)
    print("durable", flush=True)


if __name__ == "__main__":
    main()
