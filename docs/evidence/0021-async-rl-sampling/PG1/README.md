# Replay the PG1 Run Store checks

Use the [PG1 test revision](https://github.com/RISE-X-Lab/SPROUT/tree/7ff7b2ab60d5ff33c88a35ca49000a169628a25e) or its evidence commit. [Accepted ADR-0021](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md#L299) defines the wider C11 case. [Run output](results.txt) records the local checks.

## Check the CI setup

The [setup replay](ci-setup.txt) records the missing imports and the fix. In the [PR checks](https://github.com/RISE-X-Lab/SPROUT/pull/29/checks), open the push run matching the head SHA. Check both server tool versions under “Set up Extension PostgreSQL tests”. In “Test every layer”, search for `PASSED tests/extension/` and compare the individual PG1 cases with the replay. A green job alone cannot establish which tests ran.

## Start with a disposable database

Run as an ordinary user in a fresh clone. Use a new directory outside the clone for the tools. On Ubuntu 24.04 with the PostgreSQL 16 client libraries, Python 3.12 and venv available, run these commands from the repository root.

```bash
work=$(mktemp -d)
python3.12 -m venv "$work/env"
source "$work/env/bin/activate"
python3 -m pip install -e '.[dev]' -r sprout_ext/requirements.txt
(
    cd "$work" || exit 1
    apt download postgresql-16 shellcheck
    dpkg-deb -x postgresql-16_*.deb tools
    dpkg-deb -x shellcheck_*.deb tools
)
export PATH="$work/tools/usr/lib/postgresql/16/bin:$work/tools/usr/bin:$PATH"
postgres --version
initdb --version
pg_ctl --version
python3 -m pytest -q -s -rs tests/extension
```

The [fixture](../../../../tests/extension/conftest.py) creates a cluster for each database test. It clears PostgreSQL environment overrides, disables TCP and puts the socket under a private directory. Only synthetic identities enter the cluster. The Store uses the unprivileged database owner. No existing database or service credentials are needed. A skipped database test leaves that case unverified.

## Read the results

| Case | What to inspect | Limits |
| --- | --- | --- |
| UC-1, C1 | [Session tests](../../../../tests/extension/test_sessions.py#L28) call the WSGI endpoint in process. Check role, experiment, enrollment, rotation and expiry. At shutdown, login returns 503. The previous epoch still works after restart. A saturated one-connection pool refuses a second login. | Real PostgreSQL and service code. Synthetic clock in expiry cases. No network TLS or two-host pickup. |
| UC-1, UC-8 | [Store tests](../../../../tests/extension/test_store.py#L15) terminate a backend and exit a writer process. A fresh connection sees only the committed row. A deferred constraint failure leaves no partial write. | Production transaction interface. No live worker. |
| UC-8, C11 | [Replay](../../../../tests/extension/test_continuous.py#L57) interrupts a transaction, races four callers under one identity, changes a digest and drops a reply. Compare each key, task ID and digest before and after immediate database shutdown and restart. All four callers must return one ID. IDs can vary across runs. | Real database crash recovery. Test-only request table and SQL. The missing response is simulated after commit. No sampler transport or consumer. |
| UC-5, UC-8, C6 and C11 | [Lease race](../../../../tests/extension/test_continuous.py#L101) compares two workers. Only the holder renews. After forced expiry the second worker owns generation 2. Both attempts to renew generation 1 fail. | Test-only conditional writes with real row locks and server time. No worker termination, real heartbeat timing or funding policy. |
| D3 | [Offline rehearsal](../../../../tests/extension/test_pg1_migration.py#L14) copies two synthetic M1a rows. An abort clears the destination and leaves the frozen source intact. The next import invalidates prior tokens. A fresh enrollment advances epoch 7 to 8. | Tests only the session shape and rollback before destination use. No migration tool or production cutover. |

## Check the repository

Keep live Podman tests away from existing stores. Use a fresh home and a nonexistent store for this run. PyPI access is needed for some packaging tests.

```bash
mkdir "$work/home"
export HOME="$work/home" SPROUT_PODMAN_STORE="$work/home/unused-podman-store"
export PYTEST_ADDOPTS=-rs
./gate/run.sh
python3 -m pytest -q
python3 ops/contracts/ci_check.py --slot harbor
```

## Plan the next integration

Keep deployments on hold. Rehearse transfer and rollback with outstanding work, receipts, holds, leases and verified bytes before relying on migrated data. Fence the source, reconcile changes after destination writes and rotate authority before reopening. Never enable two writers.

1. Rebase [#24](https://github.com/RISE-X-Lab/SPROUT/pull/24) after PG1. Keep bundle verification, handles and conflict tests. Use `Service.authorized` with psycopg parameters, BYTEA and a unique experiment, subject and request key. Replace rowid ordering. Bind the full request digest and input bytes in one transaction.
2. Rebase [#25](https://github.com/RISE-X-Lab/SPROUT/pull/25) on that task interface. Keep replay and watchdog cases. Lock the task before reading server time. Bind grants to the session, attempt, token and generation. Check admission, cancellation and budget before replacement.
3. Rebase [#26](https://github.com/RISE-X-Lab/SPROUT/pull/26) against those claims. Keep cache checks and diagnostics. Revalidate freshness at claim time.

PG1 exposes only Store transactions and sessions. It has no continuous result feed, held rollout with two fast completions, consumer restart, acknowledgment ledger, chunk recovery, external inference or joint C15/C20 evidence.

## Reproduce the original expiry failure

Use a clone that contains the Extension base commit. This check runs only the old M1a store and service in a scratch directory. The new test should exit 1 with `DID NOT RAISE Unauthorized` on that revision. The same test passes on PG1.

```bash
scratch=$(mktemp -d)
git archive 81bcc6480f3334a5937fc3e1c2a22c806893273a sprout_ext/store.py sprout_ext/service.py tests/extension/conftest.py | tar -x -C "$scratch"
cp tests/extension/test_sessions.py "$scratch/tests/extension/"
(cd "$scratch" && python3 -m pytest -q tests/extension/test_sessions.py::test_expiry_before_commit_rolls_back)
```
