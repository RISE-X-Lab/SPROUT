# M2e · Decide what to do when a parent is lost

## What Changed

A researcher who loses a checkpoint can now read the original result, see the failed checks and choose what happens to each dependent branch. Use `Parents.describe()` for the report and `Parents.resolve()` for the decision.

Previously, removing a trial through step 1 could leave step 2 marked as released even though both steps needed the same directory. `Parents.witness_deletion()` now locks the registered inputs of the sealed attempt in step order. It retires their releases before trial cleanup. After completed removal, every affected branch, including a later arrival, sees `deleted trial`. If cleanup is interrupted, existing branches wait with specific issues. Removing only one snapshot leaves other steps usable.

Cancel for free, choose a verified alternate result and step, or authorize a fresh root with an explicit budget. One decision wins per branch. Repeating it returns the same receipt. The old lineage remains readable even after the trial directory disappears.

This is a Python adapter tested on one machine with one worker. The root receipt records an authorization for later funding. It cannot trigger paid execution. No new network endpoint, live disconnect, model call or training is included.

[ADR-0019 UC-4 / C5](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md) · [ADR-0021 D3](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md) · [ADR-0023](https://github.com/RISE-X-Lab/SPROUT/blob/e9f3725277834cfe821daa281c03494eafd279c0/docs/decisions/0023-one-machine-validation.md)

![Trial removal, interruption and snapshot removal](context.svg)

## Invariants

1. A matching display name grants no authority. Check enrollment, session, store and filesystem.
2. Trial cleanup covers every registered step. Snapshot cleanup covers only its own step. Silence and failed inspection leave work blocked. Confirmed loss opens a separate choice for each dependent, including later arrivals.
3. Keep the original parent immutable. Validate a replacement under the local pin and require fresh proof before use.
4. Lock the branch and store one receipt with the authenticated submitter. Reject conflicting choices.
5. A root requires a finite positive decimal budget. It inherits no snapshot and has no claim authority.

![Database transaction and the future training boundary](flow.svg)

## Quick Demo

From the SPROUT root use unprivileged Linux, Python 3.13, PostgreSQL server tools on PATH and a local filesystem with hard links and advisory locks. Install `.[harbor,dev]` and `sprout_ext/requirements.txt`. Each command creates a private Unix-socket cluster and disposable files.

First release two steps from the same sealed trial, remove the trial and add a late step 2 branch.

```bash
python3 -m pytest -q -s 'tests/extension/test_missing_parent.py::test_trial_steps[trial]'
echo "exit=$?"
```

```text
trial step1 needs_choice step2 needs_choice late needs_choice unrelated released calls=0 charges=0 leases=0
reason=deleted trial decisions=cancel,replace,root  <-- new: three branches can decide independently
historical_records=2 calls=0 charges=0 leases=0
.
1 passed in 1.03s
exit=0
```

Repeat with a fresh trial and remove only snapshot 1.

```bash
python3 -m pytest -q -s 'tests/extension/test_missing_parent.py::test_trial_steps[snapshot]'
echo "exit=$?"
```

```text
snapshot step1 needs_choice step2 released late waiting_for_parent unrelated released calls=0 charges=0 leases=0
historical_records=2 calls=0 charges=0 leases=0  <-- new: step 2 stays released and the late branch can prove
.
1 passed in 1.01s
exit=0
```

The `<-- new:` comments are annotations. `late` is the new step 2 branch before proof. `historical_records` counts previously uploaded scripted calls. Calls and charges measure new simulated dispatches after real claim attempts. The independent control records one scripted call on an eligible task. No money changes hands.

![Shared files, distinct snapshots and surviving handles](input.svg)

## Integration

Call `install(store)` from [parents.py](../../../../sprout_ext/parents.py) after worker initialization. It upgrades existing parent tables and adds the receipt table. The [executable examples](../../../../tests/extension/test_missing_parent.py) use the same session roles as M2b. In a trusted adapter with a reader, submitter and worker session, select one verified replacement as follows.

```python
report = parents.describe(reader_token, branch)
if report.status.state == "needs_choice":
    receipt = await parents.resolve(
        submitter_token,
        branch,
        report.status.version,
        "replace",
        parent_id=chosen_input,
        step=2,
        worker_token=worker_token,
        local=local,
    )
```

Use the ID from `Parents.record()` for the chosen sealed result and step. For cancellation use `"cancel"` alone. For a new root use `"root", budget=Decimal("12.3401")`. Save the version with the request for retries. The root task ID lives in the receipt linked to the original branch. The replacement task ID identifies a new waiting dependency. Neither creates a pollable root.

`witness_deletion()` wraps a trusted owner's cleanup under an exclusive store lock. Before yielding the target, the adapter opens the verified directory and retires active releases. Normal return signals the owner's completion. The original directory must also have zero links, its name must be absent and its containing directory unchanged. A linked directory under a different name leaves work waiting. On interruption, the owner must propagate the error.

After restoration use the current version from `describe()` for fresh proof. If loss is permanent, the submitter can use `confirm_loss()` instead. The Run Store serializes loss and new dependencies on the same input. Confirmed loss excludes the input from replacement. Existing decisions remain final.

## Known limitation (F5)

When the trusted owner completes cleanup and the original directory is removed, the system records `needs_choice` with reason `deleted trial` even if an external process keeps a directory handle open or retains hard links to the files. The managed directory can disappear while its contents remain recoverable elsewhere. The hard-link example creates the links **after** entry checks. Links already present on protected files at entry fail the existing inspection. These observations document a limitation. They provide no guarantee of erasure or detection of surviving copies.

The lock assumes cooperating writers. There is no filesystem watcher. External changes become visible on inspection. Filesystems that cannot show zero links require separate confirmation. The checks establish removal of the managed directory, without making claims about backups.

The original attempt and run identify the stream for [History.read and History.export](../../../../sprout_ext/history.py). The last failed inspection is available on the report. Successful proof clears those issues. A new run cannot guarantee the old snapshot.

## Verification

[Reproduce](verification.md#reproduce) · [Individual transcripts](transcripts.txt) · [Red and green checks](checks.md)

- [F4 trial removal](verification.md#f4-trial-removal) · [F4 interrupted trial](verification.md#f4-interrupted-trial) · [F4 single snapshot](verification.md#f4-single-snapshot)
- [F5 open directory](verification.md#f5-open-directory) · [F5 retained files](verification.md#f5-retained-files)
- [Snapshot deletion](verification.md#snapshot-deletion) · [Trial deletion](verification.md#trial-deletion) · [Absence and confirmation](verification.md#absence-and-confirmation)
- [Enrollment mismatch](verification.md#enrollment-mismatch) · [Unproven loss](verification.md#unproven-loss) · [Cancel](verification.md#cancel)
- [Alternate parent](verification.md#alternate-parent) · [Funded root request](verification.md#funded-root-request) · [Alternate refusals](verification.md#alternate-refusals)
- [Authorization gates](verification.md#authorization-gates) · [Cancel concurrency](verification.md#cancel-concurrency) · [Replace concurrency](verification.md#replace-concurrency)
- [Root concurrency](verification.md#root-concurrency) · [Mixed concurrency](verification.md#mixed-concurrency) · [Session rotation](verification.md#session-rotation)
- [Counter control](verification.md#counter-control) · [F1 staged trial](verification.md#f1-staged-trial) · [F1 staged snapshot](verification.md#f1-staged-snapshot)
- [F2 shared snapshot](verification.md#f2-shared-snapshot) · [F2 shared trial](verification.md#f2-shared-trial) · [F2 shared confirmation](verification.md#f2-shared-confirmation)
- [F3 interrupted snapshot](verification.md#f3-interrupted-snapshot) · [F3 interrupted trial](verification.md#f3-interrupted-trial) · [F3 missing snapshot](verification.md#f3-missing-snapshot)
- [F3 missing trial](verification.md#f3-missing-trial) · [F2 database restart](verification.md#f2-database-restart) · [F2 lost alternate](verification.md#f2-lost-alternate)

## Progress

- [x] Verify missing inputs, identity refusals and retained history.
- [x] Exercise each choice, retries, concurrent submissions and the scripted counter across 32 isolated cases, including two observations of the F5 limitation.
- [ ] Connect authorized requests to funding in M2f. Collect live fault evidence in M2g.
