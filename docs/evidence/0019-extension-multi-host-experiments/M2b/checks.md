# Verification record

## Local results

The [reviewed version](https://github.com/RISE-X-Lab/SPROUT/commit/41db699822226a0cf4444abee63d08a232795379) passed the original 23 cases. The [first review](https://github.com/RISE-X-Lab/SPROUT/pull/35#issuecomment-7943037936) identified two stale releases. The [test-only commit](https://github.com/RISE-X-Lab/SPROUT/commit/a7def4852094a8d00df3b4e47829ef1c4b41e6ea) reproduced both. The [correction](https://github.com/RISE-X-Lab/SPROUT/commit/9fee4335e5c3cb38e4019783321ced14a5d54b75) passed those regressions and two further missing-data checks.

| Command | Passed | Failed | Errors | Skipped | Exit |
| --- | ---: | ---: | ---: | ---: | ---: |
| `python3 -m pytest -qs tests/extension/test_recovery.py` | 36 | 0 | 0 | 0 | 0 |
| `python3 -m pytest -q tests/extension/test_sessions.py` | 10 | 0 | 0 | 0 | 0 |
| `./gate/run.sh` | 7 | 0 | 0 | 0 | 0 |
| `python3 ops/contracts/ci_check.py --slot harbor` | 100 | 0 | 0 | 0 | 0 |

The [review script](https://github.com/RISE-X-Lab/SPROUT/pull/35#issuecomment-7943037936) went from three failures and two passes to five passes. The individual cases use real PostgreSQL on a private Unix socket. The 23 original checks still pass.

## Red and green

Use the [reproduction setup](verification.md#reproduce). Each historical comparison requires the indicated revision in a disposable checkout. The excerpts omit tracebacks. The first failure concerns status at 0, 300 and 600 seconds. The second concerns a single changed byte in the stored task. The old version returned step 2 after the original bytes were restored.

### Before the correction

At `a7def48` the code under test is unchanged from `41db6998`. The restart and local repair controls passed. Nine checks failed.

```text
python3 -m pytest -qs --tb=short tests/extension/test_recovery.py -k 'restart or repair or changed_store_registration or bundle_race or stale_refusal'
same 0 released 1
same 300 released 1
same 600 released 1
.rotated 0 released 1
rotated 300 released 1
rotated 600 released 1
Fremoved 0 released 1
removed 300 released 1
removed 600 released 1
Fverifier 0 released 1
verifier 300 released 1
verifier 600 released 1
Fstored refusals=2 released 1 old step 2
Flocal refusals=2 waiting_for_parent 2 old step None
fresh proof step=2
9 failed, 2 passed, 23 deselected in 8.79s
exit=1
```

### After the correction

At `9fee433` the same selection also includes the missing verifier and missing task checks. Compare [F1](verification.md#25-f1-rotated-enrollment) and [F2](verification.md#29-f2-stored-digest) independently. A healthy restart still retains the previous release. Repair now requires a fresh proof.

```text
python3 -m pytest -qs --tb=short tests/extension/test_recovery.py -k 'restart or repair or changed_store_registration or bundle_race or stale_refusal'
same 0 released 1
same 300 released 1
same 600 released 1
.rotated 0 waiting_for_parent 2
rotated 300 waiting_for_parent 2
rotated 600 waiting_for_parent 2
new session and proof required, step=2
.removed 0 waiting_for_parent 2
removed 300 waiting_for_parent 2
removed 600 waiting_for_parent 2
new session and proof required, step=2
.verifier 0 waiting_for_parent 2
verifier 300 waiting_for_parent 2
verifier 600 waiting_for_parent 2
new session and proof required, step=2
.missing_verifier 0 waiting_for_parent 2
missing_verifier 300 waiting_for_parent 2
missing_verifier 600 waiting_for_parent 2
new session and proof required, step=2
.stored refusals=2 waiting_for_parent 2 old step None
fresh proof step=2
.local refusals=2 waiting_for_parent 2 old step None
fresh proof step=2
.missing refusals=2 waiting_for_parent 2 old step None
fresh proof step=2
.store_id changed, old proof invalid, reverified version=2
.filesystem changed, old proof invalid, reverified version=2
.proof changed during inspection, starts=0 waiting_for_parent 1
.use changed during inspection, starts=0 waiting_for_parent 2
.stale version denied, current proof intact, step=2
.
13 passed, 23 deselected in 10.72s
exit=0
```

## External review comparison

Run the shell block from the linked review in each checkout. It creates independent temporary fixtures. The reviewer script is unchanged. The following summaries show the controls and both faults.

```text
same True released 1
.rotated False released 1
Fremoved False released 1
Flocal task content waiting_for_parent 2
.stored stored bundle digest mismatch released 1
3 failed, 2 passed in 4.08s
exit=1
```
```text
same True released 1
.rotated False waiting_for_parent 2
.removed False waiting_for_parent 2
.local task content waiting_for_parent 2
.stored stored bundle digest mismatch waiting_for_parent 2
.
5 passed in 4.41s
exit=0
```

## Regression excerpts

The [manual](verification.md#reproduce) records the output of each of the 36 scenarios in isolation. Run the following commands from the repository root.

```text
python3 -m pytest -qs tests/extension/test_recovery.py
36 passed in 29.51s
exit=0

python3 -m pytest -q tests/extension/test_sessions.py
10 passed in 9.82s
exit=0

python3 ops/contracts/ci_check.py --slot harbor
100 checks, 0 failures, 0 skipped
exit=0
```

The PR reports the full `python3 -m pytest -q` regression and the remote CI run for the published head. Live Podman and live worker checks require separate infrastructure and do not count as passes here.
