# D7 · Can a trainer trust a step and recover its decision?

## What Changed

A trainer that had rejected D1 could repeat its acknowledgment (ACK) after a replay changed the first mask value from `1` to `true`. Python treated those values as equal. The D7 consumer now asks PostgreSQL to compare the stored JSONB envelope. With reward fixed at zero, only the original mask recovers the pending ACK. Changing the first value to `0` or `true` exits 3 without an ACK.

Researchers can run the pytest cases below to inspect checkpoint evidence and the decision that survives a process crash. P4 checked labels against digests. P5 saved consumed deliveries. D7 probes both step attribution and durable rejection.

### Invariants

1. Bind each attempt to its load. Keep scoring separate and leave unsupported steps unknown.
2. Commit the decision, queue effect and pending ACK together. Holds leave the delivery open.
3. Match the delivery ID, requested result and JSONB envelope before replaying a decision. Only a matching receipt clears pending.

**Progress** · D7 only. All 16 synthetic binding and 15 consumer cases passed. Consumer tests use real private PostgreSQL transactions and subprocesses, supplied decisions and a simulated ACK peer. Live weights, production trainer integration, network delivery, billing and C31 remain unverified. No optimizer guarantee.

![Turn 4 retry and recovery cases](scenario.svg)

## Evidence boundary

The [accepted ADR](https://github.com/RISE-X-Lab/SPROUT/blob/fc418124b0aadd1470346dbed2ed9e751f637231/docs/decisions/0022-comparable-policy-steps.md) calls for feasibility checks first. At baseline `454f6afef1b570ebdf2730951c5cbc1dbd5b06d6`, inspect `git ls-files docs/evidence/0021-async-rl-sampling`. P4's [synthetic capture](../../0021-async-rl-sampling/P4/synthetic.json) and prefill fixture contain request keys, run, local step, occurrence, status, digest and token evidence. P5's events are replay fixtures. PG1 covers storage. None of these is an authorized live serving trace joined to a training manifest.

A real check still needs a trusted request and call ID for each occurrence, the actual load ID, model and digest, and an authoritative checkpoint record linking that load to one training sequence and integer step. Weight bytes alone cannot resolve two steps. The [binding probe](../../../../tests/extension/policy_binding_probe.py) assumes these input sources are trusted. It checks the join only. Even the synthetic failed attempt retains its load for audit. This does not make it eligible for training.

![Synthetic attempts and input fields](input-layout.svg)

The [consumer](../../../../tests/extension/d7_consumer.py) accepts a supplied decision. A unique requested-result tuple and delivery ID protect one stored envelope. A pending flag shares the decision transaction with the queue row. The [test](../../../../tests/extension/test_d7_consumer.py) launches a fresh process for each operation. It reads the tables independently and simulates ACK loss by omitting the peer commit or withholding its result. The peer uses a separate transaction in the same temporary cluster. There is no network transport, service authorization or production trainer integration. A real trainer must provide the same atomic boundary or revisit D7 before assuming the estimate holds.

![Local PostgreSQL and trainer process boundaries](flow.svg)

## Quick Demo

From the repository root use Python 3.12, pytest, the Extension dependencies and PostgreSQL server tools on PATH. Run as a non-root user. Inputs are synthetic. The first command switches loads on a retry. The second kills a consumer around commit for D1, a permanent refusal due to missing evidence. ACK means acknowledgment. `None` means absent. Lines marked `<-- new:` carry annotations added to the observed output.

```bash
python3 -m pytest -q -s tests/extension/test_policy_step_binding.py::test_retry
```
```text
c1/p1 turn=4.1 503 opaque load=L0 seq=train policy=0 scorer=None reason=None
c2/p2 turn=4.2 ok v999 load=L1 seq=train policy=103 scorer=None reason=None  <-- new: loaded step 103 despite v999
c3/p3 turn=5.1 ok score load=L2 seq=judge policy=None scorer=150 reason=None
.
1 passed in 0.01s
exit=0
```

```bash
python3 -m pytest -q -s 'tests/extension/test_d7_consumer.py::test_crash[unknown]'
```
```text
before_commit exit=-9 no ACK
rollback decisions=[] queue=[] receipts=[]
after_commit exit=-9 no ACK
durable decisions=[('D1', {'reason': 'missing', 'outcome': 'dropped_incomparable'}, True)] queue=[] receipts=[]
restart decisions=[('D1', {'reason': 'missing', 'outcome': 'dropped_incomparable'}, True)] queue=[] receipts=[]  <-- new: pending drop, empty queue
confirmed decisions=[('D1', {'reason': 'missing', 'outcome': 'dropped_incomparable'}, False)] queue=[] receipts=[('D1', {'reason': 'missing', 'outcome': 'dropped_incomparable'})]
.
1 passed in 1.22s
exit=0
```

### Replay with reward zero

Run the three mask cases from the same root. Each starts with an independent D1 rejection for missing evidence. The new process proposes a keep. The last boolean in the decision tuple is the pending flag. A child conflict exits 3, while pytest exits 0 when the observed behavior matches the expectation.

```bash
python3 -m pytest -q -s tests/extension/test_d7_consumer.py::test_mask_replay
```
```text
replay={"mask": [1, 1, 1], "reward": 0}
exit=0 ACK {"delivery": "D1", "decision": {"reason": "missing", "outcome": "dropped_incomparable"}}  <-- new: original mask recovers the ACK
unchanged decisions=[('D1', {'reason': 'missing', 'outcome': 'dropped_incomparable'}, True)] queue=[] receipts=[]
.replay={"mask": [0, 1, 1], "reward": 0}
conflict exit=3 no ACK
unchanged decisions=[('D1', {'reason': 'missing', 'outcome': 'dropped_incomparable'}, True)] queue=[] receipts=[]
.replay={"mask": [true, 1, 1], "reward": 0}
conflict exit=3 no ACK  <-- new: boolean replay refused
unchanged decisions=[('D1', {'reason': 'missing', 'outcome': 'dropped_incomparable'}, True)] queue=[] receipts=[]
.
3 passed in 2.59s
exit=0
```

## Verification

[Reproduce](verification.md#reproduce) gives installation and isolation steps. The commands below are independent.

- **Call matching** · [Retry and scoring](verification.md#01-retry-and-scoring) · [Missing load](verification.md#02-missing-load) · [Missing manifest](verification.md#03-missing-manifest) · [Wrong occurrence](verification.md#04-wrong-occurrence) · [Digest conflict](verification.md#05-digest-conflict) · [Model conflict](verification.md#06-model-conflict)
- **Ambiguity and identity** · [Reused digest](verification.md#07-reused-digest) · [Duplicate load](verification.md#08-duplicate-load) · [Missing sequence](verification.md#09-missing-sequence) · [Duplicate call](verification.md#10-duplicate-call) · [Duplicate provider ID](verification.md#11-duplicate-provider-id)
- **Invalid steps** · [Boolean step](verification.md#12-boolean-step) · [Negative step](verification.md#13-negative-step) · [Float step](verification.md#14-float-step) · [String step](verification.md#15-string-step) · [Null step](verification.md#16-null-step)
- **Commit boundary** · [Keep across a crash](verification.md#17-keep-across-a-crash) · [Stale across a crash](verification.md#18-stale-across-a-crash) · [Incomparable across a crash](verification.md#19-incomparable-across-a-crash)
- **ACK loss and hold** · [Lost request](verification.md#20-lost-request) · [Lost response](verification.md#21-lost-response) · [Hold and resume](verification.md#22-hold-and-resume)
- **Replay and receipt conflicts** · [Remapped delivery](verification.md#23-remapped-delivery) · [Changed consumer](verification.md#24-changed-consumer) · [Changed payload](verification.md#25-changed-payload) · [Consume receipt](verification.md#26-consume-receipt) · [Stale receipt](verification.md#27-stale-receipt) · [Changed reason](verification.md#28-changed-reason)
- **F1 mask replay** · [Original mask](verification.md#29-original-mask) · [Zero mask bit](verification.md#30-zero-mask-bit) · [Boolean mask bit](verification.md#31-boolean-mask-bit)
