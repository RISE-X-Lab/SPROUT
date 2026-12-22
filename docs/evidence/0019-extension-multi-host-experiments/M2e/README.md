# M2e · Decide what to do when a parent is lost

## What Changed

A researcher who loses a checkpoint can now read the original result, see the failed checks and choose what happens to each dependent branch. Use `Parents.describe()` for the report and `Parents.resolve()` for the decision.

[First review](https://github.com/RISE-X-Lab/SPROUT/pull/37#issuecomment-7945929188) found that a staged rename could trigger permanent loss, a sibling could miss a deletion and interrupted cleanup could leave a stale release. The adapter now checks the original directory through an open handle, retires affected releases before cleanup and records confirmed loss against the parent input. Restoring a staged directory allows fresh proof. A missing input or interrupted cleanup leaves an itemized report before any attempt to use the parent.

Cancel for free, choose a verified alternate result and step, or authorize a fresh root with an explicit budget. One decision wins per branch. Repeating it returns the same receipt. The old lineage remains readable even after the trial directory disappears.

This is a Python adapter tested on one machine with one worker. The root receipt records an authorization for later funding. It cannot trigger paid execution. No new network endpoint, live disconnect, model call or training is included.

[ADR-0019 UC-4 / C5](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md) · [ADR-0021 D3](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md) · [ADR-0023](https://github.com/RISE-X-Lab/SPROUT/blob/e9f3725277834cfe821daa281c03494eafd279c0/docs/decisions/0023-one-machine-validation.md)

![Staging, interruption and verified deletion](context.svg)

## Invariants

1. A matching display name grants no authority. Check enrollment, session, store and filesystem.
2. Silence and failed inspection leave work blocked. Confirmed loss opens a separate choice for each dependent, including later arrivals.
3. Keep the original parent immutable. Validate a replacement under the local pin and require fresh proof before use.
4. Lock the branch and store one receipt with the authenticated submitter. Reject conflicting choices.
5. A root requires a finite positive decimal budget. It inherits no snapshot and has no claim authority.

![Database transaction and the future training boundary](flow.svg)

## Quick Demo

Run from the SPROUT root on unprivileged Linux with Python 3.12, PostgreSQL server tools on PATH, `.[harbor,dev]` and `sprout_ext/requirements.txt` installed. Each command starts a private Unix-socket cluster and uses temporary shell task inputs. First stage a trial directory under a different name. Restore it and prove the original branch again.

```bash
python3 -m pytest -q -s 'tests/extension/test_missing_parent.py::test_staging[trial]'
echo "exit=$?"
```

```text
trial same inode waiting_for_parent None reproof True  <-- new: no permanent loss after a rename
history=5 calls=0 charges=0 leases=0
.
1 passed in 1.03s
exit=0
```

Now remove a snapshot shared by two branches. Add one more dependent after the loss and choose independently for all three.

```bash
python3 -m pytest -q -s 'tests/extension/test_missing_parent.py::test_shared_loss[snapshot]'
echo "exit=$?"
```

```text
snapshot needs_choice needs_choice deleted snapshot calls=0 charges=0 leases=0  <-- new: both current branches see the loss
late=needs_choice decisions=cancel,replace,root unrelated=released calls=0 charges=0 leases=0
.
1 passed in 1.03s
exit=0
```

Finally interrupt cleanup after removing the snapshot. Read the issues before attempting to pin the parent for use.

```bash
python3 -m pytest -q -s 'tests/extension/test_missing_parent.py::test_cleanup_failure[interrupted-snapshot]'
echo "exit=$?"
```

```text
snapshot interrupted waiting_for_parent ('missing snapshot', 'snapshot cleanup interrupted') None  <-- new: release already retired
before pin both waiting, separate confirmation accepted calls=0 charges=0 leases=0
.
1 passed in 1.00s
exit=0
```

The `<-- new:` notes are annotations. History counts uploaded journal events. The two state names after the item label describe the two original branches. Calls and charges come from a scripted dispatcher that tries to claim the affected work. The independent control records one simulated call on an eligible root. No money changes hands.

![Original and alternate result inputs](input.svg)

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

The lock assumes cooperating writers. There is no filesystem watcher. External changes become visible on inspection. Filesystems that cannot show zero links require separate confirmation. The checks establish removal of the managed directory, without making claims about backups.

The original attempt and run identify the stream for [History.read and History.export](../../../../sprout_ext/history.py). The last failed inspection is available on the report. Successful proof clears those issues. A new run cannot guarantee the old snapshot.

## Verification

[Reproduce](verification.md#reproduce) · [Individual transcripts](transcripts.txt) · [Red and green checks](checks.md)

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
- [x] Exercise each choice, retries, concurrent submissions and the scripted counter in 27 isolated cases.
- [ ] Connect authorized requests to funding in M2f. Collect live fault evidence in M2g.
