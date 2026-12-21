# M1h · Capacity admission and the two-worker test harness

## What Changed

**Draft · Live C1–C3 evidence has not been collected.**

A researcher could lose a space reading after an image was pinned and still see a claim. The old worker used the preparation policy to acquire pins, then called cache admission directly. The new `Worker.run_once()` takes a real M1f reservation through `reserve(task)`. It checks the hold before staging, prepares images under it and uses `Reservation.admission` before each lease operation.

When space is low or unknown before claim, the caller sees `Paused`. The same root stays queued with zero starts. Once readings recover, calling `run_once()` again acquires a fresh reservation and can finish that root once. The worker never reclaims automatically. A separate owner may authorize M1f to remove only verified idle rebuildable objects.

The [two-worker harness](hosts.md) keeps PostgreSQL and Service on the controller. A and B use separately addressed accounts and disposable stores. The test adapter carries typed operations over SSH standard streams. It does not expose SQL to workers or deploy a production endpoint. The local runs used private PostgreSQL and fixture storage. No live machine, mirror, model provider or trainer participated.

[ADR-0019 · C1–C3](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md) defines the cases. [ADR-0021 · D3](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md) requires PostgreSQL.

![Local admission and proposed A and B connections](context.svg)

## Invariants

1. Bind the reservation to the exact worker cache. Hold pins through trial shutdown.
2. Recheck capacity and the existing admission guard. A stale hold cannot authorize a new claim.
3. Keep cleanup outside the claim path. A veto or uncertain reference protects the object.
4. A skip supplies no evidence about either host. Require one winner and one sealed result in the live race.

![Reservation failure and a fresh attempt on the same queued root](flow.svg)

## Quick Demo

From the SPROUT root use unprivileged Linux, Python 3.12, `.[harbor,dev]`, `sprout_ext/requirements.txt` and PostgreSQL 16 server tools on PATH. Follow [Reproduce](verification.md#reproduce) for local isolation. The test submits `study/root` from the Harbor shell fixture. It removes the store reading just after the fake base is pinned and restores 100 data bytes and 20 metadata bytes before the second poll. The trial double returns reward 1.

```bash
unset SPROUT_M1H_CONFIG
python3 -m pytest -q -s -rs 'tests/extension/test_submission.py::test_m1h_reservation[after_pin]'
echo "exit=$?"
```

```text
after_pin pause=unknown filesystem or metadata queued=1 starts=0 fresh_hold=1 finished=1 released=1  <-- new: pause before claim, then finish with a new hold
.
1 passed in 1.22s
exit=0
```

The `<-- new:` suffix is an annotation. A pin keeps a cache entry in use. A hold reserves projected growth. Check the queued state and zero starts together, then the single finish and release. Elapsed time varies. [Before the change](checks.md#red-and-green), this case failed because the worker did not raise `Paused`.

![Fixture data and metadata plan](input.svg)

## Integration

Pass `reserve=lambda task: manager.reserve(plan_for(task))` to the existing worker constructor. Use the same cache for `Capacity` and `Worker`. Include projected pull, extraction, sandbox and upload costs. Handle `Paused` at the caller. Do not reuse the hold. A pause after claim does not undo a lease or schedule a retry.

The controller's test adapter uses the same guarded `WorkerLeases.record` operation as the local worker. The public trial API and the M1f capacity, cache and reclaim modules are unchanged.

## Verification

[Local checks and skip reasons](checks.md) · [Stage 2 preparation and configuration](hosts.md#configuration)

| Independent command | Evidence |
| --- | --- |
| [Reading lost after pin](verification.md#reading-lost-after-pin) | Local |
| [One byte short](verification.md#one-byte-short) | Local |
| [Unknown at entry](verification.md#unknown-at-entry) | Local |
| [Configuration](verification.md#configuration) | Local |
| [Idle cache control](verification.md#idle-cache-control) | Local |
| [C1 B only](verification.md#c1-b-only) | Disabled only |
| [C1 two claims](verification.md#c1-two-claims) | Disabled only |
| [C2 A registry](verification.md#c2-a-registry) | Disabled only |
| [C2 B registry](verification.md#c2-b-registry) | Disabled only |
| [C2 A warm declared image](verification.md#c2-a-warm-declared-image) | Disabled only |
| [C2 A warm Dockerfile only](verification.md#c2-a-warm-dockerfile-only) | Disabled only |
| [C2 B warm declared image](verification.md#c2-b-warm-declared-image) | Disabled only |
| [C2 B warm Dockerfile only](verification.md#c2-b-warm-dockerfile-only) | Disabled only |
| [C3 A contention](verification.md#c3-a-contention) | Disabled only |
| [C3 B contention](verification.md#c3-b-contention) | Disabled only |
| [C3 A pressure](verification.md#c3-a-pressure) | Disabled only |
| [C3 B pressure](verification.md#c3-b-pressure) | Disabled only |

## Progress

- [x] Reproduce the missing capacity check and verify recovery with a fresh hold.
- [x] Check configuration offline and observe all twelve live cases skip without activation.
- [ ] Select A/B, provision disposable resources and collect C1–C3 on both accounts. Keep the PR in Draft until then.
