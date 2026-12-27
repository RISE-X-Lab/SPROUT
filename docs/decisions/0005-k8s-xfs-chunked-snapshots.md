# ADR-0005: Kubernetes Snapshots Use XFS Clones and Chunked Object Storage

Status: Accepted for prototyping · Date: 2026-12-27

## Decision

The Kubernetes version of SPROUT runs one sandbox per Pod, with a node agent (DaemonSet) on EKS and GKE. It takes a disk snapshot after every agent step.

- **Layers.** A sandbox root is an overlay of a read-only image and one writable disk. The writable disk is a file on an XFS volume. It holds ext4 and is loop-mounted.
- **Step.** The agent runs `sync -f`, freezes ext4, clones the disk file (`FICLONE`), and thaws. A helper process does the frozen part. The agent, the helper and a separate guard cover each other, so that a dead process does not leave the disk frozen.
- **Upload.** In the background, the agent compares the extent maps of two neighbouring clones, and drops the chunks that the store already has. It sends the rest as packs and then a root. The root names every chunk of the disk, so a restore does not replay earlier steps.
- **Restore.** Another node needs only the root digest. It mounts each layer read-only through FUSE and fetches a chunk at its first read. A branch adds a new, empty writable disk on top.
- **Chunk size.** Writable disks use 16 KiB, and images use 64 KiB.
- **No ext4 barriers.** The live disk mounts with `barrier=0`. After a node restart the agent discards the live disk and starts from the last local step.
- **Volume format.** The XFS volume needs `reflink=1,rmapbt=0`. New versions of `mkfs.xfs` turn the reverse map on, and then a rewrite of cloned blocks takes 2 to 3 times as long.

## Consistency

- A snapshot holds every write that finished before the freeze, also from programs that do not call `fsync`. To a program it looks like a process kill, not a power loss. A file that a program was still writing can be incomplete.
- Processes, memory and connections are not part of a snapshot (as in ADR-0002).
- A step is **local** when its clone is flushed to the volume. It is **durable** when its root is in the store. Only a durable step can branch on another node. If a node is lost, its local steps that are not durable are lost.
- When a write of the sandbox fails after the program finished it, the snapshot fails and the live disk stops. The sandbox goes back to its last step.
- When the volume reaches its limit, the next snapshot waits for uploads. The agent never drops a step.
- Each chunk, segment and root is checked against its digest. Missing or damaged data gives a failed mount or `EIO`, and never other data.

## Boundary

- The single-host path keeps btrfs, and its behaviour does not change. Core and Extension do not import the prototype, which lives in `ops/k8s_snapshots/`.
- A move into `src/`, a Pod integration, and any change to Harbor or PostgreSQL code need their own decision.

## Consequences

- A snapshot stops writes for tens of milliseconds. btrfs does not stop them. We accept this pause because the clones upload in chunks and mount on demand.
- The first rewrite of a block after a snapshot makes a copy. This is slow for large files that are rewritten in place, and it is a cost of XFS clones and not of the loop device.
- The first write to a large file in a branch on another node copies the whole file, because overlayfs copies files and not blocks. Each branch across nodes also adds one layer.
- The store has no garbage collection yet. A pack may be deleted only when no root refers to it.
- Not verified: EKS and GKE nodes, network disks, a power loss, and a real S3.
- Reproduce with `ops/k8s_snapshots/vm/run.sh`. `tests/ops/test_k8s_snapshots.py` covers the format and the failure paths that need no root.
