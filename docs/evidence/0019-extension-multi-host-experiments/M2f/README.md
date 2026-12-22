# M2f · One outcome across funded attempts

## What Changed

A researcher used to see an expired scripted task stay on hold. The Extension now offers a funded recovery path. A pull through [Recovery.reclaim](../../../../sprout_ext/worker.py) checks the last committed expiry, original inputs and remaining funds. The reader sees the winning result through `read_results` and each attempt's cause, log, stop receipt and late output through `Recovery.attempts`. `Recovery.counts` separates an unsuccessful solution from a failed launch.

In the lost-reply example, the store refuses a replacement at second 600 and accepts one at 630. A late success stays with the first attempt. The winner supplies one record through the existing history exporter. A late charge still belongs to its original call.

![Worker cutoff and server expiry](context.svg)

## Invariants

1. Heartbeats run every 30 seconds. The last acknowledged send sets a 540 second isolation deadline for a 600 second grant. A shorter grant keeps the 60 second shutdown margin.
2. The task lock orders renewals, reports and replacements. At most three generations can use the same frozen task. Each new grant requires a new hold, token and execution directory.
3. One result can win. Late evidence cannot seal a result, release a parent or enter the accepted history.
4. No automatic retry follows a zero score, ambiguous evidence, configuration error, uncertain cleanup or budget stop. An unacknowledged fault closes writes but leaves replacement waiting for server expiry.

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

The first command submits the shell fixture, loses a renewal reply and uploads two scripted journals. The second starts independently with a 1.00 limit and two pending or settled calls. Times are seconds, and the amounts are simulated. The `<-- new:` annotations explain the observations. The dot is pytest progress.

### Lost renewal

```bash
python3 -m pytest -q -s tests/extension/test_fencing.py::test_lost_reply
echo "exit=$?"
```

```text
initial expiry=600 committed expiry=630 reclaim@600=no reclaim@630=yes
generations=1,2 token=fresh winner=2 archived=1 old exports=0 winning records=1  <-- new: only generation 2 exports
.
1 passed in 0.98s
exit=0
```

### Late charge

```bash
python3 -m pytest -q -s tests/extension/test_fencing.py::test_late_charge
echo "exit=$?"
```

```text
original pending=0.30 winner=0.15 late=0.10 duplicate=0 confirmed=0.25 available=0.75  <-- new: one settlement per call
.
1 passed in 0.94s
exit=0
```

![Synthetic ledger inputs and settlements](input.svg)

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

## Progress

- [x] Exercise C6 and C7 with isolated PostgreSQL, child processes and scripted substitutes on one machine.
- [x] Record 22 independent scenarios and inspect all three diagrams.
- [ ] M2g live recovery evidence remains separate.

[ADR-0019 C6 and C7](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md) · [ADR-0021 D3](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md) · [ADR-0023](https://github.com/RISE-X-Lab/SPROUT/blob/e9f3725277834cfe821daa281c03494eafd279c0/docs/decisions/0023-one-machine-validation.md) · [ADR-0006](../../../decisions/0006-worker-heartbeat-and-rerun-from-scratch.md)
