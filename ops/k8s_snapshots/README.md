# Kubernetes snapshot prototype

This prototype takes a disk snapshot of a sandbox after every agent step, uploads it in chunks, and
mounts it on another node before the data arrives. [ADR-0005](../../docs/decisions/0005-k8s-xfs-chunked-snapshots.md)
holds the decision, the consistency rules and the boundary with the single-host btrfs path. Nothing
in `src/` uses this code. It does not talk to Kubernetes, Harbor or a real S3 yet.

## Run it

You need rootless Podman, `/dev/kvm`, 60 GB of disk space and no root. Each suite starts throwaway virtual
machines in a container, and prints its results:

```bash
ops/k8s_snapshots/vm/run.sh e2e              # node A snapshots 100 steps, node B restores and branches
ops/k8s_snapshots/vm/run.sh faults           # broken store, damaged data, killed processes
ops/k8s_snapshots/vm/run.sh databases        # 50 restores of databases that were being written
ops/k8s_snapshots/vm/run.sh pause kind=database
ops/k8s_snapshots/vm/run.sh pause kind=concurrent
ops/k8s_snapshots/vm/run.sh overhead         # daily reads and writes against plain XFS and btrfs
```

The first run downloads Alpine packages and the test sources. Add `tasks=code-edit` to run one task of
`e2e`, or `case=chunk_damaged` to run one case of `faults`. Run a timing suite alone, because two
machines share one disk. The unit tests need no virtual machine:
`python3 -m pytest -q tests/ops/test_k8s_snapshots.py`.

## Volume

Format the XFS volume with `mkfs.xfs -m reflink=1,rmapbt=0`. Keep free space above `volume_limit`,
because the agent checks the limit only before a snapshot. If the volume runs out of space, the
sandbox disk stops with `WriteLost`, and `SandboxDisk.reopen` goes back to the last step.

## Modules

| Module | Work |
| --- | --- |
| `blockdev.py` | Freeze, clone, extent maps, and the comparison of two clones |
| `freezer.py`, `guard.py` | The frozen part of a snapshot, and the thaw when a process dies |
| `sandbox.py` | Steps of one disk: local, then durable. Waits when the volume is full |
| `format.py`, `publisher.py` | Packs, segments and roots. Sends only new chunks |
| `store.py`, `s3sim.py` | The S3 client, and a simulated S3 with faults |
| `reader.py`, `lazy.py`, `branch.py` | Checked reads on demand, the FUSE mount, and the overlay of a branch |
| `suites/`, `vm/` | The measurements, and the virtual machines that they run in |
