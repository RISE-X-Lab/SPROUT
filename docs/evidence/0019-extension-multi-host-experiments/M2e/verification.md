# Reproduce

Run from the SPROUT root at this PR revision. The individual runs used [548f633](https://github.com/RISE-X-Lab/SPROUT/commit/548f6332434466170ce79a691661f539cdeca982) on 2026-12-22. The following evidence commit changes documentation only. The comparison baseline [36decac](https://github.com/RISE-X-Lab/SPROUT/commit/36decac6c08ca9140afd63e923adb6692928cf9d) includes M2a history and M2b parent verification.

Use unprivileged Linux, Python 3.12.3, PostgreSQL 16.16 server tools on PATH, psycopg 3.3.10, pytest 9.2.0 and Harbor 0.22.0. Use private local storage supporting hard links and advisory locks. Start with a fresh environment.

```bash
test "$(id -u)" -ne 0
python3.12 -m venv ../m2e-venv
source ../m2e-venv/bin/activate
python3 -m pip install -e '.[harbor,dev]' -r sprout_ext/requirements.txt
export LITELLM_LOCAL_MODEL_COST_MAP=True
unset SPROUT_M1H_CONFIG
initdb --version
pg_ctl --version
```

Each case starts its own [private cluster](../../../../tests/extension/conftest.py) on a Unix socket with TCP disabled. The [fixture](../../../../tests/extension/test_missing_parent.py) submits the shell task twice and seals two results. It uploads five events for the original, including one scripted call and a step 1 checkpoint. The alternate has step 2. Only temporary copies are removed. Files and database transactions are real. Volume identities, read-only observations, provider calls and charges are scripted.

The probes attempt real worker claims on the named branches and check the lease table. Each grant would record one simulated call at 0.25 units. Counts exclude baseline setup and historical events. The last test checks the counter with an independent eligible task. No budget ledger or actual provider runs. Each section requires one pass, no skip and exit 0. Times vary.

![Inputs and checks](input.svg)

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
1 passed in 1.00s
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
1 passed in 1.02s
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
1 passed in 1.01s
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
1 passed in 0.97s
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
1 passed in 0.98s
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
1 passed in 0.99s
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
1 passed in 0.98s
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
1 passed in 0.97s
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
1 passed in 1.01s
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
1 passed in 0.99s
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
1 passed in 0.96s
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
1 passed in 0.96s
exit=0
```

**How to check** · The blocked probe stays at zero. The control records one scripted call worth 0.25 fixture units. No provider receives a request.
