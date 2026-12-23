# C9 checks

The starting point is [eb9bc9b](https://github.com/RISE-X-Lab/SPROUT/commit/eb9bc9bf8066e8bfb4eb2d2ad40c74128cabe96d). All outcomes below refer to local deterministic tests. The [manual](verification.md) records setup and separate commands. The [transcript](transcripts.txt) retains the corresponding output.

| Revision | Observation | Exit |
| --- | --- | --- |
| [9a80d49](https://github.com/RISE-X-Lab/SPROUT/commit/9a80d4913c00e0c66108b3ecfe24c101ba59657f) | Initial test collection stopped at the missing search import. No scenario passed at this point. | 2 |
| [f873001](https://github.com/RISE-X-Lab/SPROUT/commit/f8730017ed56299db03988a07e574478fc6158c8) | Added the alternate starting fork regression. Against the first working implementation it failed to raise the expected error. | 1 |
| [37683df](https://github.com/RISE-X-Lab/SPROUT/commit/37683df7c53b3b5746823d33796a73df0db2c72b) | Nine tests passed. The separate type gate found a possibly absent parent run. | 0 for tests, 1 for gate |
| [082fb7d](https://github.com/RISE-X-Lab/SPROUT/commit/082fb7de1cfb504a899a47e44cbf87746831e1de) | The second task could not start independently after a valid common fork. The freeze test now includes an attempt already active at the split. | 1 |
| [7847190](https://github.com/RISE-X-Lab/SPROUT/commit/78471908d90c312f5716c0a4e2b8ab5190dd6c49) | Checked the parent run and applied the common start constraint at first binding. All ten tests passed with no skips. All seven repository gates passed. | 0 |

Run the following from the root after [preparation](verification.md#reproduce). For the full gates, install shellcheck and leave live fixtures disabled. The PR reports final revision suite and CI counts separately. Skips provide no live evidence.

```bash
python3 -m pytest -q -s tests/extension/test_search.py
python3 -m pytest -q -rA tests/extension
python3 -m pytest -q
./gate/run.sh
python3 ops/contracts/ci_check.py --slot harbor
```

## Cost cross-check

The scripted upstream saw one forward from the original search, one from A and two from B. The first B attempt timed out, returned its lease and received a late charge after generation two completed. The receipt replay did not add a call. The test compares both observations with the following independent query and sums confirmed rows again outside PostgreSQL. Each test starts with an empty cluster, so no experiment filter is needed here.

```sql
SELECT account, sum(actual), sum(pending), count(*)
FROM ledger_calls JOIN ledger_attempts USING (attempt)
GROUP BY account
```

| Observation | Original | A | B | B pending | Confirmed |
| --- | ---: | ---: | ---: | ---: | ---: |
| After retry | 0.10 | 0.13 | 0.04 | 0.20 | 0.27 |
| After receipt and replay | 0.10 | 0.13 | 0.11 | 0 | 0.34 |

These are simulated amounts. The separate admission scenario checks the unconverted attempt hold. Its 0.30 is absent from the call query until a forward is reserved.
