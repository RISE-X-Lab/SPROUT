# Ledger verification record

## Local results

The [reviewed build](https://github.com/RISE-X-Lab/SPROUT/commit/528f3aafb947675a4195d29dec542241f8f0cc1c) passed the original 27 tests. The [first review](https://github.com/RISE-X-Lab/SPROUT/pull/36#issuecomment-7943619870) exposed a stale decision clearing new evidence. The [test-only commit](https://github.com/RISE-X-Lab/SPROUT/commit/7a9040bc7449f737491841901d309c8cabb4a33b) reproduced the behavior. The [fix](https://github.com/RISE-X-Lab/SPROUT/commit/20d6000ad675f06ba9ac430b95046688af367465) passed all 37 cases.

| Command | Passed | Failed | Errors | Skipped | Exit |
| --- | ---: | ---: | ---: | ---: | ---: |
| `python3 -m pytest -qs tests/extension/test_accounting.py` | 37 | 0 | 0 | 0 | 0 |
| `python3 -m pytest -q tests/extension/test_claims.py` | 14 | 0 | 0 | 0 | 0 |
| `./gate/run.sh` | 7 | 0 | 0 | 0 | 0 |
| `python3 ops/contracts/ci_check.py --slot harbor` | 100 | 0 | 0 | 0 | 0 |

The unchanged review reproducer and seven interleaving and restart checks passed. Of eight additional review probes, seven passed unchanged. One selected the middle of three observations without a revision. That call now fails closed. Supplying the reviewed revision to that one call passed all eight with the same assertions. [Case 37](verification.md#37-earlier-high-charge) preserves the distinction.

## Red and green

Use the [reproduction environment](verification.md#reproduce) from the repository root at the indicated revision. Excerpts omit tracebacks. The two-connection test orders the reporter before the retry at the account lock. The restart test stops and restarts an isolated PostgreSQL cluster.

### Red at 7a9040b

The lost acknowledgement restored 0.18 to available funds and admitted 0.85. Both two-connection races cleared the pending amount. The restart case then failed to apply the fresh decision. The hold guard passed.

```text
python3 -m pytest -qs --tb=short tests/extension/test_accounting.py -k 'lost_reply or dispute or hold_guard'
confirmed=0.12 pending=0.180 available=0.700 frozen=False
old replay changed=True pending=0 available=0.88 denied 0.85=False
Famount connections=2 conflict False pending 0
Fidentity connections=2 conflict False pending 0
Fafter restart fresh applied False confirmed 0.12
Fconfirmed=0.12 pending=0.180 available=0.700 frozen=False
duplicate observation, live release and expired release preserve dispute
4 failed, 1 passed, 27 deselected in 4.40s
exit=1
```

Two additional API tests failed because entries exposed no revision yet.

```text
python3 -m pytest -qs --tb=short tests/extension/test_accounting.py -k 'versioned_acknowledgement or reviewed_evidence'
E   AttributeError: 'Entry' object has no attribute 'revision'
2 failed, 32 deselected in 1.73s
exit=1
```

### Green at 20d6000

Both forms of the two-connection retry protect 0.18. The versioned retry acknowledges the earlier decision. Neither form permits the 0.85 request. The selection also includes a three-receipt dispute with a confirmed overage.

```text
python3 -m pytest -qs --tb=short tests/extension/test_accounting.py -k 'lost_reply or dispute or hold_guard or versioned_acknowledgement or reviewed_evidence or earlier_charge'
confirmed=0.12 pending=0.180 available=0.700 frozen=False
old replay changed=False pending=0.180 available=0.700 denied 0.85=True
confirmed=0.12 pending=0.180 available=0.700 frozen=False
.amount connections=2 conflict True pending 0.180 retry result False
confirmed=0.12 pending=0.180 available=0.700 frozen=False
.identity connections=2 conflict True pending 0.180 retry result False
confirmed=0.12 pending=0.180 available=0.700 frozen=False
.amount connections=2 conflict True pending 0.180 retry result True
confirmed=0.12 pending=0.180 available=0.700 frozen=False
.identity connections=2 conflict True pending 0.180 retry result True
confirmed=0.12 pending=0.180 available=0.700 frozen=False
.after restart fresh applied True confirmed 0.29
.confirmed=0.12 pending=0.180 available=0.700 frozen=False
duplicate observation, live release and expired release preserve dispute
.restart revision=2 first=True replay=True pending=0.18 available=0.70
revision=3 confirmed=0.29 pending=0 old and current acknowledgements stable
.confirmed=0.10 pending=0.200 available=0.700 frozen=False
confirmed=0.12 pending=0 available=0.88 frozen=False
uncommitted revision 2 refused, revision 3 chose the earlier 0.12 receipt
.confirmed=0.10 pending=0.55 available=0.35 frozen=False
confirmed=0.65 pending=0 available=0 frozen=True
revision=3 selected earlier 0.65, excess frozen, duplicate receipts=3
.
10 passed, 27 deselected in 8.66s
exit=0
```

## Independent reproduction

Run the original shell block in the linked review at each revision. The test reports authorizations only. No network request is sent.

```text
True 0.12 0.180 0.700
False 0.12 0 0.88
old decision replay True new 0.85 reservation True
1 failed in 1.00s
exit=1
```
```text
True 0.12 0.180 0.700
True 0.12 0.180 0.700
old decision replay False new 0.85 reservation False
.
1 passed in 0.96s
exit=0
```

## Regression excerpts

The [manual](verification.md#reproduce) records each independent case. Full suite and CI totals, including live skips, appear in the PR for the published head.

```text
python3 -m pytest -qs tests/extension/test_accounting.py
37 passed in 30.94s
exit=0

python3 -m pytest -q tests/extension/test_claims.py
14 passed in 14.31s
exit=0

python3 ops/contracts/ci_check.py --slot harbor
100 checks, 0 failures, 0 skipped
exit=0
```
