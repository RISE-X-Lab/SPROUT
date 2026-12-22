# M1h · Validate one worker on one machine

## What Changed

A researcher could see a warm-up refused even with more than 300 billion bytes available on the device. The worker counted only already allocated btrfs pools. When a third participant was refused, the other two timed out. [F1](https://github.com/RISE-X-Lab/SPROUT/pull/33#issuecomment-7939299804) reproduces this order-dependent failure.

`Worker.run_once()` acquires a fresh space reservation before preparing images or claiming a root. `measure_linux()` now reads both pools and unallocated bytes from one usage report. It splits the physical budget between data and metadata, then accounts for duplicate copies. An unsupported profile, a missing measurement or insufficient headroom still leaves the task queued. Recovery requires a new hold. A failed recheck prevents a stale write.

The [live harness](hosts.md) runs one worker on one machine. It submits a temporary Harbor task, exits the publisher, checks the private store and pulls verified bytes. The public `sprout.run` executes a scripted trial in rootless Podman. A fresh reader reopens one result by experiment ID. On a refused pull, the operator sees the digest, reason and recovery steps. Restoring access to the private registry allows preparation of the same digest.

[ADR-0023](https://github.com/RISE-X-Lab/SPROUT/blob/e9f3725277834cfe821daa281c03494eafd279c0/docs/decisions/0023-one-machine-validation.md) changes live validation for [ADR-0019 C1–C3](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md#L99-L103). [ADR-0021 D3](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md) requires PostgreSQL.

![One machine, one worker and a fresh reader](context.svg)

## Invariants

1. Keep the worker graph, btrfs store, locks and working directory separate from Run Store data.
2. Keep pins and reservations through shutdown. Only a new hold can restart admission after a pause.
3. A cache owner must confirm an idle rebuildable entry under the existing locks. The worker never reclaims automatically.
4. A trial exit alone cannot prove success. Verify overlay output, scripted dispatches and one sealed result.
5. Preserve the 512 MiB data and 64 MiB metadata floors. Never offer the same unallocated byte to both pools.

![Admission and failure paths](flow.svg)

## Quick Demo

From the repository root use Python 3.12 with `.[harbor,dev]` and `sprout_ext/requirements.txt` installed. The replay substitutes the captured volume readings and uses real local reservation files. No live configuration or registry is required. One trial and one warm-up already hold space. The next warm-up crosses the old pool limit.

```bash
python3 -m pytest -q -s tests/extension/test_capacity.py::test_m1h_unallocated
echo "exit=$?"
```

```text
pool_free=2392973312 required=2415919104 holds=3 admitted  <-- new: third hold passes admission and recheck
.
1 passed in 0.17s
exit=0
```

The annotation marks the change. Counts are bytes. The [old probe](checks.md#f1-capacity-refusal) refused this request despite 314,581,188,608 unallocated bytes. See the [profile check](verification.md#profile-accounting) for duplication and the filesystem cap.

### Live registry example

The independent transcript below is from [feec3c6](https://github.com/RISE-X-Lab/SPROUT/commit/feec3c6c3470cf78349fce017281dbc9c243ebb2) before F1. It documents registry behavior. Its entry readings exclude unallocated space. The timeline in the input diagram also comes from this earlier isolated run.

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

![Physical allocation and the captured three-hold budget](allocation.svg)

## Verification

[Repeat both orders](hosts.md#repeat-both-orders) · [F1 root cause](checks.md#f1-capacity-refusal) · [Captured rejections](refusals.txt)

The six individual live examples establish behavior on one machine before F1. For acceptance on the updated revision, require three consecutive runs in discovery order and one in the explicit order. The PR records the published revision, group results and usage readings separately.

[Reproduce](verification.md#reproduce) · [Original isolated transcripts](live.txt) · [Failed attempts and local checks](checks.md) · [Operator checklist](hosts.md#isolation)

| Case | Surface |
| --- | --- |
| [Third reservation](verification.md#third-reservation) | F1 replay |
| [Profile accounting](verification.md#profile-accounting) | F1 replay |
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
- [x] Reproduce the rejected third hold and verify the profile-aware probe.
- [x] Run six independent live cases with zero skips and verify the local PostgreSQL race separately.
- [x] Check the evidence and pull request text against private identifiers.
