# Regression history

Run these selections from the root using the [private environment](verification.md#reproduce). The excerpts omit paths and stack traces. Counts overlap. The PR records complete checks on the final revision.

## Choices and loss reports

[236cb9c](https://github.com/RISE-X-Lab/SPROUT/commit/236cb9c67bc485f443671355df44d0823feddd2b) added the first 14 cases on the merged baseline. The adapter lacked the deletion witness and report. The enrollment denial had no message.

```bash
python3 -m pytest -q -s tests/extension/test_missing_parent.py
```

```text
E       AttributeError: 'Parents' object has no attribute 'describe'
E       AttributeError: 'Parents' object has no attribute 'witness_deletion'
14 failed in 11.54s
exit=1
```

[72b1f96](https://github.com/RISE-X-Lab/SPROUT/commit/72b1f96d0dbf65a5cf320c364cf49093b5a01f2e) added a session change during inspection and checked the underlying queue. The first local draft returned terminal status but left the pending flag set on all three paths.

```bash
python3 -m pytest -q -s tests/extension/test_missing_parent.py -k 'test_resolve or session_race'
```

```text
E           assert (True,) == (False,)
3 failed, 1 passed, 11 deselected in 3.57s
exit=1
```

[facf06c](https://github.com/RISE-X-Lab/SPROUT/commit/facf06cd705b43b472efaf3bc15ced4a15663965) clears the flag in the receipt transaction and checks both sessions around local inspection. The complete file then passed.

```text
15 passed in 12.57s
exit=0
```

## Durable mismatch details

[3f97115](https://github.com/RISE-X-Lab/SPROUT/commit/3f97115d2f87f37a67d6df65e900d33e366884e2) tested the reader separately from the worker exception. The positive control counted an eligible scripted dispatch, but the reader lacked both mismatch fields.

```bash
python3 -m pytest -q -s tests/extension/test_missing_parent.py -k 'identity or control'
```

```text
E       AssertionError: assert () == ('store id', 'filesystem')
1 failed, 1 passed, 14 deselected in 1.99s
exit=1
```

[548f633](https://github.com/RISE-X-Lab/SPROUT/commit/548f6332434466170ce79a691661f539cdeca982) stores failed checks for the matching version. All individual [transcripts](transcripts.txt) use this implementation.

```bash
python3 -m pytest -q -s tests/extension/test_missing_parent.py
```

```text
16 passed in 14.41s
exit=0
```
