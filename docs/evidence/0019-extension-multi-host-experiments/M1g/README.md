# M1g · Run a scripted root and reopen its result

## What Changed

A researcher could submit a root, close the client and later see a queued task. Running it still required someone to connect the staged input, image cache, lease and trial. A registered worker can now call `await worker.run_once()` to pick up that root from PostgreSQL without the submitter's filesystem. After both clients exit, a new reader can use the experiment ID to recover state with `reopen` and rewards or a failure type with `read_results`.

A damaged input or denied image preparation stops before launch. Two candidates can prepare, but only the lease holder starts. A lost session interrupts the trial. The reader sees a result only when the lease has sealed its digest. A finished root may contain an error or a zero reward.

This is a Python adapter for a trusted local Run Store and an operator-owned script. The example uses real PostgreSQL, the public `sprout.run` API, Harbor and one loopback gateway request. Fixtures stand in for the registry, Podman, btrfs, agent actions and verifier. No remote worker transport, provider, paid execution, automatic retry or training is enabled.

[ADR-0019 · UC-1/C1 and UC-2/C2](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md) defines the worker flow. [ADR-0021 · D3](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md) requires PostgreSQL.

![Submitter, worker and reader lifetimes](context.svg)

## Invariants

1. A poll gives a hint. Only an admitted, authorized lease can start a trial.
2. Verify the transport digest, exact tree and independent Harbor hash before publishing. Recheck before claim and launch.
3. Hold the local slot and pins through execution. Stop the trial before releasing resources on lease loss.
4. Only a matching sealed digest makes a result readable. Keep trial failures distinct from missing results.

![From PostgreSQL to the reader and the unimplemented training boundary](flow.svg)

## Quick Demo

From the SPROUT root, use an unprivileged Linux shell with Python 3.12, `.[harbor,dev]`, `sprout_ext/requirements.txt`, PostgreSQL 16 tools on PATH, Unix sockets and loopback. See [environment setup](verification.md#reproduce). The test packs `tests/fixtures/harbor/shell-task` as `study/root` for Linux amd64, starts its own private cluster and supplies a scripted OpenHands response and a verifier reward of 1.

```bash
python3 -m pytest -q -s tests/extension/test_submission.py::test_m1g_scripted_root
echo "exit=$?"
```

```text
study/root task=18246704 bundle=sha256:1ddca9f9 submit_exit=0 source=removed  <-- new: pickup needs no source directory
worker=B pins=1 sprout.run=1 scripted_requests=1 worker_exit=0  <-- new: one public trial and one scripted request
postgres=restarted reopen=finished attempt=182a9dcb reward=1 receipts=1  <-- new: a new reader sees one sealed result
.
1 passed in 3.65s
exit=0
```

The `<-- new:` notes are annotations. B is the worker. IDs and the SHA-256 digest show eight hex digits. They and elapsed times vary. Check the receipt, state and reward together. A zero exit code alone cannot establish that the task succeeded.

![Input bundle, stable task directory and attempt directory](input.svg)

## Integration

Initialize the trusted service with `initialize_worker(store)` from `sprout_ext.worker`. Supply the registered worker principal and its own credential. Use a private root and a trusted cache pool. This wiring sketch separates the worker and reader roles. The demo above supplies the adapters.

```python
from sprout_ext.client import reopen
from sprout_ext.worker import Worker, read_results

worker = Worker(
    service,
    identity,
    credential,
    root=private_root,
    cache=cache,
    platform="linux/amd64",
    scripted_url=local_script_url,
    reserve=reserve,
    can_stage=can_stage,
    guard=guard,
)
result = await worker.run_once()

# In a new reader process with a fresh reader session
tasks = reopen(reader_service, reader_token, "study")
results = read_results(reader_service, reader_token, "study")
```

- `can_stage(session, task)` must explicitly allow a download. Only OpenHands with `openai/scripted` and an optional positive `timeout_multiplier` is supported. The operator supplies a loopback URL of the form `http://127.0.0.1:<port>/v1`.
- **M1h capacity integration** belongs at `reserve(task)`. Its async context must reserve space and a pull slot, yield the M1e preparation policy and release holds and pins on every exit. M1g provides one local slot per worker instance. Tests use a reservation fixture.
- `Cache.prepare` pins required images before claim. The cache checks admission again at protected operations. The caller's `guard(db, session, locked_task)` must enforce current placement, resource, pin and budget policy. The tests inject these decisions.
- A busy worker, no eligible task or a lost claim returns `None`. A mismatch raises `NotReady`. On a grant, the worker names the trial `root-<attempt>`, renews every 30 seconds and uses the M1d watchdog. A trial exception stores its type without the message. A denied finish leaves a hidden payload and a lease for expiry handling. Retry policy belongs to M2.

## Verification

[Local checks and skip reasons](checks.md) cover the combined run. Each link below opens a separate command with its observed output and decision rule.

| Scenario | Constraint |
| --- | --- |
| [Reopen after both processes exit](verification.md#reopen-after-both-processes-exit) | C1, C2 |
| [Reuse only verified bytes](verification.md#reuse-only-verified-bytes) | C1 |
| [Reject a divergent Harbor hash](verification.md#reject-a-divergent-harbor-hash) | C1 |
| [Reject a damaged store payload](verification.md#reject-a-damaged-store-payload) | C1 |
| [Deny preflight or placement](verification.md#deny-preflight-or-placement) | C1, C2 |
| [Registry refusal](verification.md#registry-refusal) | C2 |
| [Two workers compete](verification.md#two-workers-compete) | C1, C2 |
| [Revoke after claim](verification.md#revoke-after-claim) | C1 |
| [Expire during execution](verification.md#expire-during-execution) | C1, C6 lease |
| [Reject unsupported dispatch](verification.md#reject-unsupported-dispatch) | C1, C2 |
| [Record a raised exception](verification.md#record-a-raised-exception) | C1 |
| [Preserve a reported trial failure](verification.md#preserve-a-reported-trial-failure) | C1 |
| [Hide an unsealed result](verification.md#hide-an-unsealed-result) | C1 |

## Progress

- [x] Verify staged inputs and reject stale authorization.
- [x] Exercise claim contention, preparation denial, scripted execution and restart readback.
- [x] Record 13 independent scenarios on [implementation 29e4421](https://github.com/RISE-X-Lab/SPROUT/commit/29e4421c0d0254f1a0f2b8edc56a9859f8b2c937).
- [ ] M1h will connect capacity and verify two hosts with live containers. This run does not establish real process or container cleanup.
