# Extension sessions and PostgreSQL recovery

## What Changed

A researcher can sign in to the Extension with `POST /v1/session` using the enrollment credential as a Bearer value. A **201 Created** response includes a token. Use that token with `GET /v1/session` to see the assigned identity and expiry (**200 OK**), or with `DELETE /v1/session` to sign out.

Previously, a write that began with a valid session could finish after expiry. PG1 moves sessions to PostgreSQL and checks expiry again before commit. The HTTP entry point stays the same.

- **401 Unauthorized** on an expired token means you need to sign in again. A new login replaces the previous token.
- **503 Service Unavailable** on login means the service could not admit you. Wait for database recovery and check your existing token before signing in again.

![A worker signs in, checks a token and handles expiry or an outage](session-context.svg)

### Invariants

1. Enrollment determines identity and role. A client cannot promote itself by requesting a different role.
2. If the session expires during a protected write, `Service.authorized` rolls back the transaction.
3. If PostgreSQL is unavailable, the service blocks both login and protected work.

The Extension server uses a bounded connection pool and a private PostgreSQL socket. Workers never need database access. Only the session API, `Service` and `Store` are implemented here. The core package and wheel are unchanged.

The duplicate and lease examples use test SQL. PG1 exposes no submission, lease or continuous sampling endpoint. The frozen copy uses synthetic sessions. No samples reach a trainer.

![PostgreSQL sessions, two separate SQL experiments and the future delivery path](runstore-to-training.svg)

## Quick Demo

Start in a fresh Bash shell at the root of a SPROUT clone containing `68e00e04e3f6dd635bf21bf209bd6a73330b3907`. This is the code used for the local run on 2026-12-19. The commands extract only the Extension and its tests into a new temporary directory, then stay there.

- Use a non-root account. The recorded environment was Ubuntu 24.04.4 x86_64 with Python 3.12 and venv, Git, tar, apt, dpkg-deb and the PostgreSQL 16 runtime libraries. Allow downloads from PyPI and Ubuntu. The server package is unpacked locally.
- Supply no credentials or database address. Each PG1 test generates its inputs and creates its own PostgreSQL cluster on a private Unix socket with TCP disabled. Faults affect only that cluster. HTTPX calls the real service in process at `https://store.test`. No live server, model or trainer is required.

![Generated session, request, lease and frozen file inputs](input-layout.svg)

Run the following block once. The four selected tests stop a database, replay requests across a crash, race two workers and abort a frozen copy. They use separate databases.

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
python3 -m pytest -q -s -rs \
  tests/extension/test_sessions.py::test_unavailable_store_blocks_admission \
  tests/extension/test_continuous.py::test_concurrent_replay_after_database_crash \
  tests/extension/test_continuous.py::test_claim_and_renewal_race \
  tests/extension/test_pg1_migration.py::test_frozen_session_copy_and_prewrite_rollback
```

**Observed excerpt** · exit 0 on Python 3.12.3 and PostgreSQL 16.16. The `<-- new:` notes are editorial. The ellipsis omits the two row lists, and pytest progress dots are removed. UC means use case, D3 means the storage decision, and ID means task identifier.

```text
UC-1 worker-b epoch=1 offline POST=503 authorized=denied  <-- new: outage blocks login and work
UC-8 pg1/sampler precommit=0 race=[3, 3, 3, 3] conflicts=1 …  <-- new: four callers get one ID in test SQL
UC-5/8 pg1 task=1 renewed=('a', 1) active=[('b', 2)] stale_renewals=0  <-- new: only generation 2 holds the test lease
D3 study rows=2 rollback=empty source=unchanged worker-b epoch=7->8 stale=denied  <-- new: abort leaves an empty target
4 passed in 5.96s
```

Require **four passes and zero skips**. After restart, compare the three `(key, ID, digest)` tuples in `before` and `after` for exact equality. IDs and worker names may change between runs. Within one run, all four race IDs must match and only one worker may hold the lease. The session epoch counts logins separately from the lease generation. In the frozen copy, epoch 8 follows fresh enrollment after the aborted transfer was retried.

## Verification

[Prepare the environment](verification.md#prepare-the-environment) once, then choose a single check. Each link opens the command, observed output and decision rule.

| Check | Evidence to look for |
| --- | --- |
| [1. Sign in, replace and revoke a session](verification.md#case-1-session-lifecycle) | 201 then 200, followed by 401 for invalid tokens |
| [2. Roll back an expired write](verification.md#case-2-expiry-before-commit) | Named pass checks the exception and zero committed effects |
| [3. Refuse admission while offline](verification.md#case-3-database-outage) | 503, authorization denied and the original session recovered |
| [4. Replay one key after a crash](verification.md#case-4-duplicate-requests-and-recovery) | Zero partial rows, one ID, one conflict, identical rows after restart |
| [5. Replace an expired lease](verification.md#case-5-lease-competition) | One current holder and zero stale renewals |
| [6. Abort a copy before cutover](verification.md#case-6-frozen-session-copy) | Two source rows, empty target after abort and old access denied on retry |
| [Control · Compare the old implementation](verification.md#control-legacy-expiry-failure) | Expected exit 1 on the old implementation only |

Earlier [local logs](results.txt) and [CI setup logs](ci-setup.txt) document prior revisions. The excerpts above come from the pinned local run.

## Progress

- [x] Move Extension sessions to PostgreSQL and check expiry and outages.
- [x] Exercise retries, crash recovery and lease competition with temporary SQL tables.
- [x] Rehearse aborting a frozen session import before new writes.
- [x] Install Extension dependencies in CI and report individual test outcomes.
- [x] Run the demo, six independent cases and the legacy control on the pinned sources.
- [ ] Integrate durable submissions (#24), worker leases (#25) and cache checks (#26) in order.
- [ ] Before cutover, verify outstanding work, holds, receipts, pending deliveries and rollback after new writes under [Accepted ADR-0021](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md#L215-L221).
- [ ] Verify external consumption, two-host recovery and joint C15/C20 behavior.
