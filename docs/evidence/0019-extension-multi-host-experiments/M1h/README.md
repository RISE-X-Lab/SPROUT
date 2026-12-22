# M1h · Validate one worker on one machine

## What Changed

A researcher could lose a capacity reading after image preparation and still see a claim. The worker used to call cache admission directly. Now `Worker.run_once()` obtains a fresh M1f reservation through `reserve(task)` and uses `Reservation.admission` for each lease operation. A missing or low reading before claim leaves the root queued. After recovery a new poll can run that same root once.

The [live harness](hosts.md) runs one worker on one machine. It submits a temporary Harbor task, exits the publisher, checks the private store and pulls verified bytes. The public `sprout.run` executes a scripted trial in rootless Podman. A fresh reader reopens one result by experiment ID. On a refused pull, the operator sees the digest, reason and recovery steps. Restoring access to the private registry allows preparation of the same digest.

[ADR-0023](https://github.com/RISE-X-Lab/SPROUT/blob/e9f3725277834cfe821daa281c03494eafd279c0/docs/decisions/0023-one-machine-validation.md) changes live validation for [ADR-0019 C1–C3](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md#L99-L103). [ADR-0021 D3](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md) requires PostgreSQL.

![One machine, one worker and a fresh reader](context.svg)

## Invariants

1. Keep the worker graph, btrfs store, locks and working directory separate from Run Store data.
2. Keep pins and reservations through shutdown. Only a new hold can restart admission after a pause.
3. A cache owner must confirm an idle rebuildable entry under the existing locks. The worker never reclaims automatically.
4. A trial exit alone cannot prove success. Verify overlay output, scripted dispatches and one sealed result.

![Admission and failure paths](flow.svg)

## Quick Demo

From the SPROUT root use Python 3.12, `.[harbor,dev]`, `sprout_ext/requirements.txt`, a private PostgreSQL 16 socket, rootless Podman 6, btrfs and two local OCI layouts. Set `SPROUT_M1H_CONFIG` to the private [single-worker configuration](hosts.md#configuration) with fresh directories. The primary input is a slim Python 3.11 image pinned by the local index. This case denies access to its manifest, restores it and retries.

```bash
python3 -m pytest -q -s -rs --disable-warnings tests/extension/test_cache.py::test_m1h_live_denial
echo "exit=$?"
```

```text
publisher_exit=0 source=gone digest=787d0c5aa2b8
store_id=048cde1f1b6b2b4f bytes 3992829952 metadata 774930432
credential=checked rootless=true cold=absent
image@sha256:4fe1e2a1e2068a93c8c5992a0a2e3edadacbfaa75ee1301bf6cd577a86b990a2 (linux/amd64): registry access denied. Restore pull access for the worker account in its configured registry or mirror, then retry prepare with the same pinned image.  <-- new: identify the refused image and recovery action
ready 179b34bd0da8 ro=true platform=linux/amd64
access=restored digest=sha256:4fe1e2a1e2068a93c8c5992a0a2e3edadacbfaa75ee1301bf6cd577a86b990a2  <-- new: same digest after restoring access
verified=true overlay=replayed scripted_requests=2
reopen finished {'reward': 1.0} leases=1 receipts=1  <-- new: one result from the verified trial
.
1 passed, 1 warning in 51.30s
exit=0
```

The `<-- new:` notes are annotations. The image label replaces the private registry location. The digest must match after recovery. The store ID is a one-way fingerprint. The two counts after it are free data and metadata bytes. `ro` means read-only. IDs, timing and free space vary.

![Primary and auxiliary inputs with the observed pull timeline](input.svg)

## Verification

[Reproduce](verification.md#reproduce) · [Sanitized live transcripts](live.txt) · [Failed attempts and local checks](checks.md) · [Operator checklist](hosts.md#isolation)

| Case | Surface |
| --- | --- |
| [Live pickup](verification.md#live-pickup) | Live |
| [Live declared image](verification.md#live-declared-image) | Live |
| [Live Dockerfile only](verification.md#live-dockerfile-only) | Live |
| [Live registry recovery](verification.md#live-registry-recovery) | Live |
| [Live contention](verification.md#live-contention) | Live |
| [Live pressure](verification.md#live-pressure) | Live |
| [Lost reading after pin](verification.md#lost-reading-after-pin) | Local |
| [One byte short](verification.md#one-byte-short) | Local |
| [Unknown capacity](verification.md#unknown-capacity) | Local |
| [Configuration](verification.md#configuration) | Local |
| [Redaction control](verification.md#redaction-control) | Local |
| [Claim exclusivity](verification.md#claim-exclusivity) | Local |

## Limits

The live run excludes handoff to a second worker, a two-worker claim race and preference between warm and cold workers. The existing PostgreSQL concurrency test covers claim exclusivity separately. One machine cannot establish independent disks, clock skew or a network partition between machines. M2 recovery, external mirrors, paid models and training are outside these results.

The registry served local OCI layouts. Stale inventory uses a controlled age. Pressure comes from an unavailable measurement and an oversized projected reservation on measured storage. No disk was filled. Sentinel files represent protected input, trial and pending upload content. The sandbox and retained snapshot are real.

## Progress

- [x] Connect capacity admission and demonstrate the regression before and after the fix.
- [x] Run six independent live cases with zero skips and verify the local PostgreSQL race separately.
- [x] Check the evidence and pull request text against private identifiers.
