# Test record

## Local results

The [first test commit](https://github.com/RISE-X-Lab/SPROUT/commit/ae8aed71bd26b5e1b75a80c6fa5faa11d002f0f6) failed at collection because the adapter did not exist. [Additional tests](https://github.com/RISE-X-Lab/SPROUT/commit/a168a9bf45e46a4d39a7a4ddd3bea2f81ddcb7d8) caught a stale release when the store disappeared. [Implementation](https://github.com/RISE-X-Lab/SPROUT/commit/9a7c8e6dfafdf3ef666c00cc93496277733d7ce6) passed all 23 cases.

| Command | Passed | Failed | Errors | Skipped | Exit |
| --- | ---: | ---: | ---: | ---: | ---: |
| `python3 -m pytest -qs tests/extension/test_recovery.py` | 23 | 0 | 0 | 0 | 0 |
| `python3 -m pytest -q -rA tests/extension` | 277 | 0 | 0 | 6 | 0 |
| `python3 -m pytest -q` | 1030 | 0 | 0 | 75 | 0 |
| `./gate/run.sh` | 7 | 0 | 0 | 0 | 0 |
| `python3 ops/contracts/ci_check.py --slot harbor` | 100 | 0 | 0 | 0 | 0 |

The full suite includes the Extension checks. The 75 skips include 69 Podman cases and 6 disabled live worker cases. Neither group counts as a pass. Two initial shells exited 143 without pytest totals. The signal source is unknown. The table reports completed reruns with unchanged assertions.

## Skips

| File | Count | Reason |
| --- | ---: | --- |
| `tests/api/test_api_live.py` | 3 | Requires Podman |
| `tests/cli/test_export.py` | 2 | Requires Podman |
| `tests/extension/hosts.py` | 6 | Live worker disabled |
| `tests/harbor/test_live.py` | 17 | Requires Podman |
| `tests/harbor/test_mini_swe_agent.py` | 9 | Requires Podman |
| `tests/sprout_sandbox/test_podman_live.py` | 22 | Requires Podman |
| `tests/support/test_fakes.py` | 16 | Requires Podman |

## Red and green

The initial run at `ae8aed7` exercised the new import. The missing module was a collection error, not a behavioral failure.

```text
python3 -m pytest -q tests/extension/test_recovery.py
E   ModuleNotFoundError: No module named 'sprout_ext.parents'
1 error in 0.07s
exit=2
```

The following separate observation used the in-progress adapter before its first commit, alongside the tests committed at `a168a9b`. A missing store prevented resume, but the release was still visible. That intermediate implementation is not in the test-only commit.

```text
python3 -m pytest -qs --tb=short tests/extension/test_recovery.py -k 'rotation or waiting_poll or disappears'
waiting polls=2 staging=0 reservations=0 starts=0 scripted calls=0 cost=0
.rotated during inspection, old report denied, fresh proof accepted, revoked version=2
.F
=================================== FAILURES ===================================
____________________________ test_store_disappears _____________________________
tests/extension/test_recovery.py:310: in test_store_disappears
    assert c.status().state == WAIT and c.status().version == 2
E   AssertionError: assert ('released' == 'waiting_for_parent'
E
E     - waiting_for_parent
E     + released)
1 failed, 2 passed, 20 deselected in 2.77s
exit=1
```

Moving pin acquisition inside the invalidation guard fixed that boundary. The [manual](verification.md#23-store-loss) runs the final regression independently.

```text
python3 -m pytest -qs tests/extension/test_recovery.py
expired past lease, waiting leases=0 independent=claimed
version=2 concurrent releases=1 replay=0 pinned step=2 next=waiting version=3
.same paths and display label, different enrollment denied, submitter denied
.sealed input replay stable, overwrite and unsealed task rejected
.marker blocked marker
.filesystem blocked filesystem
.config blocked config
.journal blocked journal
.task content blocked task content
.task path blocked task path, trial name, config
.run blocked checkpoint run, journal
.step blocked step, unavailable checkpoint, journal
.swept blocked swept, unavailable checkpoint, journal
.snapshot id blocked snapshot id, unavailable checkpoint, journal
.snapshot uuid blocked snapshot uuid
.sidecar blocked sidecar
.read-only blocked read-only
.missing snapshot blocked unavailable checkpoint, missing snapshot, snapshot uuid
.trial path blocked trial path
.missing inputs blocked config, journal, run, journal store, step, sidecar
.deleted after proof, starts=0 waiting version=2 confirmed loss=needs_choice
.waiting polls=2 staging=0 reservations=0 starts=0 scripted calls=0 cost=0
.rotated during inspection, old report denied, fresh proof accepted, revoked version=2
.store unavailable before pin, waiting version=2
.
23 passed in 19.03s
exit=0
```

## Regression excerpts

Use the [reproduction environment](verification.md#reproduce). These are summary excerpts. Individual test output appears alongside each command in the manual.

```text
python3 -m pytest -q -rA tests/extension
277 passed, 6 skipped in 116.46s (0:01:56)
exit=0

python3 -m pytest -q
1030 passed, 75 skipped, 76 warnings in 467.56s (0:07:47)
exit=0

./gate/run.sh
gate: pass  gate/checks/comment_length.py
gate: pass  gate/checks/doc_length.py
gate: pass  gate/checks/docs_layout.py
gate: pass  gate/checks/lint.py
gate: pass  gate/checks/no_host_paths.py
gate: pass  gate/checks/src_layout.py
Success: no issues found in 55 source files
gate: pass  gate/checks/type_hints.py
exit=0

python3 ops/contracts/ci_check.py --slot harbor
100 checks, 0 failures, 0 skipped
exit=0
```
