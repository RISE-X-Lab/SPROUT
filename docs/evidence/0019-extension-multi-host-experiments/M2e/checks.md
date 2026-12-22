# Regression history

Run these selections from the root using the [private environment](verification.md#reproduce). The excerpts omit paths and stack traces. Counts overlap. The PR records complete checks on the final revision.

## Third round

[Second review](https://github.com/RISE-X-Lab/SPROUT/pull/37#issuecomment-7947315579) found the cross-step failure on [97b79ab](https://github.com/RISE-X-Lab/SPROUT/commit/97b79ab82a101786730c1dced5051eb993c8dd7a). A parent input is keyed by attempt and step, while the trial is shared by the whole attempt. Both cleanup queries selected only the initiating input.

[425c3c2](https://github.com/RISE-X-Lab/SPROUT/commit/425c3c26aaaca08f2e5e6f7b69943fd91a11c292) added the two-step fixture and external-process observations. Run this selection on both revisions.

```bash
python3 -m pytest -q -s tests/extension/test_missing_parent.py -k 'trial_steps or external_survivor'
echo "exit=$?"
```

Red excerpts show the stale step 2 release. The snapshot control and two observations of surviving resources already matched the agreed behavior.

```text
trial step1 needs_choice step2 released late waiting_for_parent unrelated released calls=0 charges=0 leases=0
Finterrupted step1 waiting_for_parent step2 released late waiting_for_parent unrelated released calls=0 charges=0 leases=0
Fsnapshot step1 needs_choice step2 released late waiting_for_parent unrelated released calls=0 charges=0 leases=0
2 failed, 3 passed, 27 deselected in 4.39s
exit=1
```

[5728727](https://github.com/RISE-X-Lab/SPROUT/commit/572872723ebb14407abb01e4762d4cb654b904cb) locks matching inputs by step before changing branches. Late dependencies inherit the recorded reason. Single-snapshot operations stay local to one step.

```text
trial step1 needs_choice step2 needs_choice late needs_choice unrelated released calls=0 charges=0 leases=0
reason=deleted trial decisions=cancel,replace,root
historical_records=2 calls=0 charges=0 leases=0
.interrupted step1 waiting_for_parent step2 waiting_for_parent late waiting_for_parent unrelated released calls=0 charges=0 leases=0
before use step1 and step2 report trial path, no loss reason
historical_records=2 calls=0 charges=0 leases=0
.snapshot step1 needs_choice step2 released late waiting_for_parent unrelated released calls=0 charges=0 leases=0
historical_records=2 calls=0 charges=0 leases=0
.external directory handle remains open, links=0
known limitation needs_choice deleted trial calls=0 charges=0 leases=0
.external hard links restored verified input
known limitation needs_choice deleted trial calls=0 charges=0 leases=0
.
5 passed, 27 deselected in 4.37s
exit=0
```

See [trial](verification.md#f4-trial-removal), [interruption](verification.md#f4-interrupted-trial) and [snapshot](verification.md#f4-single-snapshot) for independent runs.

## Known limitation (F5)

When the trusted owner completes cleanup and the original directory is removed, the system records `needs_choice` with reason `deleted trial` even if an external process keeps a directory handle open or retains hard links to the files. The managed directory can disappear while its contents remain recoverable elsewhere. The hard-link example creates the links **after** entry checks. Links already present on protected files at entry fail the existing inspection. These observations document a limitation. They provide no guarantee of erasure or detection of surviving copies.

The review probes originally expected waiting without a reason. The accepted decision keeps the observed loss status. See [open handle](verification.md#f5-open-directory) and [hard links](verification.md#f5-retained-files) for the measured outcomes.

## First review regressions

At [d8e352f](https://github.com/RISE-X-Lab/SPROUT/commit/d8e352f884b96171f714159b2e4a6ac35a54ce6c) the [reviewer](https://github.com/RISE-X-Lab/SPROUT/pull/37#issuecomment-7945929188) found three new failures. The witness checked only the former name, updated only one branch and returned on error before retiring the release. The initial pin still blocked use.

[397979d](https://github.com/RISE-X-Lab/SPROUT/commit/397979d25e4ba83ffff7188c5f4ea9725bdf4690) added the regressions on the combined tree with [M2c](https://github.com/RISE-X-Lab/SPROUT/commit/1f2c372c6c279386ed7d7efbaf3f04452b36a3ee). The first selection ran before adding the eleventh case to this test commit.

```bash
python3 -m pytest -q -s tests/extension/test_missing_parent.py -k 'staging or shared_loss or cleanup_failure or loss_restart'
```

```text
trial same inode needs_choice deleted trial reproof False
Fsnapshot same inode needs_choice deleted snapshot reproof False
Fsnapshot needs_choice released None calls=0 charges=0 leases=0
10 failed, 16 deselected in 8.91s
exit=1
```

```bash
python3 -m pytest -q -s tests/extension/test_missing_parent.py -k lost_alternate
```

```text
E       Failed: DID NOT RAISE Rejected
1 failed, 26 deselected in 1.04s
exit=1
```

[8820573](https://github.com/RISE-X-Lab/SPROUT/commit/88205737fef1e01132df4e1a7865e6b8b5d94ea0) requires an unlinked original directory, stores loss against the input and blocks use before owner cleanup. Independent runs cover [F1](verification.md#f1-staged-trial), [F2](verification.md#f2-shared-snapshot) and [F3](verification.md#f3-interrupted-snapshot).

```bash
python3 -m pytest -q -s tests/extension/test_missing_parent.py
```

```text
27 passed in 24.78s
exit=0
```

The unchanged review reproducer went from three failures to three passes. Its separate diagnostic controls assert the original observations. Four of five now fail by design. They expect a restored trial to stay blocked, a shared branch to reject cancellation and two unavailable inputs to stay released. The outside-rename control still passes. These diagnostics are separate from the repository suite.

## Historical baseline

### Choices and loss reports

[236cb9c](https://github.com/RISE-X-Lab/SPROUT/commit/236cb9c67bc485f443671355df44d0823feddd2b) added the first 14 cases on the merged baseline. The adapter lacked the deletion witness and report. The enrollment denial had no message.

```bash
python3 -m pytest -q -s tests/extension/test_missing_parent.py
```

```text
E       AttributeError: 'Parents' object has no attribute 'describe'
E       AttributeError: 'Parents' object has no attribute 'witness_deletion'
14 failed in 11.54s
exit=1
```

[72b1f96](https://github.com/RISE-X-Lab/SPROUT/commit/72b1f96d0dbf65a5cf320c364cf49093b5a01f2e) added a session change during inspection and checked the underlying queue. The first local draft returned terminal status but left the pending flag set on all three paths.

```bash
python3 -m pytest -q -s tests/extension/test_missing_parent.py -k 'test_resolve or session_race'
```

```text
E           assert (True,) == (False,)
3 failed, 1 passed, 11 deselected in 3.57s
exit=1
```

[facf06c](https://github.com/RISE-X-Lab/SPROUT/commit/facf06cd705b43b472efaf3bc15ced4a15663965) clears the flag in the receipt transaction and checks both sessions around local inspection. The complete file then passed.

```text
15 passed in 12.57s
exit=0
```

### Durable mismatch details

[3f97115](https://github.com/RISE-X-Lab/SPROUT/commit/3f97115d2f87f37a67d6df65e900d33e366884e2) tested the reader separately from the worker exception. The positive control counted an eligible scripted dispatch, but the reader lacked both mismatch fields.

```bash
python3 -m pytest -q -s tests/extension/test_missing_parent.py -k 'identity or control'
```

```text
E       AssertionError: assert () == ('store id', 'filesystem')
1 failed, 1 passed, 14 deselected in 1.99s
exit=1
```

[548f633](https://github.com/RISE-X-Lab/SPROUT/commit/548f6332434466170ce79a691661f539cdeca982) stores failed checks for the matching version. This was the initial 16-case implementation, before the first review.

```bash
python3 -m pytest -q -s tests/extension/test_missing_parent.py
```

```text
16 passed in 14.41s
exit=0
```
