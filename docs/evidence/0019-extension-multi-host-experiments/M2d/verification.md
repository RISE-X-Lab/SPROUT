# Reproduce

Run each command from the repository root on one machine as an unprivileged Linux user. Use a clean checkout at the PR head. The [tested code](https://github.com/RISE-X-Lab/SPROUT/commit/1e690b8389a5bca2689f52e6236a0f26d313800d) and tests are unchanged in the documentation commit.

Local versions were Python 3.12.3, pytest 9.2.0, Harbor 0.22.0, HTTPX 0.28.1, PostgreSQL 16.16, psycopg 3.3.10 and psycopg-pool 3.3.4. Start with Python venv support, PostgreSQL runtime libraries and package indexes available. This Ubuntu setup extracts server tools in a temporary directory. Use no model or database credentials. Leave database connection overrides unset.

```bash
work=$(mktemp -d)
python3.12 -m venv "$work/venv"
. "$work/venv/bin/activate"
python3 -m pip install -e '.[harbor,dev]' -r sprout_ext/requirements.txt
( cd "$work" && apt-get download postgresql-16 shellcheck && for pkg in *.deb; do dpkg-deb -x "$pkg" tools; done )
export PATH="$work/tools/usr/lib/postgresql/16/bin:$work/tools/usr/bin:$PATH"
export HOME="$work/home" SPROUT_PODMAN_STORE="$work/no-store" SPROUT_PODMAN_BIN="$work/no-runtime"
mkdir -p "$HOME"
export LITELLM_LOCAL_MODEL_COST_MAP=True PYTEST_ADDOPTS=-rs
initdb --version
pg_ctl --version
```

Cases 22 and 23 install immediate and deferred constraint triggers in separate disposable clusters. Cases 24 through 29 interpose a change after the real reservation returns. The calls use PostgreSQL server time and a monotonic clock on the Run Store. No worker clock determines whether to send.

Each test starts a fresh private PostgreSQL cluster on a Unix socket, packs `tests/fixtures/harbor/shell-task` and authenticates one worker. The test calls its own Run Store WSGI app with an HTTPS scheme. Case 01 also runs a local HTTP gateway. A bridge replaces the gateway's network connection to the app. HTTPX MockTransport implements the scripted provider. No external destination, TLS negotiation, live worker or model participates.

The script accepts text `abcd`, eight maximum output units and one choice by default. It counts one input per character. The frozen rates in synthetic USD are 0.01 per input, 0.02 per output, 0.005 per cached unit and 0.03 per reasoning unit. The last two counts are zero. The initial ten-input, ten-output hold is 0.30 on a 1.00 limit.

Cases 35–37 inject the review delay after the first transaction following reservation. That transaction now checks the open call. A fresh ownership transaction guards transport entry. Cases 38–40 pause entry and check PostgreSQL's `pg_blocking_pids` from another connection. A second event holds the reply until the writer completes. Timings vary. `observed_ms` includes starting the writer and detecting its wait. `release_to_writer_ms` covers resuming acceptance through observing both provider entry and writer completion. `ownership_window_ms` spans the whole final ownership context, including the injected pause. It bounds the time locks were held.

The attempt label `A` stands for the lease in that test. Call IDs are actual random values and change on rerun. At each send the script reads the committed ledger row by attempt and client request ID. It labels provider replies `req-1`, `req-2` in order. Tests sum individual rows and compare with the account and expected amounts. The harness appends the process exit code. Require one pass and exit 0 in each case.

## 01 Gateway

**Question** — Does another send at the same step need another reservation?

**Expected** — Answer once locally. Then reserve 0.20 twice with distinct IDs. Charge 0.07 from req-1 and 0.10 from req-2.

```text
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_gateway'
confirmed=0 pending=0.300 available=0.700 frozen=False
attempt=A call=ea3b9eccec994c878d6f283b7150af5c reserved=0.200
attempt=A call=c701b5f1c87545dba0b6e7e95cc8fa29 reserved=0.200
confirmed=0.170 pending=0 available=0.830 frozen=False
step=1 local=1 forwards=2 sources=provider,usage charges=0.07+0.10
.
1 passed in 1.65s
exit=0
```

**Decision** — Check the untouched hold after insertion, two call IDs on one step and 0.83 left.

## 02 Replay

**Question** — Does a report retry send again?

**Expected** — Keep the exact 0.12345678901234567890123456789 amount, ignore its duplicate, then resolve a conflicting 0.19 at revision 2.

```text
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_replay'
attempt=A call=ada873cf406c4615ac87c20125fcde77 reserved=0.200
confirmed=0.19 pending=0 available=0.81 frozen=False
one forward, exact decimal, duplicate ignored, dispute resolved at revision 2
.
1 passed in 1.04s
exit=0
```

**Decision** — Require a single call and 0.19 confirmed after the explicit choice.

## 03 Timeout

**Question** — What happens after a read timeout?

**Expected** — Return 502 after one send. Hold 0.20 until a late 0.17 report after expiry. Replay that report.

```text
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_ambiguous[timeout]'
attempt=A call=c2d7526c35904e6ebfa94a6c2d2a84e2 reserved=0.200
confirmed=0 pending=0.200 available=0.800 frozen=False
confirmed=0.17 pending=0 available=0.83 frozen=False
timeout status=502 forwards=1 late receipt after expiry counted once
.
1 passed in 1.26s
exit=0
```

**Decision** — Require one call, 0.20 pending first and 0.17 confirmed once. The test checks the request ID when headers arrived.

## 04 Malformed

**Question** — What happens after a truncated JSON body?

**Expected** — Return 502 after one send. Hold 0.20 until a late 0.17 report after expiry. Replay that report.

```text
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_ambiguous[malformed]'
attempt=A call=0157e6fd8f7843a19bf0ed6804ac0eb9 reserved=0.200
confirmed=0 pending=0.200 available=0.800 frozen=False
confirmed=0.17 pending=0 available=0.83 frozen=False
malformed status=502 forwards=1 late receipt after expiry counted once
.
1 passed in 1.25s
exit=0
```

**Decision** — Require one call, 0.20 pending first and 0.17 confirmed once. The test checks the request ID when headers arrived.

## 05 Redirect

**Question** — What happens after a 307 redirect?

**Expected** — Return 502 after one send. Hold 0.20 until a late 0.17 report after expiry. Replay that report.

```text
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_ambiguous[redirect]'
attempt=A call=0e7cb54cce21433782fcec2d608df9c5 reserved=0.200
confirmed=0 pending=0.200 available=0.800 frozen=False
confirmed=0.17 pending=0 available=0.83 frozen=False
redirect status=502 forwards=1 late receipt after expiry counted once
.
1 passed in 1.19s
exit=0
```

**Decision** — Require one call, 0.20 pending first and 0.17 confirmed once. The test checks the request ID when headers arrived.

## 06 Unavailable upstream

**Question** — What happens after an upstream 503?

**Expected** — Return 502 after one send. Hold 0.20 until a late 0.17 report after expiry. Replay that report.

```text
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_ambiguous[error]'
attempt=A call=e068390db844451dad268a20348b1656 reserved=0.200
confirmed=0 pending=0.200 available=0.800 frozen=False
confirmed=0.17 pending=0 available=0.83 frozen=False
error status=502 forwards=1 late receipt after expiry counted once
.
1 passed in 1.17s
exit=0
```

**Decision** — Require one call, 0.20 pending first and 0.17 confirmed once. The test checks the request ID when headers arrived.

## 07 Missing usage

**Question** — Can an empty usage object settle this call?

**Expected** — Preserve the successful reply and record unknown cost with the provider request ID.

```text
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_unknown[missing]'
attempt=A call=1fcdd87d91f4417f8737706fbacaccb7 reserved=0.200
confirmed=0 pending=0.200 available=0.800 frozen=False
unattributed report held, provider reference retained
.
1 passed in 1.18s
exit=0
```

**Decision** — Require 0 confirmed, 0.20 pending and 0.80 available. The test checks the unknown receipt.

## 08 Cumulative

**Question** — Can a cumulative 0.07 report settle this call?

**Expected** — Preserve the successful reply and record unknown cost with the provider request ID.

```text
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_unknown[cumulative]'
attempt=A call=55bd9abf56624663b1dc87d544f15873 reserved=0.200
confirmed=0 pending=0.200 available=0.800 frozen=False
unattributed report held, provider reference retained
.
1 passed in 1.11s
exit=0
```

**Decision** — Require 0 confirmed, 0.20 pending and 0.80 available. The test checks the unknown receipt.

## 09 Unpriced zero

**Question** — Can an unsupported zero estimate settle this call?

**Expected** — Preserve the successful reply and record unknown cost with the provider request ID.

```text
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_unknown[zero]'
attempt=A call=508b01c928bd418195aa9272e0d04e7d reserved=0.200
confirmed=0 pending=0.200 available=0.800 frozen=False
unattributed report held, provider reference retained
.
1 passed in 1.04s
exit=0
```

**Decision** — Require 0 confirmed, 0.20 pending and 0.80 available. The test checks the unknown receipt.

## 10 Partial units

**Question** — Can input and output without cache and reasoning settle this call?

**Expected** — Preserve the successful reply and record unknown cost with the provider request ID.

```text
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_unknown[partial]'
attempt=A call=26d42aaa02a2448ea603d1cc7478312c reserved=0.200
confirmed=0 pending=0.200 available=0.800 frozen=False
unattributed report held, provider reference retained
.
1 passed in 1.20s
exit=0
```

**Decision** — Require 0 confirmed, 0.20 pending and 0.80 available. The test checks the unknown receipt.

## 11 Invalid amount

**Question** — Can a nonfinite amount settle this call?

**Expected** — Preserve the successful reply and record unknown cost with the provider request ID.

```text
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_unknown[invalid]'
attempt=A call=15d186f18f1343908e9faa5b4a93ea2a reserved=0.200
confirmed=0 pending=0.200 available=0.800 frozen=False
unattributed report held, provider reference retained
.
1 passed in 1.25s
exit=0
```

**Decision** — Require 0 confirmed, 0.20 pending and 0.80 available. The test checks the unknown receipt.

## 12 Inherited totals

**Question** — Can trial, raw and tap values together settle this call?

**Expected** — Preserve the successful reply and record unknown cost with the provider request ID.

```text
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_unknown[events]'
attempt=A call=0737c471ade74107a2c7aa78c7d3128c reserved=0.200
confirmed=0 pending=0.200 available=0.800 frozen=False
unattributed report held, provider reference retained
.
1 passed in 1.25s
exit=0
```

**Decision** — Require 0 confirmed, 0.20 pending and 0.80 available. The test checks the unknown receipt.

## 13 Exhaustion

**Question** — Can the first forward consume exactly the limit?

**Expected** — Convert 0.30 into 1.00 for four inputs and 48 maximum outputs. Refuse a second call with a nonretryable 400.

```text
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_budget'
attempt=A call=e1a3bf1377fd482ea3ae9c6c88680112 reserved=1.000
confirmed=0 pending=1.000 available=0 frozen=False
hold=0.30 converted=1.00 increment=0.70 second denied without retry
.
1 passed in 1.28s
exit=0
```

**Decision** — Require one send, 1.00 pending and zero available.

## 14 Request bounds

**Question** — Does unsupported input reach the provider?

**Expected** — Reject an unknown model, a null or boolean limit, two choices and streaming with 400.

```text
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_bounds'
confirmed=0 pending=0.300 available=0.700 frozen=False
model, missing or boolean output, multiple choices and streaming rejected
.
1 passed in 1.22s
exit=0
```

**Decision** — Require all five refusals, no forward and an unchanged 0.30 hold.

## 15 Resume

**Question** — Which credential works after resume?

**Expected** — Reject the worker token. Rotate the attempt token, then accept only the fresh token until context exit.

```text
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_resume'
attempt=A call=2cb25cfc6a9240aaa3df214d0e134928 reserved=0.200
confirmed=0.08 pending=0 available=0.92 frozen=False
worker, prior and closed credentials refused, fresh credential accepted
.
1 passed in 1.14s
exit=0
```

**Decision** — Check four 401 responses in the test and a single 0.08 charge in the output.

## 16 Expired lease

**Question** — Does the route check the lease again?

**Expected** — Backdate the private lease after issuing the credential. Reject with 403 before sending.

```text
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_expired'
confirmed=0 pending=0.300 available=0.700 frozen=False
expired lease blocked before send
.
1 passed in 1.17s
exit=0
```

**Decision** — Require no call and the original 0.30 hold.

## 17 Store outage

**Question** — What if the database pool closes before dispatch?

**Expected** — Return 503 and send nothing.

```text
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_unavailable'
store unavailable, no dispatch
.
1 passed in 1.23s
exit=0
```

**Decision** — Require zero calls. The fixture closes only its private pool.

## 18 Closed route

**Question** — Can a request outlive its credential while computing bounds?

**Expected** — Close the context inside the sizing callback. Reject with 401 before reserving.

```text
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_closed_during_bounds'
confirmed=0 pending=0.300 available=0.700 frozen=False
route closed during sizing, no reservation or send
.
1 passed in 1.30s
exit=0
```

**Decision** — Check the original 0.30 hold and zero sends.

## 19 Parallel requests

**Question** — Can two forwards each reserve 0.60 on a 1.00 limit?

**Expected** — Release two threads at a barrier. Admit one and reject the other with 400.

```text
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_parallel'
attempt=A call=7acc2d290aea42b6ac29ad99af730b35 reserved=0.600
confirmed=0 pending=0.600 available=0.400 frozen=False
two concurrent requests for 0.60 each, one send, one rejection
.
1 passed in 0.98s
exit=0
```

**Decision** — Require one actual request, 0.60 pending and 0.40 left.

## 20 Missing dimensions

**Question** — Can an incomplete ceiling authorize work?

**Expected** — Reject a missing ceiling, an output bound below eight, missing tariff dimensions and zero input.

```text
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_dimensions'
confirmed=0 pending=0.300 available=0.700 frozen=False
absent, understated, partial and empty input ceilings refused
.
1 passed in 1.05s
exit=0
```

**Decision** — Require four 400 responses, no provider call and 0.30 held.

## 21 Provider echo

**Question** — Can a successful reply echo the provider key to the caller?

**Expected** — Withhold the diagnostic body and return 502. Record its separately reported 0.07 charge.

```text
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_provider_echo'
attempt=A call=32f554535f754b9b8bf4a9e99b1322ba reserved=0.200
confirmed=0.07 pending=0 available=0.93 frozen=False
unsafe response withheld, charge recorded once
.
1 passed in 1.24s
exit=0
```

**Decision** — Check the response excludes the key and one call settles for 0.07.

## 22 Before commit

**Question** — What if a one-second insert delay consumes a half-second lease?

**Expected** — An immediate PostgreSQL trigger delays the insert before the final in-transaction check. Roll back and return 403.

```text
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_commit_expiry[immediate]'
status=403 sends=0 confirmed=0 pending=0.300
.
1 passed in 2.28s
exit=0
```

**Decision** — Check zero sends and charges. The old 0.30 hold survives because no reservation committed.

## 23 F1 deferred commit

**Question** — Can a reservation outlive the authority to send?

**Expected** — The deferred trigger waits one second at commit with 0.5 seconds left on the lease. Refuse the send and release the committed 0.20.

```text
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_commit_expiry[deferred]'
status=403 sends=0 confirmed=0 pending=0
call=61faf2e640444c15bf03fae433340328 unsent released=0.200 available=1
.
1 passed in 2.04s
exit=0
```

**Decision** — Require 403, no sends, zero confirmed and pending, an unsent ID and 1.00 available.

## 24 Expired after commit

**Question** — Does backdating the lease after commit stop a new forward?

**Expected** — First observe 0.20 pending on a second transaction. Change authority before dispatch. Reject with 403.

```text
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_after_commit[expire]'
status=403 sends=0 confirmed=0 pending=0
call=833335882f564887b032804159392614 unsent released=0.200 available=1
.
1 passed in 1.21s
exit=0
```

**Decision** — Check zero sends and confirmed charges. The unforwarded ID remains recorded and 1.00 is available.

## 25 Sealed result

**Question** — Does finishing the lease after commit stop a new forward?

**Expected** — First observe 0.20 pending on a second transaction. Change authority before dispatch. Reject with 403.

```text
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_after_commit[finish]'
status=403 sends=0 confirmed=0 pending=0
call=feae1ad8f5254eb2b0de1e7150fa95ea unsent released=0.200 available=1
.
1 passed in 1.21s
exit=0
```

**Decision** — Check zero sends and confirmed charges. The unforwarded ID remains recorded and 1.00 is available.

## 26 Lost generation

**Question** — Does changing the lease generation after commit stop a new forward?

**Expected** — First observe 0.20 pending on a second transaction. Change authority before dispatch. Reject with 403.

```text
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_after_commit[lost]'
status=403 sends=0 confirmed=0 pending=0
call=778915588e1e4adc92a65b2cf0e21b1c unsent released=0.200 available=1
.
1 passed in 1.36s
exit=0
```

**Decision** — Check zero sends and confirmed charges. The unforwarded ID remains recorded and 1.00 is available.

## 27 Context exit

**Question** — Does closing the gateway context after commit stop a new forward?

**Expected** — First observe 0.20 pending on a second transaction. Change authority before dispatch. Reject with 401.

```text
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_after_commit[close]'
status=401 sends=0 confirmed=0 pending=0
call=a9ebc19e487a49bf8c7fafe25e852f0a unsent released=0.200 available=1
.
1 passed in 1.00s
exit=0
```

**Decision** — Check zero sends and confirmed charges. The unforwarded ID remains recorded and 1.00 is available.

## 28 Rotated route

**Question** — Does issuing a new route after commit stop a new forward?

**Expected** — First observe 0.20 pending on a second transaction. Change authority before dispatch. Reject with 401.

```text
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_after_commit[rotate]'
status=401 sends=0 confirmed=0 pending=0
call=4dafb2d41ea94fe5a6e0de7a2fe9bf2e unsent released=0.200 available=1
.
1 passed in 1.06s
exit=0
```

**Decision** — Check zero sends and confirmed charges. The unforwarded ID remains recorded and 1.00 is available.

## 29 Revoked session

**Question** — Does revoking the worker session after commit stop a new forward?

**Expected** — First observe 0.20 pending on a second transaction. Change authority before dispatch. Reject with 401.

```text
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_after_commit[revoke]'
status=401 sends=0 confirmed=0 pending=0
call=5e8973384b2842a8bd49b2f1b16e11e5 unsent released=0.200 available=1
.
1 passed in 1.04s
exit=0
```

**Decision** — Check zero sends and confirmed charges. The unforwarded ID remains recorded and 1.00 is available.

## 30 Sizing delay

**Question** — What if sizing the payload consumes the remaining 0.4 seconds?

**Expected** — Wait 0.6 seconds in the fixture. Reject with 403 before a call commits.

```text
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_lease_wait[sizing]'
status=403 sends=0 confirmed=0 pending=0.300
.
1 passed in 1.79s
exit=0
```

**Decision** — Check no send, no call row and the original 0.30 hold.

## 31 Account lock

**Question** — What if waiting for the budget lock consumes the remaining 0.4 seconds?

**Expected** — Wait 0.6 seconds in the fixture. Reject with 403 before a call commits.

```text
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_lease_wait[lock]'
status=403 sends=0 confirmed=0 pending=0.300
.
1 passed in 1.89s
exit=0
```

**Decision** — Check no send, no call row and the original 0.30 hold.

## 32 No meter

**Question** — Does a bare Run Store expose Chat Completions?

**Expected** — Send an HTTPS-scheme POST to the service without installing a meter. Return 404.

```text
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_unmounted'
unmounted status=404 no calls
.
1 passed in 1.07s
exit=0
```

**Decision** — Check that there are no calls and the route remains absent.

## 33 Delayed check return

**Question** — What if the first post-reservation read returns late?

**Expected** — Give the lease another 0.5 seconds after reservation. Delay the return from the next transaction by one second. Check the lease again after this delay.

```text
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_deadline'
status=403 sends=0 confirmed=0 pending=0
call=1c93b090c61b42f8b56c25e3784d8c0b unsent released=0.200 available=1
.
1 passed in 2.14s
exit=0
```

**Decision** — Require 403, an unsent ID and no cost after the lease has expired.

## 34 Keep previous timeout

**Question** — Can a later veto erase an unresolved earlier call?

**Expected** — Time out the first send. Withdraw admission after the second reservation commits. Keep the first 0.20 pending and refuse settlement on the second ID.

```text
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_preserve_pending'
attempt=A call=671ee46283b44b61b539421f561473e5 reserved=0.200
confirmed=0 pending=0.200 available=0.800 frozen=False
confirmed=0 pending=0.200 available=0.800 frozen=False
one timeout pending, next reservation released, unsent ID refuses settlement
.
1 passed in 1.01s
exit=0
```

**Decision** — Check exactly one send, 0.20 still pending and 0.80 available. The test verifies that only the second reservation was retired.

## 35 Renew during return

**Question** — Can a renewal commit while the first post-reservation read is returning?

**Expected** — Pause the return, renew on another connection and resume. Accept one forward under the current lease.

```text
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_return[renew]'
renew committed before handoff, sends=0 pending=0.20
attempt=A call=540748328d4c4fe0a16c7a132af60cee reserved=0.200
confirmed=0.07 pending=0 available=0.93 frozen=False
.
1 passed in 1.09s
exit=0
```

**Decision** — Look for no sends at renewal, then one ID, 0.07 confirmed and 0.93 available.

## 36 Finish during return

**Question** — Can a sealed trial start a new send?

**Expected** — Commit finish while the first post-reservation transaction is returning. Recheck ownership before handoff.

```text
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_return[finish]'
finish committed before handoff, sends=0 pending=0.20
status=403 sends=0 confirmed=0 pending=0
call=4b98c77d588f43a2a82ba51016373c16 unsent released=0.200 available=1
.
1 passed in 0.97s
exit=0
```

**Decision** — Require 403, zero sends, an unsent ID, zero charge and 1.00 available.

## 37 Replace during return

**Question** — Does a generation change invalidate the earlier request?

**Expected** — Increment the generation while the return is paused. Reject the stale lease under lock.

```text
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_return[generation]'
generation committed before handoff, sends=0 pending=0.20
status=403 sends=0 confirmed=0 pending=0
call=8224210e9b7f4c3b8adcc2cb397c4ce7 unsent released=0.200 available=1
.
1 passed in 1.03s
exit=0
```

**Decision** — Check 403, zero sends, no outstanding cost and 0.20 released under the same ID.

## 38 Finish at handoff

**Question** — Does finish wait only until acceptance?

**Expected** — Pause immediately before transport acceptance. Observe a blocked database writer, allow acceptance and keep the scripted reply waiting.

```text
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_handoff_lock[finish]'
finish blocked=True observed_ms=4.9 release_to_writer_ms=2.7 response_still_held_ms=250
attempt=A call=2713a05c623f41dca957208772584d3d reserved=0.200
ownership_window_ms=6.4 includes forced handoff pause
confirmed=0.07 pending=0 available=0.93 frozen=False
.
1 passed in 1.26s
exit=0
```

**Decision** — Require a blocked writer that completes while the response is still withheld for another 250 ms. Check one charge of 0.07.

## 39 Renew at handoff

**Question** — Does renew wait only until acceptance?

**Expected** — Pause immediately before transport acceptance. Observe a blocked database writer, allow acceptance and keep the scripted reply waiting.

```text
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_handoff_lock[renew]'
renew blocked=True observed_ms=5.4 release_to_writer_ms=3.9 response_still_held_ms=250
attempt=A call=150d0e4def5e455b92f1d5710a46f988 reserved=0.200
ownership_window_ms=7.3 includes forced handoff pause
confirmed=0.07 pending=0 available=0.93 frozen=False
.
1 passed in 1.32s
exit=0
```

**Decision** — Require a blocked writer that completes while the response is still withheld for another 250 ms. Check one charge of 0.07.

## 40 Generation at handoff

**Question** — Does a direct generation update wait only until acceptance?

**Expected** — Pause immediately before transport acceptance. Observe a blocked database writer, allow acceptance and keep the scripted reply waiting.

```text
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_handoff_lock[generation]'
generation blocked=True observed_ms=5.6 release_to_writer_ms=2.2 response_still_held_ms=250
attempt=A call=1374867e8b55462abda030cba5f5640d reserved=0.200
ownership_window_ms=7.3 includes forced handoff pause
confirmed=0.07 pending=0 available=0.93 frozen=False
.
1 passed in 1.37s
exit=0
```

**Decision** — Require a blocked writer that completes while the response is still withheld for another 250 ms. Check one charge of 0.07.

## 41 Uncertain handoff

**Question** — What if the transport stops before a receipt arrives?

**Expected** — Interrupt after the transport accepts the call. Return 503 without claiming the call was unsent.

```text
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_uncertain_handoff'
confirmed=0 pending=0.200 available=0.800 frozen=False
one handoff, no receipt, reservation remains open
.
1 passed in 1.07s
exit=0
```

**Decision** — Check one call, no receipt, 0.20 pending and 0.80 available.

## 42 Extended deadline

**Question** — Can the new lease outlive the old deadline?

**Expected** — Allow 0.4 seconds on the original lease. Renew and return 0.6 seconds later. Use the current lease lifetime.

```text
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_renewed_deadline'
attempt=A call=549ccb95263b483192ce50000279bb69 reserved=0.200
confirmed=0.07 pending=0 available=0.93 frozen=False
renewed before the old deadline, sent once after it
.
1 passed in 1.73s
exit=0
```

**Decision** — Check one send after the original deadline and a single 0.07 charge.
