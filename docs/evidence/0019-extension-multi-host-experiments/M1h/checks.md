# Checks and corrections

The [manual](verification.md#reproduce) shows the setup and the pre-F1 [individual live logs](live.txt) show each individual command. No result from a failed run is included in the six live passes.

## F1 capacity refusal

The [first review](https://github.com/RISE-X-Lab/SPROUT/pull/33#issuecomment-7939299804) found two default-order failures and a 2/6 result in the explicit order. At [96bab01](https://github.com/RISE-X-Lab/SPROUT/commit/96bab01d50fbede9f05eba63785fa968a341e2d3) we reproduced the default failure on one machine with one worker. In an isolated diagnostic copy we wrapped `Capacity._check` to record the active hold files and `btrfs filesystem usage -b` on each rejection before re-raising. [Refusal records](refusals.txt) include expected pressure controls. The diagnostic observer was absent from the acceptance runs.

```bash
python3 -m pytest -q -s -rs --disable-warnings tests/extension -k m1h_live
echo "exit=$?"
```

```text
sprout_ext.capacity._Shortage: btrfs:volume data 2392973312 < 2415919104
/usr/lib64/python3.12/threading.py:763: BrokenBarrierError
1 failed, 5 passed, 253 deselected, 5 warnings in 391.13s (0:06:31)
exit=1
```

The excerpt replaces the filesystem identifier with `volume`. Only two current holds were active. Their store charges were 1,342,177,280 and 268,435,456 bytes. Adding another 268,435,456 and the 536,870,912 floor requires 2,415,919,104 bytes. The old probe subtracted 2,984,124,416 used from 5,377,097,728 allocated. It missed 314,581,188,608 unallocated bytes. Estimated free was 316,974,161,920. Metadata used 240,926,720 of 1,073,741,824 bytes. The other participants timed out at the barrier after the refusal. No previous case held a reservation. Zero hold files remained at group exit.

This is a measurement error. The first pass at [96bab01](https://github.com/RISE-X-Lab/SPROUT/commit/96bab01d50fbede9f05eba63785fa968a341e2d3) started overlap with 4,908,019,712 allocated bytes free. The reviewer saw 2,271,858,688 and 2,391,220,224. The same volume grew its data pool from 5,377,097,728 to 11,819,548,672 during the review budget check. Our replay also recorded both 4,303,355,904 and 5,377,097,728. The order changes when the probe samples an elastic pool. Enough physical space remained throughout the observed refusal.

### Inactive reservation

In the review the Dockerfile-only trial started with 2,395,123,712 data bytes. The next readings included 1,484,079,104, below the 1,879,048,192 trial requirement. The monitor sets the pause flag on a failed check. The later write guard sees that flag and reports `reservation inactive`. The review trace did not capture the monitor's initial exception. The following controlled replay verifies that mechanism, without attributing an unobserved measurement to the original monitor.

```bash
python3 - <<'PYTHON'
import asyncio
from types import SimpleNamespace
from pathlib import Path
from tempfile import TemporaryDirectory
from sprout_ext.capacity import Capacity, Volume, Paused
from tests.extension.hosts import PLAN, FLOOR


async def main(root):
    store = root / "store"
    cache = SimpleNamespace(
        graph_root=root, locks=root / "locks", pool=SimpleNamespace(store=SimpleNamespace(path=store))
    )
    free = 2395123712

    def measure(p):
        return Volume("store", free, 833404928) if p == store else Volume("other", 2**36, None)

    man = Capacity(cache, root, FLOOR, 1, measure=measure, interval=0.05)
    async with man.reserve(PLAN) as hold:
        print("start", free, "active", hold.eligible)
        free = 1484079104
        await asyncio.wait_for(hold.paused.wait(), 1)
        print("monitor", free, "active", hold.eligible)
        try:
            await hold.check()
        except Paused as error:
            print("recheck", error)


with TemporaryDirectory() as d:
    asyncio.run(main(Path(d)))
PYTHON
echo "exit=$?"
```

```text
start 2395123712 active True
monitor 1484079104 active False
recheck reservation inactive
exit=0
```

### Regression history

[0fdc919](https://github.com/RISE-X-Lab/SPROUT/commit/0fdc91977dc376b3009aee27db2d2ed83857497c) adds the regression against unchanged production code. The excerpt omits the stack. [e68d237](https://github.com/RISE-X-Lab/SPROUT/commit/e68d23716064f090ac94d3205b1503e3e7f23faf) changes the probe to share unallocated physical bytes between pools and account for duplication before admitting work. The worker estimates and floors are unchanged.

```bash
python3 -m pytest -q -s tests/extension/test_capacity.py::test_m1h_unallocated
echo "exit=$?"
```

```text
E               sprout_ext.capacity._Shortage: btrfs:fs1 data 2392973312 < 2415919104

sprout_ext/capacity.py:201: _Shortage
1 failed in 0.24s
exit=1
```

Run the same command at [e68d237](https://github.com/RISE-X-Lab/SPROUT/commit/e68d23716064f090ac94d3205b1503e3e7f23faf).

```bash
python3 -m pytest -q -s tests/extension/test_capacity.py::test_m1h_unallocated
echo "exit=$?"
```

```text
pool_free=2392973312 required=2415919104 holds=3 admitted
.
1 passed in 0.17s
exit=0
```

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

## Local commands before F1

Historical comparison at [96bab01](https://github.com/RISE-X-Lab/SPROUT/commit/96bab01d50fbede9f05eba63785fa968a341e2d3). The current run totals appear in the PR. Local shell checks used an isolated environment with unavailable Podman paths and the live configuration unset. These counts overlap. Success lists are omitted. The full suite reports the six disabled live cases plus 69 tests that require Podman. The warnings come from Harbor's deprecated task checksum property.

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
