# Regression history

The initial contract, follow-up regressions and their fixes are ordered commits. Each pair below used the same command from the SPROUT root with the [private test environment](verification.md#reproduce). Output excerpts omit local paths and stack frames. These results are historical and do not add to the 19 independent cases.

## Missing implementation

[3c44d85](https://github.com/RISE-X-Lab/SPROUT/commit/3c44d85f14786315bb94ef2bf73607703ed97683) imports the proposed API before it exists. The first failure is a collection error. During implementation the first execution exposed three more problems. The fixture needed explicit Store closure. Restart had to open the existing pin when the source name was gone. Step validation needed the full parent extent before applying an inherited selection limit.

```bash
python3 -m pytest -q -s tests/extension/test_history.py
```

```text
E   ModuleNotFoundError: No module named 'sprout_ext.history'
1 error in 0.06s
exit=2
```

[8f41990](https://github.com/RISE-X-Lab/SPROUT/commit/8f41990f876c70ad95b1c1e874a4ac56fbcf992b) passed the first eight cases.

```text
8 passed in 6.45s
exit=0
```

## Incremental reads and changed bytes

[1f560c2](https://github.com/RISE-X-Lab/SPROUT/commit/1f560c21b79db0ce4ddfbd78656e9c44ff2b6a90) showed that polling decoded the entire acknowledged prefix and closure could miss an earlier edit.

```bash
python3 -m pytest -q -s tests/extension/test_history.py -k 'changed_prefix or incremental_io'
```

```text
E       Failed: DID NOT RAISE Conflict
E           assert 1 not in [1, 1, 2, 2, 1, 2]
2 failed, 15 deselected in 1.76s
exit=1
```

[2b8581a](https://github.com/RISE-X-Lab/SPROUT/commit/2b8581ab02f0c4dc7f12bf1ad4918a2282cce412) seeks to the last complete offset on subsequent live polls. It still reads contiguous hash metadata on each poll. Closing recomputes hashes from the pinned file. A conflict keeps the original in PostgreSQL and leaves the pin for inspection.

```text
open_tail=withheld changed_prefix=quarantined pin=retained
.ack=1 appended=2 prefix_decodes=0 verified_end=3
.
2 passed, 15 deselected in 1.71s
exit=0
```

## Terminal status

[aae429c](https://github.com/RISE-X-Lab/SPROUT/commit/aae429c4c21c9792b6f55aabea303efa48775ad5) showed that a final event without status could pass the manifest check.

```bash
python3 -m pytest -q -s tests/extension/test_history.py -k 'offline or unverified_end or out_of_order'
```

```text
E       Failed: DID NOT RAISE Withheld
1 failed, 2 passed, 16 deselected in 2.75s
exit=1
```

[75524d6](https://github.com/RISE-X-Lab/SPROUT/commit/75524d6f327d08e1383ca9c1abd16fe03fa897a9) checks that the final event has a status before confirming the end.

```text
.finished_without_status=withheld
.received=3,1,2 contiguous=0,1,3 gaps=1-2,2,none delivered_records=2
.
3 passed, 16 deselected in 2.50s
exit=0
```

The PR records the exact final revision, complete suite, contract and CI totals. A disabled live case or missing dependency is a skip.
