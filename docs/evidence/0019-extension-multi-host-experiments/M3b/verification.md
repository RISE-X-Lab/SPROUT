# Reproduce

Run each command from the repository root on one machine as an unprivileged Linux user. Use a clean checkout at the PR head. The [tested code](https://github.com/RISE-X-Lab/SPROUT/commit/e6081023ca3d162eae4f2684d607d4023282f9c3) and tests are unchanged in the documentation commit.

Local versions were Python 3.12.3, pytest 9.2.0, Harbor 0.22.0, PostgreSQL 16.16, psycopg 3.3.10 and psycopg-pool 3.3.4. Start with Python venv support, PostgreSQL runtime libraries and package indexes available. This Ubuntu setup extracts server tools in a temporary directory. Use no model or database credentials. Leave database connection overrides unset.

```bash
work=$(mktemp -d)
python3.12 -m venv "$work/venv"
. "$work/venv/bin/activate"
python3 -m pip install -e '.[harbor,dev]' -r sprout_ext/requirements.txt
( cd "$work" && apt-get download postgresql-16 shellcheck && for pkg in *.deb; do dpkg-deb -x "$pkg" tools; done )
export PATH="$work/tools/usr/lib/postgresql/16/bin:$work/tools/usr/bin:$PATH"
export HOME="$work/home" SPROUT_PODMAN_STORE="$work/no-store" SPROUT_PODMAN_BIN="$work/no-runtime"
mkdir -p "$HOME"
export LITELLM_LOCAL_MODEL_COST_MAP=True PYTEST_ADDOPTS=-rs
initdb --version
pg_ctl --version
```

Each command starts a disposable PostgreSQL cluster listening only on a private Unix socket. The test uses the submitted shell task fixture, one scripted worker, the C6 recovery and C8 upload paths and the C7 ledger. Inputs are local JSONL and injected receipts. No external provider, live trial, trainer or charges are involved. The D7 consumer uses its own process, tables and connections in the same test database.

The default call uses a 0.30 reservation against a synthetic 1.00 limit. A scripted receipt reports 0.07 with one input, three output, zero cached and zero reasoning units. The usage-only case uses 0.01 per input and 0.02 per output. Explicit bindings pair journal sequence with call ID. The test supplies those bindings, not a live meter integration.

ACK means acknowledgment. Delivery IDs and times vary. The dot is pytest progress. The harness records the process exit code below each command. Require one passing case, no skip and exit 0.

## 01 Lost acknowledgment

**Question** — Can a consumer die just after committing and recover a lost acknowledgment reply?

**Expected** — Kill the D7 process after its queue transaction. Restart PostgreSQL, repeat the request, poll from the first cursor and offer a different decision. Lose the first ACK reply and recover the original decision.

```text
python3 -m pytest -q -s 'tests/extension/test_sampling.py::test_replay'
after_commit exit=-9 no ACK
delivery=1f4d668edf424567acc18e1ad9c2c11f replay=1f4d668edf424567acc18e1ad9c2c11f
consumer=reader publications=1 replay=same-ID queue=1 ACK=accepted duplicate=accepted outstanding=0
.
1 passed in 2.61s
exit=0
```

**Decision** — Require identical delivery IDs, one durable queue entry and no outstanding item after two accepted ACKs. The intentional child exit of −9 precedes the successful test exit.

## 02 Nonzero reward

**Question** — What does the consumer see for reward = 1?

**Expected** — Keep the original map and return 1 with presence true. Pair the result and run on both reads.

```text
python3 -m pytest -q -s 'tests/extension/test_sampling.py::test_verifier[one]'
verifier={'reward': 1} received=1 present=True paired=2 queue=1
.
1 passed in 1.80s
exit=0
```

**Decision** — Check the verifier and received fields, two pairings and one queue entry. The test reads the stored envelope in a fresh connection.

## 03 Zero reward

**Question** — What does the consumer see for reward = 0?

**Expected** — Keep the original map and return 0 with presence true. Pair the result and run on both reads.

```text
python3 -m pytest -q -s 'tests/extension/test_sampling.py::test_verifier[zero]'
verifier={'reward': 0} received=0 present=True paired=2 queue=1
.
1 passed in 1.60s
exit=0
```

**Decision** — Check the verifier and received fields, two pairings and one queue entry. The test reads the stored envelope in a fresh connection.

## 04 Missing reward

**Question** — What does the consumer see for no verifier map?

**Expected** — Keep the original map and return no scalar with presence false. Pair the result and run on both reads.

```text
python3 -m pytest -q -s 'tests/extension/test_sampling.py::test_verifier[missing]'
verifier=None received=None present=False paired=2 queue=1
.
1 passed in 1.51s
exit=0
```

**Decision** — Check the verifier and received fields, two pairings and one queue entry. The test reads the stored envelope in a fresh connection.

## 05 Multiple rewards

**Question** — What does the consumer see for x = 2 and y = 3?

**Expected** — Keep the original map and return no scalar with presence false. Pair the result and run on both reads.

```text
python3 -m pytest -q -s 'tests/extension/test_sampling.py::test_verifier[multiple]'
verifier={'x': 2, 'y': 3} received=None present=False paired=2 queue=1
.
1 passed in 1.34s
exit=0
```

**Decision** — Check the verifier and received fields, two pairings and one queue entry. The test reads the stored envelope in a fresh connection.

## 06 Sole reward

**Question** — What does the consumer see for x = 4?

**Expected** — Keep the original map and return 4 with presence true. Pair the result and run on both reads.

```text
python3 -m pytest -q -s 'tests/extension/test_sampling.py::test_verifier[sole]'
verifier={'x': 4} received=4 present=True paired=2 queue=1
.
1 passed in 1.51s
exit=0
```

**Decision** — Check the verifier and received fields, two pairings and one queue entry. The test reads the stored envelope in a fresh connection.

## 07 Fork and retries

**Question** — Does the fork keep both calls at step 1?

**Expected** — Take parent z and y at step 1 and child a at step 2. Exclude the parent continuation x. Keep the inclusive edge, sequence identities, account and all units.

```text
python3 -m pytest -q -s 'tests/extension/test_sampling.py::test_lineage'
steps=1,1,2 calls=z,y,a fork=1 accounts=budget sample=0.21 ledger=0.28
.
1 passed in 1.41s
exit=0
```

**Decision** — Compare steps 1,1,2 with C8. The sample totals 0.21 and the independent ledger totals 0.28. The assertions compare the full trajectory including a high-precision input.

## 08 Missing range

**Question** — Can an accepted result publish with a missing raw record?

**Expected** — Remove sequence 1, withhold the delivery, then replay from the pinned journal.

```text
python3 -m pytest -q -s 'tests/extension/test_sampling.py::test_gap[gap]'
missing=1 withheld=1 restored=1
.
1 passed in 1.29s
exit=0
```

**Decision** — Require one withheld result followed by one publication after restoration.

## 09 Missing tail

**Question** — Does a contiguous prefix suffice?

**Expected** — Remove the terminal event at sequence 2 while retaining the manifest. Restore the tail from the journal.

```text
python3 -m pytest -q -s 'tests/extension/test_sampling.py::test_gap[tail]'
missing=2 withheld=1 restored=1
.
1 passed in 1.16s
exit=0
```

**Decision** — Require no delivery before restoration and one afterwards.

## 10 Pending receipt

**Question** — Can a reserved call publish before settlement?

**Expected** — Leave the reservation open, then settle usage for one input and three output units.

```text
python3 -m pytest -q -s 'tests/extension/test_sampling.py::test_usage[pending]'
usage=pending initial=0 next=1
.
1 passed in 1.11s
exit=0
```

**Decision** — Require initial=0 and next=1 only after settlement.

## 11 Cost without units

**Question** — Does a price alone supply usage?

**Expected** — Record a confirmed 0.07 with no attributed units. Keep the request open.

```text
python3 -m pytest -q -s 'tests/extension/test_sampling.py::test_usage[cost-only]'
usage=cost-only initial=0 next=0
.
1 passed in 1.07s
exit=0
```

**Decision** — Both publication attempts must return zero.

## 12 Missing binding

**Question** — Can a single observed call be matched by guesswork?

**Expected** — Withhold the explicit journal-to-call binding. Add the binding and poll for publication again.

```text
python3 -m pytest -q -s 'tests/extension/test_sampling.py::test_usage[unbound]'
usage=unbound initial=0 next=1
.
1 passed in 1.10s
exit=0
```

**Decision** — Require initial=0, then next=1 without another task.

## 13 Conflicting receipts

**Question** — Can provisional actual cost hide an open dispute?

**Expected** — Settle 0.07 and submit a second charge of 0.08 for that call before publication.

```text
python3 -m pytest -q -s 'tests/extension/test_sampling.py::test_usage[conflict]'
usage=conflict initial=0 next=0
.
1 passed in 1.04s
exit=0
```

**Decision** — Require a ledger conflict and zero publications on both attempts.

## 14 Extra call

**Question** — Can a complete journal hide unmatched spend?

**Expected** — Settle two calls for an attempt with one raw record. Bind only one.

```text
python3 -m pytest -q -s 'tests/extension/test_sampling.py::test_usage[extra]'
usage=extra initial=0 next=0
.
1 passed in 1.09s
exit=0
```

**Decision** — The extra call prevents both publication attempts.

## 15 Late adjustment

**Question** — Does correcting a charge rewrite a delivery?

**Expected** — Publish at 0.07. Resolve a later conflicting 0.09 at ledger revision 2 and repeat the request.

```text
python3 -m pytest -q -s 'tests/extension/test_sampling.py::test_late_charge'
ledger=0.07->0.09 samples=1->1 replay=unchanged
.
1 passed in 1.16s
exit=0
```

**Decision** — Check 0.07 to 0.09 in the ledger, one sample before and after, and identical replay including the old cost.

## 16 Fenced attempt

**Question** — Does a late result from an expired attempt enter the inbox?

**Expected** — Advance the scripted lease clock to expiry and reclaim. Report the old result before sealing the replacement.

```text
python3 -m pytest -q -s 'tests/extension/test_sampling.py::test_fenced'
generation=1 archived=1 deliveries=0 generation=2 deliveries=1
.
1 passed in 1.08s
exit=0
```

**Decision** — Check one late archive and zero deliveries from generation 1. Only generation 2 supplies the delivery ID and result.

## 17 Publisher race

**Question** — Can parallel publication create duplicates?

**Expected** — Seal a result without requesting it. Then use four threads to register and publish the same request.

```text
python3 -m pytest -q -s 'tests/extension/test_sampling.py::test_concurrent'
unrequested=0 publishers=4 deliveries=1
.
1 passed in 1.36s
exit=0
```

**Decision** — Check zero unrequested deliveries and one successful publication across all four threads.

## 18 Consumer identity

**Question** — Do different consumers or distinct requests collide?

**Expected** — Use two requests under the first reader and one under a second reader. Reject the wrong consumer and a cross-request ACK.

```text
python3 -m pytest -q -s 'tests/extension/test_sampling.py::test_scope'
requests=2 consumers=2 IDs=3 cross-ACK=refused wrong consumer=refused
.
1 passed in 1.13s
exit=0
```

**Decision** — Check three distinct deliveries and the first inbox still open after the second consumer acknowledges.

## 19 Cursor recovery

**Question** — Can an earlier position become ready behind the cursor?

**Expected** — Withhold the first binding, publish the second result, then bind the first. Poll from position 2 and page from position 1.

```text
python3 -m pytest -q -s 'tests/extension/test_sampling.py::test_cursor'
cursor=2 recovered=1 replay=2 page-after-1=2
.
1 passed in 1.22s
exit=0
```

**Decision** — Look for position 1 behind the cursor, an identical replay of 2 and a one-item page containing 2.

## 20 Immutable binding

**Question** — Can the same record or call be reassigned?

**Expected** — Repeat a matching binding. Attempt a second call for that record and a second record for that call.

```text
python3 -m pytest -q -s 'tests/extension/test_sampling.py::test_binding'
identical=accepted changed-call=refused reused-call=refused deliveries=0
.
1 passed in 1.07s
exit=0
```

**Decision** — Check both conflicting writes fail, with zero deliveries for unmatched evidence.

## 21 Restart before publication

**Question** — Can a winner be recovered without resubmitting?

**Expected** — Register the task, upload the journal and settle the call. Try to publish before sealing. Seal, restart the database and build a new reader.

```text
python3 -m pytest -q -s 'tests/extension/test_sampling.py::test_pending_winner'
before seal=0 after restart=1 resubmissions=0
.
1 passed in 1.54s
exit=0
```

**Decision** — Require zero before seal and one after restart with no new request.
