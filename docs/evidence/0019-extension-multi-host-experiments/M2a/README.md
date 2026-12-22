# M2a · Offline history for one accepted fork chain

## What Changed

A researcher exporting a resumed trial previously needed the parent journal on disk. The new Extension reader can reopen an accepted result from PostgreSQL after both local trial directories disappear. In the scripted example a fork at step 2 returns six calls. Both failed calls and their retries keep their places. Repeating one upload adds no row.

[Review F1](https://github.com/RISE-X-Lab/SPROUT/pull/34#issuecomment-7942691390) found that a damaged body could leave the uploader reporting 4 while the reader reported 1. `Uploader.sync()` now checks stored bytes before resuming. With the original journal pinned, the next sync restores the damaged body and leaves valid rows alone. If damage occurs during the sync, the uploader reports the shorter verified prefix and retains the pin.

An incomplete upload stays inspectable. `History.read()` reports the contiguous acknowledgment, missing ranges and integrity issues. `History.export()` raises `Withheld` instead of returning a partial sample. The core exporter remains the local reference.

[ADR-0019 UC-6 / C8](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md#L111) · [ADR-0021 D3 and D5](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md) · [ADR-0023](https://github.com/RISE-X-Lab/SPROUT/blob/e9f3725277834cfe821daa281c03494eafd279c0/docs/decisions/0023-one-machine-validation.md)

![Offline replay after removing both local trial directories](context.svg)

## Invariants

1. Bind a run under a live lease. Only its assigned worker may append evidence. Only a sealed winning attempt may contribute a sample.
2. One complete line occupies one immutable attempt, run and sequence slot. Only bytes matching the original digest may restore a damaged body. Identical valid bytes replay safely. Conflicts quarantine the stream.
3. A complete stream needs consecutive sequences, matching hashes, a final sequence and raw count, and one terminal event with status.
4. Apply the smallest ancestor limit inclusively. Append only the child's own suffix. Never deduplicate by step.
5. Keep IDs, lineage and requested usage outside the 12 fields. Missing requested counters block the sample. Zero is a value.

![PostgreSQL to reader and the future training boundary](flow.svg)

## Quick Demo

From the SPROUT root use Python 3.12 with `.[harbor,dev]` and `sprout_ext/requirements.txt` installed. Put PostgreSQL server tools on PATH. Run without privileges on a local filesystem supporting hard links. Each test creates a private Unix-socket cluster. ACK means the last consecutive verified sequence.

### Resume after a damaged write

The fixture changes one byte in event 2 of 4, unlinks the source and starts a new uploader from the retained hard link (pin).

```bash
python3 -m pytest -q -s 'tests/extension/test_history.py::test_repair_from_pin[middle]'
echo "exit=$?"
```

```text
reader_before 1 confirmed 1 sent [2, 3, 4] returned 4 reader_after 4 pinned False  <-- new: both start at 1 and finish at 4
.
1 passed in 0.96s
exit=0
```

`sent` lists replayed sequences. Only event 2 needs repair. `pinned False` means the final manifest and terminal event verified. The arrow comments here and below are annotations.

![Verified acknowledgment before and after a pinned replay](repair.svg)

### Compare an offline fork

The fixture scripts the parent and child with the core journal writer. It saves the local export, repeats a chunk, removes the source and opens a fresh reader.

```bash
python3 -m pytest -q -s tests/extension/test_history.py::test_offline
echo "exit=$?"
```

```text
parent final 8 raw 4 stream 1d737bad9fce
child final 7 raw 3 stream 3ca2ce3734a7  <-- new: seven events include three scripted calls
parent step 1 seq 1 occurrence 1 http 200 local=central d2f3bedd3581
parent step 2 seq 2 occurrence 1 http 503 local=central bcc1c3addf59
parent step 2 seq 3 occurrence 2 http 200 local=central aa2005e8fd22
child step 3 seq 2 occurrence 1 http 503 local=central 6bdff9c89cb7
child step 3 seq 3 occurrence 2 http 200 local=central 7b3e9ab37636
child step 4 seq 4 occurrence 1 http 200 local=central aa2005e8fd22
source=removed replay=identical records=6 fields=12 equal=true  <-- new: all six rows match after source removal
.
1 passed in 1.06s
exit=0
```

The `<-- new:` notes are annotations. Raw counts include the excluded parent call at step 3. Sequence numbers include non-call events. Occurrence numbers distinguish retries. The last column abbreviates the matching request and response hashes. The test compares all 12 fields in full. Stream hashes and timings vary.

![Input layout with both occurrences of steps 2 and 3](input.svg)

## Integration

The [server and uploader](../../../../sprout_ext/history.py) are library entry points. The [example fixture](../../../../tests/extension/test_history.py) provides working bindings. At startup call `initialize_history(store)` after submission and lease initialization. Pass the authenticated server adapter to the worker integration. Register before lease expiry. The following fragment assumes an existing lease, reader and worker sessions, and a trusted local parent selection.

```python
from sprout_ext.history import History, Parent, Uploader

api = History(service, experiment, usage=lookup)
stream = api.register(leases, worker_token, lease, run_id)
edge = Parent(parent_trial, accepted_parent_stream, fork_step)
sender = Uploader(api, stream, journal_path, private_pending_dir, edge)
ack = sender.sync(worker_token)
# After the journal writer closes
ack = sender.sync(worker_token, closed=True)
# After the ordinary result seal
view = api.read(reader_token, stream)
sample = api.export(reader_token, stream, requested=("input", "output"))
```

Omit the edge for a root. Keep the pending directory private, outside trial cleanup and on the journal filesystem. A hard link keeps the bytes available through a lost reply or source unlink. A live poll seeks to the last read offset unless the confirmed prefix shrinks. PostgreSQL recomputes SHA-256 over the stored bodies on each confirmation and returns only hashes through the first intact prefix. This costs a scan of stored bytes. A live poll avoids decoding previously acknowledged lines on the worker. Restart and closure compare pinned bytes against that verified prefix.

A replay locks the row. A valid body stays immutable. Restoration requires both a damaged stored body and incoming bytes matching the original digest. A conflicting digest quarantines the stream. Recovery requires the original digest and a matching copy. The pin protects against source unlinking, not in-place changes to the same inode.

Closing verifies the full normalized stream before unlinking the pin. The hash covers newline-terminated bytes. Only the fork event replaces its local path with a checked result ID before encoding.

The existing lease finish receipt is the result ID. The reader checks the task, experiment, generation, attempt, run and sealed result. The trusted usage lookup takes a transaction and a record ID and returns reconciled nonnegative integer counters or no receipt. Omit the lookup and requested names for trajectory-only export.

## Verification

[Reproduce](verification.md#reproduce) · [Individual transcripts](transcripts.txt) · [Regression history](checks.md)

- [First chunk repair](verification.md#first-chunk-repair) · [Middle chunk repair](verification.md#middle-chunk-repair)
- [Poll race](verification.md#poll-race) · [Close race](verification.md#close-race) · [Damaged replay](verification.md#damaged-replay)
- [Offline export](verification.md#offline-export) · [Lost acknowledgment](verification.md#lost-acknowledgment) · [Middle gap](verification.md#middle-gap)
- [Tail gap](verification.md#tail-gap) · [Concurrent replay](verification.md#concurrent-replay) · [Ancestor limit](verification.md#ancestor-limit)
- [Requested usage](verification.md#requested-usage) · [Access and acceptance](verification.md#access-and-acceptance) · [Changed prefix](verification.md#changed-prefix)
- [Incremental read](verification.md#incremental-read) · [Terminal controls](verification.md#terminal-controls) · [Manifest controls](verification.md#manifest-controls)
- [Step validation](verification.md#step-validation) · [Chunk integrity](verification.md#chunk-integrity) · [Parent binding](verification.md#parent-binding)
- [Lineage cycle](verification.md#lineage-cycle) · [Late evidence](verification.md#late-evidence) · [Terminal status](verification.md#terminal-status)
- [Out of order](verification.md#out-of-order)

## Limits

This is a PostgreSQL and scripted-journal check. The parent binding is supplied by trusted worker code. Physical checkpoint proof belongs to M2b. Usage receipts here are fixture data. Reconciliation belongs to M2c. No automatic worker integration, new network route, training, paid call or durable consumer delivery is included. Directory removal demonstrates offline export. M2g still needs live disconnect and recovery evidence on one machine. Consumer delivery belongs to M3.

## Progress

- [x] Exercise 24 independent cases with a private PostgreSQL cluster per invocation.
- [x] Reproduce F1 and verify restart, poll, close and conflicting replay.
- [x] Compare normalized core and central rows and show withheld cases.
- [ ] Collect live C4–C8 recovery evidence in M2g.
