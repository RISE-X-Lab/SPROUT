# UC-2 / C3 · Capacity on one managed worker

## What Changed

A researcher can see a queued task wait for disk space even after a temporary storage fault clears. The [second review](https://github.com/RISE-X-Lab/SPROUT/pull/31#issuecomment-7925787223) found that a failed subvolume deletion left an idle base writable. The next two cleanup passes skipped it, leaving only 59 of 60 required bytes free.

The worker calls `sprout_ext.reclaim.reclaim` under pressure. If discard fails, the adapter checks the base and sidecar against the identities recorded at pin time. For the unchanged pair, it restores read-only state, verifies the base and both identities again, and propagates the deletion error. The next pass repeats the safety checks. In the fixture, it removed the idle pair and `Capacity.reserve` admitted work. A changed pair stays untouched.

M1f shares pull slots, charges growth per filesystem and holds use pins across `Cache.prepare` and pickup. After graph eviction the marker still tracks the store pair. `Reservation.admission` rechecks local evidence before `Leases.claim`. The [#32 baseline](https://github.com/RISE-X-Lab/SPROUT/pull/32) adds a scripted worker. This capacity demo stops at admission or pickup. No live worker or training run is part of this evidence.

[Accepted ADR-0019](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md) defines UC-2. [Accepted ADR-0021](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md) sets PostgreSQL as the Run Store.

![Writable failure and safe recovery](context.svg)

## Invariants

1. Acquire image then store/base locks. Keep the pull slot through command exit, including repeated cancellation.
2. Charge each filesystem for outstanding holds, projected growth and one safety floor. Unknown or insufficient capacity pauses admission.
3. Recheck before extraction, before pickup and periodically. Hold reservations and pins until use ends. The locked server predicate reads local state from memory.
4. Reclaim only previously pinned, verified idle entries on a pressured filesystem. Check identity, pins, containers, sandbox and snapshot references and owner approval under lock. Measure again after each removal. Keep the marker for any surviving component.
5. Restore only the verified pair under the image, base and exclusive pin locks. A writable replacement never inherits authority.
6. Preserve authentication, task state, placement, cancellation and budget checks. No global prune.

## Quick Demo

From the repository root on Linux with Python 3.12, install `python3 -m pip install -e '.[harbor,dev]' -r sprout_ext/requirements.txt` in a fresh virtual environment. Put PostgreSQL 16 server tools on PATH. Run as a regular user with a private temporary directory. [Reproduce](verification.md#reproduce) includes the setup commands.

Start with one verified image and store pair. Both volumes are short of space. After graph cleanup, interrupt deletion once when the base is writable. Compare a failure before the writable transition and a replacement while writable. These cases use real store methods and temporary Podman and btrfs command fixtures.

```bash
python3 -m pytest -q -s 'tests/extension/test_capacity.py::test_writable_failure[delete]'
python3 -m pytest -q -s 'tests/extension/test_capacity.py::test_writable_failure[before]'
python3 -m pytest -q -s 'tests/extension/test_capacity.py::test_writable_failure[replace]'
```

Selected output from three runs, each with exit 0. Text after `<-- new:` is annotation. `ro` means read-only, `retry` counts removals on the next pass and `protected` counts byte-identical payloads.

```text
delete after error ro=true retry 1 marker False admitted protected=5  <-- new: original restored and reclaimed
before after error ro=true retry 1 marker False admitted protected=5
replace after error ro=false retry 0 marker True store data 59 < 60 protected=5  <-- new: replacement left alone
```

![Submission, local checks, claim and future training](flow.svg)

## Integration

This example shows the call order inside an async worker. `guard` is the existing server admission predicate. `plan` is a `Growth` of four `Space(data, metadata)` estimates in bytes. Warm-up ends after preparation. Pickup holds the outer context through cleanup.

```python
from sprout_ext.cache import required_images
from sprout_ext.capacity import Capacity
from sprout_ext.leases import Leases

manager = Capacity(cache, upload_path, floor, pulls=2)
async with manager.reserve(plan) as hold:
    for image in required_images(bundle.manifest):
        await cache.prepare(image, policy=hold)
    async with hold.admission(session, task, bundle, guard, ttl=30) as admit:
        grant = Leases(service, admit).claim(token, "study", task.task_id, request_id)
    # Keep this context open while using the bases.
```

For graph-only pressure, leave the store pair in place. For store-only pressure, keep the image. A later call can address the remaining volume. When the graph image is gone, the owner receives an `absent` observation with the original pinned image ID. The store pair must match the saved file identities and pass sidecar, digest, extraction format and read-only checks. A lone sidecar must match its recorded identity. A failed check leaves the entry tracked and can keep the worker paused.

On `Paused`, leave the task queued. After a measured shortage, the owner can call `await reclaim(manager, plan, unused=owner_confirms_idle)` from `sprout_ext.reclaim` outside the transaction. The callback must positively exclude references from other stores, resume inputs, trials, uploads and retained artifacts under the same locks. If that inventory is unavailable, skip cleanup. Only a new reservation authorizes retry. A lost reading invalidates the current hold for further claims. The caller can observe `hold.paused` while retaining pins through shutdown.

![Input paths and reserved bytes](input.svg)

## Limits

The marker records the device, inode and change time of each path. A failed restore, a changed identity or an unverifiable base can leave admission paused. This recovery runs within a cooperating process during error handling. It does not repair arbitrary writable objects or handle a process killed during deletion.

This is a local Python interface for cooperating processes with a shared private lock directory on Linux. The limit is fixed for that directory. The store requires measurable btrfs metadata. The probe counts free space within allocated btrfs pools conservatively and rejects ambiguous layouts. Reservations retain the full estimate until exit. They do not impose a filesystem quota. A timed command can delay cancellation until cleanup.

Only previously verified entries in the managed store participate in this pass. Last use is recorded at pin acquisition. Deletion targets a specific base and sidecar or one untagged image with a single repository digest. External reference checks in the demo are fixtures. The M1f cases exercise no live container, registry, real btrfs pressure, remote worker, model, sample delivery or trainer. Live validation remains separate.

## Verification

[Setup](verification.md#reproduce) · [#31 F2 red and green](checks.md#writable-delete-regression) · [Regression output](checks.md#local-checks) · [#31 F1 red and green](checks.md#two-volume-regression) · [#26 cancellation control](checks.md#pull-lifetime) · [Private PostgreSQL](checks.md#database) · [Baseline CI](checks.md#baseline)

- **Budget** · [Graph headroom](verification.md#graph-headroom) · [Store data](verification.md#store-data) · [Store metadata](verification.md#store-metadata) · [Unknown readings](verification.md#unknown-readings) · [Shared filesystem](verification.md#shared-filesystem) · [Changed filesystem](verification.md#changed-filesystem)
- **Rechecks** · [Competing processes](verification.md#competing-processes) · [Periodic check](verification.md#periodic-check) · [Before extraction](verification.md#before-extraction) · [Linux probe](verification.md#linux-probe)
- **Concurrency** · [Shared slots](verification.md#shared-slots) · [Cancelled pull](verification.md#cancelled-pull) · [Denied pull](verification.md#denied-pull)
- **PostgreSQL** · [Unknown before claim](verification.md#unknown-before-claim) · [Low before claim](verification.md#low-before-claim) · [Monitor before claim](verification.md#monitor-before-claim) · [Server refusal](verification.md#server-refusal)
- **Reclamation** · [Idle eviction](verification.md#idle-eviction) · [Changed identity](verification.md#changed-identity) · [Additional tag](verification.md#additional-tag) · [Unknown references](verification.md#unknown-references) · [Unknown pressure](verification.md#unknown-pressure) · [Use pin](verification.md#use-pin)
- **Cleanup** · [Process pin](verification.md#process-pin) · [Cancelled extraction](verification.md#cancelled-extraction)
- **F1 recovery** · [Two volumes](verification.md#two-volumes) · [Store first](verification.md#store-first) · [Graph first](verification.md#graph-first) · [Failed discard](verification.md#failed-discard) · [Sidecar retry](verification.md#sidecar-retry)
- **F1 safeguards** · [Retained identity](verification.md#retained-identity) · [Retained owner](verification.md#retained-owner) · [Retained reference](verification.md#retained-reference) · [Retained pin](verification.md#retained-pin)
- **F2 recovery** · [Writable delete](verification.md#writable-delete) · [Before transition](verification.md#before-transition)
- **F2 safeguards** · [Writable replacement](verification.md#writable-replacement) · [Writable identity](verification.md#writable-identity) · [Writable sidecar](verification.md#writable-sidecar) · [Recovery pin](verification.md#recovery-pin) · [Recovery reference](verification.md#recovery-reference) · [Recovery veto](verification.md#recovery-veto)

## Progress

- [x] Bound concurrent preparations and charge projected growth per filesystem.
- [x] Verify cancellation, safe eviction, recovery and private PostgreSQL claims.
- [x] Reproduce #31 F1, recover in two passes and verify both single-volume controls.
- [x] Recover a failed writable deletion and verify both refusal and recovery.
- [x] Capture 42 independent scenarios, including interrupted cleanup and protection checks.
- [ ] Two-host acceptance remains separate.
