# Reproduce the PG1 session and recovery checks

Start in a fresh Bash shell at the root of a SPROUT clone containing `68e00e04e3f6dd635bf21bf209bd6a73330b3907`. This is the code used for the local run on 2026-12-19. The commands extract only the Extension and its tests into a new temporary directory, then stay there.

- Use a non-root account. The recorded environment was Ubuntu 24.04.4 x86_64 with Python 3.12 and venv, Git, tar, apt, dpkg-deb and the PostgreSQL 16 runtime libraries. Allow downloads from PyPI and Ubuntu. The server package is unpacked locally.
- Supply no credentials or database address. Each PG1 test generates its inputs and creates its own PostgreSQL cluster on a private Unix socket with TCP disabled. Faults affect only that cluster. HTTPX calls the real service in process at `https://store.test`. No live server, model or trainer is required.

## Prepare the environment

Run this block once. Check that the commit matches and both server tools report PostgreSQL 16. Stop on any setup error. The optional historical control also needs the base commit listed in that section.

```bash
set -eo pipefail
rev=68e00e04e3f6dd635bf21bf209bd6a73330b3907
git rev-parse --verify "$rev^{commit}"
repo=$PWD
work=$(mktemp -d)
git archive "$rev" sprout_ext tests/extension | tar -x -C "$work"
cd "$work"
python3.12 -m venv env
source env/bin/activate
unset PYTHONPATH PYTEST_ADDOPTS
python3 -m pip install -q pytest==9.2.0 httpx==0.28.1 -r sprout_ext/requirements.txt
apt download postgresql-16
dpkg-deb -x postgresql-16_*.deb tools
export PATH="$work/tools/usr/lib/postgresql/16/bin:$PATH"
python3 --version
initdb --version
pg_ctl --version
```

**Observed setup excerpt** · exit 0. Download progress and the apt command-line warning are omitted.

```text
68e00e04e3f6dd635bf21bf209bd6a73330b3907
Python 3.12.3
initdb (PostgreSQL) 16.16 (Ubuntu 16.16-0ubuntu0.24.04.1)
pg_ctl (PostgreSQL) 16.16 (Ubuntu 16.16-0ubuntu0.24.04.1)
```

From `$work` in this shell, choose any one case. Each command selects a single test and constructs fresh state. Cases 1–6 require exit 0 and one pass with no skips. A skip can mean that `initdb` or `pg_ctl` is missing from PATH. Timings vary. UC denotes a use case and D3 the storage decision in ADR-0021. The exit codes below are recorded separately from pytest output.

## Case 1 Session lifecycle

**Question** — Can a researcher check which identity they received and stop an old token from working?

**Expected behavior** — The in-process client sends a generated enrollment credential as a Bearer value to `POST /v1/session`. Even with `role=submitter` in the request, the server issues a token for `worker-b` as a worker in `study`. Expect 201, then 200 for a GET with the token. The two credentials cannot trade places. Replacement, logout and expiry invalidate tokens.

**Command and observed output** · exit 0

```bash
python3 -m pytest -q --log-cli-level=INFO --log-cli-format='%(message)s' \
  tests/extension/test_sessions.py::test_session_lifecycle
```

```text
tests/extension/test_sessions.py::test_session_lifecycle
-------------------------------- live log call ---------------------------------
HTTP Request: POST https://store.test/v1/session "HTTP/1.1 201 Created"
HTTP Request: GET https://store.test/v1/session "HTTP/1.1 200 OK"
HTTP Request: GET https://store.test/v1/session "HTTP/1.1 401 Unauthorized"
HTTP Request: POST https://store.test/v1/session "HTTP/1.1 401 Unauthorized"
HTTP Request: POST https://store.test/v1/session "HTTP/1.1 201 Created"
HTTP Request: DELETE https://store.test/v1/session "HTTP/1.1 401 Unauthorized"
HTTP Request: GET https://store.test/v1/session "HTTP/1.1 200 OK"
HTTP Request: DELETE https://store.test/v1/session "HTTP/1.1 200 OK"
HTTP Request: GET https://store.test/v1/session "HTTP/1.1 401 Unauthorized"
HTTP Request: POST https://store.test/v1/session "HTTP/1.1 201 Created"
HTTP Request: GET https://store.test/v1/session "HTTP/1.1 401 Unauthorized"
PASSED                                                                   [100%]

============================== 1 passed in 0.73s ===============================
```

**How to judge** — Read the status codes in order. The first 201 and 200 establish a working login. The next two 401s reject swapped credentials. After the second 201, the old token cannot revoke the replacement (DELETE 401). The current token works (GET 200), revokes itself (DELETE 200), then fails (GET 401). The third login expires when the test clock reaches 110 (last GET 401). The passing assertions also check the assigned role and successive session epochs 1, 2 and 3.

## Case 2 Expiry before commit

**Question** — What if the session expires while the service is writing?

**Expected behavior** — `Service.authorized` starts with a valid worker token at time 100. The test inserts one row into a temporary test table named `effects` and moves the clock to 110, exactly the expiry time. The service must raise `Unauthorized` on exit and leave zero rows.

**Command and observed output** · exit 0

```bash
python3 -m pytest -q -rps \
  tests/extension/test_sessions.py::test_expiry_before_commit_rolls_back
```

```text
.                                                                        [100%]
=========================== short test summary info ============================
PASSED tests/extension/test_sessions.py::test_expiry_before_commit_rolls_back
1 passed in 0.70s
```

**How to judge** — Require the named `PASSED` line. The test catches the expected exception and reads `effects` in a separate transaction to assert an empty result. Neither the exception nor the row count prints on success. The control below shows what happens if the exception is missing.

## Case 3 Database outage

**Question** — Can a new login or an existing token authorize work while PostgreSQL is down?

**Expected behavior** — Sign in as `worker-b`, then stop the private cluster. Expect `POST /v1/session` to return 503 with `{"error": "Service Unavailable"}`. The server-side authorization call must raise `psycopg.OperationalError`. After restart the unexpired session must still work.

**Command and observed output** · exit 0

```bash
python3 -m pytest -q -s -rs \
  tests/extension/test_sessions.py::test_unavailable_store_blocks_admission
```

```text
UC-1 worker-b epoch=1 offline POST=503 authorized=denied
.
1 passed in 2.12s
```

**How to judge** — Look for both `POST=503` and `authorized=denied`. The line prints before restart. Require `1 passed` too, because the final assertion reopens the Store and compares the recovered session to the original one at epoch 1.

## Case 4 Duplicate requests and recovery

**Question** — If four callers submit the same request, or a reply disappears, how many tasks survive restart?

**Expected behavior** — The test creates a `requests` table. Its SQL uses `(experiment, subject, request_key)` as the unique key. It terminates the database connection before commit for `interrupted`, retries, then releases four callers together on `pg1 / sampler / race` with digest label `d2`. Changing the digest must raise `ValueError`. The test simulates a lost response after committing `lost-reply`, stops PostgreSQL immediately, reopens it and retries all three keys.

**Command and observed output** · exit 0

```bash
python3 -m pytest -q -s -rs \
  tests/extension/test_continuous.py::test_concurrent_replay_after_database_crash
```

```text
UC-8 pg1/sampler precommit=0 race=[3, 3, 3, 3] conflicts=1 before=[('interrupted', 2, 'd1'), ('race', 3, 'd2'), ('lost-reply', 8, 'd3')] after=[('interrupted', 2, 'd1'), ('race', 3, 'd2'), ('lost-reply', 8, 'd3')]
.
1 passed in 1.13s
```

**How to judge** — `precommit=0` means no row survived the interrupted transaction. Require four equal task IDs in `race` and one rejected digest change (`conflicts=1`). Compare every `(key, task ID, digest)` in `before` and `after`. Each key must occur once with identical values, including `lost-reply`. IDs may have gaps. The connection termination and restart are real, the dropped reply is a local exception, and `submit` exists only in the test.

## Case 5 Lease competition

**Question** — Can both workers renew the same task after ownership changes?

**Expected behavior** — In a fresh `requests` table the test inserts key `lease` with digest label `d4`. Workers `a` and `b` compete to claim and renew the task. The test sets expiry to database time, then races the first holder’s renewal against the other worker’s claim. Only one generation may be active.

**Command and observed output** · exit 0

```bash
python3 -m pytest -q -s -rs \
  tests/extension/test_continuous.py::test_claim_and_renewal_race
```

```text
UC-5/8 pg1 task=1 renewed=('a', 1) active=[('b', 2)] stale_renewals=0
.
1 passed in 0.70s
```

**How to judge** — Read the pairs as `(holder, lease generation)`. Here `a` renewed generation 1 and only `b` held generation 2 after expiry. The names can swap. Require one entry in `active`, a different holder and `stale_renewals=0`. The SQL checks holder, session epoch, lease generation and deadline. This is a database race on one host.

## Case 6 Frozen session copy

**Question** — Can an operator abandon a frozen session copy before admitting new writes and retry without preserving old access?

**Expected behavior** — The test generates a read-only source snapshot from a synthetic SQLite file with two `study` sessions, `worker-b` at epoch 7 and a revoked reader at epoch 2. It verifies copied rows and clears token hashes and verifiers in one PostgreSQL transaction. A simulated pause aborts that transaction. A retry should commit and require fresh enrollment.

**Command and observed output** · exit 0

```bash
python3 -m pytest -q -s -rs \
  tests/extension/test_pg1_migration.py::test_frozen_session_copy_and_prewrite_rollback
```

```text
D3 study rows=2 rollback=empty source=unchanged worker-b epoch=7->8 stale=denied
.
1 passed in 0.70s
```

**How to judge** — Require `rows=2`, `rollback=empty` and `source=unchanged`. After abort the target has zero rows and both the source rows and file hash match. On retry `stale=denied` covers the old token and enrollment key. The new key advances `worker-b` from 7 to 8. This offline fixture covers sessions only. It does not exercise rollback after new writes or a live migration.

## Control Legacy expiry failure

**Question** — Does the same expiry assertion detect the old behavior?

**Expected behavior** — Run this optional control last in a disposable Bash shell after preparation. It extracts the legacy service, store and fixture from `81bcc6480f3334a5937fc3e1c2a22c806893273a` into another empty directory and copies the PG1 test there. This historical control alone uses the old file backend. Expect pytest exit 1. With `set -e` this ends the shell.

**Command and observed output** · exit 1

```bash
(
  old=$(mktemp -d)
  git -C "$repo" archive 81bcc6480f3334a5937fc3e1c2a22c806893273a \
    sprout_ext/store.py sprout_ext/service.py tests/extension/conftest.py |
    tar -x -C "$old"
  cp tests/extension/test_sessions.py "$old/tests/extension/"
  cd "$old"
  python3 -m pytest -q --tb=short \
    tests/extension/test_sessions.py::test_expiry_before_commit_rolls_back
)
```

```text
F                                                                        [100%]
=================================== FAILURES ===================================
_____________________ test_expiry_before_commit_rolls_back _____________________
tests/extension/test_sessions.py:145: in test_expiry_before_commit_rolls_back
    with pytest.raises(Unauthorized), service.authorized(token, role="worker", experiment="study") as (db, _):
E   Failed: DID NOT RAISE Unauthorized
=========================== short test summary info ============================
FAILED tests/extension/test_sessions.py::test_expiry_before_commit_rolls_back
1 failed in 0.13s
```

**How to judge** — Only `DID NOT RAISE Unauthorized` at the protected write is the expected failure. A missing commit, import error, skip or other failure is inconclusive. Compare it with the named pass in Case 2. This control tests expiry enforcement only.
