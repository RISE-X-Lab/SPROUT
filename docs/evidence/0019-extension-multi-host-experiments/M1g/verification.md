# Reproduce

## Prepare the environment

Start in the SPROUT root on the M1g branch in a new Bash shell. [Implementation 29e4421](https://github.com/RISE-X-Lab/SPROUT/tree/29e4421c0d0254f1a0f2b8edc56a9859f8b2c937) supplied the code for these observations on 2026-12-21. [Integration base f458ef5](https://github.com/RISE-X-Lab/SPROUT/tree/f458ef5acb2e3a6adf0cbb6b1aa7a604fed11ab0) supplied submission, lease and cache APIs. The evidence commit adds documentation only.

Use an unprivileged Linux x86_64 account with Python 3.12, venv, PostgreSQL runtime libraries, Git and Ubuntu package indexes. Dependency setup requires available package archives or access to the configured package sources. Use a private scratch directory. Do not use a host database, real provider key or live Podman store. The demo needs loopback and Unix sockets. Do not change host settings if either is unavailable.

```bash
set -euo pipefail
test "$(id -u)" -ne 0
git diff --exit-code 29e4421c0d0254f1a0f2b8edc56a9859f8b2c937 -- sprout_ext tests/extension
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
python3 --version
initdb --version
pg_ctl --version
```

Recorded on Ubuntu 24.04 with Python 3.12.3, PostgreSQL 16.16, psycopg 3.3.10, psycopg-pool 3.3.4, pytest 9.2.0, Harbor 0.22.0, HTTPX 0.28.1, mypy 2.5.0, Ruff 0.17.8 and ShellCheck 0.9.0. The run reused locally extracted PostgreSQL and ShellCheck binaries. Setup above shows how to extract them without a system install.

## Inputs and isolation

Each command selects one [M1g case](../../../../tests/extension/test_submission.py). Keep the environment active. Each run owns its own temporary directories. The two staging cases work on files alone. Store cases start a fresh [PostgreSQL cluster](../../../../tests/extension/conftest.py) with TCP disabled. The restart case stops only the cluster it created.

The fixture packs `tests/fixtures/harbor/shell-task` for Linux amd64 with `openai/scripted`, a synthetic Python digest and the default OpenHands agent. It uses experiment `study` and key `root` unless a case supplies variants. IDs show eight hex digits. Generated IDs and test durations vary. A skip is not a pass.

![Input layout](input.svg)

The first case exercises the real public API, Harbor trial lifecycle, Sprout gateway and PostgreSQL. The test replaces Podman, btrfs, registry access, agent installation, agent actions and verifier output. Other cases use focused fault injection as described below. No provider, real container or trainer participates.

## Reopen after both processes exit

**Question** · Can a reader recover the result after the source and both clients are gone?

**Expected behavior** · The submitter exits before pickup. B fetches the task without the original path. A real Harbor trial uses one scripted gateway request. The reader sees the same task and one reward after a PostgreSQL restart.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_submission.py::test_m1g_scripted_root
echo "exit=$?"
```

```text
study/root task=18246704 bundle=sha256:1ddca9f9 submit_exit=0 source=removed
worker=B pins=1 sprout.run=1 scripted_requests=1 worker_exit=0
postgres=restarted reopen=finished attempt=182a9dcb reward=1 receipts=1
.
1 passed in 3.65s
exit=0
```

**How to check** · Check both process exits, the verified task ID, a finished state and one receipt. The test also checks the local trial result file and the instruction received by the script. Reward 1 comes from the verifier fixture. A clean process exit alone would not prove completion.

## Reuse only verified bytes

**Question** · Does a stable local path hide input changes?

**Expected behavior** · Identical bytes resolve to one directory. A changed payload and a modified local instruction both fail validation.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_submission.py::test_m1g_stage_and_recheck
echo "exit=$?"
```

```text
stable_path=yes transport_mismatch=denied changed_local_bytes=denied
.
1 passed in 0.23s
exit=0
```

**How to check** · Look for both denials. The test checks the directory name against the full trusted digest and compares the instruction bytes.

## Reject a divergent Harbor hash

**Question** · Can a valid transport digest conceal a failed content check?

**Expected behavior** · The second Harbor hash computation reports a different digest. The candidate must never become the stable directory.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_submission.py::test_m1g_harbor_hash_before_publish
echo "exit=$?"
```

```text
transport=valid independent_harbor_hash=mismatch published=0
.
1 passed in 0.23s
exit=0
```

**How to check** · The fault changes only the independent hash reader. The assertion checks the staging directory is empty.

## Reject a damaged store payload

**Question** · Can B execute a bundle whose stored bytes have changed?

**Expected behavior** · The server detects the mismatch before local reservations or publication. The task stays queued.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_submission.py::test_m1g_corrupt_transport
echo "exit=$?"
```

```text
stored_digest=mismatch queued=1 reservations=0 trials=0
.
1 passed in 0.97s
exit=0
```

**How to check** · The case alters the stored payload while retaining its trusted digest. No worker directory or reservation may appear.

## Deny preflight or placement

**Question** · Can a poll substitute for a preflight grant or admission?

**Expected behavior** · A denied read leaves no local copy. A separate admission denial after preparation releases the pin without a trial.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_submission.py::test_m1g_no_grant
echo "exit=$?"
```

```text
read_denied=unstaged admission_denied=queued released_pins=1 trials=0
.
1 passed in 1.15s
exit=0
```

**How to check** · The task stays queued. The test checks the early return before reservation and the late return after reservation.

## Registry refusal

**Question** · What happens when the private wrapper refuses the requested pull?

**Expected behavior** · Cache.prepare reports the image, a safe reason and how to restore access. The root remains queued and the slot returns.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_submission.py::test_m1g_preparation_denied
echo "exit=$?"
```

```text
registry=denied remedy=restore_access queued=1 slots_released=1 results=0
.
1 passed in 1.06s
exit=0
```

**How to check** · Check the remedy, one released slot and zero results. The test rejects a leaked raw diagnostic. The wrapper simulates the denial.

## Two workers compete

**Question** · Can both holders of a poll hint start work?

**Expected behavior** · B and C reach a barrier with local reservations. Only one starts. Both release their pins. A zero reward survives.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_submission.py::test_m1g_competition
echo "exit=$?"
```

```text
polls=2 reservations=2 released=2 starts=1 receipts=1 reward=0
.
1 passed in 1.15s
exit=0
```

**How to check** · Compare two reservations and two releases with one trial and one result. This case substitutes a trial return to isolate real cache and claim ordering.

## Revoke after claim

**Question** · Can an assigned worker start after revocation?

**Expected behavior** · The test revokes the worker session through the session endpoint immediately after the real claim. The last authorization check rejects the launch.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_submission.py::test_m1g_revoked_before_start
echo "exit=$?"
```

```text
revoked=after_claim start=denied trials=0 released_pins=1 results=0
.
1 passed in 1.15s
exit=0
```

**How to check** · Zero starts and zero results must accompany the released pin. The attempt remains leased until expiry handling. No replacement runs.

## Expire during execution

**Question** · Does a failed renewal leave a trial running under released pins?

**Expected behavior** · The test shortens the heartbeat interval to half a second and expires the session during a waiting coroutine. Renewal fails and cancellation precedes release.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_submission.py::test_m1g_lost_heartbeat
echo "exit=$?"
```

```text
session=expired renewal=denied order=stop,release results=0
.
1 passed in 1.74s
exit=0
```

**How to check** · Check the recorded order and zero results. The coroutine observes cancellation. This does not establish a child or container exit time.

## Reject unsupported dispatch

**Question** · Can a submission redirect the worker or select another platform?

**Expected behavior** · Reject a different model, a different platform, an arbitrary agent import and unsupported options before reservation. Reject a remote script URL at worker construction.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_submission.py::test_m1g_disabled_dispatch
echo "exit=$?"
```

```text
provider=denied platform=denied agent_import=denied options=denied url=denied holds=0
.
1 passed in 1.13s
exit=0
```

**How to check** · All four queued tasks stay unchanged and no hold is acquired. The URL check is a separate constructor call.

## Record a raised exception

**Question** · Can a researcher distinguish a thrown error from a successful trial?

**Expected behavior** · A trial double raises RuntimeError. The worker seals a failure with no reward or private message. A second poll cannot replay it.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_submission.py::test_m1g_execution_failure
echo "exit=$?"
```

```text
sealed=finished outcome=RuntimeError rewards=absent retries=0 worker_read=denied
.
1 passed in 1.25s
exit=0
```

**How to check** · The reader sees the matching failure. A worker bearer cannot use the reader interface. Finished means sealed, regardless of outcome.

## Preserve a reported trial failure

**Question** · How does a returned TrialRun error differ from an unreadable record?

**Expected behavior** · Persist AgentTimeout and omit the diagnostic. A later change to the stored result bytes must fail the digest check.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_submission.py::test_m1g_trial_error_result
echo "exit=$?"
```

```text
trial_error=AgentTimeout private_detail=omitted damaged_result=rejected
.
1 passed in 1.17s
exit=0
```

**How to check** · Verify the reader accepts the recorded error before damage and rejects the corrupted payload afterward.

## Hide an unsealed result

**Question** · Does payload storage alone make a trial result visible?

**Expected behavior** · Inject LeaseLost at finish after staging a trial return. Keep the task leased with no reader-visible result.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_submission.py::test_m1g_unsealed_result
echo "exit=$?"
```

```text
finish=denied state=leased visible_results=0 released_pins=1
.
1 passed in 1.18s
exit=0
```

**How to check** · The test checks zero visible results and release of the held pin. M1g does not automatically retry or settle the abandoned attempt.
