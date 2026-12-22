# Reproduce

Run each scenario from the SPROUT repository root in a clean checkout of this PR. The individual runs used [implementation feec3c6](https://github.com/RISE-X-Lab/SPROUT/commit/feec3c6c3470cf78349fce017281dbc9c243ebb2) on 2026-12-21. These six isolated examples predate the capacity correction. Their original byte readings count only allocated pools. The two F1 checks below use [e68d237](https://github.com/RISE-X-Lab/SPROUT/commit/e68d23716064f090ac94d3205b1503e3e7f23faf). Use the [group protocol](hosts.md#repeat-both-orders) for repeatability on the published head. [Integration base 7f1227d](https://github.com/RISE-X-Lab/SPROUT/tree/7f1227d867c15722ec20c59a2a1c782c9ad57b4c) supplies the previously accepted capacity, cache, lease and submission code.

## Environment

Use an unprivileged Linux amd64 shell, Python 3.12 with venv, Git, PostgreSQL 16 server binaries on PATH and a private scratch directory. Install packages from an approved source. Keep provider keys out of this environment. Local checks used Python 3.12.3, PostgreSQL 16.16, pytest 9.2.0, psycopg 3.3.10, Harbor 0.22.0 and ShellCheck 0.9.0. Live checks on one machine used Python 3.12.16, PostgreSQL 16.16, pytest 9.2.0, rootless Podman 6.1.3 and btrfs. Keep Python assertions enabled.

```bash
set -eu
test "$(id -u)" -ne 0
scratch=$(mktemp -d)
python3.12 -m venv "$scratch/venv"
source "$scratch/venv/bin/activate"
python3 -m pip install -e '.[harbor,dev]' -r sprout_ext/requirements.txt
export LITELLM_LOCAL_MODEL_COST_MAP=True
unset SPROUT_M1H_CONFIG
initdb --version
python3 --version
```

## Inputs

For live commands, prepare [private storage, the service and two OCI layouts](hosts.md#isolation). Set `SPROUT_M1H_CONFIG` to the absolute path of the approved file described in [Configuration](hosts.md#configuration). The command selects a fresh set of directories via its case name. Each process submits a new experiment using a temporary copy of the Harbor shell task and a unique overlay proof. The publisher removes that copy and exits. The loopback script writes the expected answer, then ends the conversation. The verifier checks the replayed proof before scoring.

Store IDs are anonymous filesystem and inode hashes. The two byte counts are the store's measured data and metadata headroom at entry. Digests, identities, timing and available capacity vary. The six live commands show warning totals without lengthy warning details. A skip or missing business assertion never establishes live behavior. The local commands explicitly disable live activation. No command needs objects left by a previous case.

![Image inputs and observed pull timeline](input.svg)

## Third reservation

**Question** · Can a second warm-up join an active trial and first warm-up when the allocated data pool is temporarily short?

**Expected behavior** · With the captured single data and DUP metadata profile, admit and recheck the third hold. Use the original growth estimates and floors. This local replay uses real hold files and substitutes the filesystem readings. It requires no live configuration.

**Command and observed output**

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

**How to check** · The required data exceeds the allocated headroom by 22,945,792 bytes. Three simultaneous holds must survive the recheck. See the [original refusal and fix](checks.md#f1-capacity-refusal).

## Profile accounting

**Question** · Can the probe count the same physical space twice or accept an ambiguous layout?

**Expected behavior** · With 401 spare physical bytes, single data gains 200 logical bytes and DUP metadata gains 100. Round down the odd byte. Limit data to the filesystem reading. Reject mixed, missing, duplicate, inconsistent and unsupported profiles.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_capacity.py::test_linux_probe
echo "exit=$?"
```

```text
usage data=100 metadata=20 spare=401 split=300/120 statfs_cap=48 ambiguous=unknown
.
1 passed in 0.17s
exit=0
```

**How to check** · The two original headrooms of 100 and 20 become 300 and 120. The cap case must return 48. The test separately checks both single and DUP and the blocked cases.

## Live pickup

**Question** · Can the worker run after the source disappears and refuse an invalid graph first?

**Expected behavior** · Invalid credentials fail. A wrong graph blocks admission. Correct preflight on the same queued task allows a verified trial and a fresh reader can reopen it.

**Command and observed output**

```bash
python3 -m pytest -q -s -rs --disable-warnings tests/extension/test_submission.py::test_m1h_live_pickup
echo "exit=$?"
```

```text
publisher_exit=0 source=gone digest=99ecebdf156b
store_id=6c830898d3700c3b bytes 3995955200 metadata 775077888
credential=checked rootless=true cold=absent
bad_graph refused queued=1 requests=0
verified=true overlay=replayed scripted_requests=2
reopen finished {'reward': 1.0} leases=1 receipts=1
.
1 passed, 1 warning in 50.47s
exit=0
```

**How to check** · Check source=gone, zero requests on refusal, two scripted requests after recovery and exactly one finished lease and receipt. The test checks task identity and the local trial output.

## Live declared image

**Question** · Does this base selection preserve COPY and RUN through cold preparation, warm reuse and eviction?

**Expected behavior** · Start absent. Two preparations must agree on the read-only image ID. The reward requires overlay replay. Veto removal first, then permit the idle base to be removed. Reject an aged success.

**Command and observed output**

```bash
python3 -m pytest -q -s -rs --disable-warnings 'tests/extension/test_cache.py::test_m1h_live_inventory[declared]'
echo "exit=$?"
```

```text
publisher_exit=0 source=gone digest=4b886b6883b1
store_id=106a9de5001c63c4 bytes 3874697216 metadata 770113536
credential=checked rootless=true cold=absent
ready 179b34bd0da8 ro=true platform=linux/amd64
ready 179b34bd0da8 ro=true platform=linux/amd64
verified=true overlay=replayed scripted_requests=2
owner_veto=kept removed ['base']
aged=61 ttl=60 coverage=unknown evicted=image-only
reopen finished {'reward': 1.0} leases=1 receipts=1
.
1 passed, 1 warning in 51.32s
exit=0
```

**How to check** · Compare both ready lines, successful replay and the fresh image-only observation. A controlled report age of 61 seconds exceeds the 60-second lifetime. Check coverage=unknown and the reopened reward.

## Live Dockerfile only

**Question** · Does this base selection preserve COPY and RUN through cold preparation, warm reuse and eviction?

**Expected behavior** · Start absent. Two preparations must agree on the read-only image ID. The reward requires overlay replay. Veto removal first, then permit the idle base to be removed. Reject an aged success.

**Command and observed output**

```bash
python3 -m pytest -q -s -rs --disable-warnings 'tests/extension/test_cache.py::test_m1h_live_inventory[dockerfile]'
echo "exit=$?"
```

```text
publisher_exit=0 source=gone digest=51ad781d3f82
store_id=8ed560f07d93bccb bytes 3995848704 metadata 774946816
credential=checked rootless=true cold=absent
ready 179b34bd0da8 ro=true platform=linux/amd64
ready 179b34bd0da8 ro=true platform=linux/amd64
verified=true overlay=replayed scripted_requests=2
owner_veto=kept removed ['base']
aged=61 ttl=60 coverage=unknown evicted=image-only
reopen finished {'reward': 1.0} leases=1 receipts=1
.
1 passed, 1 warning in 51.80s
exit=0
```

**How to check** · Compare both ready lines, successful replay and the fresh image-only observation. A controlled report age of 61 seconds exceeds the 60-second lifetime. Check coverage=unknown and the reopened reward.

## Live registry recovery

**Question** · Can the operator recover a refused cold pull without changing the pinned image?

**Expected behavior** · The local registry must receive and reject a real manifest request. Show the affected image, access reason and remedy. Keep the task queued and the image absent. Restore reads and retry preparation with the same digest.

**Command and observed output**

```bash
python3 -m pytest -q -s -rs --disable-warnings tests/extension/test_cache.py::test_m1h_live_denial
echo "exit=$?"
```

```text
publisher_exit=0 source=gone digest=787d0c5aa2b8
store_id=048cde1f1b6b2b4f bytes 3992829952 metadata 774930432
credential=checked rootless=true cold=absent
image@sha256:4fe1e2a1e2068a93c8c5992a0a2e3edadacbfaa75ee1301bf6cd577a86b990a2 (linux/amd64): registry access denied. Restore pull access for the worker account in its configured registry or mirror, then retry prepare with the same pinned image.
ready 179b34bd0da8 ro=true platform=linux/amd64
access=restored digest=sha256:4fe1e2a1e2068a93c8c5992a0a2e3edadacbfaa75ee1301bf6cd577a86b990a2
verified=true overlay=replayed scripted_requests=2
reopen finished {'reward': 1.0} leases=1 receipts=1
.
1 passed, 1 warning in 51.30s
exit=0
```

**How to check** · Compare the two full digest strings, the read-only platform check and the final receipt. The assertion requires a registry refusal, so a failed connection cannot pass. The endpoint is replaced by image in the diagnostic.

## Live contention

**Question** · Can preparation processes race one worker under a shared pull cap?

**Expected behavior** · One worker and two warm-ups start together. The primary image is requested twice and the auxiliary once. Require one pull and one export for each, peak one pull, two completed preparations and one sealed trial.

**Command and observed output**

```bash
python3 -m pytest -q -s -rs --disable-warnings tests/extension/test_capacity.py::test_m1h_live_overlap
echo "exit=$?"
```

```text
publisher_exit=0 source=gone digest=20cb41936583
store_id=f85d66bfce2c5fb1 bytes 4908019712 metadata 851361792
credential=checked rootless=true cold=absent
verified=true overlay=replayed scripted_requests=2
timeline_ms [(0, 'pull', 'auxiliary'), (1444, 'end', 'auxiliary'), (1484, 'pull', 'warm'), (2192, 'export', 'auxiliary'), (2264, 'end', 'warm'), (3731, 'export', 'warm')]
peak 1 exports ['auxiliary', 'warm']
reopen finished {'reward': 1.0} leases=1 receipts=1
.
1 passed, 1 warning in 50.72s
exit=0
```

**How to check** · Pair each pull with its end before the next pull. Each export marks extraction. The winner for the primary may be either the worker or the warm-up. Check the reopened reward separately.

## Live pressure

**Question** · Can a shortage pause new work and preserve active and retained data?

**Expected behavior** · An unavailable upload reading and oversized growth each block claim. Owner veto protects the idle entry. An affirmative check permits removal only of that entry. Restore the normal plan and obtain a new hold.

**Command and observed output**

```bash
python3 -m pytest -q -s -rs --disable-warnings tests/extension/test_capacity.py::test_m1h_live_pressure
echo "exit=$?"
```

```text
publisher_exit=0 source=gone digest=ea3fc698d126
store_id=c8ec5d556618d013 bytes 3883823104 metadata 769769472
credential=checked rootless=true cold=absent
unknown refused queued=1 requests=0
low refused queued=1 requests=0
owner_veto=kept idle=removed protected=sandbox,snapshot,input,trial,upload unchanged=true 74516c750a8cb1a9
verified=true overlay=replayed scripted_requests=2
reopen finished {'reward': 1.0} leases=1 receipts=1
.
1 passed, 1 warning in 59.48s
exit=0
```

**How to check** · Require both refusals with no calls, unchanged=true, one receipt and reward 1. The test checks actual sentinel bytes in the running sandbox and snapshot, sidecars, object identities and three protected files. The printed fingerprint summarizes the inventory.

## Lost reading after pin

**Question** · Can the worker proceed on an old pin?

**Expected behavior** · Lose the reading after preparation. Pause before claim and release the pin. Restore 100 data and 20 metadata bytes. A fresh reservation can run the same task once.

**Command and observed output**

```bash
env -u SPROUT_M1H_CONFIG python3 -m pytest -q -s 'tests/extension/test_submission.py::test_m1h_reservation[after_pin]'
echo "exit=$?"
```

```text
after_pin pause=unknown filesystem or metadata queued=1 starts=0 fresh_hold=1 finished=1 released=1
.
1 passed in 1.18s
exit=0
```

**How to check** · Real PostgreSQL is paired with a synthetic meter, storage and trial. Check queued=1 and starts=0 on refusal, followed by fresh_hold=1, finished=1 and released=1.

## One byte short

**Question** · Can the worker overbook the store?

**Expected behavior** · Reject 59 bytes against 60 required including the floor. Restore 100 data and 20 metadata bytes. A fresh reservation can run the same task once.

**Command and observed output**

```bash
env -u SPROUT_M1H_CONFIG python3 -m pytest -q -s 'tests/extension/test_submission.py::test_m1h_reservation[low]'
echo "exit=$?"
```

```text
low pause=store data 59 < 60 queued=1 starts=0 fresh_hold=1 finished=1 released=1
.
1 passed in 1.22s
exit=0
```

**How to check** · Real PostgreSQL is paired with a synthetic meter, storage and trial. Check queued=1 and starts=0 on refusal, followed by fresh_hold=1, finished=1 and released=1.

## Unknown capacity

**Question** · Can the worker claim without a store reading?

**Expected behavior** · Pause before preparation when the measurement is unavailable. Restore 100 data and 20 metadata bytes. A fresh reservation can run the same task once.

**Command and observed output**

```bash
env -u SPROUT_M1H_CONFIG python3 -m pytest -q -s 'tests/extension/test_submission.py::test_m1h_reservation[unknown]'
echo "exit=$?"
```

```text
unknown pause=unknown filesystem or metadata queued=1 starts=0 fresh_hold=1 finished=1 released=1
.
1 passed in 1.17s
exit=0
```

**How to check** · Real PostgreSQL is paired with a synthetic meter, storage and trial. Check queued=1 and starts=0 on refusal, followed by fresh_hold=1, finished=1 and released=1.

## Configuration

**Question** · Can the switch be omitted or misconfigured?

**Expected behavior** · Skip by default. Accept a single isolated layout. Reject extra workers, relative or overlapping paths, database overlap, a network address, missing approval and repeated layouts.

**Command and observed output**

```bash
env -u SPROUT_M1H_CONFIG python3 -m pytest -q -s tests/extension/test_submission.py::test_m1h_configuration
echo "exit=$?"
```

```text
workers=1 invalid_configs=7 rejected default=skip
.
1 passed in 0.21s
exit=0
```

**How to check** · Check all seven invalid inputs are rejected. The test opens no containers or connections.

## Redaction control

**Question** · Does the scanner cover both evidence and PR prose?

**Expected behavior** · Seed a mixed-case synthetic identifier separately into a body and an SVG. Reject both, then accept the clean pair.

**Command and observed output**

```bash
env -u SPROUT_M1H_CONFIG python3 -m pytest -q -s tests/extension/test_submission.py::test_m1h_redaction
echo "exit=$?"
```

```text
evidence_files=1 body=1 matches=0
body_hit=rejected svg_hit=rejected clean=accepted
.
1 passed in 0.21s
exit=0
```

**How to check** · Check the two rejections and a clean result. The actual publication scan is a separate check.

## Claim exclusivity

**Question** · Does the existing PostgreSQL claim test still enforce one winner?

**Expected behavior** · Run two independent connections against one root. Exactly one grant survives and one receipt can be reopened.

**Command and observed output**

```bash
env -u SPROUT_M1H_CONFIG python3 -m pytest -q -s tests/extension/test_claims.py::test_claim_race
echo "exit=$?"
```

```text
study/root task=d62f3be2 digest=sha256:0a17f7a7 connections=2
winner=[redacted] grants=1 generation=1 seconds=600 input=verified
reopen=queued,leased,finished receipts=1
.
1 passed in 0.94s
exit=0
```

**How to check** · Compare connections=2 with grants=1 and receipts=1. The fixture winner label is redacted. This is a database control outside the live set.
