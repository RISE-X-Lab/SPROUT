# M3c · External search requests and replay

## What Changed

A researcher could compare searches and publish samples inside the Run Store. Giving an external strategy the experiment reader would also expose other strategies’ work. [StrategyApp](../../../../sprout_ext/client.py) now serves four operations on a separate HTTPS endpoint. The coordinator retains the experiment sessions and gives the caller a credential for one search.

Submit a key, selected frozen inputs or parent steps, model parameters and requested output. The response contains one handle per selection. Retrying the same decision recovers those handles. Changing the decision under that key returns HTTP 409. A failed selection rolls back the whole batch.

A caller can exit while work runs. Already submitted tasks and eligible retries continue. After reconnecting, the caller polls by cursor and acknowledges a delivery by ID. A missing acknowledgment can repeat the transfer. The participating consumer commits its decision and the delivery ID together, so the replay adds no second queue entry.

![Strategy operations and denied coordinator routes](context.svg)

[ADR-0019](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md) defines C6 and C8–C10. [ADR-0021 D7](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md) defines the consumer contract. The live test ran on one machine with one worker under [ADR-0023](https://github.com/RISE-X-Lab/SPROUT/blob/e9f3725277834cfe821daa281c03494eafd279c0/docs/decisions/0023-one-machine-validation.md).

## Invariants

1. Only the bound search’s own results and frozen prefix are visible. The endpoint has no experiment export, session or broad submission route.
2. One transaction records the decision, tasks, parent bindings and requested outputs. A retry creates no new decision.
3. The worker never selects the next branch. The store publishes only a winning result with verified edges, complete history and matched usage.
4. Experiment, search, consumer, request and result identify one logical sample. The delivery ID and payload survive redelivery.
5. The original search pays for the prefix once. Failed attempts and retries stay on the strategy that started them.

![Four requests, equal allowances and independent charges](input.svg)

## Quick Demo

From the repository root use Python 3.13 with the Harbor and dev extras, `sprout_ext/requirements.txt` and PostgreSQL server binaries on PATH. See [Reproduce](verification.md#reproduce). This local case uses a scripted shell task, an infrastructure handback, a zero reward and a caller from another search. It requires no live worker or model credentials.

```bash
python3 -m pytest -q -s tests/extension/test_sampling.py::test_external_delivery
```

```text
retry=2 late=archive new_tasks=0 decisions=0 reward=0 present=true replay=same cross_ack=403 ack=2  <-- new: stable delivery and scoped acknowledgment
.
1 passed in 1.19s
exit=0
```

The arrow and exit line are annotations. The excerpt omits the fixture’s initial reservation. Retry 2 means generation two. The decision count is the change while disconnected. ACK means acknowledgment. Both authorized attempts succeed and the sibling receives HTTP 403.

![Accepted history, durable consumer decision and replay](flow.svg)

## Using the boundary

Install the submission, worker, history, ledger, search and sampling tables. Provision a search with its verified templates. Mount `StrategyApp(service, experiment, writer, grants)` separately behind HTTPS. Each grant maps a fresh random secret to `Strategy(search, reader)` on the server. The reader subject supplies the consumer ID. Keep the broader service private.

The client below uses a caller-owned HTTPS client and the original frozen bundle digest. Add `parent` and `step` to an input selection for a branch. The caller must commit each decision and ID before acknowledging it.

```python
client = Client(http, strategy_secret)
spec = dict(
    search=search,
    key="batch",
    tasks=[{"input": digest}],
    parameters={"model": "openai/scripted", "options": {}},
    outputs=["trajectory"],
)
handles = client.strategy("submit", **spec)["handles"]
state = client.strategy("read", search=search)
for item in client.strategy("poll", search=search, key="batch", cursor=0):
    consumer.commit_once(item)
    client.strategy("ack", search=search, key="batch", delivery=item["delivery"])
```

`consumer.commit_once` denotes the caller’s transaction. The [consumer fixture](../../../../tests/extension/d7_consumer.py) shows the implementation. The coordinator dispatches bound handles through funded recovery. Poll revisits pending publications, then returns up to 100 outstanding items with cursor wraparound.

## Verification

- [Batch rollback and replay](verification.md#batch-rollback-and-replay)
- [Search isolation](verification.md#search-isolation)
- [Retry and acknowledgment](verification.md#retry-and-acknowledgment)
- [Nonzero reward](verification.md#nonzero-reward)
- [Explicit zero](verification.md#explicit-zero)
- [Absent reward](verification.md#absent-reward)
- [Live disconnect and recovery](verification.md#live-disconnect-and-recovery)

[Checks and revisions](checks.md) · [Two live transcripts](transcripts.txt)

## Limits

M3 now covers continuation, comparison, scoped requests, one logical consumption, and the final fencing and incomplete-history checks. The endpoint accepts the frozen model and options and requests a complete trajectory with usage, outcome and lineage. New parameter sets require a matching template. A trusted coordinator provisions the sessions, runs eligible retries and supplies the search bindings.

The live run uses real checkpoint resumes and a scripted Chat Completions server. The consumer exits during a call. The fixture injects an infrastructure handback and discards an ACK response before saving it. The live verifier returns one. Separate database tests cover zero and missing rewards. No multi-machine partition, real billing, model inference, training or optimizer update was tested.

## Progress

- [x] Verify atomic submission, isolation and durable consumption.
- [x] Run two consecutive single-worker passes with zero skips.
- [ ] Independent reproduction.
