# ADR-0019 M2g · Recovery on one worker

## What Changed

A researcher could check individual recovery rules with scripted journals and clocks. This gate runs the recovery sequence on one machine with one worker. It uses rootless Podman, btrfs snapshots, private PostgreSQL and a scripted Chat Completions endpoint. A controller can read the baseline during a disconnect. When the worker returns, a verified checkpoint lets the child continue from step 1. If the checkpoint is lost, the researcher can cancel, select another verified checkpoint or authorize a new root with a stated budget.

Use the opt-in pytest cases in [recovery](../../../../tests/extension/test_recovery.py), [fencing](../../../../tests/extension/test_fencing.py) and [history](../../../../tests/extension/test_history.py). The [fixture](../../../../tests/extension/hosts.py) wires the existing service adapters to real trials. No production modules change. [ADR-0019](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md) defines C4–C8. [ADR-0023](https://github.com/RISE-X-Lab/SPROUT/blob/e9f3725277834cfe821daa281c03494eafd279c0/docs/decisions/0023-one-machine-validation.md) specifies a single worker for this gate.

![Waiting branch and control reader](context.svg)

## Invariants

1. Only a current session with the matching parent proof may release a waiting branch. Silence cannot confirm loss.
2. Both the child process group and its container must exit before the earliest expiry. The server must refuse replacement until the committed renewal expires.
3. Distinct forwards count once each. Pending charges still consume budget. Each task gets at most three attempts.
4. Late output stays in the original attempt. Only a complete, accepted history can reach the reader.

![Isolation timeline and the path from the store to the reader](flow.svg)

## Quick Demo

From the repository root, activate a Python 3.12 environment with the Harbor and development extras and Extension requirements. Use a fresh private M1h configuration for the `costs` case. It needs an empty rootless Podman graph, btrfs store, two OCI layouts and a private PostgreSQL 16 socket. The [setup instructions](verification.md#reproduce) cover all inputs. The test supplies six scripted responses against a simulated budget of 1.00. Set `PRIVATE` to the directory holding the disposable configuration. OCI means Open Container Initiative. M1h is the single-worker setup from the preceding milestone.

```bash
export SPROUT_M1H_CONFIG="$PRIVATE/live.json"
python3 -u -m pytest -q -s -rs --disable-warnings --tb=short tests/extension -k m2g_live_costs
```

Selected live output follows. The `<-- new:` annotations explain the observations. The three counts follow infrastructure failure, unsuccessful solution and exhausted budget, in that order. Monetary values are exact simulated decimals.

```text
states ['exhausted', 'finished', 'budget_exhausted'] late=settled replay=duplicate available 0.19  <-- new: too little for a 0.20 hold
C7 {'attempts': [3, 1, 1], 'forwards': 6, 'ledger_calls': 6, 'sum': Decimal('0.21'), 'confirmed': Decimal('0.21'), 'pending': Decimal('0.60')}  <-- new: 6 sends, 6 ledger entries
1 passed, 463 deselected in 4.38s
exit=0
```

![Fork boundary, retries and missing chunks](input.svg)

## Verification

- [C4 Restore after disconnect](verification.md#c4-restore-after-disconnect)
- [C5 Choose after loss](verification.md#c5-choose-after-loss)
- [C6 Drop heartbeat replies](verification.md#c6-drop-heartbeat-replies)
- [C7 Account for retries](verification.md#c7-account-for-retries)
- [C8 Export without worker files](verification.md#c8-export-without-worker-files)
- [Run details and local checks](checks.md) · [Sanitized observations for both rounds](transcripts.txt)

## Limits

The worker loses its private socket connection. The controller retains a separate path to the same running database. No host network settings change. The explicit snapshot probe reads the real UUID at the subvolume root because the default detail command requires a broader filesystem query here. No extra privileges were used.

The test adapter creates the funded child inside a verified pin. C5 records choices without launching them. C6 uses a supervised sleeper and a managed container for the isolation fault, then runs the replacement through the trial API. The transport connects only to a scripted local endpoint. Amounts are test inputs. Multi-worker failover, provider billing, training and downstream sample delivery remain outside this gate.

## Progress

- [x] Add disabled-by-default live cases and capture the failing test run.
- [x] Verify C4–C8 twice with fresh resources and no live skips.
- [x] Record local gates and publish sanitized evidence.
- [ ] Independent reproduction.
