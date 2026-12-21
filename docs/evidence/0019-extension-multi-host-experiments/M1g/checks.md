# Local checks

[Setup and per-case transcripts](verification.md#reproduce) apply to each command. All commands ran at the repository root with the isolated environment on 2026-12-21. The code under test was [29e4421](https://github.com/RISE-X-Lab/SPROUT/commit/29e4421c0d0254f1a0f2b8edc56a9859f8b2c937). The gate also checked the staged evidence. The base for comparison was [f458ef5 CI](https://github.com/RISE-X-Lab/SPROUT/actions/runs/50882370568).

The first full-suite driver ended with status 143 before a summary. Its cause is unknown. Only the complete rerun with the same arguments counts below. The targeted run excludes the 11 existing submission cases. The Extension and full runs include those cases and the same 13 M1g cases. Do not add the pass counts together.

## Recorded output

These extracts omit repetitive success lines. They retain the command summaries, all skip reasons and exit codes. The isolated Podman paths point to a missing binary and store. No live container or host configuration is required for the scripted cases.

```bash
python3 -m pytest -q -s tests/extension/test_submission.py -k m1g
echo "exit=$?"
```

```text
stable_path=yes transport_mismatch=denied changed_local_bytes=denied
.transport=valid independent_harbor_hash=mismatch published=0
.registry=denied remedy=restore_access queued=1 slots_released=1 results=0
.study/root task=08b8343f bundle=sha256:1ddca9f9 submit_exit=0 source=removed
worker=B pins=1 sprout.run=1 scripted_requests=1 worker_exit=0
postgres=restarted reopen=finished attempt=1c26277b reward=1 receipts=1
.stored_digest=mismatch queued=1 reservations=0 trials=0
.read_denied=unstaged admission_denied=queued released_pins=1 trials=0
.revoked=after_claim start=denied trials=0 released_pins=1 results=0
.provider=denied platform=denied agent_import=denied options=denied url=denied holds=0
.polls=2 reservations=2 released=2 starts=1 receipts=1 reward=0
.sealed=finished outcome=RuntimeError rewards=absent retries=0 worker_read=denied
.finish=denied state=leased visible_results=0 released_pins=1
.session=expired renewal=denied order=stop,release results=0
.trial_error=AgentTimeout private_detail=omitted damaged_result=rejected
.
13 passed, 11 deselected in 12.92s
exit=0
```

```bash
python3 -m pytest -q -rA tests/extension
echo "exit=$?"
```

```text
206 passed in 88.30s (0:01:28)
exit=0
```

```bash
./gate/run.sh
echo "exit=$?"
```

```text
gate: pass  gate/checks/comment_length.py
gate: pass  gate/checks/doc_length.py
gate: pass  gate/checks/docs_layout.py
gate: pass  gate/checks/lint.py
gate: pass  gate/checks/no_host_paths.py
gate: pass  gate/checks/src_layout.py
Success: no issues found in 52 source files
gate: pass  gate/checks/type_hints.py
exit=0
```

```bash
python3 -m pytest -q -rap
echo "exit=$?"
```

```text
SKIPPED [1] tests/api/test_api_live.py:95: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/api/test_api_live.py:173: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/api/test_api_live.py:244: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/cli/test_export.py:787: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/cli/test_export.py:852: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_live.py:213: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_live.py:223: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_live.py:237: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_live.py:247: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_live.py:255: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_live.py:263: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [2] tests/harbor/test_live.py:271: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_live.py:283: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_live.py:302: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_live.py:313: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_live.py:322: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_live.py:336: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_live.py:377: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_live.py:393: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_live.py:442: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_live.py:480: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_mini_swe_agent.py:1389: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_mini_swe_agent.py:1441: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_mini_swe_agent.py:1493: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_mini_swe_agent.py:1544: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_mini_swe_agent.py:1631: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_mini_swe_agent.py:1693: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_mini_swe_agent.py:1743: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_mini_swe_agent.py:1786: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_mini_swe_agent.py:1821: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:200: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:210: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:218: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:230: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:241: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:267: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:281: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:291: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:308: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:323: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:342: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:350: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:368: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:381: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:391: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:401: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:418: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:430: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:447: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:462: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:481: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:492: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/support/test_fakes.py:130: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/support/test_fakes.py:134: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/support/test_fakes.py:147: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/support/test_fakes.py:158: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/support/test_fakes.py:170: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/support/test_fakes.py:190: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/support/test_fakes.py:201: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/support/test_fakes.py:210: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/support/test_fakes.py:222: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/support/test_fakes.py:234: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/support/test_fakes.py:243: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/support/test_fakes.py:253: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/support/test_fakes.py:267: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/support/test_fakes.py:275: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/support/test_fakes.py:284: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/support/test_fakes.py:293: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
959 passed, 69 skipped, 76 warnings in 413.22s (0:06:53)
exit=0
```

```bash
python3 ops/contracts/ci_check.py --slot harbor
echo "exit=$?"
```

```text
100 checks, 0 failures, 0 skipped
exit=0
```

## Read the results

No M1g or Extension case failed, errored or skipped. The live checks do not count as executed. No driver status substitutes for checking the task state, attempt, receipt and outcome. The [restart case](verification.md#reopen-after-both-processes-exit) checks those independently.

The initial tests exposed a missing worker module, a missing initialization function and a missing platform argument. The targeted transcript above records the final behavior after implementation.

The 76 warnings concern Harbor's deprecated `Task.checksum` property. The 69 skips cover API (3), CLI export (2), Harbor live (17), Mini SWE Agent (9), Podman sandbox (22) and support fakes (16). The comparison run on the base had 946 passes and 69 skips. This run adds 13 passes.
