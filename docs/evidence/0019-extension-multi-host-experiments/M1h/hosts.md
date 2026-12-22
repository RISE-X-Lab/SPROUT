# Preparing one disposable worker

Follow [Reproduce](verification.md#reproduce) first. These instructions describe the test fixture on one machine. Do not point it at existing data. Keep the private configuration and raw host output outside the repository.

## Isolation

- Use an unprivileged Linux environment, rootless Podman 6, subordinate UID and GID ranges, btrfs tools, findmnt and Git. The btrfs mount must support user subvolume removal, snapshots, read-only properties and measurable data and metadata pools.
- Start a fresh PostgreSQL 16 cluster with a private Unix socket and no TCP listener. Follow the schema, database ownership and startup settings in the [cluster fixture](../../../../tests/extension/conftest.py). Use a private, owner-only socket directory. Leave connection overrides unset. Keep the cluster alive through the test. Only the trusted service and the test publisher and reader adapters open the database.
- Use six independent sets of empty worker directories for `pickup`, `declared`, `dockerfile`, `denial`, `overlap` and `pressure`. Each run replaces `{case}` in its configuration. Give each rerun fresh storage. The fixture checks ownership, canonical paths, directory mode, overlap, empty inventory, effective graph root and rootless operation.
- Provide a dedicated Podman wrapper for each set. Isolate the graph root, run root, static database, temporary and network directories and volumes. Reuse installed helper binaries. Changing only the graph path can conflict with the static database of an existing wrapper. Do not change that wrapper. Keep the working directory executable for the observer.
- Use a private scratch directory for temporary files. Allow loopback, container access to the local gateway and package downloads for OpenHands. Do not supply provider keys or use a paid route. The endpoint returns one terminal action and one final reply.
- Prepare two distinct single-platform Linux amd64 OCI image layouts. We used slim Python 3.11 and 3.12. The first supplies the trial. The second supplies concurrent pull pressure and the protected sandbox. Use an isolated seed graph and authorized artifacts. The seed graph is independent of all test graphs. A registry mirror, if used for staging, must preserve the selected digest and platform. No external mirror was assessed here.

## Configuration

The following layout is illustrative. Use private absolute paths. Set the approval flag only for newly created disposable resources after verifying exclusive ownership and no external references.

```json
{
  "socket": "/private/database/socket",
  "worker": {
    "podman": "/private/{case}/podman",
    "graph": "/private/{case}/graph",
    "locks": "/private/{case}/locks",
    "root": "/private/{case}/work",
    "store": "/disposable/{case}/store"
  },
  "oci": "/private/primary",
  "auxiliary": "/private/secondary",
  "owner_approved_disposable": false
}
```

The registry reads the manifest digests from the two OCI indexes. It serves only local, digest-addressed reads and can refuse them with HTTP 403. The observer allows pulls only for these two exact references over the fixture's loopback HTTP transport. Access recovery restores reads on that same registry. It does not modify any external credentials. The observer records the start and end of pulls and the export commands. Store IDs in reports are truncated hashes of filesystem identity and directory inode. A new store gets its own observation.

## Resource plan

The trial plan estimates 256 MiB each for pulling and extracting, 1024 MiB for the sandbox and 128 MiB for uploads. Each component reserves 16 MiB of metadata. Warm-up estimates only pulling and extracting. Keep 512 MiB data and 64 MiB metadata free per volume. The overlap case starts one worker and two preparation processes on its cache. They share one pull slot. Budget for all three reservations and actual growth while they are held.

The pressure test uses an unavailable upload path and an intentionally oversized projected charge. It never fills a disk. It tests a veto before permitting removal of the verified idle entry. Do not share the graph with other stores. The protected objects include a live sandbox and its retained snapshot, their sidecars, plus input, trial and pending upload files.

## Run and dispose

Set `SPROUT_M1H_CONFIG` to the private file only for live commands. From the reviewed repository root, with the environment active, run the following set or select one case in the [manual](verification.md#live-pickup). Do not reuse the same directories for both.

```bash
python3 -m pytest -q -s -rs --disable-warnings tests/extension -k m1h_live
```

Require six passes, zero failures, zero errors and zero skips. The warnings flag shortens the printed detail. Check the business assertions and exit code. During cleanup, stop only the private cluster. Check each wrapper's graph identity and empty container list before discarding that case's subvolumes, graph contents and scratch directory. Never prune a shared graph. Keep only sanitized transcripts for publication.
