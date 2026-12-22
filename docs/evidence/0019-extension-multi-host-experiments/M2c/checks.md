# Ledger checks

## Local results

The [initial tests](https://github.com/RISE-X-Lab/SPROUT/commit/61a0b18de892f099b9738b0d596f99145d7ffd5d) failed to import the new module. The [first implementation](https://github.com/RISE-X-Lab/SPROUT/commit/6c9bcbf065a8528a98bf7d2fee928596e19f1e79) passed 24 cases. [Three additional cases](https://github.com/RISE-X-Lab/SPROUT/commit/67a418cfcaf67c81b74c78b58ab875e1d5c31799) exposed two gaps. The [final implementation](https://github.com/RISE-X-Lab/SPROUT/commit/aea7b34532307bc58580b75d1987fdd238645454) passed all 27.

| Command | Passed | Failed | Errors | Skipped | Exit |
| --- | ---: | ---: | ---: | ---: | ---: |
| `python3 -m pytest -qs tests/extension/test_accounting.py` | 27 | 0 | 0 | 0 | 0 |
| `python3 -m pytest -q -rA tests/extension` | 281 | 0 | 0 | 6 | 0 |
| `./gate/run.sh` | 7 | 0 | 0 | 0 | 0 |
| `python3 ops/contracts/ci_check.py --slot harbor` | 100 | 0 | 0 | 0 | 0 |

The Extension total includes all 27 ledger tests and 14 existing claim tests. Six disabled live worker cases were skipped. No live validation is claimed.

## Test sequence

Use the [reproduction environment](verification.md#reproduce) from the repository root. Each historical check requires its indicated revision. The first failure at `61a0b18` was a collection error. The excerpt omits local paths.

```text
python3 -m pytest -q tests/extension/test_accounting.py
E   ModuleNotFoundError: No module named 'sprout_ext.ledger'
!!!!!!!!!!!!!!!!!!!! Interrupted: 1 error during collection !!!!!!!!!!!!!!!!!!!!
1 error in 0.08s
exit=2
```

At `67a418c` an expired, unused hold lacked a reconciliation operation. A receipt with a different provider request ID settled immediately instead of entering quarantine.

```text
python3 -m pytest -q --tb=short tests/extension/test_accounting.py -k 'expired_hold or conflicting_identity or smaller'
FF.                                                                      [100%]
=================================== FAILURES ===================================
______________________________ test_expired_hold _______________________________
tests/extension/test_accounting.py:317: in test_expired_hold
    assert not s.book.reconcile_unused(lease.attempt)
               ^^^^^^^^^^^^^^^^^^^^^^^
E   AttributeError: 'Ledger' object has no attribute 'reconcile_unused'
__________________________ test_conflicting_identity ___________________________
tests/extension/test_accounting.py:333: in test_conflicting_identity
    assert s.book.settle(a, "1", wrong) == "conflict"
E   AssertionError: assert 'settled' == 'conflict'
E
E     - conflict
E     + settled
2 failed, 1 passed, 24 deselected in 2.46s
exit=1
```

At `aea7b34` the same command passed. See [expired holds](verification.md#25-expired-hold), [provider identity](verification.md#26-provider-identity), and [smaller requests](verification.md#27-smaller-request) for the separate cases.

```text
python3 -m pytest -q --tb=short tests/extension/test_accounting.py -k 'expired_hold or conflicting_identity or smaller'
...                                                                      [100%]
3 passed, 24 deselected in 2.44s
exit=0
```

## Regression excerpts

The [manual](verification.md#reproduce) preserves each isolated command and its output. The following excerpts report the combined run and repository checks.

```text
python3 -m pytest -qs tests/extension/test_accounting.py
27 passed in 21.51s
exit=0

python3 -m pytest -q -rA tests/extension
SKIPPED [6] tests/extension/hosts.py:69: single worker disabled (SPROUT_M1H_CONFIG unset)
281 passed, 6 skipped in 115.45s (0:01:55)
exit=0

./gate/run.sh
gate: pass  gate/checks/comment_length.py
gate: pass  gate/checks/doc_length.py
gate: pass  gate/checks/docs_layout.py
gate: pass  gate/checks/lint.py
gate: pass  gate/checks/no_host_paths.py
gate: pass  gate/checks/src_layout.py
Success: no issues found in 55 source files
gate: pass  gate/checks/type_hints.py
exit=0

python3 ops/contracts/ci_check.py --slot harbor
100 checks, 0 failures, 0 skipped
exit=0
```

For the full repository regression, run `python3 -m pytest -q` from the same root. The PR records the full local and CI results for the published revision, including skips outside Extension. Model access and live worker configuration are unnecessary for the ledger cases.
