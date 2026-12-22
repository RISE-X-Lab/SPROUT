# Meter verification record

## Local results

The [reviewed build](https://github.com/RISE-X-Lab/SPROUT/commit/1ec920d6d3a4dd65834c8358da12c828215a8c6c) allowed two stale sends. The [review script](https://github.com/RISE-X-Lab/SPROUT/pull/38#issuecomment-7947793721) now records zero sends after finish or replacement and one after renewal. All [42 independent scenarios](verification.md#reproduce) passed. Thirty additional review checks passed, including three independent observations per transition and the earlier commit delay controls.

| Command | Passed | Failed | Errors | Skipped | Exit |
| --- | ---: | ---: | ---: | ---: | ---: |
| `python3 -m pytest -q -rA tests/extension/test_accounting.py` | 79 | 0 | 0 | 0 | 0 |
| `./gate/run.sh` | 7 | 0 | 0 | 0 | 0 |
| `python3 ops/contracts/ci_check.py --slot harbor` | 100 | 0 | 0 | 0 | 0 |

## Red and green

Use the [manual setup](verification.md#reproduce) at the linked revisions. The original review interposes a delay after the first transaction following reservation. On the old version that transaction was the final ownership check. The corrected version checks the committed call there. It validates ownership under locks after the delayed return and holds them until transport acceptance.

The [first test commit](https://github.com/RISE-X-Lab/SPROUT/commit/f35b11e12836c39df3f608e3e407cd739efb0c69) kept the old implementation. The excerpt omits tracebacks.

```text
python3 -m pytest -qs tests/extension/test_accounting.py -k test_meter_return --tb=short
renew committed before handoff, sends=0 pending=0.20
attempt=A call=f49f4e8c574140f99e63edc3dd479702 reserved=0.200
confirmed=0.07 pending=0 available=0.93 frozen=False
.finish committed before handoff, sends=0 pending=0.20
attempt=A call=84f2c4ce64154969b610256ca7f9f455 reserved=0.200
status=200 sends=1 confirmed=0.07 pending=0
Fgeneration committed before handoff, sends=0 pending=0.20
attempt=A call=8c53695c6bda490ba5ad2020aa73437f reserved=0.200
status=200 sends=1 confirmed=0.07 pending=0
2 failed, 1 passed, 71 deselected in 2.52s
exit=1
```

The [additional tests](https://github.com/RISE-X-Lab/SPROUT/commit/32b18dbd811dbd5d45984196c6e8492e5cb027ca) exercise writer contention, an interrupted send and a renewed deadline. During development a preliminary deadline survived a valid renewal and caused a 403. The [correction](https://github.com/RISE-X-Lab/SPROUT/commit/1e690b8389a5bca2689f52e6236a0f26d313800d) uses the current server grant. Cases [35](verification.md#35-renew-during-return), [36](verification.md#36-finish-during-return) and [37](verification.md#37-replace-during-return) show the separate runs.

```text
python3 -m pytest -qs --tb=short tests/extension/test_accounting.py -k 'meter_return or handoff_lock or renewed_deadline or uncertain_handoff or meter_deadline'
9 passed, 70 deselected in 10.08s
exit=0
```

## Independent reproduction

Run the shell block from the linked review in a disposable copy at the repository root. The following excerpts omit tracebacks, pytest dots on separate lines and generated IDs. The scripts run without any provider network.

Reviewed build `1ec920d`

```text
bash ../r2/repro_r2.sh
renew 200 sent 1 confirmed 0.07 pending 0
finish 200 sent 1 confirmed 0.07 pending 0
generation 200 sent 1 confirmed 0.07 pending 0
2 failed, 1 passed in 2.46s
exit=1
```

Corrected code `1e690b8`

```text
bash ../r2/repro_r2.sh
renew 200 sent 1 confirmed 0.07 pending 0
.finish 403 sent 0 confirmed 0 pending 0
.generation 403 sent 0 confirmed 0 pending 0
3 passed in 2.75s
exit=0
```

## Lock scope

The [finish](verification.md#38-finish-at-handoff), [renewal](verification.md#39-renew-at-handoff) and [replacement](verification.md#40-generation-at-handoff) tests force contention. The verification interval starts before the final ownership transaction and ends after it returns. It includes the intentional pause while another connection observes the waiting writer. These are upper bounds on lock duration in those runs.

The intervals were 6.4, 7.3 and 7.3 ms respectively. The writers completed within 2.7, 3.9 and 2.2 ms of resuming the handoff. The script withheld the reply for at least another 250 ms. An [interrupted transport](verification.md#41-uncertain-handoff) left 0.20 pending.

## Earlier controls on the corrected code

The [first review](https://github.com/RISE-X-Lab/SPROUT/pull/38#issuecomment-7946789324) used a deferred constraint trigger. The same script still blocks the forward on the corrected code.

```text
bash ../r2/reproduce.sh
status 403 sends 0 expired, pending [] confirmed 0
.
1 passed in 2.01s
exit=0
```

The additional review scripts used fresh private clusters. The excerpts show expiry with and without an existing timeout and the read-only release control.

```text
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src python3 -m pytest -q -s -p no:cacheprovider --tb=short ../r2/test_{timing_new,extra,observe,previous}.py
four crossed expiry [403, 403, 403, 403] previous timeout False additional sends 0
four crossed expiry [403, 403, 403, 403] previous timeout True additional sends 0
read-only release 503, private retry twice, earlier timeout unchanged
30 passed in 39.24s
exit=0
```

```text
python3 -m pytest -q -rA tests/extension/test_accounting.py
79 passed in 86.09s (0:01:26)
exit=0

python3 ops/contracts/ci_check.py --slot harbor
100 checks, 0 failures, 0 skipped
exit=0
```
