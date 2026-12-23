## Reproduce

Run at the repository root on the PR revision. [7847190](https://github.com/RISE-X-Lab/SPROUT/commit/78471908d90c312f5716c0a4e2b8ab5190dd6c49) contains the measured code and tests. Use a nonprivileged shell with PostgreSQL 16.16 server binaries (including `initdb` and `pg_ctl`) on PATH and a writable temporary directory. Measured versions were Python 3.13.13, pytest 9.2.0, Harbor 0.22.0, HTTPX 0.28.1 and psycopg 3.3.10.

Create a virtual environment outside the checkout.

```bash
python3 -m venv ../m3a-venv
. ../m3a-venv/bin/activate
python3 -m pip install -e '.[harbor,dev]' -r sprout_ext/requirements.txt
export LITELLM_LOCAL_MODEL_COST_MAP=True
unset SPROUT_M1H_CONFIG
command -v initdb pg_ctl
```

The [fixture](../../../../tests/extension/conftest.py) initializes a fresh private PostgreSQL cluster over a Unix socket per test and stops it afterwards. The [scenarios](../../../../tests/extension/test_search.py) pack the repository’s shell task with a scripted model and pinned fixture image reference. A mock HTTP transport supplies usage, charges and timeouts. Journals are scripted. No provider credentials, containers or live worker are needed.

Each command must pass one test with exit 0 and no skips. The excerpts omit per-request diagnostics and retain the observed IDs. IDs and durations change between runs. The [transcript](transcripts.txt) includes the meter fixture’s fixed diagnostic label `attempt=A` for every call. That label does not identify the strategy. Account attribution comes from PostgreSQL. Amounts are simulated USD. The harness appends the exit code.

## Continue the same search

**Question** — Can B branch from the accepted result A found before reopening?

**Expected** — Keep the original account and expose A’s checkpoint at step 1. B spends another 0.05 from the remaining 0.90.

**Run** — Execute from the repository root.

```bash
python3 -m pytest -q -s tests/extension/test_search.py::test_continue
```

```text
search=base accounts=1 available=0.90->0.85 A=d716bd22eb0586fafdcac02eee8455490764b98c0a6b52bae091995c47830a0c B.parent=d716bd22eb0586fafdcac02eee8455490764b98c0a6b52bae091995c47830a0c fork=1
.
1 passed in 1.61s
exit=0
```

**Interpretation** — The two IDs must match byte for byte. The test compares the saved edge and exported child, then counts all accounts.

## Freeze membership once

**Question** — Can a running baseline attempt enter either view by finishing after the split?

**Expected** — Both searches start at the same revision with two accepted results and the same allowance. The third attempt already holds a lease when the split happens.

**Run** — Execute from the repository root.

```bash
python3 -m pytest -q -s tests/extension/test_search.py::test_freeze
```

```text
revision=4b78bfb6fa154c95aab4836b8d1f1f92 model=openai/scripted input=sha256:0a17f7a7c0ab7bc48f3d7f99cf3d8b2e69319dd323acf9a1c7ad3ee54b71f517
fork=1 frozen=2 prefix_rows=2 later_baseline_visible=0 allowances=0.80,0.80
.
1 passed in 1.54s
exit=0
```

**Interpretation** — Check for two prefix rows total and zero later results. The assertions compare the task digest, model, fork, rates and both visible sets. Export of the frozen child must still resolve the original parent.

## Start at the agreed fork

**Question** — Can a strategy start on another visible checkpoint?

**Expected** — Refuse the alternate starting point. After the agreed start, allow a fork at step 2 on the strategy’s own result.

**Run** — Execute from the repository root.

```bash
python3 -m pytest -q -s tests/extension/test_search.py::test_initial_fork
```

```text
different start rejected; own next fork=2 lineage=3 sibling_visible=0
.
1 passed in 1.59s
exit=0
```

**Interpretation** — The three-result lineage belongs to the originating view. Its tip must be absent from the sibling view.

## Bind two inputs

**Question** — Can both strategies use a second task without transplanting the first checkpoint?

**Expected** — Keep both input digests. After the common fork, bind the other task independently and reject a cross-input parent.

**Run** — Execute from the repository root.

```bash
python3 -m pytest -q -s tests/extension/test_search.py::test_task_set
```

```text
task set=2 each; different input parent denied; second task bound independently
.
1 passed in 1.74s
exit=0
```

**Interpretation** — Each strategy must accept both templates and reject the mismatched edge before binding the second task.

## Deny sibling access

**Question** — Can B use a known A result ID, or A use a known B ID?

**Expected** — Show the shared root plus one own result on each side. Refuse sibling lookup, parent selection, sample export and task binding with the explicit error “result outside search”.

**Run** — Execute from the repository root.

```bash
python3 -m pytest -q -s tests/extension/test_search.py::test_isolation
```

```text
left visible=4c67f4c8497dd8df86ddad653a0f0ac5c689337b50d319de93cdf637a752aba2,7a24da373dd8f3e541944661a6c882c06be4f48451247bb092aac1e92e505f20 denied=99ad11a5fe9aaedd8b4a740353ff8bbb7f66de037b0b184c848e5513a70c1d6f
right visible=7a24da373dd8f3e541944661a6c882c06be4f48451247bb092aac1e92e505f20,99ad11a5fe9aaedd8b4a740353ff8bbb7f66de037b0b184c848e5513a70c1d6f denied=4c67f4c8497dd8df86ddad653a0f0ac5c689337b50d319de93cdf637a752aba2
lookup,parent,sample,bind=outside search in both directions
.
1 passed in 1.74s
exit=0
```

**Interpretation** — The intersection must contain just the root. Each denied ID must be visible only on the opposite side. The test also samples each side’s own chain.

## Reject incorrect admission

**Question** — Can an incorrect label, checkpoint or claiming account consume another strategy’s budget?

**Expected** — Reject the label mismatch and nonexistent step. The wrong account gets no lease. The right one holds 0.30.

**Run** — Execute from the repository root.

```bash
python3 -m pytest -q -s tests/extension/test_search.py::test_binding
```

```text
wrong label,missing step,wrong account denied; hold A=0.30 B=0
.
1 passed in 1.49s
exit=0
```

**Interpretation** — Verify available allowances of 0.50 for A and 0.80 for B in the assertions. A hold reduces availability before any charge.

## Reject changed bytes

**Question** — Can a different initial message pass under the original model and task name?

**Expected** — Reject the altered bundle digest at binding and refuse the unbound claim.

**Run** — Execute from the repository root.

```bash
python3 -m pytest -q -s tests/extension/test_search.py::test_wrong_input
```

```text
different message rejected before claim
.
1 passed in 1.53s
exit=0
```

**Interpretation** — The test asserts an input error and no grant even with the correct search label.

## Withhold a conflicting journal

**Question** — Can a well-formed upload introduce a sibling through a hidden parent?

**Expected** — The experiment-wide history reader can reconstruct the three streams. The search sampler must withhold that chain because the worker recorded a different parent.

**Run** — Execute from the repository root.

```bash
python3 -m pytest -q -s tests/extension/test_search.py::test_untrusted_edge
```

```text
uploaded parent differs from selected edge; sample withheld
.
1 passed in 1.76s
exit=0
```

**Interpretation** — The positive control exports the full chain before the scoped call raises a lineage error. No sibling records reach the caller.

## Reject invalid comparisons

**Question** — What happens on an absent checkpoint, a nonfinite allowance or a reader-only request?

**Expected** — Reject all three attempts and preserve the single original account.

**Run** — Execute from the repository root.

```bash
python3 -m pytest -q -s tests/extension/test_search.py::test_atomic
```

```text
missing step,invalid allowance,reader write rejected; prefix_rows=0 accounts=1
.
1 passed in 1.62s
exit=0
```

**Interpretation** — Zero prefix rows and one account rule out a partial split.

## Reconcile the retry

**Question** — Where do a timeout, a successful retry and a late receipt appear?

**Expected** — The first B attempt holds 0.20 while the retry costs 0.04. Settle the original call at 0.07 and replay its receipt once.

**Run** — Execute from the repository root.

```bash
python3 -m pytest -q -s tests/extension/test_search.py::test_costs
```

```text
shared=0.10 A=0.13 B=0.04 B.pending=0.20 calls=1+1+2 total=SQL=0.27
shared=0.10 A=0.13 B=0.11 B.pending=0 calls=1+1+2 total=SQL=0.34
.
1 passed in 1.65s
exit=0
```

**Interpretation** — Four calls remain four. B alone rises to 0.11. The confirmed sum rises by 0.07 to 0.34. An independent query groups calls by the original attempt account and checks every amount against the report.
