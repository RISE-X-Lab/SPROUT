# Reproduce

Run from the repository root at this revision, on one machine with an unprivileged Linux user, Python 3.12 and PostgreSQL server tools. Tested with Python 3.12.3, pytest 9.2.0, Harbor 0.22.0, PostgreSQL 16.16, psycopg 3.3.10 and psycopg-pool 3.3.4. The code and tests are from [20d6000](https://github.com/RISE-X-Lab/SPROUT/commit/20d6000ad675f06ba9ac430b95046688af367465). Later documentation does not change these inputs.

Use a fresh checkout and a disposable environment without provider credentials. The example uses Ubuntu 24.04 with the Python venv package, standard PostgreSQL runtime libraries and package indexes already available. Download and extract tools locally if absent. No system service or elevated privilege is needed.

```bash
work=$(mktemp -d)
python3.12 -m venv "$work/venv"
. "$work/venv/bin/activate"
python3 -m pip install -e '.[harbor,dev]' -r sprout_ext/requirements.txt
( cd "$work" && apt-get download postgresql-16 shellcheck && for pkg in *.deb; do dpkg-deb -x "$pkg" tools; done )
export PATH="$work/tools/usr/lib/postgresql/16/bin:$work/tools/usr/bin:$PATH"
export HOME="$work/home" SPROUT_PODMAN_STORE="$work/no-store" SPROUT_PODMAN_BIN="$work/no-runtime"
mkdir -p "$HOME"
export LITELLM_LOCAL_MODEL_COST_MAP=True PYTEST_ADDOPTS=-rs
initdb --version
pg_ctl --version
```

Every command creates a fresh PostgreSQL cluster on a private Unix socket and checks that TCP listening is off. Each uses the shell task under `tests/fixtures/harbor/shell-task`, a scripted image resolver and a single worker enrollment. No provider, real bill, container or trainer is needed.

The default fixture uses a synthetic limit of 1 USD. Counts are mutually exclusive. Per-unit rates are 0.01 for ordinary input, 0.02 for ordinary output, 0.005 for cache and 0.03 for reasoning. A ceiling of 10 input and 10 output units costs 0.30. Cache and reasoning start at zero. The precision case supplies a separate two-dimensional tariff.

![Receipt inputs](input.svg)

The tests use real submission, claim, expiry and settlement transactions. The late case backdates an isolated lease and seals a different submitted task as a surrogate. It tests attribution across attempts, without selecting a winner for the same task. The concurrency case uses two connections under one authenticated worker. Forward counts refer to successful reservations, not network traffic.

Cases 28–37 use an append-only sequence of observations. The revision is its length. A retry with a revision acknowledges a saved decision. Without a revision the return value only reports a new write. Cases 33 and 35 stop and restart their private PostgreSQL server. The original fixture data remains in the same database.

Each output includes pytest's pass marker and elapsed time. The harness appends the exit code. Require one pass and exit 0 in every section. A skipped case supplies no evidence.

## 01 Convert once

**Question** — How much does a larger first request consume?

**Expected** — Replace 0.30 by 0.80, then reserve 0.20 for another call. Replaying a grant or call adds nothing.

**Command and observed output**
```bash
python3 -m pytest -q -s tests/extension/test_accounting.py::test_conversion
```
```text
confirmed=0 pending=0.300 available=0.700 frozen=False
confirmed=0 pending=0.800 available=0.200 frozen=False
confirmed=0 pending=1.000 available=0 frozen=False
hold=0.30 converted=0.80 increase=0.50 forwards=2 replay=0
.
1 passed in 1.06s
exit=0
```
**Decision** — Check the increase of 0.50, two forwards, and a final pending amount of 1.00.

## 02 Exhaustion

**Question** — What happens when a conversion, additional call or new claim exceeds the limit?

**Expected** — Keep the previous hold on failure. At the limit, reject further calls and roll back the new lease.

**Command and observed output**
```bash
python3 -m pytest -q -s tests/extension/test_accounting.py::test_exhaustion
```
```text
confirmed=0 pending=0.300 available=0.700 frozen=False
confirmed=0 pending=1.000 available=0 frozen=False
claim rolled back, denied forwards=0 retryable=false
.
1 passed in 0.99s
exit=0
```
**Decision** — Look for 0.30 then 1.00 pending, a rolled back claim and a nonretryable refusal.

## 03 Missing output

**Question** — Can a worker claim without a maximum output count?

**Expected** — Deny before issuing a grant.

**Command and observed output**
```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_bounds[output]'
```
```text
confirmed=0 pending=0 available=1 frozen=False
output blocked before grant
.
1 passed in 1.02s
exit=0
```
**Decision** — Check output blocked and a fully available dollar.

## 04 Missing input

**Question** — Can a worker claim without an input bound?

**Expected** — Refuse the incomplete ceiling.

**Command and observed output**
```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_bounds[input]'
```
```text
confirmed=0 pending=0 available=1 frozen=False
input blocked before grant
.
1 passed in 1.01s
exit=0
```
**Decision** — Check input blocked and zero pending.

## 05 Missing dimension

**Question** — Can the bound omit reasoning while the tariff includes it?

**Expected** — Require every priced dimension even when the maximum is zero.

**Command and observed output**
```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_bounds[extra]'
```
```text
confirmed=0 pending=0 available=1 frozen=False
extra blocked before grant
.
1 passed in 0.98s
exit=0
```
**Decision** — Check extra blocked and no attempt.

## 06 Negative count

**Question** — Can a negative cache quantity subsidize a request?

**Expected** — Reject negative unit counts.

**Command and observed output**
```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_bounds[negative]'
```
```text
confirmed=0 pending=0 available=1 frozen=False
negative blocked before grant
.
1 passed in 1.00s
exit=0
```
**Decision** — Check negative blocked and zero pending.

## 07 Float count

**Question** — Can a fractional count stand in for a token bound?

**Expected** — Require integer counts.

**Command and observed output**
```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_bounds[float]'
```
```text
confirmed=0 pending=0 available=1 frozen=False
float blocked before grant
.
1 passed in 1.06s
exit=0
```
**Decision** — Check float blocked and no grant.

## 08 Empty ceiling

**Question** — What if no next request is bounded?

**Expected** — Reject an empty map.

**Command and observed output**
```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_bounds[empty]'
```
```text
confirmed=0 pending=0 available=1 frozen=False
empty blocked before grant
.
1 passed in 1.08s
exit=0
```
**Decision** — Check empty blocked and zero pending.

## 09 Nonfinite count

**Question** — Does a nonfinite value count as a ceiling?

**Expected** — Reject the invalid output count.

**Command and observed output**
```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_bounds[nan]'
```
```text
confirmed=0 pending=0 available=1 frozen=False
nan blocked before grant
.
1 passed in 1.00s
exit=0
```
**Decision** — Check nan blocked and the dollar remains available.

## 10 Frozen tariff

**Question** — Can missing prices, a changed price, or a zero output ceiling authorize dispatch?

**Expected** — Reject the empty tariff, refuse a rewrite of the existing tariff, and deny a claim with zero maximum output.

**Command and observed output**
```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_bounds[tariff]'
```
```text
confirmed=0 pending=0 available=1 frozen=False
tariff blocked before grant
.
1 passed in 0.99s
exit=0
```
**Decision** — Check tariff blocked. All three operations must raise Denied.

## 11 Distinct charges

**Question** — Can three calls and six reports settle exactly once per call?

**Expected** — Join by attempt and call. Add 0.12 + 0.13 + 0.12 once each. The second call uses four distinct dimensions.

**Command and observed output**
```bash
python3 -m pytest -q -s tests/extension/test_accounting.py::test_receipts
```
```text
confirmed=0.370 pending=0 available=0.630 frozen=False
call 1=0.12 2=0.13 3=0.12 distinct=3 duplicates=3
.
1 passed in 1.04s
exit=0
```
**Decision** — Compare the independent sum of 0.37 to confirmed, with 0.63 available, three rows and no pending amount.

## 12 Conflict

**Question** — Can a different amount silently overwrite the first receipt?

**Expected** — Retain the booked 0.10 and protect 0.20. Accept only observed evidence for reconciliation.

**Command and observed output**
```bash
python3 -m pytest -q -s tests/extension/test_accounting.py::test_conflict
```
```text
confirmed=0.10 pending=0.200 available=0.700 frozen=False
confirmed=0.24 pending=0 available=0.76 frozen=False
quarantined=1 reconciled=1 rows=1
.
1 passed in 1.05s
exit=0
```
**Decision** — After choosing 0.24, one row remains and available rises to 0.76. Replaying either observation has no effect.

## 13 Child total

**Question** — Can a resumed trial total charge earlier steps again?

**Expected** — Reject both submissions of a child total.

**Command and observed output**
```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_unattributed[child_total]'
```
```text
confirmed=0 pending=0.300 available=0.700 frozen=False
child_total excluded twice
.
1 passed in 1.07s
exit=0
```
**Decision** — Check child_total excluded twice with 0.30 pending.

## 14 Cumulative usage

**Question** — Do repeated cumulative reports settle an individual call?

**Expected** — Reject both aggregate reports.

**Command and observed output**
```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_unattributed[cumulative]'
```
```text
confirmed=0 pending=0.300 available=0.700 frozen=False
cumulative excluded twice
.
1 passed in 0.97s
exit=0
```
**Decision** — Check cumulative excluded twice and no confirmed charge.

## 15 Raw event

**Question** — Can a raw gateway event act as a receipt?

**Expected** — Exclude the event even if it carries a number.

**Command and observed output**
```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_unattributed[gateway.raw]'
```
```text
confirmed=0 pending=0.300 available=0.700 frozen=False
gateway.raw excluded twice
.
1 passed in 0.98s
exit=0
```
**Decision** — Check gateway.raw excluded twice and 0.30 pending.

## 16 Tap event

**Question** — Can a tap duplicate a raw charge?

**Expected** — Exclude tap observations from settlement.

**Command and observed output**
```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_unattributed[tap]'
```
```text
confirmed=0 pending=0.300 available=0.700 frozen=False
tap excluded twice
.
1 passed in 1.04s
exit=0
```
**Decision** — Check tap excluded twice and zero confirmed.

## 17 Unknown zero

**Question** — Can zero computed without pricing make a forward free?

**Expected** — Reject both route estimates and retain exposure.

**Command and observed output**
```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_unattributed[route_zero]'
```
```text
confirmed=0 pending=0.300 available=0.700 frozen=False
route_zero excluded twice
.
1 passed in 1.04s
exit=0
```
**Decision** — Check route_zero excluded twice and 0.30 pending.

## 18 Late usage

**Question** — Where does a late cost go after expiry and a later sealed outcome?

**Expected** — Keep 0.30 pending, book 0.15 on the sealed surrogate, then add 0.10 against the original attempt.

**Command and observed output**
```bash
python3 -m pytest -q -s tests/extension/test_accounting.py::test_unknown_and_late
```
```text
confirmed=0 pending=0.300 available=0.700 frozen=False
confirmed=0.15 pending=0.300 available=0.550 frozen=False
confirmed=0.250 pending=0 available=0.750 frozen=False
expired pending=0.30 sealed surrogate=0.15 original late=0.10
.
1 passed in 1.08s
exit=0
```
**Decision** — Check 0.25 confirmed, 0 pending and 0.75 available. Both attempts have one call with the same call ID.

## 19 Overage

**Question** — What if a provider confirms 1.25 against a limit of 1.00?

**Expected** — Keep all 1.25, freeze the account and refuse new dispatch and claims.

**Command and observed output**
```bash
python3 -m pytest -q -s tests/extension/test_accounting.py::test_overage
```
```text
confirmed=1.25 pending=0 available=0 frozen=True
excess=0.25 additional forwards=0
.
1 passed in 1.14s
exit=0
```
**Decision** — Check frozen=True, zero available and an excess of 0.25.

## 20 Local insertion

**Question** — Does an inserted reply consume the next paid call?

**Expected** — Record one zero-cost local row with no upstream calls. Return the unconverted hold only when closing the attempt.

**Command and observed output**
```bash
python3 -m pytest -q -s tests/extension/test_accounting.py::test_local
```
```text
confirmed=0 pending=0.300 available=0.700 frozen=False
confirmed=0 pending=0 available=1 frozen=False
inserted=1 upstream=0 unused hold released once
.
1 passed in 1.08s
exit=0
```
**Decision** — Check 0.30 pending before close and 1.00 available after close. A second close has no effect.

## 21 Unresolved forward

**Question** — Does a missing receipt after dispatch release funds?

**Expected** — Keep exposure across reopen. Reject an incomplete usage report and an unreserved call ID.

**Command and observed output**
```bash
python3 -m pytest -q -s tests/extension/test_accounting.py::test_unresolved
```
```text
confirmed=0 pending=0.300 available=0.700 frozen=False
no receipt after dispatch, reopen retained pending
.
1 passed in 1.10s
exit=0
```
**Decision** — Check 0.30 pending with no confirmed charge.

## 22 Concurrent conversions

**Question** — Can two connections both enlarge their own 0.30 hold to 0.60?

**Expected** — Serialize conversions on the shared account. Allow one enlargement while retaining the other original hold.

**Command and observed output**
```bash
python3 -m pytest -q -s tests/extension/test_accounting.py::test_concurrent
```
```text
confirmed=0 pending=0.900 available=0.100 frozen=False
connections=2 holds=0.60 requests=2 admitted=1 denied=1
.
1 passed in 1.15s
exit=0
```
**Decision** — Check two distinct connections, one success, one denial and 0.90 pending.

## 23 Store outage

**Question** — Can a caller forward if the store is unavailable?

**Expected** — A closed store must fail before a send can be authorized.

**Command and observed output**
```bash
python3 -m pytest -q -s tests/extension/test_accounting.py::test_store_down
```
```text
store closed forwards=0
.
1 passed in 1.11s
exit=0
```
**Decision** — Check zero forwards after the store closes.

## 24 Exact amounts

**Question** — Does settlement preserve tiny prices even when the original rate map changes?

**Expected** — Use the frozen per-unit price of 10 to the power of minus 29 and sum three units exactly.

**Command and observed output**
```bash
python3 -m pytest -q -s tests/extension/test_accounting.py::test_exact
```
```text
confirmed=0.00000000000000000000000000003 available=0.99999999999999999999999999997
.
1 passed in 1.16s
exit=0
```
**Decision** — Check both decimal strings. Their sum must be exactly one dollar.

## 25 Expired hold

**Question** — Does an unused hold disappear at expiry?

**Expected** — Keep it until explicit reconciliation proves that the lease ended without conversion.

**Command and observed output**
```bash
python3 -m pytest -q -s tests/extension/test_accounting.py::test_expired_hold
```
```text
confirmed=0 pending=0.300 available=0.700 frozen=False
confirmed=0 pending=0 available=1 frozen=False
expired unconverted hold retained until explicit reconciliation
.
1 passed in 1.12s
exit=0
```
**Decision** — Check 0.30 pending before reconciliation, then zero. A live or repeated release fails.

## 26 Provider identity

**Question** — Can another provider request settle a pending receipt?

**Expected** — Quarantine a changed request ID and retain 0.30 pending until a trusted decision.

**Command and observed output**
```bash
python3 -m pytest -q -s tests/extension/test_accounting.py::test_conflicting_identity
```
```text
confirmed=0 pending=0.300 available=0.700 frozen=False
confirmed=0.09 pending=0 available=0.91 frozen=False
differing provider reference quarantined, adjudicated charge=0.09
.
1 passed in 1.13s
exit=0
```
**Decision** — Check zero confirmed before selection and 0.09 afterward, with 0.91 available.

## 27 Smaller request

**Question** — Can a smaller request return funds without exposing a different account?

**Expected** — Deny an incomplete request, replace 0.30 by 0.04 and reject a receipt addressed to another account.

**Command and observed output**
```bash
python3 -m pytest -q -s tests/extension/test_accounting.py::test_smaller
```
```text
confirmed=0 pending=0.300 available=0.700 frozen=False
confirmed=0 pending=0.040 available=0.960 frozen=False
confirmed=0 pending=0.040 available=0.960 frozen=False
incomplete request denied, smaller bound returned 0.26, cross-account receipt denied
.
1 passed in 1.00s
exit=0
```
**Decision** — Check that 0.26 returns to available and the wrong account stays untouched.

## 28 F1 lost reply

**Question** — Can a replay of the first decision clear a later dispute?

**Expected** — Preserve 0.12 confirmed and 0.18 pending after a late 0.29 report. Deny the 0.85 request before and after the retry.

**Command and observed output**
```bash
python3 -m pytest -q -s tests/extension/test_accounting.py::test_lost_reply
```
```text
confirmed=0.12 pending=0.180 available=0.700 frozen=False
old replay changed=False pending=0.180 available=0.700 denied 0.85=True
confirmed=0.12 pending=0.180 available=0.700 frozen=False
.
1 passed in 1.21s
exit=0
```
**Decision** — Check changed=False, available 0.70 and denied 0.85=True. The call count stays at one.

## 29 Amount race

**Question** — What if another connection submits a late amount while an earlier write retries?

**Expected** — The reporting transaction locks the account first. The retry must leave the new conflict open.

**Command and observed output**
```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_interleaved_dispute[write-amount]'
```
```text
amount connections=2 conflict True pending 0.180 retry result False
confirmed=0.12 pending=0.180 available=0.700 frozen=False
.
1 passed in 0.98s
exit=0
```
**Decision** — Check two connections, pending 0.18 and a false write result.

## 30 Identity race

**Question** — Can a changed provider reference be dismissed by a stale write?

**Expected** — A different request ID must leave the charge in dispute even without an amount.

**Command and observed output**
```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_interleaved_dispute[write-identity]'
```
```text
identity connections=2 conflict True pending 0.180 retry result False
confirmed=0.12 pending=0.180 available=0.700 frozen=False
.
1 passed in 1.05s
exit=0
```
**Decision** — Check two connections, conflict True and available 0.70.

## 31 Amount acknowledgement

**Question** — Does confirming an earlier revision imply that a new amount was resolved?

**Expected** — Return the original acknowledgement without touching the later dispute.

**Command and observed output**
```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_interleaved_dispute[ack-amount]'
```
```text
amount connections=2 conflict True pending 0.180 retry result True
confirmed=0.12 pending=0.180 available=0.700 frozen=False
.
1 passed in 1.10s
exit=0
```
**Decision** — Check a true return alongside an open conflict, pending 0.18 and a blocked 0.85 request.

## 32 Identity acknowledgement

**Question** — Can an acknowledged decision clear a later reference conflict on a second connection?

**Expected** — Only confirm the saved choice for revision 2. Leave the changed reference at revision 3 unresolved.

**Command and observed output**
```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_interleaved_dispute[ack-identity]'
```
```text
identity connections=2 conflict True pending 0.180 retry result True
confirmed=0.12 pending=0.180 available=0.700 frozen=False
.
1 passed in 1.09s
exit=0
```
**Decision** — Check a true return, conflict True and available 0.70.

## 33 Restart and retry

**Question** — Does replay after a PostgreSQL restart prevent the fresh decision?

**Expected** — Restart after accepting 0.12. Deliver 0.29, replay the old write and the receipt, then choose the new amount.

**Command and observed output**
```bash
python3 -m pytest -q -s tests/extension/test_accounting.py::test_restart_dispute
```
```text
after restart fresh applied True confirmed 0.29
.
1 passed in 1.53s
exit=0
```
**Decision** — Check the fresh write succeeds and confirms 0.29.

## 34 Hold guards

**Question** — Can replaying a receipt or releasing a hold remove a dispute?

**Expected** — Refuse live and expired release of an already converted hold. A duplicate observation must have no effect.

**Command and observed output**
```bash
python3 -m pytest -q -s tests/extension/test_accounting.py::test_hold_guard
```
```text
confirmed=0.12 pending=0.180 available=0.700 frozen=False
duplicate observation, live release and expired release preserve dispute
.
1 passed in 1.02s
exit=0
```
**Decision** — Check pending 0.18 and available 0.70 after all three operations.

## 35 Durable acknowledgement

**Question** — Can the caller recover the original result after losing the acknowledgement and restarting PostgreSQL?

**Expected** — A replay at revision 2 must return the original success. Selecting another receipt for that revision must fail. Revision 3 must still be independently decidable.

**Command and observed output**
```bash
python3 -m pytest -q -s tests/extension/test_accounting.py::test_versioned_acknowledgement
```
```text
restart revision=2 first=True replay=True pending=0.18 available=0.70
revision=3 confirmed=0.29 pending=0 old and current acknowledgements stable
.
1 passed in 1.38s
exit=0
```
**Decision** — Check first=True and replay=True with 0.18 pending. After choosing 0.29 at revision 3, both acknowledgements remain stable.

## 36 Uncommitted stale decision

**Question** — What if the reconciler reviewed two records but a third arrived before it committed?

**Expected** — Reject the uncommitted revision 2 decision. A duplicate report must leave revision 3 unchanged. A fresh review may choose an earlier observation.

**Command and observed output**
```bash
python3 -m pytest -q -s tests/extension/test_accounting.py::test_reviewed_evidence
```
```text
confirmed=0.10 pending=0.200 available=0.700 frozen=False
confirmed=0.12 pending=0 available=0.88 frozen=False
uncommitted revision 2 refused, revision 3 chose the earlier 0.12 receipt
.
1 passed in 0.96s
exit=0
```
**Decision** — Check 0.20 pending until revision 3 explicitly selects 0.12, then zero pending.

## 37 Earlier high charge

**Question** — How does a reconciler choose an earlier receipt when three prices disagree?

**Expected** — Refuse an unversioned choice of the middle observation. Permit it after review of all three. Book the full overage and freeze the account.

**Command and observed output**
```bash
python3 -m pytest -q -s tests/extension/test_accounting.py::test_earlier_charge
```
```text
confirmed=0.10 pending=0.55 available=0.35 frozen=False
confirmed=0.65 pending=0 available=0 frozen=True
revision=3 selected earlier 0.65, excess frozen, duplicate receipts=3
.
1 passed in 0.96s
exit=0
```
**Decision** — Check 0.55 pending before the decision, then 0.65 confirmed, frozen True and three harmless duplicate observations.
