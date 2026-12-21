## What Changed

A researcher can cancel a speculative warm-up while an execution worker needs the same image. In the [first review of #26](https://github.com/RISE-X-Lab/SPROUT/pull/26#issuecomment-7922693497), cancellation released the image lock and pull slot while the wrapper still ran. A second process could start another pull.

Now `Cache.prepare` keeps both resources through wrapper exit and then propagates cancellation. The waiter inspects again. It reuses a successful pull or retries a failed one. Cancellation can take up to the remaining command timeout plus cleanup. The pool's default bulk timeout is 1,800 seconds.

The Python adapter also ranks eligible polls with `choose_worker`, accepts a lone cold worker and reports the image, cause and remedy on denial. `Cache.admission` rechecks held bases before `Leases.claim`. An evicted image leaves the root queued until the worker prepares it again.

[Accepted ADR-0019](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md) covers UC-2. [Accepted ADR-0021 D3](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md) selects PostgreSQL. This local adapter uses real PostgreSQL and fixture approvals. The tests simulate Podman, btrfs and the registry. No worker transport, live trial, training consumer or paid call ships here. M1f owns space and pin management. M1h owns two-host acceptance.

![Cancellation and control results](context.svg)

## Invariants

1. **C2 placement.** Exclude unavailable workers first. Prefer full fresh coverage, then the oldest poll. No warm worker has to arrive before a cold one can start.
2. **C2 identity.** Match the pinned repository digest and platform. Verify the image ID, sidecar, extraction format and read-only flag. Warm only the selected base. Leave overlay replay to each trial.
3. **C3 coordination.** Cooperating processes share a lock per account, graph and digest. A second lock protects each store and image ID. Reinspect after each lock. Repeated cancellation must never release a live pull.
4. **D3 admission.** Prepare outside PostgreSQL. Under the task lock, match the session, task, digests and deadline. Require current server approval on every live operation. M1d enforces task state and authentication.

![The scripted root and the future training boundary](flow.svg)

## Quick Demo

Run as a non-root Linux user at the SPROUT root on this revision. Use Python 3.12, procfs and `pip install -e '.[harbor,dev]' -r sprout_ext/requirements.txt`. [Reproduce](verification.md#reproduce) includes isolated setup. This case creates two processes, a shared temporary graph, two stores and a synthetic Python pin for linux/amd64. It cancels the warm-up while its wrapper is blocked.

```bash
python3 -m pytest -q -s 'tests/extension/test_cache.py::test_pull_lifetime[cancel]'
echo "exit=$?"
```

```text
cancel exit=0 pulls=1 peak=1 held=True exports=['two']  <-- new: one live pull at most
waiter=present live_at_release=[0, 0] slots=0 live=0  <-- new: waiter reuses the image
.
1 passed in 0.67s
exit=0
```

The arrows are annotations. The first exit code belongs to the waiter. The last belongs to pytest. In the original review, both driver and waiter exited zero despite two concurrent pulls. Compare `peak` and `held`. The two release counts cover the original slot and a fresh acquisition. PID means process ID. The test counts only fixture pull processes. Timings vary.

![Local image and PostgreSQL input fields](input.svg)

## Verification

All five local checks exited 0. The cache suite includes the [original 36 cases, including 14 on private PostgreSQL](checks.md#original-cases-and-database-subset) plus four cancellation cases. The full suite recorded 946 passes, no failures or errors, 69 live Podman skips and 76 Harbor warnings.

[Red and green traces](checks.md#cancellation-regression) · [40 cache cases](checks.md#cache-tests) · [193 Extension cases](checks.md#extension) · [Gates](checks.md#gates) · [100 Harbor contracts](checks.md#harbor-contracts) · [Repository suite](checks.md#repository-suite)

- C2 inputs · [Declared image](verification.md#declared-image) · [Matching overlay](verification.md#matching-overlay) · [Different build image](verification.md#different-build-image) · [Dockerfile only](verification.md#dockerfile-only)
- C2 placement · [Warm placement](verification.md#warm-placement) · [Excluded polls](verification.md#excluded-polls) · [Eviction](verification.md#eviction)
- C2 base checks · [Base config](verification.md#base-config) · [Base identity](verification.md#base-identity) · [Extraction format](verification.md#extraction-format) · [Base repository](verification.md#base-repository) · [Damaged sidecar](verification.md#damaged-sidecar) · [Writable base](verification.md#writable-base) · [Worker identity](verification.md#worker-identity)
- C2 registry · [Denied pull](verification.md#denied-pull) · [Mirror digest](verification.md#mirror-digest) · [Mirror architecture](verification.md#mirror-architecture) · [Mirror variant](verification.md#mirror-variant) · [Mirror image ID](verification.md#mirror-image-id)
- C3 preparation · [Cold race](verification.md#cold-race) · [Shared image ID](verification.md#shared-image-id) · [Missing policy](verification.md#missing-policy)
- PostgreSQL · [PostgreSQL pickup](verification.md#postgresql-pickup) · [Capacity](verification.md#capacity) · [Budget](verification.md#budget) · [Placement](verification.md#placement) · [Cancellation](verification.md#cancellation) · [Authorization](verification.md#authorization)
- Claim binding · [Worker binding](verification.md#worker-binding) · [Session epoch](verification.md#session-epoch) · [Bundle digest](verification.md#bundle-digest) · [Task identity](verification.md#task-identity) · [Experiment](verification.md#experiment) · [Expired evidence](verification.md#expired-evidence) · [Missing pin](verification.md#missing-pin) · [Changed image](verification.md#changed-image)
- C3 cancellation · [Cancelled warmup](verification.md#cancelled-warmup) · [Uncancelled control](verification.md#uncancelled-control) · [Repeated cancellation](verification.md#repeated-cancellation) · [Denied after cancellation](verification.md#denied-after-cancellation)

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
