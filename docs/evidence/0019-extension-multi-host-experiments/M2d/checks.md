# Meter verification record

## Local results

The [21 new scenarios](verification.md#reproduce) use private PostgreSQL and scripted replies. Each passed independently. The accounting suite passed all 58 cases, including 37 existing ledger cases. The full regression and CI counts appear in the PR at the tested head.

| Command | Passed | Failed | Errors | Skipped | Exit |
| --- | ---: | ---: | ---: | ---: | ---: |
| `python3 -m pytest -q -rA tests/extension/test_accounting.py` | 58 | 0 | 0 | 0 | 0 |
| `./gate/run.sh` | 7 | 0 | 0 | 0 | 0 |
| `python3 ops/contracts/ci_check.py --slot harbor` | 100 | 0 | 0 | 0 | 0 |

## First route

Use the [manual setup](verification.md#reproduce) at each linked commit. These are excerpts from separate runs. The first red result was a missing implementation during setup. No behavioral assertion ran at that revision.

[Tests first](https://github.com/RISE-X-Lab/SPROUT/commit/facdad464c9950f6344cc5b0d85d0ce901f428fd)

```text
python3 -m pytest -qs tests/extension/test_accounting.py -k test_meter --tb=short
E   ModuleNotFoundError: No module named 'sprout_ext.meter'
37 deselected, 17 errors in 12.85s
exit=1
```

[First implementation](https://github.com/RISE-X-Lab/SPROUT/commit/65eb6a6afe76a6ede8da991b4b23859eef7ef943)

```text
python3 -m pytest -qs tests/extension/test_accounting.py -k test_meter --tb=short
17 passed, 37 deselected in 13.62s
exit=0
```

## Two additional regressions

[Guard tests](https://github.com/RISE-X-Lab/SPROUT/commit/a7d30a14030140bf14451690a86b59acf4f1f15e) closed a credential while sizing a request and made the provider echo its credential in a successful reply. Both responses were 200. The concurrency and tariff controls passed.

```text
python3 -m pytest -qs tests/extension/test_accounting.py -k 'closed_during_bounds or meter_parallel or meter_dimensions or meter_provider_echo' --tb=short
E   assert (200 == 401)
E   assert (200 == 502)
2 failed, 2 passed, 54 deselected in 3.29s
exit=1
```

[Final implementation](https://github.com/RISE-X-Lab/SPROUT/commit/96fc54ae8e4b2f5082901c516c8b4b5321e46b4d) rechecks the active grant and withholds the echoed response while retaining its charge. See [closed route](verification.md#18-closed-route) and [provider echo](verification.md#21-provider-echo).

```text
python3 -m pytest -qs tests/extension/test_accounting.py -k test_meter --tb=short
21 passed, 37 deselected in 16.69s
exit=0

python3 -m pytest -q -rA tests/extension/test_accounting.py
58 passed in 45.34s
exit=0

python3 ops/contracts/ci_check.py --slot harbor
100 checks, 0 failures, 0 skipped
exit=0
```
