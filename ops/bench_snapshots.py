#!/usr/bin/env python3
"""Time one Podman btrfs snapshot across idle, small-write and bulk-write steps.

The script measures the cost of a snapshot. It starts one sandbox from the image
and times ``snapshot()``, the call that the checkpointer makes once per model turn, from the
client. It times the call after three kinds of step: nothing written since the last
snapshot, a 4 KiB file written, and 100 MiB of new, incompressible data written. Podman
snapshots are disk-only. Before it exits, the script deletes the snapshots that it took and
then the sandbox.

    python ops/bench_snapshots.py --store ~/sprout-btrfs \\
        --runtime-bin runtime/sprout-runtime --image <image>

The figures are for an idle host. Under the load of a batch, the same call waits for the
disk writes of the other sandboxes.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
from pathlib import Path

from sprout_sandbox import PodmanPool

WORKDIR = "/var/tmp/sprout-bench"
STEPS = (
    ("nothing written", None),
    ("4 KiB written", "head -c 4096 /dev/urandom > %s/edit-{i}" % WORKDIR),
    ("100 MiB written", "head -c 104857600 /dev/urandom > %s/blob-{i}" % WORKDIR),
)
RESOURCES = {"cpu": 2, "memory_mb": 8192}


async def shell(sandbox, command: str) -> None:
    result = await sandbox.call("shell", command=command, timeout=120)
    if result.is_error or result.exit_code not in (None, 0):
        raise RuntimeError(f"{command!r} failed in the sandbox: {result.output[:500]}")


async def ready(sandbox, seconds: float = 120) -> None:
    """Wait until the runtime in ``sandbox`` answers, for at most ``seconds``.

    A new sandbox can still be booting. After the deadline, the last error propagates.
    """
    deadline = time.monotonic() + seconds
    while True:
        try:
            return await shell(sandbox, "mkdir -p %s" % WORKDIR)
        except Exception:  # noqa: BLE001 - not up yet
            if time.monotonic() > deadline:
                raise
            await asyncio.sleep(1)


async def bench(pool, sandbox, repeat: int, taken: list[str]) -> list[dict]:
    """The timed samples, without the warm-up.

    Each snapshot id goes into ``taken`` when the snapshot exists. After a failure,
    ``taken`` still lists each snapshot that the caller must delete.
    """
    samples = []

    async def timed(step: str) -> None:
        started = time.perf_counter()
        snapshot = await pool.snapshot(sandbox, disk_only=True)
        samples.append({"step": step, "disk_only": True, "seconds": time.perf_counter() - started})
        taken.append(snapshot.id)

    await timed("warm-up")
    for step, command in STEPS:
        for i in range(repeat):
            if command:
                await shell(sandbox, command.format(i=i))
            await timed(step)
    return [s for s in samples if s["step"] != "warm-up"]


async def run(args) -> list[dict]:
    pool = PodmanPool(args.store, args.runtime_bin)
    sandbox = await pool.spawn_from_image(args.image, resources=RESOURCES)
    taken: list[str] = []
    try:
        await ready(sandbox)
        samples = await bench(pool, sandbox, args.repeat, taken)
    finally:
        for snapshot_id in taken:
            await pool.delete_snapshot(snapshot_id)
        await pool.destroy(sandbox)
        await pool.close()
    return samples


def table(samples: list[dict], backend: str) -> str:
    rows = [f"| {backend} | step | n | median | min | max |", "|---|---|---|---|---|---|"]
    for step in dict.fromkeys(s["step"] for s in samples):
        x = [s["seconds"] * 1000 for s in samples if s["step"] == step]
        rows.append(
            f"| | {step} | {len(x)} | {statistics.median(x):.0f} ms | {min(x):.0f} ms | {max(x):.0f} ms |"
        )
    return "\n".join(rows)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--backend", choices=("podman",), default="podman")
    parser.add_argument("--image", required=True, help="an OCI image reference, e.g. a task's docker_image")
    parser.add_argument("--runtime-bin", required=True)
    parser.add_argument("--store", help="podman: the btrfs store")
    parser.add_argument("--repeat", type=int, default=10, help="snapshots per kind of step")
    parser.add_argument("--output", type=Path, help="also write every sample here, as JSON")
    args = parser.parse_args(argv)
    if not args.store:
        parser.error("--backend podman needs --store")
    samples = asyncio.run(run(args))
    if args.output:
        args.output.write_text(
            json.dumps({"backend": args.backend, "image": args.image, "samples": samples}, indent=1)
        )
    print(table(samples, args.backend))
    return 0


if __name__ == "__main__":
    sys.exit(main())
