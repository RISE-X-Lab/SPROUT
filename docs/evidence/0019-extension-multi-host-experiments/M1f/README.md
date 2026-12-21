# UC-2 / C3 · Capacity on one managed worker

## What Changed

A researcher can queue tasks that need different images on one worker. [M1e](https://github.com/RISE-X-Lab/SPROUT/pull/26) coordinated repeats of the same image. Different pulls could still compete for the last free space.

The local Extension adapter now reserves growth for a warm-up or pickup. Six processes using two slots pulled four distinct images and exported five bases across three stores. When the monitor lost the store reading, the submitted task stayed queued with zero leases. Worker A obtained generation one after a fresh measurement.

Use `Capacity.reserve` around `Cache.prepare` and the entire use of its pins. `Reservation.admission` checks local evidence before `Leases.claim`. A caller can request a single `reclaim` pass under pressure. The caller must supply projections, a shared private lock directory, a consistent host limit, the existing server guard and current evidence of external references.

[Accepted ADR-0019](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md) defines UC-2. [Accepted ADR-0021](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md) sets PostgreSQL as the Run Store.

![Preparation requests and measured concurrency](context.svg)

## Invariants

1. Acquire image then store/base locks. Keep the pull slot through command exit, including repeated cancellation.
2. Charge each filesystem for outstanding holds, projected growth and one safety floor. Unknown or insufficient capacity pauses admission.
3. Recheck before extraction, before pickup and periodically. Hold reservations and pins until use ends. The locked server predicate reads local state from memory.
4. Reclaim only previously pinned, verified idle entries on a pressured filesystem. Check identity, pins, containers, sandbox and snapshot references and owner approval under lock. Measure again after each removal.
5. Preserve authentication, task state, placement, cancellation and budget checks. No global prune.

## Quick Demo

From the repository root on Linux with Python 3.12, install `python3 -m pip install -e '.[harbor,dev]' -r sprout_ext/requirements.txt` in a fresh virtual environment. Put PostgreSQL 16 server tools on PATH. Run as a regular user with a private temporary directory. [Reproduce](verification.md#reproduce) includes the setup commands.

The first fixture gives six processes one graph, three stores and two slots. The second submits the shell task to a real private PostgreSQL cluster and loses its store reading. The third selects an idle base among six candidates. Podman, btrfs, capacity readings and external references use temporary fixtures.

```bash
python3 -m pytest -q -s tests/extension/test_capacity.py::test_shared_slots
python3 -m pytest -q -s 'tests/extension/test_capacity.py::test_postgres_capacity[monitor]'
python3 -m pytest -q -s tests/extension/test_capacity.py::test_lru
```

Selected output from three independent runs, each with exit 0. Text after `<-- new:` is annotation. The task ID shows eight hex digits. LRU means least recently used. Times and IDs vary.

```text
peak=2 pulls=4 exports=5 holds=0  <-- new: peak active pull wrappers, no outstanding reservations
study/root 6b8f0acb monitor queued leases=0 retry=leased generation=1 leases=1  <-- new: refusal then pickup
bases=abcdef touch=e pinned=a referenced=b container=c input=d LRU=f
free=69 after-base=79 after-image=10000 bases=abcde admitted  <-- new: retry after fresh readings
unchanged live retained input trial upload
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
    # A future executor must keep this context open while using the bases.
```

On `Paused`, leave the task queued. After a measured shortage, the owner can call `await reclaim(manager, plan, unused=owner_confirms_idle)` from `sprout_ext.reclaim` outside the transaction. The callback must positively exclude references from other stores, resume inputs, trials, uploads and retained artifacts under the same locks. If that inventory is unavailable, skip cleanup. Only a new reservation authorizes retry. A lost reading invalidates the current hold for further claims. The caller can observe `hold.paused` while retaining pins through shutdown.

![Input paths and reserved bytes](input.svg)

## Limits

This is a local Python interface for cooperating processes with a shared private lock directory on Linux. The limit is fixed for that directory. The store requires measurable btrfs metadata. The probe counts free space within allocated btrfs pools conservatively and rejects ambiguous layouts. Reservations retain the full estimate until exit. They do not impose a filesystem quota. A timed command can delay cancellation until cleanup.

Only previously verified entries in the managed store participate in this pass. Last use is recorded at pin acquisition. Deletion targets a specific base and sidecar or one untagged image with a single repository digest. External reference checks in the demo are fixtures. No live container, registry, real btrfs pressure, remote worker, execution script, model, sample delivery or trainer was exercised. Live validation remains separate.

## Verification

[Setup](verification.md#reproduce) · [Regression output](checks.md#local-checks) · [F1 control](checks.md#pull-lifetime) · [Private PostgreSQL](checks.md#database) · [Baseline CI](checks.md#baseline)

- **Budget** · [Graph headroom](verification.md#graph-headroom) · [Store data](verification.md#store-data) · [Store metadata](verification.md#store-metadata) · [Unknown readings](verification.md#unknown-readings) · [Shared filesystem](verification.md#shared-filesystem) · [Changed filesystem](verification.md#changed-filesystem)
- **Rechecks** · [Competing processes](verification.md#competing-processes) · [Periodic check](verification.md#periodic-check) · [Before extraction](verification.md#before-extraction) · [Linux probe](verification.md#linux-probe)
- **Concurrency** · [Shared slots](verification.md#shared-slots) · [Cancelled pull](verification.md#cancelled-pull) · [Denied pull](verification.md#denied-pull)
- **PostgreSQL** · [Unknown before claim](verification.md#unknown-before-claim) · [Low before claim](verification.md#low-before-claim) · [Monitor before claim](verification.md#monitor-before-claim) · [Server refusal](verification.md#server-refusal)
- **Reclamation** · [Idle eviction](verification.md#idle-eviction) · [Changed identity](verification.md#changed-identity) · [Additional tag](verification.md#additional-tag) · [Unknown references](verification.md#unknown-references) · [Unknown pressure](verification.md#unknown-pressure) · [Use pin](verification.md#use-pin)
- **Cleanup** · [Process pin](verification.md#process-pin) · [Cancelled extraction](verification.md#cancelled-extraction)

## Progress

- [x] Bound concurrent preparations and charge projected growth per filesystem.
- [x] Verify cancellation, safe eviction, recovery and private PostgreSQL claims.
- [x] Capture independent scenario logs and diagrams.
- [ ] Separate follow-up milestones cover the scripted executor and two-host acceptance.
