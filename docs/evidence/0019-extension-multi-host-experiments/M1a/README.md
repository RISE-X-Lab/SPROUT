# ADR-0019 M1a — local Run Store and sessions

2026-12-17 (US Pacific) · [Accepted decision](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md) · [Implementation](https://github.com/RISE-X-Lab/SPROUT/tree/5dea3c8f00ced31e0cba19b2853fd00d88552ab1) · Base `0f6f58504670f4e316dad50db8699d6729768c3b`

## UC-1 / C1 scope

| Local condition | Observable result | Reproduction |
| --- | --- | --- |
| A second Store opens the database and a separate Python process attempts a plain SQLite read. | The second owner fails, the reader gets SQLITE_BUSY, and a new file grants no group or other permissions. | `test_owner_excludes_second_store_and_external_reader` |
| A process commits a row and then exits with code 23 during another transaction. | Reopen regains ownership, rejects a concurrent owner, passes integrity_check and returns only the first row. | `test_process_exit_preserves_only_committed_data` |
| Unique constraint, deferred foreign key, nested transaction and concurrent read-modify-write operations. | Both body and commit failures roll back, a nested scope cannot commit the outer change and 32 increments persist without loss. | Store tests below |
| Reader, submitter and worker authenticate using independent random test enrollments. | Only the enrolled role and experiment are authorized. Missing or invalid credentials, wrong scheme and a forged forwarding header fail. A failed protected mutation leaves no table. | Session tests below |
| Rotate, revoke, expire and reopen sessions. | The latest epoch wins concurrent logins. Correctly enrolled sessions survive restart. Removed or changed enrollment invalidates access. Plaintext test credentials and session tokens are absent from the database file. | Session tests below |

The WSGI application expects a trusted HTTPS endpoint to supply the request scheme. Tests use HTTPX's in-process WSGI transport. No TLS handshake or deployment was performed. The service must own a private local directory on storage with functioning SQLite locks. The lock excludes ordinary SQLite connections while the owner is alive. Host file access still depends on OS permissions.

Server code can call `Service.authorized` to check the token, exact role and experiment in the same transaction as a protected operation. One session is current per subject, role and experiment. POST to `/v1/session` exchanges an enrollment bearer for a session bearer, GET inspects it and DELETE revokes it. The server clock controls expiry. The session epoch is independent of future task leases.

**Coverage limit.** This is only the authentication and persistence foundation. No submission, portable task, worker preflight, placement, claims, lease, result or paid model execution is exercised here. B-only pickup and two-worker races remain for M1h on two machines. These local results do not establish C1–C3 acceptance.

## Environment

Linux, CPython 3.12.3, SQLite 3.45.1, Harbor 0.22.0, HTTPX 0.28.1, pytest 9.2.0, mypy 2.5.0, Ruff 0.17.8. The disposable environment used the repository's editable Harbor and development dependencies. The Podman store variable pointed at an unused location separate from any user store. The full run used `PYTEST_ADDOPTS=-rs` to show skips. Output excerpts omit machine paths and credentials.

## Local commands and receipts

### Extension tests

`python3 -m pytest tests/extension -q` → exit 0

```text
.............                                                            [100%]
13 passed in 0.47s
```

### Individual cases

`python3 -m pytest tests/extension -v` → exit 0

```text
tests/extension/test_sessions.py::test_session_lifecycle PASSED          [  7%]
tests/extension/test_sessions.py::test_reject_bad_transport_and_bad_credentials PASSED [ 15%]
tests/extension/test_sessions.py::test_permissions_and_mutation_share_transaction PASSED [ 23%]
tests/extension/test_sessions.py::test_restart_and_enrollment_rotation PASSED [ 30%]
tests/extension/test_sessions.py::test_simultaneous_rotation_leaves_one_current_session PASSED [ 38%]
tests/extension/test_sessions.py::test_conflicting_enrollment_rejected PASSED [ 46%]
tests/extension/test_store.py::test_owner_excludes_second_store_and_external_reader PASSED [ 53%]
tests/extension/test_store.py::test_commit_and_rollback_survive_restart PASSED [ 61%]
tests/extension/test_store.py::test_failed_commit_rolls_back PASSED      [ 69%]
tests/extension/test_store.py::test_nested_scope_cannot_commit_outer_work PASSED [ 76%]
tests/extension/test_store.py::test_threaded_transactions_are_serialized PASSED [ 84%]
tests/extension/test_store.py::test_reject_unrelated_database PASSED     [ 92%]
tests/extension/test_store.py::test_process_exit_preserves_only_committed_data PASSED [100%]

============================== 13 passed in 0.41s ==============================
```

### Gates with Ubuntu Noble ShellCheck 0.9.0

`./gate/run.sh` → exit 0

```text
gate: pass  gate/checks/comment_length.py
gate: pass  gate/checks/doc_length.py
gate: pass  gate/checks/docs_layout.py
gate: pass  gate/checks/lint.py
gate: pass  gate/checks/no_host_paths.py
gate: pass  gate/checks/src_layout.py
Success: no issues found in 47 source files
gate: pass  gate/checks/type_hints.py
```

### Harbor contract summary

`python3 ops/contracts/ci_check.py --slot harbor` → exit 0

```text
100 checks, 0 failures, 0 skipped
```

### Repository suite

`python3 -m pytest -q` → exit 0

```text
sss..................................................................... [  8%]
.................ss..................................................... [ 17%]
........................................................................ [ 25%]
........................................................................ [ 34%]
............................sssssssssssssssss........................... [ 43%]
..................................sssssssss............................. [ 51%]
........................................................................ [ 60%]
........................................................................ [ 68%]
........................................................................ [ 77%]
..............................................................ssssssssss [ 86%]
ssssssssssss.........................................................s.s [ 94%]
.s.s.s.s.s.s.s.s.s.s.s.s.s.s...............                              [100%]
=============================== warnings summary ===============================
tests/api/test_resume_errors.py: 12 warnings
tests/harbor/test_mini_swe_agent.py: 33 warnings
tests/harbor/test_openhands.py: 31 warnings
  <venv>/lib/python3.12/site-packages/harbor/trial/trial.py:848: DeprecationWarning: Task.checksum will be deprecated soon. Use TrialLock.task.digest from the trial lock when you need the task content hash.
    task_checksum=self.task.checksum,

-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html
766 passed, 69 skipped, 76 warnings in 333.99s (0:05:33)
```

All 69 skipped cases require a live btrfs store. The 76 warnings concern Harbor's deprecated Task.checksum. Skip counts grouped from the pytest summary follow.

- `tests/api/test_api_live.py` — 3
- `tests/cli/test_export.py` — 2
- `tests/harbor/test_live.py` — 17
- `tests/harbor/test_mini_swe_agent.py` — 9
- `tests/sprout_sandbox/test_podman_live.py` — 22
- `tests/support/test_fakes.py` — 16

## Tool compatibility

A separate run with ShellCheck 0.12.0 flagged existing scripts. Both files match the pinned base. Recheck with `git diff 0f6f58504670f4e316dad50db8699d6729768c3b HEAD -- ops/btrfs_store.sh ops/setup_podman.sh`. Neither the scripts nor gate rules were changed. No warnings were disabled.

### ShellCheck 0.12.0 diagnostic excerpt

`./gate/run.sh` → exit 1

```text
In ops/btrfs_store.sh line 59:
                                                      ^-----------------------------^ SC2337 (warning): In pipefail mode, the exit code of grep -q/-m/-L is subject to a race. Use a non-pipe input like '< <(cmd)' or '<<<' instead.
In ops/setup_podman.sh line 117:
                                                               ^-----------------------^ SC2337 (warning): In pipefail mode, the exit code of grep -q/-m/-L is subject to a race. Use a non-pipe input like '< <(cmd)' or '<<<' instead.
In ops/setup_podman.sh line 266:
           ^------------^ SC2115 (warning): Use "${var:?}" to ensure this never expands to /root .
gate: FAIL  gate/checks/lint.py
```
