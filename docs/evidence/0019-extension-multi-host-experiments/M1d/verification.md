# Reproduce

Start at the SPROUT root on PR #25 in a fresh Bash shell. These local cases ran on 2026-12-20 on Ubuntu 24.04 x86_64. [Measured source ac55b4d](https://github.com/RISE-X-Lab/SPROUT/tree/ac55b4d446aa05502dc2b8a9bd5eb57727501a69) includes [#24 at fbdfd96](https://github.com/RISE-X-Lab/SPROUT/tree/fbdfd96c3cfac15ea4f14d8e061bb8df96b6d24f). Later evidence changes leave the tested Python files unchanged.

Use a non-root account with Python 3.12 and venv, Ubuntu package indexes, PostgreSQL runtime libraries, Git and access to Python packages. Use a fresh private directory. No host installation, database account, provider key, registry pull or live Podman store is needed. Stop if the source check or server tools fail.

```bash
set -euo pipefail
test "$(id -u)" -ne 0
git diff --exit-code ac55b4d446aa05502dc2b8a9bd5eb57727501a69 -- sprout_ext tests/extension
sandbox=$(mktemp -d)
/usr/bin/python3.12 -m venv "$sandbox/venv"
source "$sandbox/venv/bin/activate"
python3 -m pip install -e '.[harbor,dev]' -r sprout_ext/requirements.txt
(
  cd "$sandbox"
  apt-get download postgresql-16 shellcheck
  dpkg-deb -x postgresql-16_*.deb tools
  dpkg-deb -x shellcheck_*.deb tools
)
export PATH="$sandbox/tools/usr/lib/postgresql/16/bin:$sandbox/tools/usr/bin:$PATH"
mkdir "$sandbox/home"
export HOME="$sandbox/home" SPROUT_PODMAN_BIN="$sandbox/no-bin" SPROUT_PODMAN_STORE="$sandbox/no-store"
export LITELLM_LOCAL_MODEL_COST_MAP=True PYTEST_ADDOPTS=-rs
initdb --version
pg_ctl --version
python3 --version
```

Observed versions include Python 3.12.3, PostgreSQL 16.16, psycopg and psycopg-binary 3.3.10, psycopg-pool 3.3.4, Harbor 0.22.0, HTTPX 0.28.1, pytest 9.2.0, Ruff 0.17.8, mypy 2.5.0 and ShellCheck 0.9.0.

Each command below starts a new [private cluster](../../../../tests/extension/conftest.py) on a temporary Unix socket with TCP disabled. Only that fixture creates roles, stops the server or interrupts its own connections. Each [case](../../../../tests/extension/test_claims.py) submits the bundled shell task using the M1c submitter in experiment study. The request key is root, the message is first and the model label is openai/scripted. The fixture pins a synthetic Python image digest. Worker A and worker B have distinct enrollment secrets. IDs and timings vary. A skip provides no evidence.

![Fixture and claim fields](input.svg)

## One winning claim

**Question** · Can A and B claim the same submitted task?

**Expected behavior** · Exactly one connection gets generation 1 for 600 seconds. The winner reads the original bytes and seals one result.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_claims.py::test_claim_race
echo "exit=$?"
```

```text
study/root task=04ca40de digest=sha256:0a17f7a7 connections=2
winner=A grants=1 generation=1 seconds=600 input=verified
reopen=queued,leased,finished receipts=1
.
1 passed in 0.96s
exit=0
```

**How to check** · Check connections=2 against grants=1. The reader sees all three states. Either identity can win.

## Lost replies and restart

**Question** · Does losing a committed reply change authority?

**Expected behavior** · Restart PostgreSQL after claim. Recover the same token and expiry. Concurrent copies of heartbeat 1 must extend only once.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_claims.py::test_reply_recovery
echo "exit=$?"
```

```text
restart=postgres claim=same renewal_connections=2 sequence=1 retries=stable older=denied
.
1 passed in 1.47s
exit=0
```

**How to check** · The test compares both grants and a later retry. A new number advances the lease. The old number then fails.

## Competing digests

**Question** · Can two independent connections seal different digests?

**Expected behavior** · Either left or right wins once. A fresh service must recover the same receipt.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_claims.py::test_independent_finishes
echo "exit=$?"
```

```text
connections=2 accepted=left rejected=1 replay=same after_restart=finished
.
1 passed in 1.00s
exit=0
```

**How to check** · Compare the rejection count with the one persisted digest. Only a matching replay returns its receipt.

## Old generation race

**Question** · Can an obsolete generation finish first?

**Expected behavior** · Reject generation 0 even if it gets the lock first. Only generation 1 can publish.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_claims.py::test_stale_finish
echo "exit=$?"
```

```text
connections=2 generation_0=rejected generation_1=valid
.
1 passed in 1.05s
exit=0
```

**How to check** · Both connections carry the same owner credentials. Only the valid digest reaches PostgreSQL. Generation 0 is injected.

## Invalid authority

**Question** · Can the wrong worker or a rotated session keep writing?

**Expected behavior** · Reject altered fields, reader access, a different experiment, the old bearer and a new epoch holding the old lease.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_claims.py::test_session_and_generation
echo "exit=$?"
```

```text
wrong_owner,token,task,attempt,generation,role,epoch=denied renewals=0 winner=none
.
1 passed in 0.99s
exit=0
```

**How to check** · The test tries renew, guarded write and finish. Zero renewals and no result survive.

## Short and expired sessions

**Question** · Can a lease outlive the session?

**Expected behavior** · Refuse a claim with 45 seconds left. Cap a new interval at about 300 seconds and reject writes once the session expires.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_claims.py::test_session_deadline
echo "exit=$?"
```

```text
short_session=denied renewal=capped expired_session=denied
.
1 passed in 1.02s
exit=0
```

**How to check** · The fixture changes session deadlines on the server. Renewal preserves the cap.

## Budget and cancellation

**Question** · Can an ineligible or cancelled task advance?

**Expected behavior** · Reject unknown work, a false budget predicate, conflicting request reuse and cancel intent before or after claim.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_claims.py::test_admission_and_cancellation
echo "exit=$?"
```

```text
missing=denied budget=denied reused_key=conflict cancellation=blocks_queued_and_leased
.
1 passed in 1.14s
exit=0
```

**How to check** · The case injects a policy refusal and commits cancel_requested directly. The server denies new grants and further writes. It does not exercise an accounting ledger or cancellation API.

## Expiry and retained work

**Question** · What happens when a write crosses expiry?

**Expected behavior** · Keep earlier output, roll back the late transaction and hold generation 1 without retry.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_claims.py::test_expiry
echo "exit=$?"
```

```text
expired=held generation=1 kept=1 late=rolled_back retries=0
.
1 passed in 1.58s
exit=0
```

**How to check** · The fixture shortens expiry to half a second and waits inside the write. A server sweep makes held visible through reopen. Another worker still cannot claim.

## Expiry while waiting

**Question** · Can a heartbeat use its pre-lock timestamp?

**Expected behavior** · Once PostgreSQL confirms a blocked writer, keep the task locked beyond the shortened deadline. Deny renewal after release.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_claims.py::test_waiting_writer
echo "exit=$?"
```

```text
blocked_renewal=observed after_lock=expired renewal=denied
.
1 passed in 1.65s
exit=0
```

**How to check** · The observer reads pg_locks and pg_blocking_pids before releasing the lock. A stale time read would let the heartbeat through.

## Database connection loss

**Question** · Does a disconnected writer leave partial output?

**Expected behavior** · Terminate only the disposable transaction's own database connection. Keep the committed lease and discard the incomplete write.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_claims.py::test_disconnect
echo "exit=$?"
```

```text
connection=lost uncommitted_rows=0 surviving_leases=1
.
1 passed in 0.97s
exit=0
```

**How to check** · A replacement connection reads zero output rows and one lease. No host service is involved.

## Two fast results

**Question** · Does a locked task block other roots?

**Expected behavior** · Hold the slow task lock while two other roots finish.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_claims.py::test_independent_roots
echo "exit=$?"
```

```text
slow=locked fast_receipts=2 reopen=leased,finished,finished
.
1 passed in 1.15s
exit=0
```

**How to check** · The fast receipts are distinct and both complete before unlock. The reader still sees the slow root leased. No delivery cursor is involved.

## Lost heartbeat acknowledgment

**Question** · Can an unacknowledged commit postpone local isolation?

**Expected behavior** · Stop at monotonic second 580, even though sequence 2 committed. Ignore old or unrelated replies.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_claims.py::test_watchdog
echo "exit=$?"
```

```text
ack_send=40 ack_received=47 dropped_sequence=2 stop=580 callbacks=1
.
1 passed in 1.03s
exit=0
```

**How to check** · Send 40 plus 540 equals 580. Receipt at 47 must not shift the deadline to 587. The local clock is controlled. Renewal writes are real.

## Independent stop signal

**Question** · Does the worker receive a stop without polling?

**Expected behavior** · Reject an aged initial reply, signal explicit loss immediately and let a real timer fire without polling.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_claims.py::test_stop_signal
echo "exit=$?"
```

```text
late_claim=denied explicit_loss=immediate autonomous_timer=stopped
.
1 passed in 1.56s
exit=0
```

**How to check** · The test ages the send timestamp to leave half a second. It observes a thread event, not the exit of a child or container.

## Timer failure

**Question** · What if a replacement timer cannot start?

**Expected behavior** · Close the watchdog and signal stop even if a renewal committed.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_claims.py::test_watchdog_failure
echo "exit=$?"
```

```text
timer_start=failed stop=signalled running=false
.
1 passed in 1.04s
exit=0
```

**How to check** · The fixture makes Timer.start raise. The stop event must be set and running must stay false.
