# M2e · Decide what to do when a parent is lost

## What Changed

Previously, a researcher could confirm loss but had no way to resolve the waiting branch. The Run Store now shows the original result, failed checks, loss reason and decision through `Parents.describe()`. A missing file keeps the branch waiting. A witnessed deletion or separate submitter confirmation opens three choices through `Parents.resolve()`.

Cancel for free, choose a verified alternate result and step, or authorize a fresh root with an explicit budget. One decision wins. Repeating it returns the same receipt. The old lineage remains readable even after the trial directory disappears.

This is a Python adapter tested on one machine with one worker. The root receipt records an authorization for later funding. It cannot trigger paid execution. No new network endpoint, live disconnect, model call or training is included.

[ADR-0019 UC-4 / C5](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md) · [ADR-0021 D3](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md) · [ADR-0023](https://github.com/RISE-X-Lab/SPROUT/blob/e9f3725277834cfe821daa281c03494eafd279c0/docs/decisions/0023-one-machine-validation.md)

![A lost checkpoint and three available decisions](context.svg)

## Invariants

1. A matching display name grants no authority. Check enrollment, session, store and filesystem.
2. Silence and failed inspection leave work blocked. Only confirmed loss opens a choice.
3. Keep the original parent immutable. Validate a replacement under the local pin and require fresh proof before use.
4. Lock the branch and store one receipt with the authenticated submitter. Reject conflicting choices.
5. A root requires a finite positive decimal budget. It inherits no snapshot and has no claim authority.

![Database transaction and the future training boundary](flow.svg)

## Quick Demo

Run from the SPROUT root on unprivileged Linux with Python 3.12, PostgreSQL server tools on PATH, `.[harbor,dev]` and `sprout_ext/requirements.txt` installed. Each command starts a private Unix-socket cluster and uses temporary shell task inputs. The first removes three inputs and confirms loss separately.

```bash
python3 -m pytest -q -s tests/extension/test_missing_parent.py::test_absence
echo "exit=$?"
```

```text
missing=config,snapshot,sidecar waiting_for_parent calls=0 charges=0 leases=0  <-- new: absence blocks proof
submitter confirmed permanent loss needs_choice history=5 calls=0 charges=0 leases=0  <-- new: confirmation opens the choice
.
1 passed in 1.01s
exit=0
```

The second creates a separate loss and selects a verified result at step 2. It replays the request, checks the actor and rejects a conflicting decision.

```bash
python3 -m pytest -q -s 'tests/extension/test_missing_parent.py::test_resolve[replace]'
echo "exit=$?"
```

```text
before needs_choice history=5 step=1 calls=0 charges=0 leases=0  <-- new: original step 1 remains readable
after replace step 2 budget None actor=verified receipts=1 history=5 calls=0 charges=0 leases=0  <-- new: one linked branch after replay
.
1 passed in 0.99s
exit=0
```

The `<-- new:` notes are annotations. History counts uploaded journal events. Receipts count decisions. Calls and charges come from a scripted dispatcher that tries to claim the affected work. The independent control records one simulated call on an eligible root. No money changes hands.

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

`witness_deletion()` wraps an existing trusted owner's deletion under the exclusive store pin. The caller performs the removal. The adapter checks the original input and verifies disappearance under the same containing directory. A missed operation, interrupted witness or external move requires separate confirmation via `confirm_loss()` after the researcher establishes permanent loss. The lock assumes cooperating writers.

The original attempt and run identify the stream for [History.read and History.export](../../../../sprout_ext/history.py). The last failed inspection is available on the report. Successful proof clears those issues. A new run cannot guarantee the old snapshot.

## Verification

[Reproduce](verification.md#reproduce) · [Individual transcripts](transcripts.txt) · [Red and green checks](checks.md)

- [Snapshot deletion](verification.md#snapshot-deletion) · [Trial deletion](verification.md#trial-deletion) · [Absence and confirmation](verification.md#absence-and-confirmation)
- [Enrollment mismatch](verification.md#enrollment-mismatch) · [Unproven loss](verification.md#unproven-loss) · [Cancel](verification.md#cancel)
- [Alternate parent](verification.md#alternate-parent) · [Funded root request](verification.md#funded-root-request) · [Alternate refusals](verification.md#alternate-refusals)
- [Authorization gates](verification.md#authorization-gates) · [Cancel concurrency](verification.md#cancel-concurrency) · [Replace concurrency](verification.md#replace-concurrency)
- [Root concurrency](verification.md#root-concurrency) · [Mixed concurrency](verification.md#mixed-concurrency) · [Session rotation](verification.md#session-rotation)
- [Counter control](verification.md#counter-control)

## Progress

- [x] Verify missing inputs, identity refusals and retained history.
- [x] Exercise each choice, retries, concurrent submissions and the scripted counter in 16 isolated cases.
- [ ] Connect funds and claims in M2c and M2f. Collect live fault evidence in M2g.
