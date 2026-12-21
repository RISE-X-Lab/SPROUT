# Reproduce

Run from the repository root of this change in Bash on Linux as a regular user. [Tested source](https://github.com/RISE-X-Lab/SPROUT/tree/cdc7b1988308041a45a48e8ffc27b0f199f29138) includes [the #32 merge](https://github.com/RISE-X-Lab/SPROUT/commit/53a5b2dcb1ba100df8767edbe9f71718a163e655). The documentation commit preserves that source. Use a fresh checkout with Python 3.12, venv, Git, the PostgreSQL runtime libraries, Ubuntu package indexes and package download access. Run setup once and keep this shell. Each scenario starts with fresh private state.

```bash
test "$(id -u)" -ne 0 || exit 1
git diff --exit-code cdc7b1988308041a45a48e8ffc27b0f199f29138 -- sprout_ext tests/extension || exit 1
work=$(mktemp -d)
/usr/bin/python3.12 -m venv "$work/venv"
source "$work/venv/bin/activate"
python3 -m pip install -e '.[harbor,dev]' -r sprout_ext/requirements.txt
(
  cd "$work" || exit 1
  apt-get download postgresql-16 shellcheck
  dpkg-deb -x postgresql-16_*.deb tools
  dpkg-deb -x shellcheck_*.deb tools
)
mkdir "$work/home"
export PATH="$work/tools/usr/lib/postgresql/16/bin:$work/tools/usr/bin:$PATH"
export HOME="$work/home" SPROUT_PODMAN_BIN="$work/no-bin" SPROUT_PODMAN_STORE="$work/no-store"
export LITELLM_LOCAL_MODEL_COST_MAP=True PYTEST_ADDOPTS=-rs
initdb --version
pg_ctl --version
```

Measured 2026-12-21 on Ubuntu 24.04.4 x86_64, kernel 7.0.0-44-generic. Python 3.12.3, pytest 9.2.0, PostgreSQL 16.16, psycopg and psycopg-binary 3.3.10, psycopg-pool 3.3.4, Harbor 0.22.0, HTTPX 0.28.1, Ruff 0.17.8, mypy 2.5.0 and ShellCheck 0.9.0. This run reused locally extracted server and ShellCheck binaries and the isolated task virtual environment.

[Capacity fixtures](../../../../tests/extension/test_capacity.py) drive the real pool, file locks and subprocesses with temporary shell doubles for Podman and btrfs. The growth plan and meter use small synthetic byte counts. Graph storage has its own key unless a case shares it with the store. Uploads use the store path. Linux probe tests inject command output. No real image, snapshot or host cleanup is involved.

![Budget inputs](input.svg)

Six spawned processes request a/a/d in store one, a/b in two and c in three. Each letter encodes a synthetic linux/amd64 digest and image ID of 64 repeated digits. Start and end records count the interval inside each pull wrapper by PID. Exports count the pool's export commands. Times are relative to the first event. The test blocks the first two pulls to measure overlap. It cannot measure registry traffic.

[Database fixtures](../../../../tests/extension/conftest.py) start a private PostgreSQL cluster per case on a Unix socket with TCP disabled. M1c submits the [shell task](../../../../tests/fixtures/harbor/shell-task) as study/root with model openai/scripted. Worker A uses the [M1e fixtures](../../../../tests/extension/test_cache.py) with a synthetic Python image. The submitter and worker use temporary sessions. Each database case checks the stored task and counts rows in `task_leases`. Storage commands and capacity probes are checked outside the claim.

For the F1 cases, each temporary store starts with verified entry a. The meter returns 29 data bytes on a pressured graph and 59 on a pressured store, versus thresholds of 30 and 60. After removal it returns 49 and 89 respectively. The store meter follows the sidecar so it can model an interrupted discard. The single-volume controls switch pressure to the other volume for pass two. In the logs `base` in a removal list means the store cleanup operation, including a sidecar-only retry. The five protected payloads are compared byte for byte. [Red and green traces](checks.md#two-volume-regression) show the original defect.

For F2, the fixture calls the real `BtrfsStore.discard` and `delete` methods on a temporary base after graph removal. The property command updates a fixture file. The test intercepts the subvolume deletion command once after it observes `ro=false`. The control interrupts the preceding property command. The store meter follows the base. `retry` counts removals on the next pass. `protected=5` means the sandbox, snapshot, input, trial and pending upload payloads match their initial bytes. [The review replay](checks.md#writable-delete-regression) also injects the failure through a shell wrapper.

Read the assertion and the event counts together. Require one pass, zero skips and exit 0 for each command. Task prefixes (eight hex digits), event order and timings can vary. The dot is pytest progress. [Regression logs](checks.md) cover the earlier cancellation case and database controls.

## Graph headroom
**Question** · Can a separate graph afford the pull?<br>
**Expected** · Refuse before running a wrapper.<br>
**Command and observation**
```bash
python3 -m pytest -q -s 'tests/extension/test_capacity.py::test_headroom[graph]'
echo "exit=$?"
```
```text
graph graph data 29 < 30 restored=80/8 reserved=70/6 floor=10/2 admitted
.
1 passed in 0.19s
exit=0
```
**Decision** · 29 is below 20 plus 10. The next shared reading admits the plan.

## Store data
**Question** · Does upload growth count with sandbox and extraction?<br>
**Expected** · Block even though extraction alone fits.<br>
**Command and observation**
```bash
python3 -m pytest -q -s 'tests/extension/test_capacity.py::test_headroom[data]'
echo "exit=$?"
```
```text
data store data 59 < 60 restored=80/8 reserved=70/6 floor=10/2 admitted
.
1 passed in 0.17s
exit=0
```
**Decision** · 59 misses 30 + 10 + 10 + 10 by one.

## Store metadata
**Question** · Can plentiful data offset scarce metadata?<br>
**Expected** · Reject the attempt.<br>
**Command and observation**
```bash
python3 -m pytest -q -s 'tests/extension/test_capacity.py::test_headroom[metadata]'
echo "exit=$?"
```
```text
metadata store metadata 6 < 7 restored=80/8 reserved=70/6 floor=10/2 admitted
.
1 passed in 0.20s
exit=0
```
**Decision** · Six metadata bytes fall short of the required seven.

## Unknown readings
**Question** · What happens when the store cannot be measured?<br>
**Expected** · Pause before preparation.<br>
**Command and observation**
```bash
python3 -m pytest -q -s 'tests/extension/test_capacity.py::test_headroom[unknown]'
echo "exit=$?"
```
```text
unknown unknown filesystem or metadata restored=80/8 reserved=70/6 floor=10/2 admitted
.
1 passed in 0.18s
exit=0
```
**Decision** · Unknown is visible and a fresh reading allows retry.

## Shared filesystem
**Question** · Are all four projections counted together?<br>
**Expected** · Charge 70 data and 6 metadata plus one floor.<br>
**Command and observation**
```bash
python3 -m pytest -q -s 'tests/extension/test_capacity.py::test_headroom[shared]'
echo "exit=$?"
```
```text
shared same data 79 < 80 restored=80/8 reserved=70/6 floor=10/2 admitted
.
1 passed in 0.20s
exit=0
```
**Decision** · 79 fails. Exactly 80 data and 8 metadata pass.

## Changed filesystem
**Question** · Can a live hold move silently to another filesystem?<br>
**Expected** · Invalidate the original hold.<br>
**Command and observation**
```bash
python3 -m pytest -q -s 'tests/extension/test_capacity.py::test_headroom[moved]'
echo "exit=$?"
```
```text
moved filesystem changed restored=80/8 reserved=70/6 floor=10/2 admitted
.
1 passed in 0.19s
exit=0
```
**Decision** · A changed key interrupts the check even when the new volume has more space.

## Competing processes
**Question** · Can a second store spend the same graph bytes?<br>
**Expected** · Deny the child while the parent holds 20.<br>
**Command and observation**
```bash
python3 -m pytest -q -s tests/extension/test_capacity.py::test_process_reservations
echo "exit=$?"
```
```text
graph free=49 floor=10 held=20 incoming=20 second=paused released=20
.
1 passed in 0.49s
exit=0
```
**Decision** · 49 is less than 20 + 20 + 10. The child exits cleanly and the parent releases its hold.

## Periodic check
**Question** · What if capacity becomes unknown during work?<br>
**Expected** · Revoke eligibility but retain the hold until exit.<br>
**Command and observation**
```bash
python3 -m pytest -q -s tests/extension/test_capacity.py::test_periodic_recheck
echo "exit=$?"
```
```text
monitor=paused hold=retained
.
1 passed in 0.23s
exit=0
```
**Decision** · The monitor signals pause. The test checks the hold file inside and after the context.

## Before extraction
**Question** · What if space falls after a successful pull?<br>
**Expected** · Stop before exporting the base.<br>
**Command and observation**
```bash
python3 -m pytest -q -s tests/extension/test_capacity.py::test_before_extract
echo "exit=$?"
```
```text
pull=1 store free=59 required=60 exports=0 holds=0
.
1 passed in 0.24s
exit=0
```
**Decision** · One pull, zero exports and zero leaked holds show the second check ran.

## Linux probe
**Question** · How does the probe handle ambiguous pool reports?<br>
**Expected** · Accept separate data and metadata only.<br>
**Command and observation**
```bash
python3 -m pytest -q -s tests/extension/test_capacity.py::test_linux_probe
echo "exit=$?"
```
```text
df data=100 metadata=20 missing/duplicate/mixed=unknown
.
1 passed in 0.18s
exit=0
```
**Decision** · 120 minus 20 gives 100. Metadata has 20 free. Missing, duplicate and mixed pools stay unknown.

## Shared slots
**Question** · Do six preparations obey one host limit across stores?<br>
**Expected** · Reach two active pulls, pull a through d once each and export five distinct pairs.<br>
**Command and observation**
```bash
python3 -m pytest -q -s tests/extension/test_capacity.py::test_shared_slots
echo "exit=$?"
```
```text
+0ms start image=a store=two live=1
+25ms start image=c store=three live=2
+33ms end image=a store=two live=1
+37ms end image=c store=three live=0
+52ms export image=a store=two live=0
+56ms export image=c store=three live=0
+75ms start image=d store=one live=1
+77ms end image=d store=one live=0
+85ms export image=a store=one live=0
+95ms export image=d store=one live=0
+101ms start image=b store=two live=1
+102ms end image=b store=two live=0
+124ms export image=b store=two live=0
peak=2 pulls=4 exports=5 holds=0
.
1 passed in 0.71s
exit=0
```
**Decision** · Read the live column and the five image/store pairs. Two requests for a in one share an export. No hold remains.

## Cancelled pull
**Question** · Can another digest use a busy slot after two cancellations?<br>
**Expected** · Delay b until the first wrapper finishes. Reuse a on retry.<br>
**Command and observation**
```bash
python3 -m pytest -q -s 'tests/extension/test_capacity.py::test_release[cancel]'
echo "exit=$?"
```
```text
+0ms start image=a store=store live=1
+12ms end image=a store=store live=0
+35ms start image=b store=store live=1
+37ms end image=b store=store live=0
+55ms export image=b store=store live=0
+84ms export image=a store=store live=0
peak=1 pulls=2 exports=2 holds=0
.
1 passed in 0.29s
exit=0
```
**Decision** · End a precedes start b. Both bases publish once. The cancelled caller receives cancellation.

## Denied pull
**Question** · Does a denied request strand capacity?<br>
**Expected** · Release the first reservation and let the same digest retry.<br>
**Command and observation**
```bash
python3 -m pytest -q -s 'tests/extension/test_capacity.py::test_release[deny]'
echo "exit=$?"
```
```text
+0ms start image=a store=store live=1
+0ms denied image=a store=store live=0
+8ms start image=a store=store live=1
+10ms end image=a store=store live=0
+29ms export image=a store=store live=0
peak=1 pulls=2 exports=1 holds=0
.
1 passed in 0.23s
exit=0
```
**Decision** · Two starts, one denial and one export leave zero holds.

## Unknown before claim
**Question** · Can an unknown graph produce a lease?<br>
**Expected** · Keep the submitted task queued.<br>
**Command and observation**
```bash
python3 -m pytest -q -s 'tests/extension/test_capacity.py::test_postgres_capacity[unknown]'
echo "exit=$?"
```
```text
study/root 181cbca0 unknown queued leases=0 retry=leased generation=1 leases=1
.
1 passed in 1.14s
exit=0
```
**Decision** · The initial count is zero. A fresh reservation admits generation one.

## Low before claim
**Question** · Does capacity get checked after preparation?<br>
**Expected** · Block pickup on a new 59-byte reading.<br>
**Command and observation**
```bash
python3 -m pytest -q -s 'tests/extension/test_capacity.py::test_postgres_capacity[low]'
echo "exit=$?"
```
```text
study/root d075fee0 low queued leases=0 retry=leased generation=1 leases=1
.
1 passed in 1.07s
exit=0
```
**Decision** · Zero rows precede the retry. The accepted retry creates one lease.

## Monitor before claim
**Question** · What if the monitor pauses after opening the admission guard?<br>
**Expected** · Refuse the locked claim even with upstream approval.<br>
**Command and observation**
```bash
python3 -m pytest -q -s 'tests/extension/test_capacity.py::test_postgres_capacity[monitor]'
echo "exit=$?"
```
```text
study/root 02343e0b monitor queued leases=0 retry=leased generation=1 leases=1
.
1 passed in 1.17s
exit=0
```
**Decision** · The open guard reads the pause flag. Only a new reservation can obtain generation one.

## Server refusal
**Question** · Does adequate space override an upstream refusal?<br>
**Expected** · Return no grant until the upstream guard allows it.<br>
**Command and observation**
```bash
python3 -m pytest -q -s 'tests/extension/test_capacity.py::test_postgres_capacity[guard]'
echo "exit=$?"
```
```text
study/root 4d95c617 guard queued leases=0 retry=leased generation=1 leases=1
.
1 passed in 1.07s
exit=0
```
**Decision** · The queued task has zero lease rows. The approved retry creates one.

## Idle eviction
**Question** · Which entry may be reclaimed under pressure?<br>
**Expected** · Keep pinned a, referenced b, container c, input d and recently touched e. Drop f first.<br>
**Command and observation**
```bash
python3 -m pytest -q -s tests/extension/test_capacity.py::test_lru
echo "exit=$?"
```
```text
bases=abcdef touch=e pinned=a referenced=b container=c input=d LRU=f
free=69 after-base=79 after-image=10000 bases=abcde admitted
unchanged live retained input trial upload
.
1 passed in 0.45s
exit=0
```
**Decision** · The base and sidecar go together. 79 is still low. Only after image removal does the next reservation succeed. All five protected files retain their bytes.

## Changed identity
**Question** · Can a rewritten sidecar authorize removal?<br>
**Expected** · Keep the object even if its JSON still parses.<br>
**Command and observation**
```bash
python3 -m pytest -q -s 'tests/extension/test_capacity.py::test_no_reclaim[identity]'
echo "exit=$?"
```
```text
identity kept=base,sidecar,image
.
1 passed in 0.24s
exit=0
```
**Decision** · The file identity changed. The base remains ready and no image removal runs.

## Additional tag
**Question** · Can reclamation untag a second name?<br>
**Expected** · Skip the tagged image.<br>
**Command and observation**
```bash
python3 -m pytest -q -s 'tests/extension/test_capacity.py::test_no_reclaim[alias]'
echo "exit=$?"
```
```text
alias kept=base,sidecar,image
.
1 passed in 0.24s
exit=0
```
**Decision** · All three objects survive despite low graph space.

## Unknown references
**Question** · Can an inconclusive reference check count as idle?<br>
**Expected** · Require explicit confirmation.<br>
**Command and observation**
```bash
python3 -m pytest -q -s 'tests/extension/test_capacity.py::test_no_reclaim[unverified]'
echo "exit=$?"
```
```text
unverified kept=base,sidecar,image
.
1 passed in 0.23s
exit=0
```
**Decision** · The callback returns no decision. All three objects survive.

## Unknown pressure
**Question** · Should an unreadable graph trigger cleanup?<br>
**Expected** · Stop before deleting anything.<br>
**Command and observation**
```bash
python3 -m pytest -q -s 'tests/extension/test_capacity.py::test_no_reclaim[unknown]'
echo "exit=$?"
```
```text
unknown kept=base,sidecar,image
.
1 passed in 0.23s
exit=0
```
**Decision** · The caller observes a pause and inventory remains ready.

## Use pin
**Question** · Can eviction remove an in-use image?<br>
**Expected** · Skip the held entry.<br>
**Command and observation**
```bash
python3 -m pytest -q -s 'tests/extension/test_capacity.py::test_no_reclaim[pinned]'
echo "exit=$?"
```
```text
pinned kept=base,sidecar,image
.
1 passed in 0.23s
exit=0
```
**Decision** · The exclusive pin cannot be acquired. The ready inventory survives.

## Process pin
**Question** · Can cancellation release a different process’s pin safely?<br>
**Expected** · Keep the active base. After cancellation remove only the store pair.<br>
**Command and observation**
```bash
python3 -m pytest -q -s tests/extension/test_capacity.py::test_cross_process_pin
echo "exit=$?"
```
```text
other process pinned=kept cancelled=released base+sidecar=removed graph=kept free=59 still paused
.
1 passed in 0.55s
exit=0
```
**Decision** · The graph survives. Despite reclamation, free space of 59 still blocks admission.

## Cancelled extraction
**Question** · Can repeated cancellation release the hold during export?<br>
**Expected** · Drain the extraction before propagating cancellation.<br>
**Command and observation**
```bash
python3 -m pytest -q -s tests/extension/test_capacity.py::test_extract_cancellation
echo "exit=$?"
```
```text
+0ms start image=a store=store live=1
+1ms end image=a store=store live=0
+19ms export image=a store=store live=0
peak=1 pulls=1 exports=1 holds=0
.
1 passed in 0.23s
exit=0
```
**Decision** · A retry reuses the ready result. One pull, one export and zero holds remain.

## Two volumes
**Question** · Can pickup resume with 29 graph bytes and 59 store bytes?<br>
**Expected** · Resolve both shortages within two passes.<br>
**Command and observation**
```bash
python3 -m pytest -q -s 'tests/extension/test_capacity.py::test_two_volumes[both]'
echo "exit=$?"
```
```text
both 1 ['image'] base True sidecar True marker True store data 59 < 60
both 2 ['base'] base False sidecar False marker False admitted
unchanged live retained input trial upload
.
1 passed in 0.25s
exit=0
```
**Decision** · First the image goes and the marker stays. Next the store pair goes, the marker disappears and a fresh reservation succeeds.

## Store first
**Question** · Does store pressure remove a healthy graph image?<br>
**Expected** · Remove only the pair. Retain the marker for later graph pressure.<br>
**Command and observation**
```bash
python3 -m pytest -q -s 'tests/extension/test_capacity.py::test_two_volumes[store]'
echo "exit=$?"
```
```text
store 1 ['base'] base False sidecar False marker True admitted
store 2 ['image'] base False sidecar False marker False admitted
unchanged live retained input trial upload
.
1 passed in 0.25s
exit=0
```
**Decision** · Both retries admit. Only the second pass removes the image.

## Graph first
**Question** · Does graph pressure discard a healthy base?<br>
**Expected** · Remove only the image. Keep the pair discoverable.<br>
**Command and observation**
```bash
python3 -m pytest -q -s 'tests/extension/test_capacity.py::test_two_volumes[graph]'
echo "exit=$?"
```
```text
graph 1 ['image'] base True sidecar True marker True admitted
graph 2 ['base'] base False sidecar False marker False admitted
unchanged live retained input trial upload
.
1 passed in 0.26s
exit=0
```
**Decision** · The first reservation succeeds. Later store pressure removes the pair without a new pull.

## Failed discard
**Question** · Can a failed store deletion strand the pair after image removal?<br>
**Expected** · Propagate the injected error and keep both files tracked.<br>
**Command and observation**
```bash
python3 -m pytest -q -s 'tests/extension/test_capacity.py::test_two_volumes[failure]'
echo "exit=$?"
```
```text
failure 1 ['image'] base True sidecar True marker True admitted
delete failed, base True sidecar and marker retained
failure 2 ['base'] base False sidecar False marker False admitted
unchanged live retained input trial upload
.
1 passed in 0.27s
exit=0
```
**Decision** · The unchanged pair is still present just after the error. The next successful pass removes it.

## Sidecar retry
**Question** · What if deletion stops between subvolume removal and sidecar unlink?<br>
**Expected** · Keep the marker for the remaining verified sidecar.<br>
**Command and observation**
```bash
python3 -m pytest -q -s 'tests/extension/test_capacity.py::test_two_volumes[partial]'
echo "exit=$?"
```
```text
partial 1 ['image'] base True sidecar True marker True admitted
delete failed, base False sidecar and marker retained
partial 2 ['base'] base False sidecar False marker False admitted
unchanged live retained input trial upload
.
1 passed in 0.25s
exit=0
```
**Decision** · The fault leaves the base absent. The next store operation clears the sidecar and permits admission.

## Retained identity
**Question** · Can a replacement sidecar pass the second check?<br>
**Expected** · Reject a rewritten sidecar despite equivalent JSON.<br>
**Command and observation**
```bash
python3 -m pytest -q -s 'tests/extension/test_capacity.py::test_two_volumes[identity]'
echo "exit=$?"
```
```text
identity 1 ['image'] base True sidecar True marker True admitted
identity 2 [] base True sidecar True marker True store data 59 < 60
.
1 passed in 0.24s
exit=0
```
**Decision** · The second pass removes nothing. The store stays below 60 and the marker stays.

## Retained owner
**Question** · Can the owner veto deletion after image removal?<br>
**Expected** · Require fresh affirmative approval.<br>
**Command and observation**
```bash
python3 -m pytest -q -s 'tests/extension/test_capacity.py::test_two_volumes[owner]'
echo "exit=$?"
```
```text
owner 1 ['image'] base True sidecar True marker True admitted
owner 2 [] base True sidecar True marker True store data 59 < 60
.
1 passed in 0.25s
exit=0
```
**Decision** · With approval withdrawn, both files and their marker remain.

## Retained reference
**Question** · Does a new container reference protect the remaining pair?<br>
**Expected** · Check references again on the second pass.<br>
**Command and observation**
```bash
python3 -m pytest -q -s 'tests/extension/test_capacity.py::test_two_volumes[reference]'
echo "exit=$?"
```
```text
reference 1 ['image'] base True sidecar True marker True admitted
reference 2 [] base True sidecar True marker True store data 59 < 60
.
1 passed in 0.24s
exit=0
```
**Decision** · The fixture reports a container. Nothing is removed and admission stays paused.

## Retained pin
**Question** · Does a use pin acquired between passes protect the pair?<br>
**Expected** · Skip the held entry.<br>
**Command and observation**
```bash
python3 -m pytest -q -s 'tests/extension/test_capacity.py::test_two_volumes[pin]'
echo "exit=$?"
```
```text
pin 1 ['image'] base True sidecar True marker True admitted
pin 2 [] base True sidecar True marker True store data 59 < 60
.
1 passed in 0.24s
exit=0
```
**Decision** · An exclusive pin cannot be obtained. Both files and the marker survive.

## Writable delete
**Question** · Can a deletion failure after the writable transition permanently block pickup?<br>
**Expected** · Restore the verified pair and propagate the error. Admit on the next pass.<br>
**Command and observation**
```bash
python3 -m pytest -q -s 'tests/extension/test_capacity.py::test_writable_failure[delete]'
echo "exit=$?"
```
```text
delete after error ro=true retry 1 marker False admitted protected=5
.
1 passed in 0.26s
exit=0
```
**Decision** · Read-only state returns. One removal retires the marker and a fresh reservation succeeds.

## Before transition
**Question** · What if the command fails before making the base writable?<br>
**Expected** · Preserve the original read-only pair for retry.<br>
**Command and observation**
```bash
python3 -m pytest -q -s 'tests/extension/test_capacity.py::test_writable_failure[before]'
echo "exit=$?"
```
```text
before after error ro=true retry 1 marker False admitted protected=5
.
1 passed in 0.26s
exit=0
```
**Decision** · The next pass removes one entry and admits work.

## Writable replacement
**Question** · Can a replacement at the same path be adopted?<br>
**Expected** · Reject a different directory even if its property also says writable.<br>
**Command and observation**
```bash
python3 -m pytest -q -s 'tests/extension/test_capacity.py::test_writable_failure[replace]'
echo "exit=$?"
```
```text
replace after error ro=false retry 0 marker True store data 59 < 60 protected=5
.
1 passed in 0.24s
exit=0
```
**Decision** · The replacement stays writable and tracked for inspection. Nothing is removed.

## Writable identity
**Question** · What if the same directory changes while writable?<br>
**Expected** · Reject a changed ctime with the same inode.<br>
**Command and observation**
```bash
python3 -m pytest -q -s 'tests/extension/test_capacity.py::test_writable_failure[identity]'
echo "exit=$?"
```
```text
identity after error ro=false retry 0 marker True store data 59 < 60 protected=5
.
1 passed in 0.25s
exit=0
```
**Decision** · A new child changes the directory identity. The marker remains unchanged and the next pass refuses cleanup.

## Writable sidecar
**Question** · Can a rewritten sidecar authorize restoration?<br>
**Expected** · Reject even a whitespace-only edit.<br>
**Command and observation**
```bash
python3 -m pytest -q -s 'tests/extension/test_capacity.py::test_writable_failure[sidecar]'
echo "exit=$?"
```
```text
sidecar after error ro=false retry 0 marker True store data 59 < 60 protected=5
.
1 passed in 0.25s
exit=0
```
**Decision** · The changed pair stays writable. The retry removes nothing and the store remains short.

## Recovery pin
**Question** · Does a use pin still block the next pass?<br>
**Expected** · Restore the pair but skip deletion under a shared pin.<br>
**Command and observation**
```bash
python3 -m pytest -q -s 'tests/extension/test_capacity.py::test_writable_failure[pin]'
echo "exit=$?"
```
```text
pin after error ro=true retry 0 marker True store data 59 < 60 protected=5
.
1 passed in 0.25s
exit=0
```
**Decision** · The marker remains and a fresh reservation still needs 60 bytes.

## Recovery reference
**Question** · Can a container appear before retry?<br>
**Expected** · Repeat the container reference check.<br>
**Command and observation**
```bash
python3 -m pytest -q -s 'tests/extension/test_capacity.py::test_writable_failure[reference]'
echo "exit=$?"
```
```text
reference after error ro=true retry 0 marker True store data 59 < 60 protected=5
.
1 passed in 0.25s
exit=0
```
**Decision** · The fixture reports a new reference. The read-only base and marker remain.

## Recovery veto
**Question** · What if the owner withdraws approval?<br>
**Expected** · Recheck approval after restoration.<br>
**Command and observation**
```bash
python3 -m pytest -q -s 'tests/extension/test_capacity.py::test_writable_failure[owner]'
echo "exit=$?"
```
```text
owner after error ro=true retry 0 marker True store data 59 < 60 protected=5
.
1 passed in 0.28s
exit=0
```
**Decision** · The read-only pair remains tracked. No removal or new admission follows.
