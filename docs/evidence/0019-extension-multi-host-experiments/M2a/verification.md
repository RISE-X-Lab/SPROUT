# Reproduce

Run from the SPROUT repository root on the PR revision. All 24 individual measurements used [888a475](https://github.com/RISE-X-Lab/SPROUT/commit/888a475e3877b00c45630b3f616140fe1a5767f1) on 2026-12-22. The following commit updates documentation only. [93fe5de](https://github.com/RISE-X-Lab/SPROUT/commit/93fe5de31ac5ee21c7a7d3125c21ffc461136a7b) supplies the original lease receipt and the core exporter used for comparison.

Use an unprivileged Linux environment with Python 3.12, PostgreSQL server binaries on PATH and private local storage with hard links. The recorded versions were Python 3.12.3, PostgreSQL 16.16, psycopg 3.3.10, Harbor 0.22.0 and pytest 9.2.0. Use a new virtual environment outside the checkout. Run each command in that environment with assertions enabled.

```bash
test "$(id -u)" -ne 0
python3.12 -m venv "$PWD/../m2a-venv"
source ../m2a-venv/bin/activate
python3 -m pip install -e '.[harbor,dev]' -r sprout_ext/requirements.txt
export LITELLM_LOCAL_MODEL_COST_MAP=True
unset SPROUT_M1H_CONFIG
initdb --version
pg_ctl --version
```

Each invocation uses its own [private PostgreSQL fixture](../../../../tests/extension/conftest.py). It creates a new Unix socket directory, disables TCP, initializes the schema and stops the cluster on teardown. Missing PostgreSQL binaries cause a skip, which supplies no evidence. No existing database, model credentials, live worker or previous case is needed.

The [scripted fixture](../../../../tests/extension/test_history.py) submits the shell task through the existing submission path and claims a real lease. It writes version 2 journals with the core writer. The offline case includes Unicode, a 29-digit fractional value and an integer above 64 bits. The fork is the first child event. A record ID combines the sealed attempt receipt, run and journal sequence. In the transcript, stream and payload hashes are the first 12 hexadecimal characters of SHA-256. Stream hashes vary with timestamps and receipt IDs. The test compares the complete encoded rows after normalizing only the two path labels.

![Input journals and selected records](input.svg)

The five storage fault tests change a byte in the disposable database while keeping the original chunk digest. ACK means the highest contiguous verified sequence. The pin is a hard link to the local journal.

Each heading below has a self-contained test. A pass requires its assertions, one test passed and exit 0. Commands print the process exit code on the following line. All outputs are from separate runs, with no model calls.

## Offline export

**Question** · Can the child be exported after both local trials disappear?

**Expected behavior** · Save the core projection, replay child sequence 2, remove both directories and reopen the database. Match each normalized row byte for byte.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_history.py::test_offline
echo "exit=$?"
```

```text
parent final 8 raw 4 stream 1d737bad9fce
child final 7 raw 3 stream 3ca2ce3734a7
parent step 1 seq 1 occurrence 1 http 200 local=central d2f3bedd3581
parent step 2 seq 2 occurrence 1 http 503 local=central bcc1c3addf59
parent step 2 seq 3 occurrence 2 http 200 local=central aa2005e8fd22
child step 3 seq 2 occurrence 1 http 503 local=central 6bdff9c89cb7
child step 3 seq 3 occurrence 2 http 200 local=central 7b3e9ab37636
child step 4 seq 4 occurrence 1 http 200 local=central aa2005e8fd22
source=removed replay=identical records=6 fields=12 equal=true
.
1 passed in 1.06s
exit=0
```

**How to check** · Expect parent steps 1, 2, 2 and child steps 3, 3, 4. Each 503 precedes its own success. There are six unique record IDs across two runs.

## Lost acknowledgment

**Question** · Does a partial line or lost acknowledgment advance the cursor incorrectly?

**Expected behavior** · Stop at the last newline. Lose the reply after committing sequence 2. Remove the original pathname and resume from the pin with a new uploader.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_history.py::test_incremental
echo "exit=$?"
```

```text
partial_ack=1 lost_reply=2 resumed=3 pin=released raw=2 final=3 sha256=verified
.
1 passed in 1.02s
exit=0
```

**How to check** · Only sequence 3 should be sent on restart. Release the pin after the terminal manifest matches all three events and two raw records.

## Middle gap

**Question** · What happens when sequence 2 of 5 is deleted?

**Expected behavior** · Keep four events readable. Stop acknowledgment at 1 and refuse export until a replay fills the hole.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_history.py::test_gap[middle]'
echo "exit=$?"
```

```text
ack 1 missing ((2, 2),) readable=4 withheld=true repaired=2
.
1 passed in 1.04s
exit=0
```

**How to check** · The inclusive missing range must be 2 through 2. Both raw rows return after repair.

## Tail gap

**Question** · Can a contiguous prefix hide a deleted final event?

**Expected behavior** · The manifest still promises sequence 5. Show the missing tail and withhold export until restored.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_history.py::test_gap[tail]'
echo "exit=$?"
```

```text
ack 4 missing ((5, 5),) readable=4 withheld=true repaired=2
.
1 passed in 0.97s
exit=0
```

**How to check** · Four readable events and acknowledgment 4 still leave a gap at 5. Repair restores two rows.

## Concurrent replay

**Question** · What if several senders repeat a committed event and a later copy differs?

**Expected behavior** · Eight identical writes leave one row. A different body with its own valid checksum must quarantine the stream.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_history.py::test_replay
echo "exit=$?"
```

```text
parallel_replays=8 original=kept conflict=flagged sample=withheld
.
1 passed in 0.99s
exit=0
```

**How to check** · Check the original payload survives and subsequent sampling fails with a conflict.

## Ancestor limit

**Question** · Does an earlier downstream fork also shorten the grandparent prefix?

**Expected behavior** · Fork the second run at 3, then the third at 1. Read the grandparent through 1, no raw rows from the second run and two from the third.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_history.py::test_ancestor_limit
echo "exit=$?"
```

```text
limits=3,1 selected=first:1,third:2,third:3 ancestor_gap=withheld
.
1 passed in 1.02s
exit=0
```

**How to check** · Compare order with the core exporter. Removing an ancestor chunk must block even this shortened projection.

## Requested usage

**Question** · Can one retry borrow another call's usage?

**Expected behavior** · Keep a receipt per record ID. Block absent, partial and negative counters. Accept an explicit zero.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_history.py::test_usage
echo "exit=$?"
```

```text
missing=withheld partial=withheld invalid=withheld receipts=2 zero=preserved
.
1 passed in 0.97s
exit=0
```

**How to check** · Two receipts for the same step must retain their distinct values. These are injected counters, not billing evidence.

## Access and acceptance

**Question** · Who may inspect or append a registered stream?

**Expected behavior** · Deny worker reads through the reader API, another worker's upload and a mismatched run. Do not sample an unsealed attempt.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_history.py::test_audit
echo "exit=$?"
```

```text
unsealed=audit-only wrong_role=denied other_worker=denied wrong_run=denied
.
1 passed in 1.03s
exit=0
```

**How to check** · The reader can inspect the attempt but the winner check and all three unauthorized operations must fail.

## Changed prefix

**Question** · Can a sender change an acknowledged event before closing?

**Expected behavior** · Without a manifest the stream is open. Changing a previously confirmed byte sequence must persist a conflict.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_history.py::test_changed_prefix
echo "exit=$?"
```

```text
open_tail=withheld changed_prefix=quarantined pin=retained
.
1 passed in 1.04s
exit=0
```

**How to check** · Verify both the quarantine and the retained local link.

## Incremental read

**Question** · Does the next poll decode the earlier journal body again?

**Expected behavior** · Append event 2 to a live writer. Observe decoding only during that poll, then finish the stream.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_history.py::test_incremental_io
echo "exit=$?"
```

```text
ack=1 appended=2 prefix_decodes=0 verified_end=3
.
1 passed in 1.00s
exit=0
```

**How to check** · No decode of sequence 1 is allowed during the second poll. Final verification separately reads the full stream.

## Terminal controls

**Question** · Can a truncated file or a manifest without a terminal event unlock a sample?

**Expected behavior** · Reject a partial line at closure. Then remove the ending completely and submit the remaining prefix as a closed file.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_history.py::test_terminal
echo "exit=$?"
```

```text
partial_close=rejected manifest_without_terminal=withheld pin=retained
.
1 passed in 1.00s
exit=0
```

**How to check** · The first attempt has no manifest. The second still fails the terminal check. The pin stays in both cases.

## Manifest controls

**Question** · Can replay change the promised count or digest?

**Expected behavior** · An identical manifest is harmless. Corrupt the count and then the hash separately in the private test database.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_history.py::test_manifest
echo "exit=$?"
```

```text
replay=unchanged count_mismatch=withheld hash_mismatch=withheld conflict=flagged
.
1 passed in 1.03s
exit=0
```

**How to check** · Each independent mismatch prevents export. A conflicting manifest must be flagged.

## Step validation

**Question** · Can a stream skip a step, go backwards or contain no calls?

**Expected behavior** · Reject steps 1 and 3, steps 1 then 2 then 1, and a stream containing only the terminal event.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_history.py::test_steps
echo "exit=$?"
```

```text
step_gap=withheld reversal=withheld empty=withheld
.
1 passed in 1.08s
exit=0
```

**How to check** · All three attempts must be withheld.

## Chunk integrity

**Question** · Which invalid inputs can enter the sample?

**Expected behavior** · Reject bad checksums, wrong sequence and multiline input at ingestion. Block a raw event lacking a response and detect later storage corruption.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_history.py::test_invalid_chunk
echo "exit=$?"
```

```text
bad_hash=denied wrong_sequence=denied multiline=denied missing_response=withheld corrupt=withheld
.
1 passed in 1.03s
exit=0
```

**How to check** · No invalid upload advances acknowledgment. Corruption at sequence 1 must appear as a gap and prevent export.

## Parent binding

**Question** · Can a fork point to an unrelated result?

**Expected behavior** · Check the worker's selected local path, run and fork step. Revoke the parent's accepted state inside the fixture.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_history.py::test_edge
echo "exit=$?"
```

```text
path=denied step=denied run=denied missing_accepted_parent=withheld
.
1 passed in 1.06s
exit=0
```

**How to check** · The three mismatched local bindings fail. The offline reader rejects the missing accepted edge.

## Lineage cycle

**Question** · Can a self-reference start an infinite walk?

**Expected behavior** · Submit a self-referencing edge to the low-level journal API for an already sealed result.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_history.py::test_cycle
echo "exit=$?"
```

```text
self_edge=detected cycle=withheld
.
1 passed in 1.02s
exit=0
```

**How to check** · The export must stop with a cycle error before returning a sample.

## Late evidence

**Question** · Does a late upload create a winner?

**Expected behavior** · Expire a registered attempt before uploading two events. Keep them readable for audit.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_history.py::test_late_upload
echo "exit=$?"
```

```text
expired=archived events=2 winner=absent sample=withheld
.
1 passed in 0.98s
exit=0
```

**How to check** · The late stream is visible, but has no accepted result and yields no sample.

## Terminal status

**Question** · Is a bare final event enough?

**Expected behavior** · Emit a final event without its status and close the stream.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_history.py::test_unverified_end
echo "exit=$?"
```

```text
finished_without_status=withheld
.
1 passed in 1.02s
exit=0
```

**How to check** · Even a matching manifest cannot release the sample.

## Out of order

**Question** · What if the last event arrives first?

**Expected behavior** · Upload a manifest and then chunks 3, 1 and 2. Read after every commit.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_history.py::test_out_of_order
echo "exit=$?"
```

```text
received=3,1,2 contiguous=0,1,3 gaps=1-2,2,none delivered_records=2
.
1 passed in 1.04s
exit=0
```

**How to check** · The contiguous cursor must be 0, 1, 3. Ranges 1–2 and 2–2 must block export until both records are present.

## First chunk repair

**Question** · Can a fresh uploader recover when the very first stored event is damaged?

**Expected behavior** · Write one call and one terminal event. Damage sequence 1, unlink the source, then reopen from the pin. Withhold export until both events verify.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_history.py::test_repair_from_pin[first]'
echo "exit=$?"
```

```text
reader_before 0 confirmed 0 sent [1, 2] returned 2 reader_after 2 pinned False
.
1 passed in 0.95s
exit=0
```

**How to check** · Reader and uploader start at 0. Resend 1 and 2. Both end at 2. The test compares every restored byte and digest, the manifest and one exported call before reporting success.

## Middle chunk repair

**Question** · Can a good tail hide a bad middle event?

**Expected behavior** · Damage sequence 2 of four events and remove the source name. Preserve the first event, withhold the sample and resume from the second event using the pin.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_history.py::test_repair_from_pin[middle]'
echo "exit=$?"
```

```text
reader_before 1 confirmed 1 sent [2, 3, 4] returned 4 reader_after 4 pinned False
.
1 passed in 0.96s
exit=0
```

**How to check** · Both prefixes must be 1. Send 2, 3 and 4. Only body 2 needs restoration. Both ACKs reach 4. All three calls export once and the pin disappears after verification.

## Poll race

**Question** · What if sequence 2 changes after the third write commits but before a live poll returns?

**Expected behavior** · Report the verified prefix, retain the pin and remove the source path. Retry with the same uploader and close separately.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_history.py::test_damage_during_sync[poll]'
echo "exit=$?"
```

```text
closed False returned 1 reader 1 pinned True
live_retry=3 verified_close=3 pin=released
.
1 passed in 1.00s
exit=0
```

**How to check** · The first return and reader ACK must both be 1. A live retry reaches 3 with the pin intact. Only verified closure releases it.

## Close race

**Question** · What if sequence 2 changes just after the three-event manifest commits?

**Expected behavior** · Recheck the stored bytes on failed verification. Keep the pin and report only the prefix through sequence 1. Retry without the source name.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_history.py::test_damage_during_sync[close]'
echo "exit=$?"
```

```text
closed True returned 1 reader 1 pinned True
live_retry=3 verified_close=3 pin=released
.
1 passed in 1.02s
exit=0
```

**How to check** · Look for closed True, both ACKs at 1 and pinned True. A retry must restore the original bytes under the existing manifest before release at 3.

## Damaged replay

**Question** · Can a replay bless the damaged first body by supplying a new digest for it?

**Expected behavior** · Submit the same damaged bytes with their own hash. Reject the new digest and quarantine the stream.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_history.py::test_repair_conflict
echo "exit=$?"
```

```text
stored_body_replayed=true original_digest=unchanged conflict=quarantined ack=0 pin=retained
.
1 passed in 0.98s
exit=0
```

**How to check** · Check for conflict, ACK 0 and retained pin. The test queries the row to verify that the original digest remains and that this replay changed no bytes.
