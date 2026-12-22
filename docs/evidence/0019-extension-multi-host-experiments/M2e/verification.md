# Reproduce

Run from the SPROUT root at this PR revision. The individual runs used [5728727](https://github.com/RISE-X-Lab/SPROUT/commit/572872723ebb14407abb01e4762d4cb654b904cb) on 2026-12-22. The following evidence commit changes documentation only. The comparison baseline [1f2c372](https://github.com/RISE-X-Lab/SPROUT/commit/1f2c372c6c279386ed7d7efbaf3f04452b36a3ee) includes M2a history, M2b parent verification and M2c accounting.

Use unprivileged Linux, Python 3.13.13, PostgreSQL 16.16 server tools on PATH, psycopg 3.3.10, pytest 9.2.0 and Harbor 0.22.0. Use private local storage supporting hard links, advisory locks and zero link counts on removed open directories. Start with a fresh environment.

```bash
test "$(id -u)" -ne 0
python3.13 -m venv ../m2e-venv
source ../m2e-venv/bin/activate
python3 -m pip install -e '.[harbor,dev]' -r sprout_ext/requirements.txt
export LITELLM_LOCAL_MODEL_COST_MAP=True
unset SPROUT_M1H_CONFIG
initdb --version
pg_ctl --version
```

Each case starts its own [private cluster](../../../../tests/extension/conftest.py) on a Unix socket with TCP disabled. The [fixture](../../../../tests/extension/test_missing_parent.py) submits the shell task twice and seals two results. In the single-step cases it uploads five events for the original, including one scripted call and a step 1 checkpoint. The alternate has step 2. The F4 fixture registers two distinct snapshots on one sealed attempt and uploads seven events including two scripted calls. F5 uses an extra local process inside the disposable fixture. Only temporary copies are removed. Files and database transactions are real. Volume identities, read-only observations, provider calls and charges are scripted.

The probes attempt real worker claims on the named branches and check the lease table. Each grant would record one simulated call at 0.25 units. Counts exclude baseline setup and historical events. The counter control checks the counter with an independent eligible task. No budget ledger or actual provider runs. Each section requires one pass, no skip and exit 0. Times vary.

F1 stages an intact directory. F2 uses one registered input with multiple dependents, including a later arrival. F3 checks readers before a final use attempt. The restart case stops only its own disposable database. No live worker is required.

![Inputs and checks](input.svg)

## Known limitation (F5)

When the trusted owner completes cleanup and the original directory is removed, the system records `needs_choice` with reason `deleted trial` even if an external process keeps a directory handle open or retains hard links to the files. The managed directory can disappear while its contents remain recoverable elsewhere. The hard-link example creates the links **after** entry checks. Links already present on protected files at entry fail the existing inspection. These observations document a limitation. They provide no guarantee of erasure or detection of surviving copies.

## Snapshot deletion

**Question** · Does a witnessed snapshot deletion require a decision?

**Expected behavior** · Verify the existing step under the exclusive pin, remove the temporary snapshot and request proof again.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_missing_parent.py::test_deletion[snapshot]'
echo "exit=$?"
```

```text
deleted snapshot needs_choice history=5 step=1 calls=0 charges=0 leases=0
.
1 passed in 0.97s
exit=0
```

**How to check** · Look for deleted snapshot, needs_choice and five readable events. The old branch cannot release.

## Trial deletion

**Question** · Does the journal survive removal of the entire parent trial?

**Expected behavior** · Remove only the disposable trial under the owner pin. Read the original step and export its scripted call from PostgreSQL.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_missing_parent.py::test_deletion[trial]'
echo "exit=$?"
```

```text
deleted trial needs_choice history=5 step=1 calls=0 charges=0 leases=0
.
1 passed in 0.96s
exit=0
```

**How to check** · The reason must name the trial. Five events remain and the branch has no lease.

## Absence and confirmation

**Question** · Can a missing file alone trigger a paid decision?

**Expected behavior** · Remove the config, snapshot and sidecar outside the witness. Reject early cancellation. Confirm permanent loss separately as the submitter.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_missing_parent.py::test_absence
echo "exit=$?"
```

```text
missing=config,snapshot,sidecar waiting_for_parent calls=0 charges=0 leases=0
submitter confirmed permanent loss needs_choice history=5 calls=0 charges=0 leases=0
.
1 passed in 0.99s
exit=0
```

**How to check** · Compare the two states. Each missing item stays visible. Only the confirmation advances to needs_choice.

## Enrollment mismatch

**Question** · Can the same display label substitute for enrollment?

**Expected behavior** · Try a different worker principal against both adapter bindings with the original paths. Then change the enrolled store and filesystem IDs.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_missing_parent.py::test_identity
echo "exit=$?"
```

```text
same display label: installation mismatch denied; store id, filesystem rejected calls=0 charges=0 leases=0
.
1 passed in 0.95s
exit=0
```

**How to check** · Check the installation denial and both store fields. The test reads the two fields back as a reader. The invalid principal cannot write reports.

## Unproven loss

**Question** · Does leaving the target intact prove deletion?

**Expected behavior** · Exit the deletion context without removing the trial. Move it outside that operation and try ordinary proof.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_missing_parent.py::test_unproven
echo "exit=$?"
```

```text
unchanged=denied missing=trial path waiting_for_parent calls=0 charges=0 leases=0
.
1 passed in 0.96s
exit=0
```

**How to check** · The no-op fails. The missing trial path remains a waiting condition.

## Cancel

**Question** · Can the researcher stop for free?

**Expected behavior** · Confirm the loss, cancel twice, try a different decision and query the original history.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_missing_parent.py::test_resolve[cancel]'
echo "exit=$?"
```

```text
before needs_choice history=5 step=1 calls=0 charges=0 leases=0
after cancel step None budget None actor=verified receipts=1 history=5 calls=0 charges=0 leases=0
.
1 passed in 0.99s
exit=0
```

**How to check** · Expect one receipt without a replacement or budget. The old branch is cancelled with all five events and no charge.

## Alternate parent

**Question** · Can a different sealed result supply the chosen checkpoint?

**Expected behavior** · Choose the other registered result at step 2. Repeat the request, check the linked branch and prove its inputs anew.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_missing_parent.py::test_resolve[replace]'
echo "exit=$?"
```

```text
before needs_choice history=5 step=1 calls=0 charges=0 leases=0
after replace step 2 budget None actor=verified receipts=1 history=5 calls=0 charges=0 leases=0
.
1 passed in 0.98s
exit=0
```

**How to check** · The new branch references the alternate attempt at step 2. The original stays at step 1. Both probes show zero calls.

## Funded root request

**Question** · What does a fresh root authorization commit?

**Expected behavior** · Submit an exact decimal limit of 12.3401, repeat and try changing the amount. Verify the writer identity against the session.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_missing_parent.py::test_resolve[root]'
echo "exit=$?"
```

```text
before needs_choice history=5 step=1 calls=0 charges=0 leases=0
after root step None budget 12.3401 actor=verified receipts=1 history=5 calls=0 charges=0 leases=0
.
1 passed in 0.96s
exit=0
```

**How to check** · Check one receipt, the original amount and no inherited step. The new request cannot acquire a lease.

## Alternate refusals

**Question** · Which bad alternatives preserve the choice?

**Expected behavior** · Try a boolean step, wrong step, original input, unknown parent, writable snapshot and missing sidecar.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_missing_parent.py::test_alternate_checks
echo "exit=$?"
```

```text
invalid step, original, absent, writable, missing sidecar rejected receipts=0 calls=0 charges=0 leases=0
.
1 passed in 0.98s
exit=0
```

**How to check** · All six refusals leave zero receipts and no calls.

## Authorization gates

**Question** · Can a malformed or stale decision consume the choice?

**Expected behavior** · Try absent, nonpositive, nondecimal and nonfinite budgets, mixed fields, an unknown action, old version, wrong roles and superseded worker session.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_missing_parent.py::test_gate
echo "exit=$?"
```

```text
invalid budget, mixed choices, stale version, wrong role and stale session denied calls=0 charges=0 leases=0
.
1 passed in 0.97s
exit=0
```

**How to check** · Each request must fail. The reader still sees no receipt.

## Cancel concurrency

**Question** · What happens when three requests arrive together?

**Expected behavior** · Race three identical cancel requests. Synchronize three threads before they enter the adapter.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_missing_parent.py::test_once[cancel]'
echo "exit=$?"
```

```text
before calls=0 charges=0 leases=0
cancel requests=3 receipts=1 after calls=0 charges=0 leases=0
.
1 passed in 0.96s
exit=0
```

**How to check** · All three return the same receipt. The database contains one extra branch only if replacement won. Both probes stay at zero.

## Replace concurrency

**Question** · What happens when three requests arrive together?

**Expected behavior** · Race three identical replace requests. Synchronize three threads before they enter the adapter.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_missing_parent.py::test_once[replace]'
echo "exit=$?"
```

```text
before calls=0 charges=0 leases=0
replace requests=3 receipts=1 after calls=0 charges=0 leases=0
.
1 passed in 0.98s
exit=0
```

**How to check** · All three return the same receipt. The database contains one extra branch only if replacement won. Both probes stay at zero.

## Root concurrency

**Question** · What happens when three requests arrive together?

**Expected behavior** · Race three identical root requests. Synchronize three threads before they enter the adapter.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_missing_parent.py::test_once[root]'
echo "exit=$?"
```

```text
before calls=0 charges=0 leases=0
root requests=3 receipts=1 after calls=0 charges=0 leases=0
.
1 passed in 0.97s
exit=0
```

**How to check** · All three return the same receipt. The database contains one extra branch only if replacement won. Both probes stay at zero.

## Mixed concurrency

**Question** · What happens when three requests arrive together?

**Expected behavior** · Race cancel, replacement and root authorization. Synchronize three threads before they enter the adapter.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_missing_parent.py::test_once[mixed]'
echo "exit=$?"
```

```text
before calls=0 charges=0 leases=0
mixed requests=3 receipts=1 after calls=0 charges=0 leases=0
.
1 passed in 0.97s
exit=0
```

**How to check** · Exactly one succeeds. The other two are rejected. The database contains one extra branch only if replacement won. Both probes stay at zero.

## Session rotation

**Question** · What if the session changes during local inspection?

**Expected behavior** · Deny a premature decision. Confirm loss, then replace the authenticated worker session from the volume probe before commit.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_missing_parent.py::test_session_race
echo "exit=$?"
```

```text
premature choice denied session changed during proof receipts=0 calls=0 charges=0 leases=0
.
1 passed in 0.97s
exit=0
```

**How to check** · The stale proof creates no receipt. No lease or charge appears.

## Counter control

**Question** · Would the scripted counter detect a grant?

**Expected behavior** · Probe the blocked branch, then run the same dispatcher on a separately submitted eligible control.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_missing_parent.py::test_control
echo "exit=$?"
```

```text
blocked calls=0 charges=0 leases=0
independent control calls=1 scripted units=0.25
.
1 passed in 0.95s
exit=0
```

**How to check** · The blocked probe stays at zero. The control records one scripted call worth 0.25 fixture units. No provider receives a request.

## F1 staged trial

**Question** · Can a rename inside the deletion witness prove loss?

**Expected behavior** · Move the trial under the exclusive lock, return normally and restore the same inode. Prove again with the new waiting version.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_missing_parent.py::test_staging[trial]'
echo "exit=$?"
```

```text
trial same inode waiting_for_parent None reproof True
history=5 calls=0 charges=0 leases=0
.
1 passed in 0.98s
exit=0
```

**How to check** · The report must show waiting_for_parent, no permanent reason and an issue. Reproof succeeds, clears the issue and preserves all five events.

## F1 staged snapshot

**Question** · Can a rename inside the deletion witness prove loss?

**Expected behavior** · Move the snapshot under the exclusive lock, return normally and restore the same inode. Prove again with the new waiting version.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_missing_parent.py::test_staging[snapshot]'
echo "exit=$?"
```

```text
snapshot same inode waiting_for_parent None reproof True
history=5 calls=0 charges=0 leases=0
.
1 passed in 0.97s
exit=0
```

**How to check** · The report must show waiting_for_parent, no permanent reason and an issue. Reproof succeeds, clears the issue and preserves all five events.

## F2 shared snapshot

**Question** · Do current and future dependents see one loss but keep separate decisions?

**Expected behavior** · Delete the snapshot inside the witness. Check a waiting branch, a released sibling, a later branch and an unrelated released input. Cancel the first, replace the second and authorize a root for the third.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_missing_parent.py::test_shared_loss[snapshot]'
echo "exit=$?"
```

```text
snapshot needs_choice needs_choice deleted snapshot calls=0 charges=0 leases=0
late=needs_choice decisions=cancel,replace,root unrelated=released calls=0 charges=0 leases=0
.
1 passed in 0.99s
exit=0
```

**How to check** · Look for needs_choice on all three affected branches. Each receives a separate decision and the unrelated branch stays released. Neither probe grants a lease.

## F2 shared trial

**Question** · Do current and future dependents see one loss but keep separate decisions?

**Expected behavior** · Delete the trial inside the witness. Check a waiting branch, a released sibling, a later branch and an unrelated released input. Cancel the first, replace the second and authorize a root for the third.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_missing_parent.py::test_shared_loss[trial]'
echo "exit=$?"
```

```text
trial needs_choice needs_choice deleted trial calls=0 charges=0 leases=0
late=needs_choice decisions=cancel,replace,root unrelated=released calls=0 charges=0 leases=0
.
1 passed in 1.01s
exit=0
```

**How to check** · Look for needs_choice on all three affected branches. Each receives a separate decision and the unrelated branch stays released. Neither probe grants a lease.

## F2 shared confirmation

**Question** · Do current and future dependents see one loss but keep separate decisions?

**Expected behavior** · Confirm permanent loss as the submitter. Check a waiting branch, a released sibling, a later branch and an unrelated released input. Cancel the first, replace the second and authorize a root for the third.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_missing_parent.py::test_shared_loss[confirmation]'
echo "exit=$?"
```

```text
confirmation needs_choice needs_choice permanent loss confirmed calls=0 charges=0 leases=0
late=needs_choice decisions=cancel,replace,root unrelated=released calls=0 charges=0 leases=0
.
1 passed in 1.01s
exit=0
```

**How to check** · Look for needs_choice on all three affected branches. Each receives a separate decision and the unrelated branch stays released. Neither probe grants a lease.

## F3 interrupted snapshot

**Question** · What can a reader see before anyone tries to use the input?

**Expected behavior** · Remove the snapshot and raise an error inside the witness. Read both released branches immediately, deny cancellation and then separately confirm permanent loss.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_missing_parent.py::test_cleanup_failure[interrupted-snapshot]'
echo "exit=$?"
```

```text
snapshot interrupted waiting_for_parent ('missing snapshot', 'snapshot cleanup interrupted') None
before pin both waiting, separate confirmation accepted calls=0 charges=0 leases=0
.
1 passed in 0.96s
exit=0
```

**How to check** · Both reports must show waiting_for_parent at version 2 with an itemized issue and no permanent reason. The final confirmation must reach both dependents.

## F3 interrupted trial

**Question** · What can a reader see before anyone tries to use the input?

**Expected behavior** · Remove the trial and raise an error inside the witness. Read both released branches immediately, deny cancellation and then separately confirm permanent loss.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_missing_parent.py::test_cleanup_failure[interrupted-trial]'
echo "exit=$?"
```

```text
trial interrupted waiting_for_parent ('trial path', 'trial cleanup interrupted') None
before pin both waiting, separate confirmation accepted calls=0 charges=0 leases=0
.
1 passed in 0.98s
exit=0
```

**How to check** · Both reports must show waiting_for_parent at version 2 with an itemized issue and no permanent reason. The final confirmation must reach both dependents.

## F3 missing snapshot

**Question** · What can a reader see before anyone tries to use the input?

**Expected behavior** · Remove the snapshot before entering the witness and expect inspection to fail. Read both released branches immediately, deny cancellation and then separately confirm permanent loss.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_missing_parent.py::test_cleanup_failure[missing-snapshot]'
echo "exit=$?"
```

```text
snapshot missing waiting_for_parent ('unavailable checkpoint', 'missing snapshot', 'snapshot uuid') None
before pin both waiting, separate confirmation accepted calls=0 charges=0 leases=0
.
1 passed in 0.98s
exit=0
```

**How to check** · Both reports must show waiting_for_parent at version 2 with an itemized issue and no permanent reason. The final confirmation must reach both dependents.

## F3 missing trial

**Question** · What can a reader see before anyone tries to use the input?

**Expected behavior** · Remove the trial before entering the witness and expect inspection to fail. Read both released branches immediately, deny cancellation and then separately confirm permanent loss.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_missing_parent.py::test_cleanup_failure[missing-trial]'
echo "exit=$?"
```

```text
trial missing waiting_for_parent ('trial path',) None
before pin both waiting, separate confirmation accepted calls=0 charges=0 leases=0
.
1 passed in 0.98s
exit=0
```

**How to check** · Both reports must show waiting_for_parent at version 2 with an itemized issue and no permanent reason. The final confirmation must reach both dependents.

## F2 database restart

**Question** · Do the loss and the receipt survive an actual database restart?

**Expected behavior** · Confirm loss and authorize a root. Close the pool, stop the private cluster immediately, restart it, replay the request and queue another dependent.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_missing_parent.py::test_loss_restart
echo "exit=$?"
```

```text
database restarted receipt=unchanged decisions=1 late=needs_choice
.
1 passed in 1.38s
exit=0
```

**How to check** · The original receipt must match exactly. Count one decision in PostgreSQL and check the later branch needs a choice.

## F2 lost alternate

**Question** · Can a previously confirmed loss serve as a replacement when files still exist?

**Expected behavior** · Confirm loss of both original and alternate inputs. Try selecting the alternate at its registered step.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_missing_parent.py::test_lost_alternate
echo "exit=$?"
```

```text
confirmed lost alternate denied receipts=0 calls=0 charges=0 leases=0
.
1 passed in 0.97s
exit=0
```

**How to check** · Check the refusal, zero receipts and blocked claim. File presence cannot undo confirmed loss.

## F4 trial removal

**Question** · Does removing the shared trial through step 1 also reach step 2?

**Expected behavior** · Release both steps, remove the trial and queue a late step 2 branch. Read the same loss reason on all three. Cancel the first, replace the second and authorize a root on the third.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_missing_parent.py::test_trial_steps[trial]'
echo "exit=$?"
```

```text
trial step1 needs_choice step2 needs_choice late needs_choice unrelated released calls=0 charges=0 leases=0
reason=deleted trial decisions=cancel,replace,root
historical_records=2 calls=0 charges=0 leases=0
.
1 passed in 1.03s
exit=0
```

**How to check** · Look for three needs_choice states and deleted trial. The unrelated trial stays released. Two historical records export after the three separate decisions. Both claim probes stay at zero.

## F4 interrupted trial

**Question** · What do both readers see before anyone tries to use the missing trial?

**Expected behavior** · Interrupt cleanup after removing the directory. Check both releases immediately, then check a new step 2 dependency.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_missing_parent.py::test_trial_steps[interrupted]'
echo "exit=$?"
```

```text
interrupted step1 waiting_for_parent step2 waiting_for_parent late waiting_for_parent unrelated released calls=0 charges=0 leases=0
before use step1 and step2 report trial path, no loss reason
historical_records=2 calls=0 charges=0 leases=0
.
1 passed in 1.00s
exit=0
```

**How to check** · Both original branches must wait with a trial path issue and no loss reason. The late branch waits. The unrelated trial stays released and both records remain readable.

## F4 single snapshot

**Question** · Does deleting only the first checkpoint interrupt the second?

**Expected behavior** · Remove snapshot 1 while preserving the shared directory and snapshot 2. Queue another step 2 branch and prove it with its own snapshot.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_missing_parent.py::test_trial_steps[snapshot]'
echo "exit=$?"
```

```text
snapshot step1 needs_choice step2 released late waiting_for_parent unrelated released calls=0 charges=0 leases=0
historical_records=2 calls=0 charges=0 leases=0
.
1 passed in 1.01s
exit=0
```

**How to check** · Only step 1 needs a choice. The existing step 2 stays released and the later one waits until its proof succeeds. The test asserts the new proof and checks both historical records.

## F5 open directory

**Question** · Can a process retain an open handle after the owner removes the directory?

**Expected behavior** · Pass the directory descriptor to a child process and close the original descriptor. After normal cleanup, ask the child for the link count on its still-open descriptor.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_missing_parent.py::test_external_survivor[open]'
echo "exit=$?"
```

```text
external directory handle remains open, links=0
known limitation needs_choice deleted trial calls=0 charges=0 leases=0
.
1 passed in 0.96s
exit=0
```

**How to check** · A zero link count coexists with a working handle and deleted trial. A passing assertion reproduces this limitation. It does not establish that handles were closed.

## F5 retained files

**Question** · Can an external process preserve recoverable files during cleanup?

**Expected behavior** · After the trusted entry checks, create hard links in a separate temporary directory. Remove the trial, restore the saved files and verify the original input ID.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_missing_parent.py::test_external_survivor[hardlinks]'
echo "exit=$?"
```

```text
external hard links restored verified input
known limitation needs_choice deleted trial calls=0 charges=0 leases=0
.
1 passed in 0.98s
exit=0
```

**How to check** · Look for restored verified input alongside needs_choice and deleted trial. The successful restoration demonstrates the limitation. The recorded loss remains in force.
