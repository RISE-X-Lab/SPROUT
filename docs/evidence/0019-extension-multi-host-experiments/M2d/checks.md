# Meter verification record

## Local results

The [reviewed version](https://github.com/RISE-X-Lab/SPROUT/commit/0c38c9cfe359ae77980f03e4f511bdf9330e63c6) passed the first 21 scripted cases. The [review reproducer](https://github.com/RISE-X-Lab/SPROUT/pull/38#issuecomment-7946789324) exposed a lease that expired during commit. At the corrected revision the same script reports 403, zero sends and zero charges. All seven additional review probes passed, including an interrupted provider call followed by a database restart.

[All 34 cases](verification.md#reproduce) passed independently. The accounting suite initially stopped with shell exit 143 before a pytest summary. The cause is unknown. The table counts the complete rerun only.

| Command | Passed | Failed | Errors | Skipped | Exit |
| --- | ---: | ---: | ---: | ---: | ---: |
| `python3 -m pytest -q -rA tests/extension/test_accounting.py` | 71 | 0 | 0 | 0 | 0 |
| `./gate/run.sh` | 7 | 0 | 0 | 0 | 0 |
| `python3 ops/contracts/ci_check.py --slot harbor` | 100 | 0 | 0 | 0 | 0 |

## Review reproducer

In a separate workspace, use the [manual setup](verification.md#reproduce) and run a copy of the review script from the repository root. The trigger delays commit by one second on a lease with 0.5 seconds left. The script checks the database again at the scripted endpoint. The empty observation list on the fixed version means the endpoint never ran.

Reviewed build `0c38c9c`, traceback omitted

```text
bash ../fix/reproduce.sh
attempt=A call=8002d23bbc904b8eb08e86a32d0007b8 reserved=0.200
status 200 sends 1 expired, pending [(True, Decimal('0.200'))] confirmed 0.07
1 failed in 1.96s
exit=1
```

Corrected code `0304f34`

```text
bash ../fix/reproduce.sh
status 403 sends 0 expired, pending [] confirmed 0
.
1 passed in 1.94s
exit=0
```

## Lease and credential changes

The [test commit](https://github.com/RISE-X-Lab/SPROUT/commit/489d32b78fbb8e070ef104bde70476082c746c16) covers immediate and deferred triggers, changes after commit, delays in sizing and locking, route absence and a delayed verification return. The [implementation](https://github.com/RISE-X-Lab/SPROUT/commit/3a8f9677e62e8209a84f83900e5a4d1621c3df78) uses the service's existing ownership check and compares elapsed monotonic time with the remaining server lifetime. These excerpts show the immediate and deferred controls and the summary.

```text
python3 -m pytest -qs tests/extension/test_accounting.py -k 'meter_commit_expiry or meter_after_commit or meter_lease_wait or meter_unmounted or meter_deadline' --tb=short
status=403 sends=0 confirmed=0 pending=0.300
.attempt=A call=8449815626ea495fbac203db632cd98b reserved=0.200
status=200 sends=1 confirmed=0.07 pending=0
8 failed, 4 passed, 58 deselected in 13.69s
exit=1
```

```text
python3 -m pytest -qs tests/extension/test_accounting.py -k 'meter_commit_expiry or meter_after_commit or meter_lease_wait or meter_unmounted or meter_deadline' --tb=short
status=403 sends=0 confirmed=0 pending=0.300
.status=403 sends=0 confirmed=0 pending=0
call=24faeef42cf2484c92f18820f2afc05e unsent released=0.200 available=1
12 passed, 58 deselected in 13.57s
exit=0
```

## Two calls with different outcomes

The [additional regression](https://github.com/RISE-X-Lab/SPROUT/commit/18b8b2afb650e16fcaaf52a1ac85133cb54b7040) checks an explicit admission denial after an earlier timeout. The second ID initially lacked an unsent receipt. The [fix](https://github.com/RISE-X-Lab/SPROUT/commit/0304f34f32f2daea16d90ecdeb1725eaa0a9ee4e) retires that ID while keeping the first exposure pending. See [case 34](verification.md#34-keep-previous-timeout) for an independent run.

```text
python3 -m pytest -qs tests/extension/test_accounting.py::test_meter_preserve_pending --tb=short
E   AttributeError: 'NoneType' object has no attribute 'source'
1 failed in 0.99s
exit=1
```

```text
python3 -m pytest -qs tests/extension/test_accounting.py::test_meter_preserve_pending --tb=short
attempt=A call=aa48b29e6d1c44af9f4a9cdb2e1c1697 reserved=0.200
confirmed=0 pending=0.200 available=0.800 frozen=False
confirmed=0 pending=0.200 available=0.800 frozen=False
one timeout pending, next reservation released, unsent ID refuses settlement
.
1 passed in 0.90s
exit=0
```

## Historical comparison

The following records describe the original 21 scenarios before the lease correction. Their timings refer only to the linked revisions.
### First route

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

### Two additional regressions

[Guard tests](https://github.com/RISE-X-Lab/SPROUT/commit/a7d30a14030140bf14451690a86b59acf4f1f15e) closed a credential while sizing a request and made the provider echo its credential in a successful reply. Both responses were 200. The concurrency and tariff controls passed.

```text
python3 -m pytest -qs tests/extension/test_accounting.py -k 'closed_during_bounds or meter_parallel or meter_dimensions or meter_provider_echo' --tb=short
E   assert (200 == 401)
E   assert (200 == 502)
2 failed, 2 passed, 54 deselected in 3.29s
exit=1
```

[Original guard implementation](https://github.com/RISE-X-Lab/SPROUT/commit/96fc54ae8e4b2f5082901c516c8b4b5321e46b4d) rechecks the active grant and withholds the echoed response while retaining its charge. See [closed route](verification.md#18-closed-route) and [provider echo](verification.md#21-provider-echo).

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
