# Reproduce

Run from the repository root in a clean checkout of this PR on one machine. Use an unprivileged Linux environment with Python, venv, PostgreSQL server tools (`initdb` and `pg_ctl` on PATH) and Unix sockets. The full gate also needs ShellCheck. The local run used Python 3.13.13, PostgreSQL 16.16, psycopg 3.3.10, psycopg-pool 3.3.4, pytest 9.2.0, Harbor 0.22.0 and HTTPX 0.28.1.

```bash
work=$(mktemp -d)
python3 -m venv "$work/venv"
. "$work/venv/bin/activate"
python3 -m pip install -e '.[harbor,dev]' -r sprout_ext/requirements.txt
export HOME="$work/home" SPROUT_PODMAN_BIN="$work/no-runtime" SPROUT_PODMAN_STORE="$work/no-store"
mkdir -p "$HOME"
unset SPROUT_M1H_CONFIG
export PYTEST_ADDOPTS=-rs LITELLM_LOCAL_MODEL_COST_MAP=True
initdb --version
pg_ctl --version
```

Use the [implementation](https://github.com/RISE-X-Lab/SPROUT/blob/108d4f7298f244d635d0e8ac502dac4f197ea557/sprout_ext/worker.py) at [108d4f72](https://github.com/RISE-X-Lab/SPROUT/commit/108d4f7298f244d635d0e8ac502dac4f197ea557) or the PR head with the same code. Every command starts independently. Database cases create a disposable PostgreSQL cluster with TCP disabled and a fresh temporary socket directory. Process-only cases need no database. The task input is `tests/fixtures/harbor/shell-task` with frozen scripted settings. A trusted callback supplies a step identity for parent comparisons. No model, production credentials or real containers participate.

Amounts are synthetic USD. The initial ceiling uses ten inputs at 0.01 each and ten outputs at 0.02 each. Cache and reasoning units are zero. Ledger cases use independent call IDs. The in-memory meter script labels its attempt A and generates a fresh call ID. ACK means acknowledgment. Timings and opaque IDs vary. The shell records pytest's exit code. Require exactly one pass, zero skips and exit 0 each time. The dot is pytest progress.

## 01 Lost renewal

**Question** — Can a committed renewal outlive its reply?

**Expected** — Refuse replacement at 600 and issue a different token at 630. Replaying a pull returns that grant. Deliver both complete streams and replay both reports.

**Run and observe**

```bash
python3 -m pytest -q -s tests/extension/test_fencing.py::test_lost_reply
echo "exit=$?"
```

```text
initial expiry=600 committed expiry=630 reclaim@600=no reclaim@630=yes
generations=1,2 token=fresh winner=2 archived=1 old exports=0 winning records=1
.
1 passed in 0.98s
exit=0
```

**Decide** — Check the two expiries, one archived output, one winning record and zero old exports. The old stream fails the same acceptance check used for parent traversal.

## 02 Attempt limit

**Question** — Can a sequence of confirmed infrastructure faults spend a fourth hold?

**Expected** — Close each of three generations to writes, preserving each log. End at exhausted even with funds left.

**Run and observe**

```bash
python3 -m pytest -q -s tests/extension/test_fencing.py::test_funded_limit
echo "exit=$?"
```

```text
faults=3 generations=1,2,3 retired writes=0 attempts=3 fourth=denied state=exhausted
.
1 passed in 1.05s
exit=0
```

**Decide** — Look for three generations and no fourth grant.

## 03 Frozen inputs

**Question** — Can missing inputs or a changed parent authorize replacement?

**Expected** — Refuse a closed admission gate, an absent parent, another step and changed request bytes.

**Run and observe**

```bash
python3 -m pytest -q -s tests/extension/test_fencing.py::test_input_gate
echo "exit=$?"
```

```text
closed gate, absent parent, different step and changed request denied before grant
.
1 passed in 0.96s
exit=0
```

**Decide** — Only the initial generation may remain in the reader view.

## 04 Concurrent reports

**Question** — Can independent pulls or terminal writers create two results?

**Expected** — Race two fresh requests, then race zero and one rewards on the replacement. Reject a forged token.

**Run and observe**

```bash
python3 -m pytest -q -s tests/extension/test_fencing.py::test_race
echo "exit=$?"
```

```text
two pulls → one replacement, two outcomes → one winner and one archive, forged report rejected
.
1 passed in 1.09s
exit=0
```

**Decide** — Both races have a single winner. The conflicting report remains archived. Either reward may win.

## 05 Zero reward

**Question** — Does a valid zero score cause a retry?

**Expected** — Seal the result as unsuccessful with a finished task.

**Run and observe**

```bash
python3 -m pytest -q -s 'tests/extension/test_fencing.py::test_outcomes[completed-0-None-unsuccessful]'
echo "exit=$?"
```

```text
worker=completed reward=0 exception=None cause=unsuccessful state=finished attempts=1
.
1 passed in 0.95s
exit=0
```

**Decide** — Check the unsuccessful cause and a single attempt.

## 06 Configuration

**Question** — How does a configuration fault surface?

**Expected** — Block the task and preserve the ValueError and log.

**Run and observe**

```bash
python3 -m pytest -q -s 'tests/extension/test_fencing.py::test_outcomes[configuration-None-ValueError-configuration]'
echo "exit=$?"
```

```text
worker=configuration reward=None exception=ValueError cause=configuration state=blocked attempts=1
.
1 passed in 1.07s
exit=0
```

**Decide** — Read configuration and blocked together.

## 07 No verdict

**Question** — Can a missing verdict count as infrastructure failure?

**Expected** — Hold the task for inspection without a retry.

**Run and observe**

```bash
python3 -m pytest -q -s 'tests/extension/test_fencing.py::test_outcomes[unknown-None-None-ambiguous]'
echo "exit=$?"
```

```text
worker=unknown reward=None exception=None cause=ambiguous state=blocked attempts=1
.
1 passed in 0.95s
exit=0
```

**Decide** — Check ambiguous and one attempt.

## 08 Contradictory verdict

**Question** — Can a transport failure override a positive verifier score?

**Expected** — Block the conflicting report.

**Run and observe**

```bash
python3 -m pytest -q -s 'tests/extension/test_fencing.py::test_outcomes[infrastructure-1-ConnectionError-ambiguous]'
echo "exit=$?"
```

```text
worker=infrastructure reward=1 exception=ConnectionError cause=ambiguous state=blocked attempts=1
.
1 passed in 0.93s
exit=0
```

**Decide** — Check reward 1 and ConnectionError together with ambiguous.

## 09 Mislabelled configuration

**Question** — Does the worker label alone decide eligibility?

**Expected** — Treat ValueError as configuration even with an infrastructure label.

**Run and observe**

```bash
python3 -m pytest -q -s 'tests/extension/test_fencing.py::test_outcomes[infrastructure-None-ValueError-configuration]'
echo "exit=$?"
```

```text
worker=infrastructure reward=None exception=ValueError cause=configuration state=blocked attempts=1
.
1 passed in 0.92s
exit=0
```

**Decide** — Check configuration and blocked.

## 10 Exception with reward

**Question** — Does a positive reward erase an exception?

**Expected** — Keep RuntimeError visible and block the task.

**Run and observe**

```bash
python3 -m pytest -q -s 'tests/extension/test_fencing.py::test_outcomes[completed-1-RuntimeError-ambiguous]'
echo "exit=$?"
```

```text
worker=completed reward=1 exception=RuntimeError cause=ambiguous state=blocked attempts=1
.
1 passed in 0.94s
exit=0
```

**Decide** — Check ambiguous with one attempt.

## 11 Reported denial

**Question** — Does an explicit budget stop retry automatically?

**Expected** — Close the attempt at budget exhaustion.

**Run and observe**

```bash
python3 -m pytest -q -s 'tests/extension/test_fencing.py::test_outcomes[budget-None-None-budget]'
echo "exit=$?"
```

```text
worker=budget reward=None exception=None cause=budget state=budget_exhausted attempts=1
.
1 passed in 0.93s
exit=0
```

**Decide** — Check the budget cause and absence of a replacement.

## 12 Insufficient funds

**Question** — Can a retry overbook a pending request?

**Expected** — Leave 0.80 pending and refuse another 0.30 under a 1.00 limit. Keep the stop after a smaller receipt arrives.

**Run and observe**

```bash
python3 -m pytest -q -s tests/extension/test_fencing.py::test_budget
echo "exit=$?"
```

```text
limit=1.00 pending=0.80 required=0.30 replacement denied even after late settlement
.
1 passed in 0.94s
exit=0
```

**Decide** — Confirm the second pull also fails and only one generation exists.

## 13 Late charge

**Question** — What happens to an unknown charge after a replacement wins?

**Expected** — Retain 0.30 pending, settle 0.15 on the winner and apply the late 0.10 once on the old call.

**Run and observe**

```bash
python3 -m pytest -q -s tests/extension/test_fencing.py::test_late_charge
echo "exit=$?"
```

```text
original pending=0.30 winner=0.15 late=0.10 duplicate=0 confirmed=0.25 available=0.75
.
1 passed in 0.94s
exit=0
```

**Decide** — Compare 0.25 confirmed and 0.75 available against the two distinct calls.

## 14 Unconfirmed handback

**Question** — Can a fault release a live lease without a confirmed return?

**Expected** — Deny writes immediately and keep the task held until PostgreSQL expiry.

**Run and observe**

```bash
python3 -m pytest -q -s tests/extension/test_fencing.py::test_unacknowledged
echo "exit=$?"
```

```text
fault closed writes immediately, no clean handback, replacement waited for server expiry
.
1 passed in 0.95s
exit=0
```

**Decide** — Look for the blocked write and deferred replacement. The test advances expiry in the private database.

## 15 Lost ownership

**Question** — Does an invalid reply extend local execution?

**Expected** — Accept the fresh send only. Signal ownership loss with a live process that ignores termination.

**Run and observe**

```bash
python3 -m pytest -q -s tests/extension/test_fencing.py::test_isolation
echo "exit=$?"
```

```text
heartbeat=30 isolation=540 lease=600 old and expired ACK ignored
ownership lost: admission closed group forced down and container confirmed before expiry
.
1 passed in 2.28s
exit=0
```

**Decide** — Check the deadlines, forced shutdown and verification marker. The assertions compare monotonic group and cleanup times with expiry.

## 16 Missing acknowledgment

**Question** — Does a stalled worker loop need to poll before stopping?

**Expected** — Use a 65 second grant with the standard 60 second margin. Wait for the supervisor report without polling the lease.

**Run and observe**

```bash
python3 -m pytest -q -s tests/extension/test_fencing.py::test_timeout
echo "exit=$?"
```

```text
short grant=65 missing ACK deadline=send+5 group and container stopped within margin=60
.
1 passed in 6.22s
exit=0
```

**Decide** — Check group and container substitute confirmation between seconds 5 and 65.

## 17 Worker death

**Question** — Can shutdown finish after abrupt worker exit?

**Expected** — Exit the worker without cleanup. Its independent supervisor should detect socket closure and stop the child.

**Run and observe**

```bash
python3 -m pytest -q -s tests/extension/test_fencing.py::test_worker_exit
echo "exit=$?"
```

```text
worker exited without teardown, supervisor confirmed group and container exit
.
1 passed in 1.63s
exit=0
```

**Decide** — Require the persisted receipt and the separate cleanup marker.

## 18 Uncertain cleanup

**Question** — Does an unsuccessful cleanup command block a second forward?

**Expected** — Forward once to an in-memory script. Return exit 1 from cleanup and retry through the existing meter route.

**Run and observe**

```bash
python3 -m pytest -q -s tests/extension/test_fencing.py::test_uncertain
echo "exit=$?"
```

```text
attempt=A call=ba5f988d01dd422e9d45fa5f37375c61 reserved=0.200
cleanup unconfirmed, attempt blocked, forwards before=1 after=0 replacements=0
.
1 passed in 2.43s
exit=0
```

**Decide** — Require one original forward, none after the stop and no replacement.

## 19 Clean return

**Question** — Can a confirmed shutdown make the next attempt eligible immediately?

**Expected** — Stop twice with no clock change. Keep the original parent and both directories.

**Run and observe**

```bash
python3 -m pytest -q -s tests/extension/test_fencing.py::test_handback
echo "exit=$?"
```

```text
confirmed handback: two fresh directories, same frozen parent, unused holds=0
.
1 passed in 3.64s
exit=0
```

**Decide** — Check two paths, two confirmed receipts and no unused hold.

## 20 Renewal rejection

**Question** — Can a rejected owner publish when admission later recovers?

**Expected** — Drop a committed reply, replay sequence 1, reject the next renewal and restore the gate.

**Run and observe**

```bash
python3 -m pytest -q -s tests/extension/test_fencing.py::test_heartbeat
echo "exit=$?"
```

```text
lost ACK kept deadline, sequence=1 replayed, rejection stopped group, post-stop output archived
.
1 passed in 2.29s
exit=0
```

**Decide** — The initial timeout leaves the deadline unchanged and the rejected execution produces audit output only.

## 21 Local dispatch

**Question** — Can the meter rely solely on a renewable server token?

**Expected** — Close the supervisor while the server still accepts renewal. Use the per-attempt meter admission gate.

**Run and observe**

```bash
python3 -m pytest -q -s tests/extension/test_fencing.py::test_local_dispatch
echo "exit=$?"
```

```text
server lease still renewable, local admission closed before settlement, forwards=0
.
1 passed in 2.27s
exit=0
```

**Decide** — Zero forwards despite a successful server renewal isolates the local decision.

## 22 Automatic heartbeat

**Question** — Can a clean exit race the last heartbeat?

**Expected** — Shorten the loop interval to 0.05 seconds for a 0.3 second command. Preserve the terminal zero score even when the supervisor exits during renewal.

**Run and observe**

```bash
python3 -m pytest -q -s tests/extension/test_fencing.py::test_monitor
echo "exit=$?"
```

```text
short heartbeat loop renewed, clean group exit, unsuccessful=1 infrastructure=0
.
1 passed in 1.51s
exit=0
```

**Decide** — Require a positive stored heartbeat sequence, a confirmed clean stop and only the unsuccessful count.
