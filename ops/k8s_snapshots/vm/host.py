"""Runs in the container: start the simulated store and one virtual machine per node."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tarfile
import threading
import time
from pathlib import Path

from ..s3sim import SimulatedS3

WORK = Path("/w")
IMAGES = WORK / "images"
#: The nodes of each suite, in order. A node starts after the previous one is powered off.
NODES = {"e2e": ["a", "b"], "overhead": ["a"], "pause": ["a"], "databases": ["a"], "faults": ["a"]}
STORE_PORT = 9000
CPUS, MEMORY = "8", "6G"


def without_caches(item: tarfile.TarInfo) -> tarfile.TarInfo | None:
    return None if "__pycache__" in item.name else item


def boot(suite: str, node: str, settings: list[str], run: Path) -> bool:
    """Run one machine until it powers off. Return whether its suite exited with 0."""
    data, code = run / f"data-{node}.raw", run / "code.tar"
    with data.open("wb") as file:
        file.truncate(60 * 2**30)
    with tarfile.open(code, "w") as archive:
        archive.add("/code/ops", "ops", filter=without_caches)
    words = [f"sprout.{word}" for word in (f"suite={suite}", f"node={node}", *settings)]
    argv = ["qemu-system-x86_64", "-enable-kvm", "-cpu", "host", "-smp", CPUS, "-m", MEMORY]
    argv += ["-nographic", "-no-reboot", "-kernel", str(IMAGES / "kernel"), "-initrd", str(IMAGES / "initrd")]
    argv += ["-append", " ".join(["console=ttyS0 quiet panic=1", *words])]
    drives = [(data, "off", "none"), (IMAGES / "base.img", "on", "writeback"), (code, "on", "writeback")]
    drives.append((IMAGES / "assets.img", "on", "writeback"))
    for path, read_only, cache in drives:
        argv += [
            "-drive",
            f"file={path},format=raw,if=virtio,readonly={read_only},cache={cache},discard=unmap",
        ]
    argv += ["-netdev", "user,id=n", "-device", "virtio-net-pci,netdev=n"]
    ended = ""
    with (run / f"console-{node}.log").open("w") as log:
        machine = subprocess.Popen(
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True, errors="replace"
        )
        assert machine.stdout is not None
        for line in machine.stdout:
            log.write(line)
            log.flush()
            print(f"[{node}] {line.rstrip()}", flush=True)
            ended = line.strip() if line.startswith("SUITE-EXIT") else ended
        machine.wait()
    data.unlink()
    return ended == "SUITE-EXIT 0"


def main() -> int:
    suite, *settings = sys.argv[1:]
    run = WORK / "runs" / f"{suite}-{time.strftime('%Y%m%d-%H%M%S')}"
    store = run / "store"
    store.mkdir(parents=True)
    server = SimulatedS3(("127.0.0.1", STORE_PORT), store)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    passed = all(boot(suite, node, settings, run) for node in NODES[suite])
    results = WORK / "results" / run.name
    if (store / "results").is_dir():
        shutil.copytree(store / "results", results)
    (run / "stats.json").write_text(json.dumps(server.stats))
    shutil.rmtree(store)
    print(f"{suite}: {'passed' if passed else 'FAILED'}; results in results/{run.name}", flush=True)
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
