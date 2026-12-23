# M3a · Continue a search or compare strategies

## What Changed

A researcher could label a submission with a search ID, but the label alone did not recover a tree or separate two strategies. [Searches](../../../../sprout_ext/search.py) now connects that submission to a funded search in the Run Store.

- **Continue** reopens one ID. B can select A’s accepted step 1, branch from it and read the resulting parent edge. The same account goes from 0.90 available to 0.85.
- **Compare** takes one snapshot of the accepted result IDs and their immutable edges. Two fresh searches start at the same fork with 0.80 each in the example. Later baseline completions and sibling results stay out of both the candidate list and direct reads.
- **Account** reports actual charges and pending holds separately. A delayed receipt changes the originating strategy’s spend even after a successful retry.

![Continuation and isolated comparison](context.svg)

This implements [ADR-0019 UC-7 / C9](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md) with a scripted fixture and real PostgreSQL. [ADR-0023](https://github.com/RISE-X-Lab/SPROUT/blob/e9f3725277834cfe821daa281c03494eafd279c0/docs/decisions/0023-one-machine-validation.md) governs live evidence. This slice has no live run.

## Invariants

1. One search uses one ledger account. Reopening allocates nothing.
2. One SQL statement captures membership for both strategies. The revision holds references to accepted attempts. Original edges, histories and charges stay in place.
3. Task digests include message, model, run options and content. Both sides inherit the same digest list, rates and initial fork. The first binding must use that fork.
4. Only frozen or own results can supply a parent or sample. The stored fork must match the uploaded origin at every generation.
5. The experiment total sums each participating account once, including later activity in the original search. Pending amounts reduce availability but stay outside confirmed spend.

![Frozen task set and comparison inputs](input.svg)

## Quick Demo

From the repository root, use Python 3.13 with the Harbor and dev extras, `sprout_ext/requirements.txt` and PostgreSQL server binaries on PATH. See [Reproduce](verification.md#reproduce) for setup. The input is a bundled shell task, two strategies and four scripted calls, including one timeout and retry. No external credentials are needed.

```bash
python3 -m pytest -q -s tests/extension/test_search.py::test_costs
```

```text
shared=0.10 A=0.13 B=0.04 B.pending=0.20 calls=1+1+2 total=SQL=0.27  <-- new: hold shown separately
shared=0.10 A=0.13 B=0.11 B.pending=0 calls=1+1+2 total=SQL=0.34  <-- new: late receipt on B only
.
1 passed in 1.65s
exit=0
```

A and B are strategy labels. Amounts are simulated USD. SQL denotes an independent sum of ledger calls grouped by account. The arrows and exit line are annotations. Per-call diagnostics are omitted. The retry and original attempt account for two B calls, even after receipt replay.

![PostgreSQL charges and the research view before consumer delivery](flow.svg)

## Integration

After installing the submission, lease, worker and history schemas, provision the baseline account with `Ledger.open`. Call `initialize_searches(store)` once. Use the existing experiment’s submitter and reader sessions. The following excerpt assumes an accepted baseline result with a captured step 1 and a matching submitted template.

```python
api = Searches(service, experiment)
state = api.reopen(reader, baseline)
fork = api.parent(reader, baseline, result_id, 1)
a, b = api.compare(writer, baseline, fork, Decimal("0.80"))
task = submit(service, writer, experiment, key, bundle, options=RootOptions(search=b))
api.bind(writer, b, task.task_id, fork)
worker = api.recovery(b, admit, ceiling)
```

For a new baseline call `api.create(writer, baseline, (template_task_id,))` before binding its first root with `fork=None`. Dispatch through the returned funded recovery object with the worker’s existing input checks. Read `reopen(...).results` for candidates, `lookup` for a specific edge, `sample` for scoped C8 history and `costs(reader)` for the experiment report. [The fixture](../../../../tests/extension/test_search.py) shows the full sequence.

## Verification

- [Continue the same search](verification.md#continue-the-same-search)
- [Freeze membership once](verification.md#freeze-membership-once)
- [Start at the agreed fork](verification.md#start-at-the-agreed-fork)
- [Bind two inputs](verification.md#bind-two-inputs)
- [Deny sibling access](verification.md#deny-sibling-access)
- [Reject incorrect admission](verification.md#reject-incorrect-admission)
- [Reject changed bytes](verification.md#reject-changed-bytes)
- [Withhold a conflicting journal](verification.md#withhold-a-conflicting-journal)
- [Reject invalid comparisons](verification.md#reject-invalid-comparisons)
- [Reconcile the retry](verification.md#reconcile-the-retry)

[Checks and revisions](checks.md) · [Individual outputs](transcripts.txt)

## Limits

The caller is a trusted Run Store component. It must supply the intended search ID on every operation. Experiment credentials alone do not create separate strategy principals. Existing experiment-wide readers remain available to the coordinator. The external request boundary and reconnect proof belong to M3c.

The tests exercise funded claims, scripted HTTP responses, uploaded journals and accepted results. They do not restore a live checkpoint or test provider billing. Worker admission still needs local parent proof. Scoped history export stops before consumer delivery, acknowledgment or training.

## Progress

- [x] Implement continuation, comparison and scoped reads.
- [x] Exercise ten isolated scenarios and reconcile calls with SQL.
- [ ] Independent reproduction.
