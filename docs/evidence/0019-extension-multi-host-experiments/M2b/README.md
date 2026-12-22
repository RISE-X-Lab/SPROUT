# UC-3 / C4 · Proving a retained parent

## What Changed

A researcher who saved a successful root could read its result, but could not tell whether a branch could still use its local checkpoint after a disconnect. The new Python adapter `sprout_ext.parents.Parents` binds that result to the original installation, store, task and SPROUT step. `status` shows `waiting_for_parent` until the enrolled worker proves the files in its current session. Independent roots can still run.

After reconnect, `prove` compares the retained files and volume identity and releases one matching waiting version. `pinned` checks again before handing the caller a trial, step and store. If a sidecar disappears, the branch waits again with an explicit reason. A submitter can confirm permanent loss to enter `needs_choice`. A heartbeat, fresh login or missing file alone cannot make that decision.

This is a trusted local Run Store adapter. There is no new CLI or network endpoint, paid dispatch, live resume, replacement decision or trainer integration. The tests use one machine, one worker, real PostgreSQL and scripted storage observations. M2g owns live disconnect evidence.

[ADR-0019](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md) · [ADR-0021](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md) · [ADR-0023](https://github.com/RISE-X-Lab/SPROUT/blob/e9f3725277834cfe821daa281c03494eafd279c0/docs/decisions/0023-one-machine-validation.md)

![A branch across three waiting versions](context.svg)

## Invariants

1. A sealed successful attempt and step identify one immutable tuple. Branches hold its reference.
2. Only the enrolled worker can prove it. Every read or use checks the current session. Expiry, rotation or revocation invalidates the release.
3. A waiting dependency never enters root polling, leasing, reservation or retry.
4. File checks occur outside SQL transactions. The final transaction checks the session and conditionally updates one waiting version.
5. The input pin covers reinspection and use. A failed check blocks entry. Confirmed loss requires an explicit choice.

![PostgreSQL and worker flow with the future training boundary](flow.svg)

## Quick Demo

From the repository root use Python 3.12 with `.[harbor,dev]` and `sprout_ext/requirements.txt` installed, and PostgreSQL 16 server tools on `PATH`. Use an unprivileged Linux environment without live storage or model credentials. Each command builds an independent root from `tests/fixtures/harbor/shell-task`, then queues a branch at SPROUT step 2. No pre-existing database is used.

```bash
python3 -m pytest -q -s tests/extension/test_recovery.py::test_return
python3 -m pytest -q -s tests/extension/test_recovery.py::test_waiting_poll
python3 -m pytest -q -s tests/extension/test_recovery.py::test_race
```

```text
expired past lease, waiting leases=0 independent=claimed  <-- new: root remains eligible
version=2 concurrent releases=1 replay=0 pinned step=2 next=waiting version=3  <-- new: one release
waiting polls=2 staging=0 reservations=0 starts=0 scripted calls=0 cost=0  <-- new: no dispatch
deleted after proof, starts=0 waiting version=2 confirmed loss=needs_choice  <-- new: explicit loss
```

Each command passed once and exited 0. These are observed lines with pytest timing and dots omitted. The `<-- new:` notes are annotations. “Version” refers to a waiting generation, “step” to one SPROUT reply. Zero cost follows from zero entries into the scripted call path. This example does not exercise a billing ledger.

![Input layout for a single checkpoint](input.svg)

## Integration

After `initialize_worker(store)`, call `sprout_ext.parents.install(store)`. Configure `Parents(service, worker_principal, store_id, filesystem)` from trusted enrollment and `Local(root, store_path)` from canonical managed paths. The operator supplies the retained store marker and filesystem UUID. Neither comes from a branch request.

```python
parent_id = await parents.record(worker_token, task_id, 2, local)
branch = parents.queue(submitter_token, parent_id)
waiting = parents.status(reader_token, branch)
if await parents.prove(current_worker_token, branch, waiting.version, local):
    async with parents.pinned(current_worker_token, branch, waiting.version, local) as target:
        # A later executor must obtain its own lease and spending authority.
        print(target.step)
```

The immutable tuple includes task, bundle, source and execution digests, sealed attempt and result digest, installation and store identities, trial-relative path, config and journal digests, run, step, snapshot ID, subvolume UUID and sidecar digest. Verification calls `sprout.list_snapshots` and independently checks the checkpoint run ID and the retained execution tree.

Keep the context open through use. Cooperating deletion must take `local.pin(exclusive=True)`. The advisory lock cannot prevent arbitrary external writers. Read availability through `status`, which tests the session on access and advances the version on first observation of an invalid proof. A raw stored epoch alone conveys no eligibility. Use `confirm_loss` only after confirming deletion or permanent loss. M2e owns the choice.

## Verification

[Reproduce](verification.md#reproduce) · [Checks and skips](checks.md)

[01 Reconnect](verification.md#01-reconnect) · [02 Enrollment](verification.md#02-enrollment) · [03 Sealed baseline](verification.md#03-sealed-baseline) · [04 Store marker](verification.md#04-store-marker)

[05 Filesystem](verification.md#05-filesystem) · [06 Trial config](verification.md#06-trial-config) · [07 Journal digest](verification.md#07-journal-digest) · [08 Task content](verification.md#08-task-content)

[09 Task path](verification.md#09-task-path) · [10 Checkpoint run](verification.md#10-checkpoint-run) · [11 Step](verification.md#11-step) · [12 Swept](verification.md#12-swept)

[13 Snapshot identifier](verification.md#13-snapshot-identifier) · [14 Volume identity](verification.md#14-volume-identity) · [15 Sidecar](verification.md#15-sidecar) · [16 Read only](verification.md#16-read-only)

[17 Missing volume](verification.md#17-missing-volume) · [18 Trial escape](verification.md#18-trial-escape) · [19 Missing files](verification.md#19-missing-files) · [20 Deletion race](verification.md#20-deletion-race)

[21 Waiting poll](verification.md#21-waiting-poll) · [22 Session race](verification.md#22-session-race) · [23 Store loss](verification.md#23-store-loss)

## Progress

- [x] Record an immutable parent and guard the waiting branch in PostgreSQL.
- [x] Exercise reconnect, replay, mismatch, deletion and revocation in 23 isolated cases.
- [ ] Live fault validation remains with M2g. Choice resolution remains with M2e.
