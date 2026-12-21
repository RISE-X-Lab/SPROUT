## What Changed

With [#24](https://github.com/RISE-X-Lab/SPROUT/pull/24), a researcher could submit a root and reopen it as `queued`. Now two authenticated workers can race through the Run Store's Python method `Leases.claim`. Only the winner can read the task under its grant, renew it and seal a result digest. The reader sees `leased`, then `finished`, through the same `reopen` call.

This is the PostgreSQL lease part of [ADR-0019](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md) under [ADR-0021 D3](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md). The local demo uses real transactions and a scripted input. It runs no model. The worker transport, cache placement, two-host pickup and training pipeline remain separate work.

![One local race, two connections and one grant](context.svg)

## Invariants

1. **One claim.** Lock the submitted task before reading PostgreSQL time. Replay a lost claim or heartbeat without adding time twice.
2. **One result.** Check the session, worker, generation, attempt and token. Only an identical finish can recover the receipt.
3. **No automatic retry.** Cancel intent and a failed budget check block writes. Expiry blocks writes immediately. A server sweep marks the retained attempt `held` for M2.
4. **Stop on isolation.** Use the last acknowledged send time. Signal stop on lost authority, timer failure or deadline. No paid dispatch is available.

![PostgreSQL to the future training consumer](flow.svg)

## Quick Demo

From the SPROUT root on this revision, use an unprivileged Linux account with Python 3.12, `.[harbor,dev]`, `sprout_ext/requirements.txt` and PostgreSQL 16 server tools on PATH. [Reproduce](verification.md#reproduce) includes private setup. The test creates its own database and submits `tests/fixtures/harbor/shell-task` with message `first`, platform `linux/amd64` and a synthetic image pin.

```bash
python3 -m pytest -q -s tests/extension/test_claims.py::test_claim_race
echo "exit=$?"
```

```text
study/root task=04ca40de digest=sha256:0a17f7a7 connections=2
winner=A grants=1 generation=1 seconds=600 input=verified  <-- new: only A can write
reopen=queued,leased,finished receipts=1                  <-- new: reader sees completion
.
1 passed in 0.96s
exit=0
```

The arrows are editorial notes. Task ID and bundle digest show eight hex digits. Either worker can win. IDs and durations vary. ACK means acknowledgment.

![Task, input and worker credentials by field](input.svg)

## Verification

| Local case | Constraint |
| --- | --- |
| [One winning claim](verification.md#one-winning-claim) | C1 |
| [Lost replies and restart](verification.md#lost-replies-and-restart) | C6, C11 |
| [Competing digests](verification.md#competing-digests) | C1, C11 |
| [Old generation race](verification.md#old-generation-race) | C6 |
| [Invalid authority](verification.md#invalid-authority) | C6 |
| [Short and expired sessions](verification.md#short-and-expired-sessions) | C6 |
| [Budget and cancellation](verification.md#budget-and-cancellation) | C1, C6 |
| [Expiry and retained work](verification.md#expiry-and-retained-work) | C6 |
| [Expiry while waiting](verification.md#expiry-while-waiting) | C6 |
| [Database connection loss](verification.md#database-connection-loss) | C6, C11 |
| [Two fast results](verification.md#two-fast-results) | C11 |
| [Lost heartbeat acknowledgment](verification.md#lost-heartbeat-acknowledgment) | C6 |
| [Independent stop signal](verification.md#independent-stop-signal) | C6 |
| [Timer failure](verification.md#timer-failure) | C6 |

## Progress

- [x] Integrated [#24 at fbdfd96](https://github.com/RISE-X-Lab/SPROUT/tree/fbdfd96c3cfac15ea4f14d8e061bb8df96b6d24f) with the original #25 history. [Measured code ac55b4d](https://github.com/RISE-X-Lab/SPROUT/tree/ac55b4d446aa05502dc2b8a9bd5eb57727501a69) passed all 14 lease cases and all 122 Extension tests locally.
- [x] Replayed 14 isolated PostgreSQL scenarios. Repository gates and 100 Harbor checks passed.
- [ ] Independent reproduction by EM. M1h owns live two-host checks. M2 owns retry rules, child and container cleanup evidence and accounting.

**Delivery limits.** The test injects cancellation and budget decisions. It implements no cancellation endpoint, ledger, external consumer or trainer. The watchdog test observes a stop signal. No claim of complete C1, C6 or C11 acceptance.

[Local check receipts](checks.md) include every skip. The repository suite had 875 passes, 69 skips for unavailable live Podman and 76 Harbor deprecation warnings. All five local commands exited 0.

## Integration with #26

The store owns the database. Call `initialize_submissions(store)` first. Then run `install(db)` in a startup transaction. Construct `Leases(service, admit)` on the server. The required `admit(db, session, task)` predicate receives the locked M1c `Task`. Return exactly `True` only for a verified scripted task with current placement, capacity and budget approval. Bind that decision to the experiment, worker, epoch, task ID and digest. Reject missing evidence. Keep the predicate local and read-only. Recheck ongoing eligibility for `leased` tasks as well as new claims.

Prepare the local slot and space before calling the store. The following server adapter returns the same live grant on a retry with the same request ID. A losing worker should release its holds. Keep the worker bearer and lease token out of logs. Pass the authenticated task digest with the bytes. Reconstruct with `stage_task` outside the transaction.

```python
from sprout_ext.client import read_input


def claim_input(server, bearer, experiment, task_id, request_id):
    grant = server.claim(bearer, experiment, task_id, request_id)
    if grant is None:
        return None
    with server.writing(bearer, grant.lease) as db:
        bundle = read_input(db, experiment, task_id)
    return grant, bundle
```

Use an authenticated transport. The Python adapter is server-side only. No lease HTTP route ships here. The [race test](../../../../tests/extension/test_claims.py) exercises the same access path. Check the grant again before starting work. Hold a fresh session long enough to leave a 60-second shutdown margin. Session rotation immediately fences the old writer.

- Start `Watchdog(grant, sent, stop)` with the local monotonic claim send time. The thread-safe callback must close admission and begin cleanup. Check `running()` before work. Call `lost()` on explicit rejection and `close()` only after work stops.
- Every 30 seconds call `server.renew(bearer, grant.lease, grant.sequence + 1)`. Repeat that number on a lost reply. Only advance the local grant after `watch.acknowledge(reply, sent)` succeeds. Use the monotonic send time of that request. Never count a timeout as an acknowledgment.
- Keep mutations short and attempt-specific inside `server.writing`. Stage the result first. Call `server.finish(bearer, grant.lease, digest)` with the verified result digest. The attempt ID identifies the receipt. An authenticated identical retry can read the sealed receipt.
- Commit cancellation intent on the same submitted task row before waiting for cleanup. A state outside `queued` and `leased` blocks new claims and live writes. The server controller can call `hold_expired(db, experiment, task_id)` in a transaction. Until then a reader can see `leased` even though writes already fail. No scheduler or replacement generation runs here.
