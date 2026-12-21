# Local checks

[Reproduce](verification.md#reproduce) covers setup and versions. Run from the repository root. The [integration base](https://github.com/RISE-X-Lab/SPROUT/actions/runs/50920717441) passed 1001 tests and skipped 69. The complete local commands below use [901d385](https://github.com/RISE-X-Lab/SPROUT/commit/901d3852795a94e52b8eded739ce87d8dbea3f56) plus the documentation checked by the gate. Counts overlap.

## Red and green

How can we tell that a pin did not guarantee capacity? The new regression changes the meter immediately after preparation. On the base with the new tests, the worker skipped the capacity check at admission. The initial low and unknown cases already paused at reservation. Only the lost reading after pin failed.

```bash
python3 -m pytest -q -s tests/extension/test_submission.py -k m1h
echo "exit=$?"
```

```text
low pause=store data 59 < 60 queued=1 starts=0 fresh_hold=1 finished=1 released=1
.unknown pause=unknown filesystem or metadata queued=1 starts=0 fresh_hold=1 finished=1 released=1
.F
=================================== FAILURES ===================================
_______________________ test_m1h_reservation[after_pin] ________________________
        monkeypatch.setattr("sprout.run", trial)
>       with pytest.raises(Paused) as error:
E       Failed: DID NOT RAISE Paused

tests/extension/test_submission.py:886: Failed
1 failed, 2 passed, 24 deselected in 4.45s
exit=1
```

The same command after [becefd6](https://github.com/RISE-X-Lab/SPROUT/commit/becefd6325a47a0ddb9f91dc3f841e80af82b0ba) passed all three cases. The earlier selection contained only the reservation cases. At the final revision use `-k m1h_reservation` for that same subset.

```bash
python3 -m pytest -q -s tests/extension/test_submission.py -k m1h
echo "exit=$?"
```

```text
low pause=store data 59 < 60 queued=1 starts=0 fresh_hold=1 finished=1 released=1
.unknown pause=unknown filesystem or metadata queued=1 starts=0 fresh_hold=1 finished=1 released=1
.after_pin pause=unknown filesystem or metadata queued=1 starts=0 fresh_hold=1 finished=1 released=1
.
3 passed, 24 deselected in 2.95s
exit=0
```

The two-worker regression fixture also exposed a real change in accounting. Its original fake volume provided 100 bytes. Two concurrent 50-byte holds require 110 bytes including the shared floor. The competition setup now supplies exactly 110. The independent low test retains 59 against a requirement of 60. No production threshold or assertion was relaxed.

The offline configuration test initially failed before the controller module existed. It now accepts a same-host pair, rejects seven invalid layouts and checks the disabled switch.

```bash
python3 -m pytest -q -s tests/extension/test_submission.py::test_m1h_configuration
echo "exit=$?"
```

```text
E       ModuleNotFoundError: No module named 'tests.extension.hosts'

tests/extension/test_submission.py:903: ModuleNotFoundError
1 failed in 0.27s
exit=1
```

```bash
python3 -m pytest -q -s tests/extension/test_submission.py::test_m1h_configuration
echo "exit=$?"
```

```text
off=skip same_host_accounts=accepted invalid_configs=7 rejected connections=0
.
1 passed in 0.22s
exit=0
```

## Final local commands

Timings and the individual skip records come from the named runs. Long success lists are omitted.

```bash
python3 -m pytest -q -s -rs tests/extension -k m1h
echo "exit=$?"
```

```text
sssssssssslow pause=store data 59 < 60 queued=1 starts=0 fresh_hold=1 finished=1 released=1
.unknown pause=unknown filesystem or metadata queued=1 starts=0 fresh_hold=1 finished=1 released=1
.after_pin pause=unknown filesystem or metadata queued=1 starts=0 fresh_hold=1 finished=1 released=1
.off=skip same_host_accounts=accepted invalid_configs=7 rejected connections=0
.ss
=========================== short test summary info ============================
SKIPPED [12] tests/extension/hosts.py:64: M1h live A/B disabled (SPROUT_M1H_CONFIG unset)
4 passed, 12 skipped, 248 deselected in 3.17s
exit=0
```

```bash
python3 -m pytest -q -rs tests/extension -k m1h_live
echo "exit=$?"
```

```text
ssssssssssss                                                             [100%]
=========================== short test summary info ============================
SKIPPED [12] tests/extension/hosts.py:64: M1h live A/B disabled (SPROUT_M1H_CONFIG unset)
12 skipped, 252 deselected in 0.20s
exit=0
```

```bash
python3 -m pytest -q -rA tests/extension
echo "exit=$?"
```

```text
SKIPPED [12] tests/extension/hosts.py:64: M1h live A/B disabled (SPROUT_M1H_CONFIG unset)
252 passed, 12 skipped in 95.40s (0:01:35)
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
python3 -m pytest -q -rap
echo "exit=$?"
```

```text
SKIPPED [1] tests/api/test_api_live.py:95: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/api/test_api_live.py:173: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/api/test_api_live.py:244: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/cli/test_export.py:787: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/cli/test_export.py:852: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [12] tests/extension/hosts.py:64: M1h live A/B disabled (SPROUT_M1H_CONFIG unset)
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
1005 passed, 81 skipped, 76 warnings in 427.19s (0:07:07)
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

Read the skip reasons separately. Twelve cases require the A/B opt-in. The other 69 require live Podman, unavailable in the isolated PATH. Harbor reports 76 warnings for the deprecated Task.checksum property. No stage 2 case contributed a pass.
