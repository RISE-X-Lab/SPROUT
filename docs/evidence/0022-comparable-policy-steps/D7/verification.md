# Reproduce

Run from the SPROUT repository root on Linux as a non-root user. The recorded commands used Python 3.12.3, pytest 9.2.0, psycopg 3.3.10, psycopg-pool 3.3.4 and PostgreSQL 16.16 on x86_64. Probe revision `4b22ccc104850682fc18d86b9159fb12ad7cdb16` includes the F1 correction. Cases 01–28 retain their original timings from `65ed000c6c4b01ba9ec4fe3e5acbf21f3b6dae2e`. All 28 were rerun and matched apart from elapsed time. Baseline `454f6afef1b570ebdf2730951c5cbc1dbd5b06d6` contains P4, P5 and PG1 only.

Use an isolated Python environment with the development and Extension dependencies. For example, with PostgreSQL 16 server tools already available:

```bash
python3.12 -m venv .venv-d7
source .venv-d7/bin/activate
python3 -m pip install -e '.[dev]' -r sprout_ext/requirements.txt
export PATH="/usr/lib/postgresql/16/bin:$PATH"
initdb --version && pg_ctl --version
```

The recorded run reused a private copy of the installed dependencies. Each consumer case initializes its own temporary cluster with no TCP listener using the existing Extension fixture. A skip does not establish recovery. No shared database, service, model or credentials are required. Each command starts a fresh case. Expect exit 0 and one pass. Times vary. The child exit codes in the output are deliberate fault observations.

[Inputs](input-layout.svg) come from the two test files. Cases 1–16 join synthetic attempts, serving records and checkpoint records. Cases 17–31 send a synthetic envelope and a supplied trainer choice to a separate process. A fresh connection reads the trainer tables and the test peer's receipt table after the process exits. The last decision tuple field means an acknowledgment (ACK) is pending. A 503 is a simulated failed attempt. None denotes a missing value. The output contains only test IDs.

[F1](https://github.com/RISE-X-Lab/SPROUT/pull/30#issuecomment-7903590621) reproduced at `b2fc2150d91311af9847320585519f9ceb40ec64`. The boolean replay returned the pending ACK and exited 0 even though PostgreSQL reported unequal envelopes. Case 25 also removes the reward. Cases 29–31 isolate the first mask value while keeping reward 0 and all identities unchanged. Each checks the stored envelope against the original using JSONB equality and independently reads the decision, queue and peer receipts. This checks JSON values, not bytewise serialization.

## 01 Retry and scoring

**Question**  Can two attempts on turn 4 use different checkpoints?

**Expected**  Keep both attempts. Bind the 503 to step 0 and the successful retry to 103. Only prefill gets scorer step 150.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_policy_step_binding.py::test_retry
```
```text
c1/p1 turn=4.1 503 opaque load=L0 seq=train policy=0 scorer=None reason=None
c2/p2 turn=4.2 ok v999 load=L1 seq=train policy=103 scorer=None reason=None
c3/p3 turn=5.1 ok score load=L2 seq=judge policy=None scorer=150 reason=None
.
1 passed in 0.01s
exit=0
```

**Judge**  Compare the two turn 4 rows. The label v999 never becomes a step. The judge row must have policy=None.

## 02 Missing load

**Question**  What happens when the serving trace lacks the retry?

**Expected**  Return no step for the retry. Report `missing_load`.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_policy_step_binding.py::test_unbound[missing_load-missing_load]'
```
```text
c1/p1 turn=4.1 503 opaque load=L0 seq=train policy=0 scorer=None reason=None
c2/p2 turn=4.2 ok v999 load=None seq=None policy=None scorer=None reason=missing_load
c3/p3 turn=5.1 ok score load=L2 seq=judge policy=None scorer=150 reason=None
.
1 passed in 0.01s
exit=0
```

**Judge**  Check turn 4.2 for policy=None and missing_load. Turn 4.1 must retain zero. Scoring remains independent.

## 03 Missing manifest

**Question**  What happens when the training manifest omits L1?

**Expected**  Return no step for the retry. Report `missing_manifest`.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_policy_step_binding.py::test_unbound[missing_manifest-missing_manifest]'
```
```text
c1/p1 turn=4.1 503 opaque load=L0 seq=train policy=0 scorer=None reason=None
c2/p2 turn=4.2 ok v999 load=L1 seq=None policy=None scorer=None reason=missing_manifest
c3/p3 turn=5.1 ok score load=L2 seq=judge policy=None scorer=150 reason=None
.
1 passed in 0.01s
exit=0
```

**Judge**  Check turn 4.2 for policy=None and missing_manifest. Turn 4.1 must retain zero. Scoring remains independent.

## 04 Wrong occurrence

**Question**  What happens when the trace points at occurrence 1 instead of 2?

**Expected**  Return no step for the retry. Report `attempt_mismatch`.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_policy_step_binding.py::test_unbound[wrong_occurrence-attempt_mismatch]'
```
```text
c1/p1 turn=4.1 503 opaque load=L0 seq=train policy=0 scorer=None reason=None
c2/p2 turn=4.2 ok v999 load=None seq=None policy=None scorer=None reason=attempt_mismatch
c3/p3 turn=5.1 ok score load=L2 seq=judge policy=None scorer=150 reason=None
.
1 passed in 0.01s
exit=0
```

**Judge**  Check turn 4.2 for policy=None and attempt_mismatch. Turn 4.1 must retain zero. Scoring remains independent.

## 05 Digest conflict

**Question**  What happens when the checkpoint digest disagrees with the load?

**Expected**  Return no step for the retry. Report `digest_conflict`.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_policy_step_binding.py::test_unbound[wrong_digest-digest_conflict]'
```
```text
c1/p1 turn=4.1 503 opaque load=L0 seq=train policy=0 scorer=None reason=None
c2/p2 turn=4.2 ok v999 load=L1 seq=None policy=None scorer=None reason=digest_conflict
c3/p3 turn=5.1 ok score load=L2 seq=judge policy=None scorer=150 reason=None
.
1 passed in 0.01s
exit=0
```

**Judge**  Check turn 4.2 for policy=None and digest_conflict. Turn 4.1 must retain zero. Scoring remains independent.

## 06 Model conflict

**Question**  What happens when the manifest names another model?

**Expected**  Return no step for the retry. Report `model_conflict`.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_policy_step_binding.py::test_unbound[wrong_model-model_conflict]'
```
```text
c1/p1 turn=4.1 503 opaque load=L0 seq=train policy=0 scorer=None reason=None
c2/p2 turn=4.2 ok v999 load=L1 seq=None policy=None scorer=None reason=model_conflict
c3/p3 turn=5.1 ok score load=L2 seq=judge policy=None scorer=150 reason=None
.
1 passed in 0.01s
exit=0
```

**Judge**  Check turn 4.2 for policy=None and model_conflict. Turn 4.1 must retain zero. Scoring remains independent.

## 07 Reused digest

**Question**  What happens when L1 maps to steps 103 and 104 with identical bytes?

**Expected**  Return no step for the retry. Report `ambiguous_manifest`.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_policy_step_binding.py::test_unbound[reused_digest-ambiguous_manifest]'
```
```text
c1/p1 turn=4.1 503 opaque load=L0 seq=train policy=0 scorer=None reason=None
c2/p2 turn=4.2 ok v999 load=L1 seq=None policy=None scorer=None reason=ambiguous_manifest
c3/p3 turn=5.1 ok score load=L2 seq=judge policy=None scorer=150 reason=None
.
1 passed in 0.01s
exit=0
```

**Judge**  Check turn 4.2 for policy=None and ambiguous_manifest. Turn 4.1 must retain zero. Scoring remains independent.

## 08 Duplicate load

**Question**  What happens when the same request has two serving records?

**Expected**  Return no step for the retry. Report `ambiguous_load`.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_policy_step_binding.py::test_unbound[duplicate_load-ambiguous_load]'
```
```text
c1/p1 turn=4.1 503 opaque load=L0 seq=train policy=0 scorer=None reason=None
c2/p2 turn=4.2 ok v999 load=None seq=None policy=None scorer=None reason=ambiguous_load
c3/p3 turn=5.1 ok score load=L2 seq=judge policy=None scorer=150 reason=None
.
1 passed in 0.01s
exit=0
```

**Judge**  Check turn 4.2 for policy=None and ambiguous_load. Turn 4.1 must retain zero. Scoring remains independent.

## 09 Missing sequence

**Question**  What happens when the sequence is empty?

**Expected**  Return no step for the retry. Report `invalid_checkpoint`.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_policy_step_binding.py::test_unbound[missing_sequence-invalid_checkpoint]'
```
```text
c1/p1 turn=4.1 503 opaque load=L0 seq=train policy=0 scorer=None reason=None
c2/p2 turn=4.2 ok v999 load=L1 seq=None policy=None scorer=None reason=invalid_checkpoint
c3/p3 turn=5.1 ok score load=L2 seq=judge policy=None scorer=150 reason=None
.
1 passed in 0.01s
exit=0
```

**Judge**  Check turn 4.2 for policy=None and invalid_checkpoint. Turn 4.1 must retain zero. Scoring remains independent.

## 10 Duplicate call

**Question**  What happens when both attempts use c1?

**Expected**  Return no step for either colliding attempt. Report `duplicate_call`.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_policy_step_binding.py::test_unbound[duplicate_call-duplicate_call]'
```
```text
c1/p1 turn=4.1 503 opaque load=None seq=None policy=None scorer=None reason=duplicate_call
c1/p2 turn=4.2 ok v999 load=None seq=None policy=None scorer=None reason=duplicate_call
c3/p3 turn=5.1 ok score load=L2 seq=judge policy=None scorer=150 reason=None
.
1 passed in 0.01s
exit=0
```

**Judge**  Check turn 4.2 for policy=None and duplicate_call. Turn 4.1 must also lose its step. Scoring remains independent.

## 11 Duplicate provider ID

**Question**  What happens when both attempts use p1?

**Expected**  Return no step for either colliding attempt. Report `duplicate_provider`.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_policy_step_binding.py::test_unbound[duplicate_provider-duplicate_provider]'
```
```text
c1/p1 turn=4.1 503 opaque load=None seq=None policy=None scorer=None reason=duplicate_provider
c2/p1 turn=4.2 ok v999 load=None seq=None policy=None scorer=None reason=duplicate_provider
c3/p3 turn=5.1 ok score load=L2 seq=judge policy=None scorer=150 reason=None
.
1 passed in 0.01s
exit=0
```

**Judge**  Check turn 4.2 for policy=None and duplicate_provider. Turn 4.1 must also lose its step. Scoring remains independent.

## 12 Boolean step

**Question**  Can a boolean value supply the retry step?

**Expected**  Reject the value without coercion. Report invalid_checkpoint.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_policy_step_binding.py::test_invalid_step[bool]'
```
```text
candidate=True
c1/p1 turn=4.1 503 opaque load=L0 seq=train policy=0 scorer=None reason=None
c2/p2 turn=4.2 ok v999 load=L1 seq=None policy=None scorer=None reason=invalid_checkpoint
c3/p3 turn=5.1 ok score load=L2 seq=judge policy=None scorer=150 reason=None
.
1 passed in 0.01s
exit=0
```

**Judge**  Check the candidate and the retry row for policy=None. The other two rows retain 0 and 150.

## 13 Negative step

**Question**  Can a negative value supply the retry step?

**Expected**  Reject the value without coercion. Report invalid_checkpoint.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_policy_step_binding.py::test_invalid_step[negative]'
```
```text
candidate=-1
c1/p1 turn=4.1 503 opaque load=L0 seq=train policy=0 scorer=None reason=None
c2/p2 turn=4.2 ok v999 load=L1 seq=None policy=None scorer=None reason=invalid_checkpoint
c3/p3 turn=5.1 ok score load=L2 seq=judge policy=None scorer=150 reason=None
.
1 passed in 0.01s
exit=0
```

**Judge**  Check the candidate and the retry row for policy=None. The other two rows retain 0 and 150.

## 14 Float step

**Question**  Can a float value supply the retry step?

**Expected**  Reject the value without coercion. Report invalid_checkpoint.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_policy_step_binding.py::test_invalid_step[float]'
```
```text
candidate=103.0
c1/p1 turn=4.1 503 opaque load=L0 seq=train policy=0 scorer=None reason=None
c2/p2 turn=4.2 ok v999 load=L1 seq=None policy=None scorer=None reason=invalid_checkpoint
c3/p3 turn=5.1 ok score load=L2 seq=judge policy=None scorer=150 reason=None
.
1 passed in 0.01s
exit=0
```

**Judge**  Check the candidate and the retry row for policy=None. The other two rows retain 0 and 150.

## 15 String step

**Question**  Can a string value supply the retry step?

**Expected**  Reject the value without coercion. Report invalid_checkpoint.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_policy_step_binding.py::test_invalid_step[text]'
```
```text
candidate='103'
c1/p1 turn=4.1 503 opaque load=L0 seq=train policy=0 scorer=None reason=None
c2/p2 turn=4.2 ok v999 load=L1 seq=None policy=None scorer=None reason=invalid_checkpoint
c3/p3 turn=5.1 ok score load=L2 seq=judge policy=None scorer=150 reason=None
.
1 passed in 0.01s
exit=0
```

**Judge**  Check the candidate and the retry row for policy=None. The other two rows retain 0 and 150.

## 16 Null step

**Question**  Can a null value supply the retry step?

**Expected**  Reject the value without coercion. Report invalid_checkpoint.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_policy_step_binding.py::test_invalid_step[null]'
```
```text
candidate=None
c1/p1 turn=4.1 503 opaque load=L0 seq=train policy=0 scorer=None reason=None
c2/p2 turn=4.2 ok v999 load=L1 seq=None policy=None scorer=None reason=invalid_checkpoint
c3/p3 turn=5.1 ok score load=L2 seq=judge policy=None scorer=150 reason=None
.
1 passed in 0.01s
exit=0
```

**Judge**  Check the candidate and the retry row for policy=None. The other two rows retain 0 and 150.

## 17 Keep across a crash

**Question**  What survives SIGKILL before and after committing consumed?

**Expected**  Before commit all tables stay empty. After commit retain consumed and 1 queue entries across restart, even when the new process supplies the opposite choice.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_d7_consumer.py::test_crash[keep]'
```
```text
before_commit exit=-9 no ACK
rollback decisions=[] queue=[] receipts=[]
after_commit exit=-9 no ACK
durable decisions=[('D1', {'outcome': 'consumed'}, True)] queue=[('D1',)] receipts=[]
restart decisions=[('D1', {'outcome': 'consumed'}, True)] queue=[('D1',)] receipts=[]
confirmed decisions=[('D1', {'outcome': 'consumed'}, False)] queue=[('D1',)] receipts=[('D1', {'outcome': 'consumed'})]
.
1 passed in 1.14s
exit=0
```

**Judge**  Compare rollback, durable, restart and confirmed rows. The decision and queue must survive. Only a matching receipt changes pending from True to False. Both killed children exit with signal 9 before emitting an ACK.

## 18 Stale across a crash

**Question**  What survives SIGKILL before and after committing dropped_stale with lag 10?

**Expected**  Before commit all tables stay empty. After commit retain dropped_stale with lag 10 and 0 queue entries across restart, even when the new process supplies the opposite choice.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_d7_consumer.py::test_crash[stale]'
```
```text
before_commit exit=-9 no ACK
rollback decisions=[] queue=[] receipts=[]
after_commit exit=-9 no ACK
durable decisions=[('D1', {'lag': 10, 'outcome': 'dropped_stale'}, True)] queue=[] receipts=[]
restart decisions=[('D1', {'lag': 10, 'outcome': 'dropped_stale'}, True)] queue=[] receipts=[]
confirmed decisions=[('D1', {'lag': 10, 'outcome': 'dropped_stale'}, False)] queue=[] receipts=[('D1', {'lag': 10, 'outcome': 'dropped_stale'})]
.
1 passed in 1.14s
exit=0
```

**Judge**  Compare rollback, durable, restart and confirmed rows. The decision and queue must survive. Only a matching receipt changes pending from True to False. Both killed children exit with signal 9 before emitting an ACK.

## 19 Incomparable across a crash

**Question**  What survives SIGKILL before and after committing dropped_incomparable with reason missing and no lag?

**Expected**  Before commit all tables stay empty. After commit retain dropped_incomparable with reason missing and no lag and 0 queue entries across restart, even when the new process supplies the opposite choice.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_d7_consumer.py::test_crash[unknown]'
```
```text
before_commit exit=-9 no ACK
rollback decisions=[] queue=[] receipts=[]
after_commit exit=-9 no ACK
durable decisions=[('D1', {'reason': 'missing', 'outcome': 'dropped_incomparable'}, True)] queue=[] receipts=[]
restart decisions=[('D1', {'reason': 'missing', 'outcome': 'dropped_incomparable'}, True)] queue=[] receipts=[]
confirmed decisions=[('D1', {'reason': 'missing', 'outcome': 'dropped_incomparable'}, False)] queue=[] receipts=[('D1', {'reason': 'missing', 'outcome': 'dropped_incomparable'})]
.
1 passed in 1.22s
exit=0
```

**Judge**  Compare rollback, durable, restart and confirmed rows. The decision and queue must survive. Only a matching receipt changes pending from True to False. Both killed children exit with signal 9 before emitting an ACK.

## 20 Lost request

**Question**  Does D1 reappear when the ACK never reaches the peer?

**Expected**  D1 and D2 remain outstanding. Replaying D1 repeats the saved drop even if the trainer now proposes a keep.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_d7_consumer.py::test_ack_loss[request]'
```
```text
request decisions=[('D1', {'reason': 'missing', 'outcome': 'dropped_incomparable'}, True)] queue=[] receipts=[]
poll after lost request=[('D1',), ('D2',)]
reconciled decisions=[('D1', {'reason': 'missing', 'outcome': 'dropped_incomparable'}, False)] queue=[] receipts=[('D1', {'reason': 'missing', 'outcome': 'dropped_incomparable'})]
.
1 passed in 1.12s
exit=0
```

**Judge**  Look for both IDs before retry and one receipt after recovery. The queue must stay empty. The test also checks that only D2 remains after retry.

## 21 Lost response

**Question**  Can the consumer finish an ACK without another D1 delivery?

**Expected**  The peer has committed D1. Poll shows only D2. Recover the pending ACK locally and match the original receipt.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_d7_consumer.py::test_ack_loss[response]'
```
```text
response decisions=[('D1', {'reason': 'missing', 'outcome': 'dropped_incomparable'}, True)] queue=[] receipts=[('D1', {'reason': 'missing', 'outcome': 'dropped_incomparable'})]
poll after lost response=[('D2',)]
reconciled decisions=[('D1', {'reason': 'missing', 'outcome': 'dropped_incomparable'}, False)] queue=[] receipts=[('D1', {'reason': 'missing', 'outcome': 'dropped_incomparable'})]
.
1 passed in 1.17s
exit=0
```

**Judge**  Check for one receipt before retry, pending True, then pending False with the same single receipt and an empty queue.

## 22 Hold and resume

**Question**  Does a hold close D1?

**Expected**  Leave D1 outstanding with no decision, queue item or ACK. A later keep can commit.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_d7_consumer.py::test_hold
```
```text
hold decisions=[] queue=[] receipts=[]
resumed decisions=[('D1', {'outcome': 'consumed'}, True)] queue=[('D1',)] receipts=[]
.
1 passed in 0.94s
exit=0
```

**Judge**  Check all three empty lists on hold. Only the resumed consumer may create one queue entry and a pending decision.

## 23 Remapped delivery

**Question**  Can a restart change the delivery ID?

**Expected**  Refuse the conflicting input. The saved incomparable decision must stay pending.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_d7_consumer.py::test_changed_replay[delivery]'
```
```text
changed={'delivery': 'other'}
conflict exit=3 no ACK
unchanged decisions=[('D1', {'reason': 'missing', 'outcome': 'dropped_incomparable'}, True)] queue=[] receipts=[]
.
1 passed in 0.90s
exit=0
```

**Judge**  Check child exit 3 and no ACK. The original missing reason and True flag must remain with no queue entry or peer receipt.

## 24 Changed consumer

**Question**  Can a restart change the consumer identity?

**Expected**  Refuse the conflicting input. The saved incomparable decision must stay pending.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_d7_consumer.py::test_changed_replay[consumer]'
```
```text
changed={'consumer': 'B'}
conflict exit=3 no ACK
unchanged decisions=[('D1', {'reason': 'missing', 'outcome': 'dropped_incomparable'}, True)] queue=[] receipts=[]
.
1 passed in 0.92s
exit=0
```

**Judge**  Check child exit 3 and no ACK. The original missing reason and True flag must remain with no queue entry or peer receipt.

## 25 Changed payload

**Question**  Can a restart change the mask?

**Expected**  Refuse the conflicting input. The saved incomparable decision must stay pending.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_d7_consumer.py::test_changed_replay[payload]'
```
```text
changed={'payload': {'mask': []}}
conflict exit=3 no ACK
unchanged decisions=[('D1', {'reason': 'missing', 'outcome': 'dropped_incomparable'}, True)] queue=[] receipts=[]
.
1 passed in 0.91s
exit=0
```

**Judge**  Check child exit 3 and no ACK. The original missing reason and True flag must remain with no queue entry or peer receipt.

## 26 Consume receipt

**Question**  Can a restart change the receipt outcome to consumed?

**Expected**  Refuse the conflicting input. The saved incomparable decision must stay pending.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_d7_consumer.py::test_wrong_receipt[consume]'
```
```text
wrong receipt={'outcome': 'consumed'}
conflict exit=3 no ACK
unchanged decisions=[('D1', {'reason': 'missing', 'outcome': 'dropped_incomparable'}, True)] queue=[] receipts=[]
.
1 passed in 0.90s
exit=0
```

**Judge**  Check child exit 3 and no ACK. The original missing reason and True flag must remain with no queue entry or peer receipt.

## 27 Stale receipt

**Question**  Can a restart change the receipt outcome to dropped_stale?

**Expected**  Refuse the conflicting input. The saved incomparable decision must stay pending.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_d7_consumer.py::test_wrong_receipt[stale]'
```
```text
wrong receipt={'outcome': 'dropped_stale', 'lag': 10}
conflict exit=3 no ACK
unchanged decisions=[('D1', {'reason': 'missing', 'outcome': 'dropped_incomparable'}, True)] queue=[] receipts=[]
.
1 passed in 0.90s
exit=0
```

**Judge**  Check child exit 3 and no ACK. The original missing reason and True flag must remain with no queue entry or peer receipt.

## 28 Changed reason

**Question**  Can a restart change the receipt reason to conflicting?

**Expected**  Refuse the conflicting input. The saved incomparable decision must stay pending.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_d7_consumer.py::test_wrong_receipt[reason]'
```
```text
wrong receipt={'outcome': 'dropped_incomparable', 'reason': 'conflicting'}
conflict exit=3 no ACK
unchanged decisions=[('D1', {'reason': 'missing', 'outcome': 'dropped_incomparable'}, True)] queue=[] receipts=[]
.
1 passed in 0.91s
exit=0
```

**Judge**  Check child exit 3 and no ACK. The original missing reason and True flag must remain with no queue entry or peer receipt.

## 29 Original mask

**Question**  Does the exact mask [1,1,1] recover the saved rejection when a restarted consumer proposes a keep?

**Expected**  The child exits 0 and repeats D1's original dropped_incomparable ACK with reason missing.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_d7_consumer.py::test_mask_replay[exact]'
```
```text
replay={"mask": [1, 1, 1], "reward": 0}
exit=0 ACK {"delivery": "D1", "decision": {"reason": "missing", "outcome": "dropped_incomparable"}}
unchanged decisions=[('D1', {'reason': 'missing', 'outcome': 'dropped_incomparable'}, True)] queue=[] receipts=[]
.
1 passed in 0.88s
exit=0
```

**Judge**  Check the original ACK and child exit 0. The independent read must show D1 still pending with reason missing, an empty queue and no peer receipt.

## 30 Zero mask bit

**Question**  Does changing only the first mask value to numeric zero block the pending ACK?

**Expected**  The child exits 3 with no ACK for [0,1,1].

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_d7_consumer.py::test_mask_replay[zero]'
```
```text
replay={"mask": [0, 1, 1], "reward": 0}
conflict exit=3 no ACK
unchanged decisions=[('D1', {'reason': 'missing', 'outcome': 'dropped_incomparable'}, True)] queue=[] receipts=[]
.
1 passed in 0.88s
exit=0
```

**Judge**  Check conflict exit 3 and no ACK. The independent read must show D1 still pending with reason missing, an empty queue and no peer receipt.

## 31 Boolean mask bit

**Question**  Does JSON true in place of numeric 1 cause a conflict with reward still present and equal to zero?

**Expected**  The child exits 3 with no ACK for [true,1,1]. Returning the saved ACK reproduces F1.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_d7_consumer.py::test_mask_replay[boolean]'
```
```text
replay={"mask": [true, 1, 1], "reward": 0}
conflict exit=3 no ACK
unchanged decisions=[('D1', {'reason': 'missing', 'outcome': 'dropped_incomparable'}, True)] queue=[] receipts=[]
.
1 passed in 0.87s
exit=0
```

**Judge**  Check conflict exit 3 and no ACK. The independent read must show D1 still pending with reason missing, an empty queue and no peer receipt.
