# Checks on one machine

The base was [245e90c3](https://github.com/RISE-X-Lab/SPROUT/commit/245e90c347f5aef436f1aa164a62c2e0f0b40956). [Prepare the environment](verification.md#reproduce) before running the commands from the repository root. Each red revision precedes the corresponding implementation.

| Revision | Observation |
| --- | --- |
| [db37af16](https://github.com/RISE-X-Lab/SPROUT/commit/db37af16cb4cc84d8a31ad30916930fab9dca7ae) | The first 19 scenarios reported 3 failures and 16 setup errors. The recovery and isolation entry points were absent. Exit 1. |
| [969c2b4a](https://github.com/RISE-X-Lab/SPROUT/commit/969c2b4a8c4de3489d7b4c10475f65e43baf92ad) | Added a post-rejection race and local meter control. In the first implementation before the fix, renewed admission incorrectly returned success for a stopped attempt. |
| [b8b86eae](https://github.com/RISE-X-Lab/SPROUT/commit/b8b86eae25f29fba068edbe03a146a8e4f04a240) | The first 21 scenarios passed. A stopped attempt now archives its output even when the gate reopens. |
| [f4a3463a](https://github.com/RISE-X-Lab/SPROUT/commit/f4a3463ac43602ae22647f39d99d96159cf3f95c) | The heartbeat driver test failed on the missing monitor method. Exit 1. |
| [108d4f72](https://github.com/RISE-X-Lab/SPROUT/commit/108d4f7298f244d635d0e8ac502dac4f197ea557) | A supervisor may have finished normally while a renewal was in flight. Check the receipt before interpreting the closed control socket. All 22 passed together and independently. |

```bash
python3 -m pytest -q -s tests/extension/test_fencing.py
echo "exit=$?"
```

```text
.
22 passed in 32.81s
exit=0
```

[All independent outputs](transcripts.txt) include the full command and exit status. The combined run and Quick Demo repeat cases and do not increase coverage counts. The private cluster fixture uses PostgreSQL 16.16. The scripted expiry case advances the server clock function. The short-grant case uses elapsed monotonic time. The tests replace container management with a bounded command and use an in-memory provider.

## Final revision checks

Run these from the same environment. The PR records final revision counts and links the corresponding CI run. Count skips separately. No live acceptance is claimed.

```bash
python3 -m pytest -q -rA tests/extension
./gate/run.sh
python3 -m pytest -q
python3 ops/contracts/ci_check.py --slot harbor
```

The lease table upgrade runs under the startup transaction lock. It retains attempt IDs and their foreign keys, replaces the old single-task key with a unique task and generation pair, and limits each task to one open writer and one sealed result. Recovery uses the same account as the preceding grant. A failed funding check rolls back the proposed generation and records a budget stop. Unresolved forwards keep their pending amounts.
