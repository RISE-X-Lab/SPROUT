# UC-3 / C4 · When a retained checkpoint is safe to use

## What Changed

A researcher can queue a branch against a sealed parent and check whether the worker can still use SPROUT step 2. Previously the reader could see `released` after a service restart had invalidated the worker enrollment. A damaged stored task also blocked use without retiring that release. Repairing the bytes could revive the old version.

The Python adapter `sprout_ext.parents.Parents` now checks the worker's enrollment and session verifier when reading a release. On the first read after session loss, `status` reports `waiting_for_parent` at the next version. An unchanged enrollment keeps the live proof. Independent roots remain eligible while a dependency waits.

`prove` and `pinned` check the stored task before and after local inspection. Corruption blocks entry and retires a matching release. Restoring the bytes cannot revive it. Only fresh proof can release the new version. A missing file or failed check alone cannot confirm permanent loss.

This is a trusted Run Store adapter tested on one machine with one worker. It uses private PostgreSQL, temporary trial files, and scripted volume probes. No new network endpoint, paid execution, actual resume, sample delivery, or training is enabled. M2e owns choice resolution and M2g owns live fault evidence.

[ADR-0019](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md) · [ADR-0021](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md) · [ADR-0023](https://github.com/RISE-X-Lab/SPROUT/blob/e9f3725277834cfe821daa281c03494eafd279c0/docs/decisions/0023-one-machine-validation.md)

![A branch across three versions](context.svg)

## Invariants

1. Each branch refers to one immutable tuple for a sealed attempt and step.
2. Bearer authentication and stored proof checks use the same enrollment, expiry, and verifier logic.
3. A waiting branch gets no lease, reservation, retry, or call. A matching proof releases one version once.
4. Check the requested version before loading stored input. A stale request cannot invalidate a newer release.
5. Hold the input pin through reinspection and use. Commit a matching invalidation before reporting failed verification.
6. Only confirmed loss enters `needs_choice`.

![Session and stored input checks before use](flow.svg)

## Quick Demo

At the repository root, use an unprivileged Linux environment with Python 3.12, `.[harbor,dev]`, `sprout_ext/requirements.txt` and PostgreSQL 16 server tools on `PATH`. No live storage or credentials are needed. Each test creates a private database, packs `tests/fixtures/harbor/shell-task` and records a temporary checkpoint at step 2.

```bash
python3 -m pytest -q -s 'tests/extension/test_recovery.py::test_restart[rotated]'
python3 -m pytest -q -s 'tests/extension/test_recovery.py::test_repair[stored]'
python3 -m pytest -q -s tests/extension/test_recovery.py::test_return
```

```text
rotated 0 waiting_for_parent 2  <-- new: first read retires the old release
rotated 300 waiting_for_parent 2
rotated 600 waiting_for_parent 2
new session and proof required, step=2

stored refusals=2 waiting_for_parent 2 old step None  <-- new: repair cannot revive version 1
fresh proof step=2

expired past lease, waiting leases=0 independent=claimed
version=2 concurrent releases=1 replay=0 pinned step=2 next=waiting version=3  <-- new: one release
```

Each command passed once and exited 0. The `<-- new:` notes are annotations. Only pytest progress and timing are omitted. Numbers after `rotated` are seconds on the scripted clock. The final number on each waiting line is the branch version. `None` means that the guarded block returned no target for the old version.

![Files and volume identity used to verify step 2](input.svg)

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

The only change outside the parent adapter, recovery tests, and evidence is in `sprout_ext/service.py`. The private `_session_current` lookup obtains the recorded session fingerprint for the enrolled principal and epoch. It delegates to `_authenticate_hash`, which also checks bearer sessions. A missing verifier fails authentication. No public endpoint or database schema change is required for this correction.

## Verification

[Reproduce](verification.md#reproduce) · [Red and green checks](checks.md)

[01 Reconnect](verification.md#01-reconnect) · [02 Enrollment](verification.md#02-enrollment) · [03 Sealed baseline](verification.md#03-sealed-baseline) · [04 Store marker](verification.md#04-store-marker)

[05 Filesystem](verification.md#05-filesystem) · [06 Trial config](verification.md#06-trial-config) · [07 Journal digest](verification.md#07-journal-digest) · [08 Task content](verification.md#08-task-content)

[09 Task path](verification.md#09-task-path) · [10 Checkpoint run](verification.md#10-checkpoint-run) · [11 Step](verification.md#11-step) · [12 Swept](verification.md#12-swept)

[13 Snapshot identifier](verification.md#13-snapshot-identifier) · [14 Volume identity](verification.md#14-volume-identity) · [15 Sidecar](verification.md#15-sidecar) · [16 Read only](verification.md#16-read-only)

[17 Missing volume](verification.md#17-missing-volume) · [18 Trial escape](verification.md#18-trial-escape) · [19 Missing files](verification.md#19-missing-files) · [20 Deletion race](verification.md#20-deletion-race)

[21 Waiting poll](verification.md#21-waiting-poll) · [22 Session race](verification.md#22-session-race) · [23 Store loss](verification.md#23-store-loss) · [24 Unchanged restart](verification.md#24-unchanged-restart)

[25 F1 rotated enrollment](verification.md#25-f1-rotated-enrollment) · [26 F1 removed enrollment](verification.md#26-f1-removed-enrollment) · [27 Changed verifier](verification.md#27-changed-verifier) · [28 Missing verifier](verification.md#28-missing-verifier)

[29 F2 stored digest](verification.md#29-f2-stored-digest) · [30 Local repair](verification.md#30-local-repair) · [31 Missing stored task](verification.md#31-missing-stored-task) · [32 Changed store](verification.md#32-changed-store)

[33 Changed filesystem](verification.md#33-changed-filesystem) · [34 Change during proof](verification.md#34-change-during-proof) · [35 Change during use](verification.md#35-change-during-use) · [36 Stale request](verification.md#36-stale-request)

## Progress

- [x] Record immutable inputs, wait without dispatch, and prove one matching version.
- [x] Reproduce the two stale release states and verify both repairs.
- [x] Run the 23 original cases and 13 additional cases independently.
- [ ] Live fault validation remains with M2g. Choice resolution remains with M2e.
