## What Changed

A researcher could submit a root and reopen its lease with [#25](https://github.com/RISE-X-Lab/SPROUT/pull/25). A past warm-up still left the worker guessing whether the image and base were present. Now a local Python caller can inspect both, prefer an idle warm worker with `choose_worker`, or prepare a lone cold worker with `Cache.prepare`. A denied pull identifies the image and explains how to retry.

`Cache.admission` reinspects the held bases before `Leases.claim`. In the demo, a worker loses its image after preparation. The researcher sees `queued` until the worker prepares again. The same submission then becomes `leased`.

[Accepted ADR-0019](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md) covers UC-2. [Accepted ADR-0021 D3](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md) selects PostgreSQL. This local adapter uses real PostgreSQL and fixture approvals. The tests simulate Podman, btrfs and the registry. No worker transport, live trial, training consumer or paid call ships here. M1f owns space and pin management. M1h owns two-host acceptance.

![Eligible polls and coordinated preparation](context.svg)

## Invariants

1. **C2 placement.** Exclude unavailable workers first. Prefer full fresh coverage, then the oldest poll. No warm worker has to arrive before a cold one can start.
2. **C2 identity.** Match the pinned repository digest and platform. Verify the image ID, sidecar, extraction format and read-only flag. Warm only the selected base. Leave overlay replay to each trial.
3. **C3 coordination.** Cooperating processes share a lock per account, graph and digest. A second lock protects each store and image ID. Reinspect after each lock.
4. **D3 admission.** Prepare outside PostgreSQL. Under the task lock, match the session, task, digests and deadline. Require current server approval on every live operation. Cancellation and authentication still use M1d.

![The scripted root and the future training boundary](flow.svg)

## Quick Demo

Run from the SPROUT root on this revision as a non-root Linux user. Use Python 3.12, `pip install -e '.[harbor,dev]' -r sprout_ext/requirements.txt` and PostgreSQL 16 server tools on PATH. [Reproduce](verification.md#reproduce) gives the isolated setup. The test starts a private Unix-socket cluster and submits `tests/fixtures/harbor/shell-task` as `study/root` on linux/amd64 with a synthetic Python digest.

```bash
python3 -m pytest -q -s tests/extension/test_cache.py::test_postgres_pickup
echo "exit=$?"
```

```text
study/root 12d5aa9d sha256:1ddca9f9 A cold selected, evicted before claim, queued  <-- new: stale success gives no lease
retry ready, leased generation=1, replay=same, capacity lost, renewal refused      <-- new: fresh check, same grant on replay
.
1 passed in 1.21s
exit=0
```

The arrows are editorial notes. The task ID and bundle digest show eight hex digits. IDs and times vary. A skip means the database case did not run. In the fixtures, `ro` means read-only and an export counts one extraction through the wrapper.

![Harbor inputs, local inspect fields and server checks](input.svg)

## Verification

[Cache](checks.md#cache-tests) passed 36 cases including 14 with private PostgreSQL. [Extension](checks.md#extension) passed all 189. [Gates](checks.md#gates) and [100 Harbor contracts](checks.md#harbor-contracts) passed. The [full rerun](checks.md#repository-suite) recorded 942 passes, no failures or errors, 69 live Podman skips and 76 Harbor warnings. All five commands exited 0. The [interrupted run](checks.md#development-history) had no summary.

- C2 inputs · [Declared image](verification.md#declared-image) · [Matching overlay](verification.md#matching-overlay) · [Different build image](verification.md#different-build-image) · [Dockerfile only](verification.md#dockerfile-only)
- C2 placement · [Warm placement](verification.md#warm-placement) · [Excluded polls](verification.md#excluded-polls) · [Eviction](verification.md#eviction)
- C2 base checks · [Base config](verification.md#base-config) · [Base identity](verification.md#base-identity) · [Extraction format](verification.md#extraction-format) · [Base repository](verification.md#base-repository) · [Damaged sidecar](verification.md#damaged-sidecar) · [Writable base](verification.md#writable-base) · [Worker identity](verification.md#worker-identity)
- C2 registry · [Denied pull](verification.md#denied-pull) · [Mirror digest](verification.md#mirror-digest) · [Mirror architecture](verification.md#mirror-architecture) · [Mirror variant](verification.md#mirror-variant) · [Mirror image ID](verification.md#mirror-image-id)
- C3 preparation · [Cold race](verification.md#cold-race) · [Shared image ID](verification.md#shared-image-id) · [Missing policy](verification.md#missing-policy)
- PostgreSQL · [PostgreSQL pickup](verification.md#postgresql-pickup) · [Capacity](verification.md#capacity) · [Budget](verification.md#budget) · [Placement](verification.md#placement) · [Cancellation](verification.md#cancellation) · [Authorization](verification.md#authorization)
- Claim binding · [Worker binding](verification.md#worker-binding) · [Session epoch](verification.md#session-epoch) · [Bundle digest](verification.md#bundle-digest) · [Task identity](verification.md#task-identity) · [Experiment](verification.md#experiment) · [Expired evidence](verification.md#expired-evidence) · [Missing pin](verification.md#missing-pin) · [Changed image](verification.md#changed-image)

## Integration

Use a trusted local adapter and an authenticated, verified M1c bundle. Restrict preparation to the selected worker after reserving capacity. Keep the reservation and use pins through execution. The caller releases them after rejection or when work stops. Use a common private lock directory across stores on the same host. Pass the enrolled UID, canonical graph root and the same pool wrapper used for the trial.

```python
from sprout_ext.cache import Cache, choose_worker, required_images
from sprout_ext.leases import Leases


async def claim_selected(
    pool, uid, graph, locks, polls, now, ttl, service, session, token, task, bundle, holds, guard, request_id
):
    cache = Cache(pool, uid, graph, locks)
    images = required_images(bundle.manifest)
    choice = choose_worker(images, polls, now=now, ttl=ttl)
    if choice.worker != session.principal.subject:
        return None
    pins = [await cache.prepare(image, policy=holds) for image in images]
    async with cache.admission(session, task, bundle, pins, guard, ttl=ttl) as admit:
        return Leases(service, admit).claim(token, task.experiment, task.task_id, request_id)
```

Supply one authenticated poll per worker. Express observations and polls on the scheduler clock. Discard reports on disconnect or identity change. A poll only ranks candidates. Refresh the admission context before each later lease operation. Its deadline uses local monotonic seconds and ends when the context closes. A failed inspect raises `CacheError`. Show its safe reason and remedy to the operator.

`holds` supplies a pull slot, a pre-extraction check and a pin under the locks. Eviction must take `image_lock` then `base_lock` and respect live pins. The required server `guard(db, session, locked_task)` must confirm current placement, capacity, pin ownership and budget. Keep it read-only and local. The adapter accepts only `openai/scripted` and does not transmit credentials or expose an HTTP route. [Executable fixture](../../../../tests/extension/test_cache.py) uses a local policy double.
