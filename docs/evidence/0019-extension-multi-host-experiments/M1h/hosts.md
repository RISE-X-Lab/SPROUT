# Stage 2 operator checklist

**Pending, not executed.** Keep `SPROUT_M1H_CONFIG` unset during stage 1. The JSON below is a layout example. Its false approval field deliberately prevents activation. Stage 2 needs an explicit choice of machines or accounts and authorization for dedicated disposable resources. Never use existing research data or a shared production graph.

## Controller and accounts

1. Prepare a controller that stays available independently of A. Use a clean checkout at the same reviewed commit on all three endpoints. Use Python 3.12 and the packages in [Reproduce](verification.md#reproduce). Keep assertions enabled. The two workers can be separate accounts on one machine or accounts on different machines. Give them distinct SSH addresses, private working directories and isolated stores.
2. On the controller only, provide a private, dedicated PostgreSQL database and role both named `sprout`, port 5432 on a private Unix socket. The controller user must own the socket directory with no group or other access. Clear PGHOSTADDR and PGSERVICE. Use the normal trusted Run Store setup. The test creates a fresh experiment and temporary enrollment keys. It leaves the database and evidence for inspection.
3. The controller opens noninteractive SSH connections to A and B. Require existing access and verified host keys. Each worker talks back to the controller's Service over that authenticated bidirectional stream. Only the controller opens PostgreSQL. There is no public database port, network filesystem or deployed HTTPS worker endpoint. The harness supplies a test transport for poll, admission and lease messages. Production transport remains separate.
4. On each worker verify the assigned account, rootless Podman, usable subordinate UID and GID ranges, user namespaces, btrfs-progs, findmnt, Git and Python on PATH. Prepare btrfs with user subvolume removal available and measurable separate data and metadata pools. The account must be able to create a subvolume, read properties, snapshot and remove its own disposable subvolumes. Provide executable private storage for the observer.
5. Verify loopback and the Sprout gateway path from the sandbox. Allow access to the designated registry or mirror and required OpenHands installation packages. Use a pre-approved script-only environment with no provider keys. Test model traffic goes only to a local Chat Completions server. Network policy must allow these operations. If prerequisites fail, stop the live run and record the reason.
6. Allocate fresh paths for **every** case on both workers. Expand `{case}` to each of `pickup`, `race`, `declared-A`, `declared-B`, `dockerfile-A`, `dockerfile-B`, `denial-A`, `denial-B`, `pressure-A`, `pressure-B`, `overlap-A` and `overlap-B`. Each case expects empty private `store`, `locks` and `root` directories and a private graph with no containers or images. Give a rerun a fresh set of directories. Keep all cooperating processes on one account and case on the same lock directory. No cleanup of unrelated paths is part of the protocol.

## Configuration

Set `socket` on the controller. Supply a pinned Linux amd64 Python 3.11 slim repository digest as `image` and a different compatible image and digest as `auxiliary`. Both must resolve to distinct image IDs. Use images with a single repository digest and no extra tags for eviction. The owner must verify that no other store, resume input, trial, pending upload, snapshot or external user references the disposable idle image. Only then set `owner_approved_disposable` to true.

For each worker, `target` is the SSH account and address. `repo` and `python` are absolute paths. `podman` is the effective worker wrapper, including any approved mirror configuration. `denied` must be a second wrapper for the same graph and registry whose real pull receives an access denial. No synthetic error qualifies. Switching back to the authorized wrapper restores pull access without editing credentials. `graph` must match Podman's canonical graph root. `store` is the btrfs directory. `root` contains staged inputs, trial files and observations. The observer records only timestamps, action types and image references for pulls.

```json
{
  "socket": "/private/store/socket",
  "owner_approved_disposable": false,
  "image": "docker.io/library/python@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "auxiliary": "docker.io/library/python@sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  "A": {
    "target": "alice@node-a", "repo": "/private/repo", "python": "/private/venv/bin/python",
    "podman": "/private/a/{case}/podman", "denied": "/private/a/{case}/denied",
    "graph": "/private/a/{case}/graph", "store": "/private/a/{case}/store",
    "locks": "/private/a/{case}/locks", "root": "/private/a/{case}/root"
  },
  "B": {
    "target": "bob@node-b", "repo": "/private/repo", "python": "/private/venv/bin/python",
    "podman": "/private/b/{case}/podman", "denied": "/private/b/{case}/denied",
    "graph": "/private/b/{case}/graph", "store": "/private/b/{case}/store",
    "locks": "/private/b/{case}/locks", "root": "/private/b/{case}/root"
  }
}
```

## Future run

Only on an approved controller after the above checks, set the variable for a single invocation. Use an isolated copy of the configuration with real pins and owner approval. Keep raw host reports private. The case names map to [individual commands](verification.md#inputs) with the disable prefix removed.

```bash
SPROUT_M1H_CONFIG=/private/m1h.json python3 -m pytest -q -s -rA tests/extension -k m1h_live
```

Require all 12 live cases to pass with no skips or errors. Compare the actual account, hostname, per-experiment machine hash, filesystem UUID, subvolume ID, inode, graph, wrapper hash and revision throughout. Redact raw identifiers and infrastructure paths before publication. Capture both claim responses, lease times, stage digests, terminal reward and script request counts. The script writes `ready` and ends the conversation. The verifier requires the experiment-specific file produced by COPY and RUN before awarding the reward. C1's publisher runs on the controller and removes its only source copy. B receives bundle bytes, never a path on A.

For C2 retain candidate order, before and after inventory, denial details, remedy and the restored digest and platform. The stale report uses a deliberately aged timestamp. The mirror, if selected, must expose the pinned canonical digest. For C3 retain the monotonic pull and export timeline, peak, release, free-space reports, veto and allowed removals, and both protected inventories.

The live plan charges 1, 2, 2 and 1 GiB of data for pull, extraction, sandbox and uploads with 16 MiB of metadata each. The floor is 1 GiB of data and 64 MiB of metadata per volume. Allow for three simultaneous reservations in overlap cases. The host pull limit is one. The pressure case uses an unavailable upload path and an oversized projected charge against measured space. It never fills a disk. In the live phase only, the eviction check calls M1f on newly prepared idle objects with an owner veto first. It protects a running sandbox, a real retained snapshot and sentinel files for input, trial and upload paths. The harness destroys its own temporary sandbox and retains the disposable stores for evidence. It does not establish a low-disk incident on a production machine.
