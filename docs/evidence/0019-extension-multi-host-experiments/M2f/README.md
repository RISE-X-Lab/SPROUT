# M2f · Stop queued forwards and fence funded retries

## What Changed

A researcher can stop an isolated attempt while a request is waiting for transport. Previously, a request that had already reserved 0.20 could still reach the scripted provider after shutdown and cost 0.07. The [meter adapter](../../../../sprout_ext/meter.py) now uses the same lock as the local watchdog when accepting a request from `Isolation.dispatch`.

If shutdown wins, the reader sees the original call ID marked `unsent`, zero charge and the reservation released, even when cleanup is uncertain. If HTTPX accepts first, stop can return before the reply. A receipt settles once. An interrupted forward keeps its exposure pending.

![Local stop and adapter acceptance in both orders](context.svg)

The same worker can recover an expired task through [Recovery.reclaim](../../../../sprout_ext/worker.py). A committed renewal with a lost reply delays the next grant from second 600 to 630. The new attempt uses the same frozen inputs and a fresh hold. Only its winning record exports. `Recovery.attempts` retains causes, logs, stop receipts and late output. `Recovery.counts` separates unsuccessful solutions from infrastructure faults. Live disconnects and external sample delivery remain outside this PR.

## Invariants

1. Heartbeats run every 30 seconds. The last acknowledged send sets a 540 second isolation deadline for a 600 second grant. A shorter grant keeps the 60 second shutdown margin.
2. The task lock orders renewals, reports and replacements. At most three generations can use the same frozen task. Each new grant requires a new hold, token and execution directory.
3. One result can win. Late evidence cannot seal a result, release a parent or enter the accepted history.
4. No automatic retry follows a zero score, ambiguous evidence, configuration error, uncertain cleanup or budget stop. An unacknowledged fault closes writes but leaves replacement waiting for server expiry.
5. A reservation alone cannot authorize transport. The local check and acceptance share a critical section. Both local and server locks end before the provider response is awaited.

![PostgreSQL through history export and the future training boundary](flow.svg)

## Quick Demo

Run from the repository root in a clean checkout of this PR on one machine. Use an unprivileged Linux environment with Python, venv, PostgreSQL server tools (`initdb` and `pg_ctl` on PATH) and Unix sockets. The full gate also needs ShellCheck. The local run used Python 3.13.13, PostgreSQL 16.16, psycopg 3.3.10, psycopg-pool 3.3.4, pytest 9.2.0, Harbor 0.22.0 and HTTPX 0.28.1.

```bash
work=$(mktemp -d)
python3 -m venv "$work/venv"
. "$work/venv/bin/activate"
python3 -m pip install -e '.[harbor,dev]' -r sprout_ext/requirements.txt
export HOME="$work/home" SPROUT_PODMAN_BIN="$work/no-runtime" SPROUT_PODMAN_STORE="$work/no-store"
mkdir -p "$HOME"
unset SPROUT_M1H_CONFIG
export PYTEST_ADDOPTS=-rs LITELLM_LOCAL_MODEL_COST_MAP=True
initdb --version
pg_ctl --version
```

The first command submits the shell fixture, loses a renewal reply and uploads two scripted journals. The next two start independently with text `abcd`, an eight-unit output ceiling and a 1.00 limit. They stop before and after acceptance. The script labels its attempt A. ID means call identifier. Times are seconds, and the amounts are simulated. The `<-- new:` annotations explain the observations. The dot is pytest progress.

### Lost renewal

```bash
python3 -m pytest -q -s tests/extension/test_fencing.py::test_lost_reply
echo "exit=$?"
```

```text
initial expiry=600 committed expiry=630 reclaim@600=no reclaim@630=yes
generations=1,2 token=fresh winner=2 archived=1 old exports=0 winning records=1  <-- new: only generation 2 exports
.
1 passed in 0.95s
exit=0
```

### Stop with uncertain cleanup

```bash
python3 -m pytest -q -s 'tests/extension/test_fencing.py::test_cutoff[stop-uncertain]'
echo "exit=$?"
```

```text
first=stop cleanup=uncertain reserved=0.20 stop_before_response=True
HTTP=403 forwards=0 confirmed=0 pending=0 receipt=unsent same_id=True  <-- new: stop wins and releases 0.20
.
1 passed in 1.27s
exit=0
```

### Acceptance before stop

```bash
python3 -m pytest -q -s 'tests/extension/test_fencing.py::test_cutoff[accept-confirmed]'
echo "exit=$?"
```

```text
attempt=A call=a740f2b50d1447e9b39c5ec903a35c25 reserved=0.200
first=accept cleanup=confirmed reserved=0.20 stop_before_response=True
HTTP=200 forwards=1 confirmed=0.07 pending=0 receipt=provider same_id=True  <-- new: acceptance wins and settles once
.
1 passed in 1.29s
exit=0
```

![Scripted call inputs and alternative settlements](input.svg)

## Integration and limits

- Initialize the worker tables and the M2c ledger. Supply `Recovery` with a trusted admission check, next-call ceiling and parent identity callback. Hold any required M2b proof while admitting work. A missing proof must fail admission. The test uses a step label and the submission API still accepts roots.
- Capture the monotonic send time before `claim` or `reclaim`. Construct `Isolation` with the grant, send time, private root, scripted command and operator cleanup command. Give `run.dispatch(api)` to the M2d meter. Call `run.monitor(api, bearer)` and then `run.complete(api, bearer, evidence)`. Explicit loss calls `run.stop()`. Cleanup must stop and verify just this attempt's containers and return zero only after confirmation.
- The supervisor records local monotonic times in `stop.json`. It gives the process group one second before forced termination and bounds the cleanup command at 30 seconds. A worker crash leaves a local receipt for inspection. PostgreSQL alone determines lease expiry.
- The scripted verifier recognizes a single binary reward. Unknown combinations block for inspection. These entry points are opt-in. The M1g loop remains scripted and unchanged. A real disconnect and container shutdown belong to M2g. External sample delivery and training are outside this test.

## Verification

[Checks and red/green commits](checks.md) · [Standalone output](transcripts.txt) · [Tests](../../../../tests/extension/test_fencing.py)

- [Reproduce](verification.md#reproduce)
- [01 Lost renewal](verification.md#01-lost-renewal)
- [02 Attempt limit](verification.md#02-attempt-limit)
- [03 Frozen inputs](verification.md#03-frozen-inputs)
- [04 Concurrent reports](verification.md#04-concurrent-reports)
- [05 Zero reward](verification.md#05-zero-reward)
- [06 Configuration](verification.md#06-configuration)
- [07 No verdict](verification.md#07-no-verdict)
- [08 Contradictory verdict](verification.md#08-contradictory-verdict)
- [09 Mislabelled configuration](verification.md#09-mislabelled-configuration)
- [10 Exception with reward](verification.md#10-exception-with-reward)
- [11 Reported denial](verification.md#11-reported-denial)
- [12 Insufficient funds](verification.md#12-insufficient-funds)
- [13 Late charge](verification.md#13-late-charge)
- [14 Unconfirmed handback](verification.md#14-unconfirmed-handback)
- [15 Lost ownership](verification.md#15-lost-ownership)
- [16 Missing acknowledgment](verification.md#16-missing-acknowledgment)
- [17 Worker death](verification.md#17-worker-death)
- [18 Uncertain cleanup](verification.md#18-uncertain-cleanup)
- [19 Clean return](verification.md#19-clean-return)
- [20 Renewal rejection](verification.md#20-renewal-rejection)
- [21 Local dispatch](verification.md#21-local-dispatch)
- [22 Automatic heartbeat](verification.md#22-automatic-heartbeat)
- [23 Stop before acceptance](verification.md#23-stop-before-acceptance)
- [24 Stop with uncertain cleanup](verification.md#24-stop-with-uncertain-cleanup)
- [25 Acceptance before stop](verification.md#25-acceptance-before-stop)
- [26 Acceptance before uncertain cleanup](verification.md#26-acceptance-before-uncertain-cleanup)
- [27 Interrupted after acceptance](verification.md#27-interrupted-after-acceptance)
- [28 Interrupted with uncertain cleanup](verification.md#28-interrupted-with-uncertain-cleanup)

## Progress

- [x] Reproduce and correct [F1](https://github.com/RISE-X-Lab/SPROUT/pull/39#issuecomment-7972136733) with both cleanup outcomes and both handoff orders.
- [x] Exercise C6 and C7 with isolated PostgreSQL, child processes and scripted substitutes on one machine.
- [x] Record 28 independent scenarios and inspect all three diagrams.
- [ ] M2g live recovery evidence remains separate.

[ADR-0019 C6 and C7](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md) · [ADR-0021 D3](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md) · [ADR-0023](https://github.com/RISE-X-Lab/SPROUT/blob/e9f3725277834cfe821daa281c03494eafd279c0/docs/decisions/0023-one-machine-validation.md) · [ADR-0006](../../../decisions/0006-worker-heartbeat-and-rerun-from-scratch.md)
