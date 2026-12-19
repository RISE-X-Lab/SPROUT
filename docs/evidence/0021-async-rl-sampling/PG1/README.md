# Sign in to the Extension Run Store and check recovery

When you sign in to the Extension, `POST /v1/session` returns **201 Created** and a session token. Use that token with `GET /v1/session` to check your identity and expiry. If an expired token returns **401 Unauthorized**, sign in again with the enrollment credential. A **503 Service Unavailable** during a database outage means the service cannot admit you. Wait for recovery and check your existing session before signing in again. A new login replaces that session.

Previously, a protected operation could start with a valid session and commit after it expired. PG1 checks again before commit and rolls back the write if the session expired. The session API stays the same. The service now stores sessions in PostgreSQL through a bounded connection pool.

**Available now.** The Extension service handles session creation, inspection and revocation. The server uses `Store` and `Service.authorized` for protected transactions. Only the server receives the private socket directory. The core package and wheel are unchanged.

**Test only.** The submission and lease examples use SQL in the tests. They demonstrate storage behavior. There is no public submission, lease or continuous sampling endpoint in PG1. The migration example copies two synthetic sessions before cutover. It cannot migrate a live deployment.

## Reproduce the use cases

Run the steps in order in **one fresh Bash shell**. Each block should exit 0 unless a command is explicitly marked as the old failure. Stop on missing tools, unexpected errors or skipped cases. The excerpts below come from a local run on 2026-12-19. Durations and race winners may change.

- **Version.** Use a SPROUT clone containing PG1 `8faa643` and its Extension base `81bcc64`. The commands pin both commits.
- **Starting directory.** Start at the repository root. Step 1 moves into a disposable copy. Stay there for the remaining steps.
- **Environment.** The recorded run used Ubuntu 24.04.4 x86_64, Python 3.12 with venv, Git, tar, apt, dpkg-deb and PostgreSQL 16 runtime libraries. Allow package downloads from PyPI and Ubuntu.
- **Safety.** Run as a non-root user. Supply no credentials or database address. Each database test creates a new private Unix socket cluster with TCP disabled. The fault tests stop only those clusters. No model, deployment or paid service is involved.
- **Inputs.** The tests generate identities, tokens and records. `https://store.test` is an in-process HTTPX address. No listener, TLS setup or external request to that address is needed.

### Step 1. Prepare the two versions

Extract the PG1 tree and the old session implementation into temporary directories. This leaves your checkout intact.

```bash
set -eo pipefail
rev=8faa643bacc9edd1cc52f9e1483f4617ac2d0752
base=81bcc6480f3334a5937fc3e1c2a22c806893273a
git rev-parse --verify "$rev^{commit}"
git rev-parse --verify "$base^{commit}"
work=$(mktemp -d)
mkdir "$work/pg1" "$work/base"
git archive "$rev" | tar -x -C "$work/pg1"
git archive "$base" sprout_ext/store.py sprout_ext/service.py tests/extension/conftest.py |
  tar -x -C "$work/base"
cd "$work/pg1"
python3.12 --version
```

**Expected.** Both full commit IDs must match in order. Python should report 3.12.x.

**Observed excerpt**

```text
8faa643bacc9edd1cc52f9e1483f4617ac2d0752
81bcc6480f3334a5937fc3e1c2a22c806893273a
Python 3.12.3
```

### Step 2. Install the test tools

Install the development and Extension dependencies in a virtual environment. Download and unpack the server package locally without installing it on the host.

```bash
python3.12 -m venv "$work/env"
source "$work/env/bin/activate"
unset PYTHONPATH PYTEST_ADDOPTS
python3 -m pip install -q -e '.[dev]' -r sprout_ext/requirements.txt
(cd "$work" && apt download postgresql-16 && dpkg-deb -x postgresql-16_*.deb tools)
export PATH="$work/tools/usr/lib/postgresql/16/bin:$PATH"
initdb --version
pg_ctl --version
python3 -m pytest --version
```

**Expected.** Both server programs must run and report PostgreSQL 16. A missing program can cause pytest to skip the database cases. The apt CLI warning about script stability is informational if the download succeeded.

**Observed excerpt**

```text
initdb (PostgreSQL) 16.16 (Ubuntu 16.16-0ubuntu0.24.04.1)
pg_ctl (PostgreSQL) 16.16 (Ubuntu 16.16-0ubuntu0.24.04.1)
pytest 9.2.0
```

### Step 3. Sign in, rotate the token and let the session expire (UC-1)

Run the session endpoint with a generated enrollment credential for `worker-b` in `study`. The test sends a bearer credential on POST and a bearer session token on GET and DELETE.

```bash
python3 -m pytest -q --log-cli-level=INFO --log-cli-format='%(message)s' \
  tests/extension/test_sessions.py::test_session_lifecycle
```

**Expected.** Look for **201**, then **200**. The next two **401** responses come from swapping the credential and token. Signing in again invalidates the first token, so its DELETE fails. The current token can inspect and revoke its own session. The final GET must return **401** when the test clock reaches the expiry time. Require `PASSED`.

**Observed excerpt**

```text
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
```

### Step 4. Check what happens when a write crosses expiry (UC-1)

Run the same regression test against both versions. The test inserts a row while authorized, then moves the clock from 100 to the expiry time of 110 before commit. Only the temporary base copy receives the PG1 test file.

```bash
cp tests/extension/test_sessions.py "$work/base/tests/extension/"
case_id=tests/extension/test_sessions.py::test_expiry_before_commit_rolls_back
old=0
(cd "$work/base" && python3 -m pytest -q --tb=short "$case_id") || old=$?
echo "Base exit $old"
test "$old" -eq 1
python3 -m pytest -q -rs "$case_id"
```

**Expected.** On the **old implementation**, the test must fail with `DID NOT RAISE Unauthorized` and exit 1. A different failure does not reproduce this bug. The PG1 test must pass. It checks that `Service.authorized` raises `Unauthorized` and that a new transaction sees no inserted row.

**Observed excerpt**

```text
E   Failed: DID NOT RAISE Unauthorized
FAILED tests/extension/test_sessions.py::test_expiry_before_commit_rolls_back
1 failed in 0.14s
Base exit 1
1 passed in 0.86s
```

### Step 5. Try to log in during an outage (UC-1)

This test signs in, stops its own temporary database and tries another login and a protected operation. It then restarts PostgreSQL and reopens the Store. Do not stop any service yourself.

```bash
python3 -m pytest -q -s -rs \
  tests/extension/test_sessions.py::test_unavailable_store_blocks_admission
```

**Expected.** Look for `POST=503` and `authorized=denied`. The response body reports `Service Unavailable`. The protected code must not run. The printed line precedes recovery, so also require `1 passed`. That final check confirms the original token still identifies the same session after restart. `epoch=1` is its session generation.

**Observed excerpt**

```text
UC-1 worker-b epoch=1 offline POST=503 authorized=denied
.
1 passed in 2.33s
```

### Step 6. Repeat a submission and recover after a database crash (UC-8, test SQL)

Run four callers as the same sampler. The test uses `d1`, `d2` and `d3` as synthetic digest labels. The test terminates a real database connection before commit, retries the request, races duplicate submissions and changes one digest. It simulates losing a response after commit, shuts down PostgreSQL immediately, restarts it and retries all keys.

```bash
python3 -m pytest -q -s -rs \
  tests/extension/test_continuous.py::test_concurrent_replay_after_database_crash
```

**Expected.** `precommit=0` means the interrupted transaction left no row. All four `race` IDs must agree. `conflicts=1` means reuse of the key with a different digest was rejected. Compare each `(request key, task ID, digest)` in `before` and `after` within this run. All three tuples must survive unchanged, including `lost-reply`. The IDs can have gaps. For example, the `race` tuple below keeps task 3 and digest `d2` on both sides of the restart.

**Observed excerpt**

```text
UC-8 pg1/sampler precommit=0 race=[3, 3, 3, 3] conflicts=1 before=[('interrupted', 2, 'd1'), ('race', 3, 'd2'), ('lost-reply', 8, 'd3')] after=[('interrupted', 2, 'd1'), ('race', 3, 'd2'), ('lost-reply', 8, 'd3')]
.
1 passed in 1.31s
```

### Step 7. Check which worker can renew (UC-5 and UC-8, test SQL)

Race workers `a` and `b` for one task. Both try to renew. The test forces expiry in SQL, then races a stale renewal against a replacement claim.

```bash
python3 -m pytest -q -s -rs \
  tests/extension/test_continuous.py::test_claim_and_renewal_race
```

**Expected.** The worker in `renewed` held generation 1. `active` must contain exactly one entry for the other worker at generation 2. `stale_renewals=0` means neither worker could renew generation 1 afterward. The letters can swap between runs. In this run `b` renewed first and `a` took over.

**Observed excerpt**

```text
UC-5/8 pg1 task=1 renewed=('b', 1) active=[('a', 2)] stale_renewals=0
.
1 passed in 0.74s
```

### Step 8. Abort a frozen session import and retry (D3, synthetic data)

Copy two synthetic legacy SQLite session rows into the disposable PostgreSQL store. The test aborts before cutover, checks the source, then repeats the import and rotates credentials.

```bash
python3 -m pytest -q -s -rs tests/extension/test_pg1_migration.py
```

**Expected.** `rollback=empty` describes the destination immediately after the abort. `source=unchanged` means both rows and the source file hash matched. On retry, `stale=denied` covers the old token and enrollment key. `epoch=7->8` shows a fresh login continued the worker’s session numbering.

**Observed excerpt**

```text
D3 study rows=2 rollback=empty source=unchanged worker-b epoch=7->8 stale=denied
.
1 passed in 0.81s
```

### Step 9. Check the complete Extension suite

Run all Extension tests, including the input packaging tests and the individual scenarios above.

```bash
python3 -m pytest -q -rs tests/extension
```

**Expected.** Require 59 passes, exit 0 and no skips on this revision. A lower count or a skip leaves coverage unconfirmed. This suite does not exercise a live worker fleet or an external consumer.

**Observed excerpt**

```text
...........................................................              [100%]
59 passed in 18.10s
```

## Evidence and limits

The [session tests](../../../../tests/extension/test_sessions.py) and [Store tests](../../../../tests/extension/test_store.py) exercise the service and database directly. The [concurrency tests](../../../../tests/extension/test_continuous.py) supply their own request table and lease rules. The [migration test](../../../../tests/extension/test_pg1_migration.py) stops at a synthetic session import.

The [original logs](results.txt) include an earlier run on `7ff7b2a`. The [CI setup log](ci-setup.txt) records the dependency fix. The commands above use `8faa643`, which has the same implementation and tests. Compare the IDs within each run, never across logs. In the [CI job for that code revision](https://github.com/RISE-X-Lab/SPROUT/actions/runs/50457298475/job/155688653732), PostgreSQL 18.7 ran all 59 Extension cases. The full repository suite passed 812 tests and skipped 69 requiring a btrfs store. Harbor passed 100 checks.

[Accepted ADR-0021](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md#L215-L221) requires more before cutover. Outstanding work, holds, receipts and rollback after new writes still need verification against production schemas. The planned integration order is [#24](https://github.com/RISE-X-Lab/SPROUT/pull/24) for durable submissions, [#25](https://github.com/RISE-X-Lab/SPROUT/pull/25) for worker leases and [#26](https://github.com/RISE-X-Lab/SPROUT/pull/26) for cache checks at claim time. No two-host recovery, consumer acknowledgments, inference or joint C15/C20 validation is demonstrated here.
