# M3c checks

[Baseline 5687741](https://github.com/RISE-X-Lab/SPROUT/commit/5687741f147e378fbb32288f25bfcf21de363c73) contains M3a and M3b. Use the [verification manual](verification.md) for setup, single-case commands and outputs. The [transcripts](transcripts.txt) retain request handles and delivery IDs. The PR reports full-suite and CI counts separately.

## Red to green

| Revision | Observation | Exit |
| --- | --- | --- |
| [cc9caf9](https://github.com/RISE-X-Lab/SPROUT/commit/cc9caf9841159ecd0c8a62543ea4004da1991013) | Three setup errors on the absent StrategyApp import. The live scenario skipped without configuration. | 1 |
| [28dbebc](https://github.com/RISE-X-Lab/SPROUT/commit/28dbebc3027da451feadb5263289865bcb59b341) | All 24 deterministic sampling cases passed. The separate default run skipped one opt-in live case. Seven gates and 100 Harbor checks passed. | 0 |

A live development probe returned HTTP 400. The scripted gateway requested up to eight output units but the fixture reserved only seven. The corrected fixture reserves eight and reports the actual seven. The worker’s admission check did not change. The preliminary run tested only the winning B delivery. The two measured runs consume all four results and disconnect during a forward.

An initial local Extension process ended with signal status 143 before a pytest summary. Its log did not identify the cause. Exclude that invocation from pass counts.

## Request and delivery checks

- The [strategy endpoint](../../../../sprout_ext/client.py) shares the verified task insert and HTTP parsing with submissions. Its route allowlist has no coordinator fallback. The [service](../../../../sprout_ext/service.py) binds the credential to a single search and keeps the reader secret on the server.
- [Search binding](../../../../sprout_ext/search.py) exposes the existing transaction body to the batch writer. This lets one failed selection roll back every task, binding, decision and output slot. The public binding path retains its checks.
- [Sampling](../../../../sprout_ext/sampling.py) uses scoped export for external requests and filters a requested result before pagination. The internal coordinator retains its original default.
- The [single-worker fixture](../../../../tests/extension/hosts.py) correlates chat response IDs to metered calls. The [test](../../../../tests/extension/test_sampling.py) checks the live consumer database independently. Its unique identity is the experiment, search, consumer, request and result. The first B poll commits consumption without sending an ACK. After reconnection the consumer sees the identical payload. It discards the first ACK response before saving the receipt and repeats the ACK.

## Accounting

Each upstream response carries 11 input units, 7 output units and a direct simulated 0.01 charge. Every raw call must have a unique binding and settled receipt. The B sample includes one inherited call and two new calls. The inherited call remains charged to its original account. The losing generation contributes spend but no sample.

| Owner | Calls | Confirmed | Pending |
| --- | ---: | ---: | ---: |
| Root and continuation | 5 | 0.05 | 0 |
| A | 2 | 0.02 | 0 |
| B including retry | 4 | 0.04 | 0 |
| Combined | 11 | 0.11 | 0 |

The fixture compares the upstream count, search report and a separate query over its fresh cluster.

```sql
SELECT account, sum(actual), count(*)
FROM ledger_attempts JOIN ledger_calls USING (attempt)
GROUP BY account
```

## Local checks

From the repository root after preparation, keep the live configuration unset and install shellcheck. Cases requiring Podman or explicit live configuration are reported separately.

```bash
python3 -m pytest -q -s tests/extension/test_sampling.py
python3 -m pytest -q -rA tests/extension
python3 -m pytest -q
./gate/run.sh
python3 ops/contracts/ci_check.py --slot harbor
```
