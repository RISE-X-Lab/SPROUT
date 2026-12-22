# Checks and corrections

The [manual](verification.md#reproduce) shows the setup and the final [live logs](live.txt) show each individual command. No result from a failed run is included in the six live passes.

## Before and after

In stage 1 the existing preparation path allowed a claim after losing the space reading. The regression on the [integration base](https://github.com/RISE-X-Lab/SPROUT/tree/7f1227d867c15722ec20c59a2a1c782c9ad57b4c) failed before [reservation admission](https://github.com/RISE-X-Lab/SPROUT/commit/becefd6325a47a0ddb9f91dc3f841e80af82b0ba). This historical selection included three reservation cases.

```bash
python3 -m pytest -q -s tests/extension/test_submission.py -k m1h
```

```text
E       Failed: DID NOT RAISE Paused

tests/extension/test_submission.py:886: Failed
1 failed, 2 passed, 24 deselected in 4.45s
exit=1
```

```bash
python3 -m pytest -q -s tests/extension/test_submission.py -k m1h
```

```text
low pause=store data 59 < 60 queued=1 starts=0 fresh_hold=1 finished=1 released=1
.unknown pause=unknown filesystem or metadata queued=1 starts=0 fresh_hold=1 finished=1 released=1
.after_pin pause=unknown filesystem or metadata queued=1 starts=0 fresh_hold=1 finished=1 released=1
.
3 passed, 24 deselected in 2.95s
exit=0
```

Stage 2 first exercised the new single-worker configuration and the privacy scanner against the old harness. Both checks failed as intended. After the change the fixture rejects seven invalid layouts and both seeded leaks.

```bash
python3 -m pytest -q tests/extension/test_submission.py -k 'm1h_configuration or m1h_redaction'
```

```text
E           ValueError: expected controller and two workers
E       ImportError: cannot import name 'scan' from 'tests.extension.hosts'
2 failed, 28 deselected in 1.59s
exit=1
```

```bash
python3 -m pytest -q -s tests/extension/test_submission.py -k 'm1h_configuration or m1h_redaction'
```

```text
workers=1 invalid_configs=7 rejected default=skip
.evidence_files=1 body=1 matches=0
body_hit=rejected svg_hit=rejected clean=accepted
.
2 passed, 28 deselected in 1.50s
exit=0
```

## Live attempts

The first private registry trial stopped before a manifest refusal. The client tried HTTPS against the fixture's HTTP listener. The zero refusal counter caught the transport failure. The observer now permits pull only for the exact two loopback references and selects HTTP for those local requests. All other pull references fail closed.

```bash
python3 -m pytest -q -s -rA -x tests/extension -k m1h_live_denial
```

```text
E           assert (0 > 0)
FAILED tests/extension/test_cache.py::test_m1h_live_denial - assert (0 > 0)
1 failed, 258 deselected in 2.50s
exit=1
```

The next denial run passed. See [the final recovery trace](verification.md#live-registry-recovery). In a separate two-case run the pressure control passed. Overlap then paused during admission because two preparation-only processes also reserved trial sandboxes and uploads. The measured headroom could not cover the combined estimates. The barrier timed out.

```bash
python3 -m pytest -q -s -rs -x tests/extension -k 'm1h_live_pressure or m1h_live_overlap'
```

```text
sprout_ext.capacity._Shortage: [volume] data 3921502208 < 4563402752
1 failed, 1 passed, 257 deselected, 1 warning in 179.50s (0:02:59)
exit=1
```

The [corrected warm-up](verification.md#live-contention) charges only pull and extraction. The worker still reserves all four components. The floor, pull limit and acceptance assertions did not change. The live pressure control still exercises actual refusal.

## Local commands

Local shell checks used an isolated environment with unavailable Podman paths and the live configuration unset. These counts overlap. Success lists are omitted. The full suite reports the six disabled live cases plus 69 tests that require Podman. The warnings come from Harbor's deprecated task checksum property.

```bash
python3 -m pytest -q -s -rs tests/extension -k m1h
echo "exit=$?"
```

```text
ssssslow pause=store data 59 < 60 queued=1 starts=0 fresh_hold=1 finished=1 released=1
.unknown pause=unknown filesystem or metadata queued=1 starts=0 fresh_hold=1 finished=1 released=1
.after_pin pause=unknown filesystem or metadata queued=1 starts=0 fresh_hold=1 finished=1 released=1
.workers=1 invalid_configs=7 rejected default=skip
.evidence_files=1 body=1 matches=0
body_hit=rejected svg_hit=rejected clean=accepted
.s
=========================== short test summary info ============================
SKIPPED [6] tests/extension/hosts.py:69: single worker disabled (SPROUT_M1H_CONFIG unset)
5 passed, 6 skipped, 248 deselected in 3.02s
exit=0
```

```bash
python3 -m pytest -q -rA tests/extension
echo "exit=$?"
```

```text
SKIPPED [6] tests/extension/hosts.py:69: single worker disabled (SPROUT_M1H_CONFIG unset)
253 passed, 6 skipped in 94.78s (0:01:34)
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
SKIPPED [6] tests/extension/hosts.py:69: single worker disabled (SPROUT_M1H_CONFIG unset)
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
1006 passed, 75 skipped, 76 warnings in 421.44s (0:07:01)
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
Success: no issues found in 54 source files
gate: pass  gate/checks/type_hints.py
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

## Publication check

Keep the private list outside the checkout. Use one literal identifier per line. Include all account, host, alias, instance and address variants and any identifying hardware labels. The scanner rejects a missing list, missing evidence, symlinks and direct matches regardless of case. It additionally rejects dotted IPv4 strings. Review the text manually for identifiers absent from the list. Never publish the list or print matching values.

```bash
python3 -m tests.extension.hosts "$PRIVATE_LIST" "$PR_BODY"
```

The publication check covers all files under this evidence directory and the entire PR body, including SVG text and the raw transcript file. A clean run must exit zero and print zero matches. Recheck the body fetched from GitHub after every update.
