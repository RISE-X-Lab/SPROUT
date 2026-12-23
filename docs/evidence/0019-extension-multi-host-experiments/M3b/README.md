# UC-8 / C10 · Delivering requested samples

## What Changed

A researcher could export a complete trajectory but had to track which results a consumer had already applied. The Run Store now keeps a durable inbox for each explicit request. In the scripted run, a consumer died after saving a sample. After PostgreSQL restarted, the consumer received the same ID, recovered its original decision and acknowledged it twice. Its queue still contained one item.

The entry point is the internal Python API in `sprout_ext/sampling.py`. A trusted submitter registers the requested task in its own transaction. A reader can publish eligible results, poll from a cursor and acknowledge by delivery ID. Missing evidence leaves a request open. A later ledger correction does not rewrite a delivered trajectory.

![A lost acknowledgment leaves one queue entry](context.svg)

## Quick Demo

From the repository root, use Python 3.12 with `.[harbor,dev]` and `sprout_ext/requirements.txt` installed. Put PostgreSQL 16 `initdb` and `pg_ctl` on PATH. Run as an unprivileged user with no database overrides. Each test creates a fresh private cluster and a scripted task. [Installation and inputs](verification.md#reproduce) include the exact versions.

The first command kills the D7 consumer after its transaction. The second adjusts a settled receipt for the same call. ACK means acknowledgment. The `<-- new:` notes are annotations. Delivery IDs change between runs.

```bash
python3 -m pytest -q -s tests/extension/test_sampling.py::test_replay
python3 -m pytest -q -s tests/extension/test_sampling.py::test_late_charge
```

```text
after_commit exit=-9 no ACK
delivery=1f4d668edf424567acc18e1ad9c2c11f replay=1f4d668edf424567acc18e1ad9c2c11f  <-- new: identical after restart
consumer=reader publications=1 replay=same-ID queue=1 ACK=accepted duplicate=accepted outstanding=0  <-- new: one application
ledger=0.07->0.09 samples=1->1 replay=unchanged  <-- new: accounting only
```

Both commands exited 0. The child exit of −9 is intentional. The test checks the consumer tables from a separate connection.

## Invariants

1. Only the sealed winner of a requested task can publish. A late attempt stays in the archive.
2. A verified C8 chain and reconciled calls are both required. The payload preserves numeric precision, verifier map, scalar and presence.
3. A repeated request reuses its delivery. Distinct requests and consumers retain the existing experiment, search, consumer, request and result identity.
4. A cursor changes ordering. It never acknowledges an item. Replaying or repeating an ACK does not create another queue entry.
5. A late adjustment changes only the ledger. Each call keeps its original account.

![PostgreSQL publication and consumer transaction](flow.svg)

## Integration

Install `initialize_sampling(store)` after the worker, history and ledger tables. The caller supplies an authorized `Request` and calls `request_result(db, scope, task)` in its submission transaction. This durable row joins the accepted lease even if the process stops before publishing. A trusted adapter calls `bind_call(db, record_id, call_id)` with an explicit C8 sequence and ledger ID. The fixture supplies those pairs. No matching by step, timestamp or cost is attempted.

Create `feed = Sampling(service, scope)`. Call `feed.publish(reader_token)` again when evidence arrives or after restart. It checks every originating stream, including calls outside the selected prefix, then freezes only the requested records. The count reports new publications. Read `feed.poll(reader_token, cursor=0, limit=100)` and use the last item's cursor for the next page. Outstanding entries wrap behind the cursor. The reader subject must match the consumer.

The envelope carries the result attempt, run, delivery ID, position, payload digest and a null score revision. Decode the JSON text in `payload` with a decimal-aware parser. The parallel `trajectory` and `calls` arrays follow journal order. The `edges` array names both streams and the inclusive fork step. The D7 test process commits the envelope, decision and queue entry together before `feed.ack(reader_token, delivery_id)`. After a lost reply it can retry the saved decision by ID.

![Parent and child sequence layout with attributed costs](input.svg)

The local tests use real private PostgreSQL and the existing D7 consumer process with scripted journals and receipts. M3c owns external request keys, search authorization, reconnect and proof of no decisions while disconnected. This change adds no network endpoint, live meter correlation, rescoring, model invocation or training. The consumer demonstrates one logical application to its queue. No optimizer update was attempted.

## Verification

[Reproduce](verification.md#reproduce) · [Checks and commit history](checks.md)

[01 Lost acknowledgment](verification.md#01-lost-acknowledgment) · [02 Nonzero reward](verification.md#02-nonzero-reward) · [03 Zero reward](verification.md#03-zero-reward)

[04 Missing reward](verification.md#04-missing-reward) · [05 Multiple rewards](verification.md#05-multiple-rewards) · [06 Sole reward](verification.md#06-sole-reward)

[07 Fork and retries](verification.md#07-fork-and-retries) · [08 Missing range](verification.md#08-missing-range) · [09 Missing tail](verification.md#09-missing-tail)

[10 Pending receipt](verification.md#10-pending-receipt) · [11 Cost without units](verification.md#11-cost-without-units) · [12 Missing binding](verification.md#12-missing-binding)

[13 Conflicting receipts](verification.md#13-conflicting-receipts) · [14 Extra call](verification.md#14-extra-call) · [15 Late adjustment](verification.md#15-late-adjustment)

[16 Fenced attempt](verification.md#16-fenced-attempt) · [17 Publisher race](verification.md#17-publisher-race) · [18 Consumer identity](verification.md#18-consumer-identity)

[19 Cursor recovery](verification.md#19-cursor-recovery) · [20 Immutable binding](verification.md#20-immutable-binding) · [21 Restart before publication](verification.md#21-restart-before-publication)

## Progress

- [x] Register requests and publish reconciled winners.
- [x] Reuse the durable consumer and exercise crash recovery, replay and acknowledgment.
- [x] Check rewards, history gaps, competing publishers, late charges and fenced attempts.
- [ ] M3c will demonstrate the external caller across disconnect and reconnect.

[Accepted ADR-0019](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md) · [ADR-0021 delivery identity](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md) · [Accepted ADR-0023](https://github.com/RISE-X-Lab/SPROUT/blob/e9f3725277834cfe821daa281c03494eafd279c0/docs/decisions/0023-one-machine-validation.md)

Assisted-by: Cindy (https://cindy.app)
