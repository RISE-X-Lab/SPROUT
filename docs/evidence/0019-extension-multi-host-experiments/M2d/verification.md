# Reproduce

Run each command from the repository root on one machine as an unprivileged Linux user. Use a clean checkout at the PR head. The [tested code](https://github.com/RISE-X-Lab/SPROUT/commit/0304f34f32f2daea16d90ecdeb1725eaa0a9ee4e) and tests are unchanged in the documentation commit.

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

The attempt label `A` stands for the lease in that test. Call IDs are actual random values and change on rerun. At each send the script reads the committed ledger row by attempt and client request ID. It labels provider replies `req-1`, `req-2` in order. Tests sum individual rows and compare with the account and expected amounts. The harness appends the process exit code. Require one pass and exit 0 in each case.

## 01 Gateway

**Question** — Does another send at the same step need another reservation?

**Expected** — Answer once locally. Then reserve 0.20 twice with distinct IDs. Charge 0.07 from req-1 and 0.10 from req-2.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_gateway'
```
```text
confirmed=0 pending=0.300 available=0.700 frozen=False
attempt=A call=810c4ee85b624cbeaab28ed898259db6 reserved=0.200
attempt=A call=4c4e732e38aa4725a18ef8f4cb4203da reserved=0.200
confirmed=0.170 pending=0 available=0.830 frozen=False
step=1 local=1 forwards=2 sources=provider,usage charges=0.07+0.10
.
1 passed in 1.42s
exit=0
```

**Decision** — Check the untouched hold after insertion, two call IDs on one step and 0.83 left.

## 02 Replay

**Question** — Does a report retry send again?

**Expected** — Keep the exact 0.12345678901234567890123456789 amount, ignore its duplicate, then resolve a conflicting 0.19 at revision 2.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_replay'
```
```text
attempt=A call=a71626eb8f7d49fdbd211b662639ca1e reserved=0.200
confirmed=0.19 pending=0 available=0.81 frozen=False
one forward, exact decimal, duplicate ignored, dispute resolved at revision 2
.
1 passed in 0.92s
exit=0
```

**Decision** — Require a single call and 0.19 confirmed after the explicit choice.

## 03 Timeout

**Question** — What happens after a read timeout?

**Expected** — Return 502 after one send. Hold 0.20 until a late 0.17 report after expiry. Replay that report.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_ambiguous[timeout]'
```
```text
attempt=A call=78fccc0f8e0048e69d8decd55ac9fdc5 reserved=0.200
confirmed=0 pending=0.200 available=0.800 frozen=False
confirmed=0.17 pending=0 available=0.83 frozen=False
timeout status=502 forwards=1 late receipt after expiry counted once
.
1 passed in 0.91s
exit=0
```

**Decision** — Require one call, 0.20 pending first and 0.17 confirmed once. The test checks the request ID when headers arrived.

## 04 Malformed

**Question** — What happens after a truncated JSON body?

**Expected** — Return 502 after one send. Hold 0.20 until a late 0.17 report after expiry. Replay that report.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_ambiguous[malformed]'
```
```text
attempt=A call=889c4741cb3e4296b813a6e86994b4d3 reserved=0.200
confirmed=0 pending=0.200 available=0.800 frozen=False
confirmed=0.17 pending=0 available=0.83 frozen=False
malformed status=502 forwards=1 late receipt after expiry counted once
.
1 passed in 0.91s
exit=0
```

**Decision** — Require one call, 0.20 pending first and 0.17 confirmed once. The test checks the request ID when headers arrived.

## 05 Redirect

**Question** — What happens after a 307 redirect?

**Expected** — Return 502 after one send. Hold 0.20 until a late 0.17 report after expiry. Replay that report.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_ambiguous[redirect]'
```
```text
attempt=A call=a4702e245b30488c964060ac74feeb25 reserved=0.200
confirmed=0 pending=0.200 available=0.800 frozen=False
confirmed=0.17 pending=0 available=0.83 frozen=False
redirect status=502 forwards=1 late receipt after expiry counted once
.
1 passed in 0.91s
exit=0
```

**Decision** — Require one call, 0.20 pending first and 0.17 confirmed once. The test checks the request ID when headers arrived.

## 06 Unavailable upstream

**Question** — What happens after an upstream 503?

**Expected** — Return 502 after one send. Hold 0.20 until a late 0.17 report after expiry. Replay that report.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_ambiguous[error]'
```
```text
attempt=A call=82c0bf8f263c4401b2e24c53e8b8c618 reserved=0.200
confirmed=0 pending=0.200 available=0.800 frozen=False
confirmed=0.17 pending=0 available=0.83 frozen=False
error status=502 forwards=1 late receipt after expiry counted once
.
1 passed in 0.91s
exit=0
```

**Decision** — Require one call, 0.20 pending first and 0.17 confirmed once. The test checks the request ID when headers arrived.

## 07 Missing usage

**Question** — Can an empty usage object settle this call?

**Expected** — Preserve the successful reply and record unknown cost with the provider request ID.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_unknown[missing]'
```
```text
attempt=A call=53c58f4f91c741d7a480ca79b1795d64 reserved=0.200
confirmed=0 pending=0.200 available=0.800 frozen=False
unattributed report held, provider reference retained
.
1 passed in 0.92s
exit=0
```

**Decision** — Require 0 confirmed, 0.20 pending and 0.80 available. The test checks the unknown receipt.

## 08 Cumulative

**Question** — Can a cumulative 0.07 report settle this call?

**Expected** — Preserve the successful reply and record unknown cost with the provider request ID.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_unknown[cumulative]'
```
```text
attempt=A call=68099fc9f1724b43a9895a680b6763aa reserved=0.200
confirmed=0 pending=0.200 available=0.800 frozen=False
unattributed report held, provider reference retained
.
1 passed in 0.90s
exit=0
```

**Decision** — Require 0 confirmed, 0.20 pending and 0.80 available. The test checks the unknown receipt.

## 09 Unpriced zero

**Question** — Can an unsupported zero estimate settle this call?

**Expected** — Preserve the successful reply and record unknown cost with the provider request ID.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_unknown[zero]'
```
```text
attempt=A call=ca0d717a88644513bc4eec6a88a46488 reserved=0.200
confirmed=0 pending=0.200 available=0.800 frozen=False
unattributed report held, provider reference retained
.
1 passed in 0.91s
exit=0
```

**Decision** — Require 0 confirmed, 0.20 pending and 0.80 available. The test checks the unknown receipt.

## 10 Partial units

**Question** — Can input and output without cache and reasoning settle this call?

**Expected** — Preserve the successful reply and record unknown cost with the provider request ID.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_unknown[partial]'
```
```text
attempt=A call=49b1fce457334beda34e28395f578d19 reserved=0.200
confirmed=0 pending=0.200 available=0.800 frozen=False
unattributed report held, provider reference retained
.
1 passed in 0.90s
exit=0
```

**Decision** — Require 0 confirmed, 0.20 pending and 0.80 available. The test checks the unknown receipt.

## 11 Invalid amount

**Question** — Can a nonfinite amount settle this call?

**Expected** — Preserve the successful reply and record unknown cost with the provider request ID.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_unknown[invalid]'
```
```text
attempt=A call=851107a60d504641aa8efca558b33d8a reserved=0.200
confirmed=0 pending=0.200 available=0.800 frozen=False
unattributed report held, provider reference retained
.
1 passed in 0.90s
exit=0
```

**Decision** — Require 0 confirmed, 0.20 pending and 0.80 available. The test checks the unknown receipt.

## 12 Inherited totals

**Question** — Can trial, raw and tap values together settle this call?

**Expected** — Preserve the successful reply and record unknown cost with the provider request ID.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_unknown[events]'
```
```text
attempt=A call=07373a2cf04945b29b5d1a1aa29678ef reserved=0.200
confirmed=0 pending=0.200 available=0.800 frozen=False
unattributed report held, provider reference retained
.
1 passed in 0.90s
exit=0
```

**Decision** — Require 0 confirmed, 0.20 pending and 0.80 available. The test checks the unknown receipt.

## 13 Exhaustion

**Question** — Can the first forward consume exactly the limit?

**Expected** — Convert 0.30 into 1.00 for four inputs and 48 maximum outputs. Refuse a second call with a nonretryable 400.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_budget'
```
```text
attempt=A call=3920a26148664e2fabcc6ecc02ca8c40 reserved=1.000
confirmed=0 pending=1.000 available=0 frozen=False
hold=0.30 converted=1.00 increment=0.70 second denied without retry
.
1 passed in 0.91s
exit=0
```

**Decision** — Require one send, 1.00 pending and zero available.

## 14 Request bounds

**Question** — Does unsupported input reach the provider?

**Expected** — Reject an unknown model, a null or boolean limit, two choices and streaming with 400.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_bounds'
```
```text
confirmed=0 pending=0.300 available=0.700 frozen=False
model, missing or boolean output, multiple choices and streaming rejected
.
1 passed in 0.89s
exit=0
```

**Decision** — Require all five refusals, no forward and an unchanged 0.30 hold.

## 15 Resume

**Question** — Which credential works after resume?

**Expected** — Reject the worker token. Rotate the attempt token, then accept only the fresh token until context exit.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_resume'
```
```text
attempt=A call=c38abf7fefe94ae48d5a9e271266394b reserved=0.200
confirmed=0.08 pending=0 available=0.92 frozen=False
worker, prior and closed credentials refused, fresh credential accepted
.
1 passed in 0.90s
exit=0
```

**Decision** — Check four 401 responses in the test and a single 0.08 charge in the output.

## 16 Expired lease

**Question** — Does the route check the lease again?

**Expected** — Backdate the private lease after issuing the credential. Reject with 403 before sending.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_expired'
```
```text
confirmed=0 pending=0.300 available=0.700 frozen=False
expired lease blocked before send
.
1 passed in 0.90s
exit=0
```

**Decision** — Require no call and the original 0.30 hold.

## 17 Store outage

**Question** — What if the database pool closes before dispatch?

**Expected** — Return 503 and send nothing.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_unavailable'
```
```text
store unavailable, no dispatch
.
1 passed in 0.90s
exit=0
```

**Decision** — Require zero calls. The fixture closes only its private pool.

## 18 Closed route

**Question** — Can a request outlive its credential while computing bounds?

**Expected** — Close the context inside the sizing callback. Reject with 401 before reserving.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_closed_during_bounds'
```
```text
confirmed=0 pending=0.300 available=0.700 frozen=False
route closed during sizing, no reservation or send
.
1 passed in 0.90s
exit=0
```

**Decision** — Check the original 0.30 hold and zero sends.

## 19 Parallel requests

**Question** — Can two forwards each reserve 0.60 on a 1.00 limit?

**Expected** — Release two threads at a barrier. Admit one and reject the other with 400.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_parallel'
```
```text
attempt=A call=7ac97b80660b49deb2acadf89ccd10c1 reserved=0.600
confirmed=0 pending=0.600 available=0.400 frozen=False
two concurrent requests for 0.60 each, one send, one rejection
.
1 passed in 0.90s
exit=0
```

**Decision** — Require one actual request, 0.60 pending and 0.40 left.

## 20 Missing dimensions

**Question** — Can an incomplete ceiling authorize work?

**Expected** — Reject a missing ceiling, an output bound below eight, missing tariff dimensions and zero input.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_dimensions'
```
```text
confirmed=0 pending=0.300 available=0.700 frozen=False
absent, understated, partial and empty input ceilings refused
.
1 passed in 0.90s
exit=0
```

**Decision** — Require four 400 responses, no provider call and 0.30 held.

## 21 Provider echo

**Question** — Can a successful reply echo the provider key to the caller?

**Expected** — Withhold the diagnostic body and return 502. Record its separately reported 0.07 charge.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_provider_echo'
```
```text
attempt=A call=8531a6f9067c40318592d1232b638f99 reserved=0.200
confirmed=0.07 pending=0 available=0.93 frozen=False
unsafe response withheld, charge recorded once
.
1 passed in 0.90s
exit=0
```

**Decision** — Check the response excludes the key and one call settles for 0.07.

## 22 Before commit

**Question** — What if a one-second insert delay consumes a half-second lease?

**Expected** — An immediate PostgreSQL trigger delays the insert before the final in-transaction check. Roll back and return 403.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_commit_expiry[immediate]'
```
```text
status=403 sends=0 confirmed=0 pending=0.300
.
1 passed in 1.90s
exit=0
```

**Decision** — Check zero sends and charges. The old 0.30 hold survives because no reservation committed.

## 23 F1 deferred commit

**Question** — Can a reservation outlive the authority to send?

**Expected** — The deferred trigger waits one second at commit with 0.5 seconds left on the lease. Refuse the send and release the committed 0.20.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_commit_expiry[deferred]'
```
```text
status=403 sends=0 confirmed=0 pending=0
call=66377e4578a14cbf910ea5eac4d050ad unsent released=0.200 available=1
.
1 passed in 1.93s
exit=0
```

**Decision** — Require 403, no sends, zero confirmed and pending, an unsent ID and 1.00 available.

## 24 Expired after commit

**Question** — Does backdating the lease after commit stop a new forward?

**Expected** — First observe 0.20 pending on a second transaction. Change authority before dispatch. Reject with 403.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_after_commit[expire]'
```
```text
status=403 sends=0 confirmed=0 pending=0
call=a7e9034a9ad341be81c68e8a6898a62b unsent released=0.200 available=1
.
1 passed in 0.90s
exit=0
```

**Decision** — Check zero sends and confirmed charges. The unforwarded ID remains recorded and 1.00 is available.

## 25 Sealed result

**Question** — Does finishing the lease after commit stop a new forward?

**Expected** — First observe 0.20 pending on a second transaction. Change authority before dispatch. Reject with 403.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_after_commit[finish]'
```
```text
status=403 sends=0 confirmed=0 pending=0
call=077db52e52014f63961a644c1124ee63 unsent released=0.200 available=1
.
1 passed in 0.91s
exit=0
```

**Decision** — Check zero sends and confirmed charges. The unforwarded ID remains recorded and 1.00 is available.

## 26 Lost generation

**Question** — Does changing the lease generation after commit stop a new forward?

**Expected** — First observe 0.20 pending on a second transaction. Change authority before dispatch. Reject with 403.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_after_commit[lost]'
```
```text
status=403 sends=0 confirmed=0 pending=0
call=23dc28a9bf974281bbaa539d84347623 unsent released=0.200 available=1
.
1 passed in 0.90s
exit=0
```

**Decision** — Check zero sends and confirmed charges. The unforwarded ID remains recorded and 1.00 is available.

## 27 Context exit

**Question** — Does closing the gateway context after commit stop a new forward?

**Expected** — First observe 0.20 pending on a second transaction. Change authority before dispatch. Reject with 401.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_after_commit[close]'
```
```text
status=401 sends=0 confirmed=0 pending=0
call=2047b3c2d3d945648dd4468bd0d46445 unsent released=0.200 available=1
.
1 passed in 0.88s
exit=0
```

**Decision** — Check zero sends and confirmed charges. The unforwarded ID remains recorded and 1.00 is available.

## 28 Rotated route

**Question** — Does issuing a new route after commit stop a new forward?

**Expected** — First observe 0.20 pending on a second transaction. Change authority before dispatch. Reject with 401.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_after_commit[rotate]'
```
```text
status=401 sends=0 confirmed=0 pending=0
call=8f2534ba6d1f456dbe158f4f3da580e2 unsent released=0.200 available=1
.
1 passed in 0.91s
exit=0
```

**Decision** — Check zero sends and confirmed charges. The unforwarded ID remains recorded and 1.00 is available.

## 29 Revoked session

**Question** — Does revoking the worker session after commit stop a new forward?

**Expected** — First observe 0.20 pending on a second transaction. Change authority before dispatch. Reject with 401.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_after_commit[revoke]'
```
```text
status=401 sends=0 confirmed=0 pending=0
call=d9661f52229c4c86b4165bdc2ff5afa2 unsent released=0.200 available=1
.
1 passed in 0.90s
exit=0
```

**Decision** — Check zero sends and confirmed charges. The unforwarded ID remains recorded and 1.00 is available.

## 30 Sizing delay

**Question** — What if sizing the payload consumes the remaining 0.4 seconds?

**Expected** — Wait 0.6 seconds in the fixture. Reject with 403 before a call commits.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_lease_wait[sizing]'
```
```text
status=403 sends=0 confirmed=0 pending=0.300
.
1 passed in 1.52s
exit=0
```

**Decision** — Check no send, no call row and the original 0.30 hold.

## 31 Account lock

**Question** — What if waiting for the budget lock consumes the remaining 0.4 seconds?

**Expected** — Wait 0.6 seconds in the fixture. Reject with 403 before a call commits.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_lease_wait[lock]'
```
```text
status=403 sends=0 confirmed=0 pending=0.300
.
1 passed in 1.50s
exit=0
```

**Decision** — Check no send, no call row and the original 0.30 hold.

## 32 No meter

**Question** — Does a bare Run Store expose Chat Completions?

**Expected** — Send an HTTPS-scheme POST to the service without installing a meter. Return 404.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_unmounted'
```
```text
unmounted status=404 no calls
.
1 passed in 0.87s
exit=0
```

**Decision** — Check that there are no calls and the route remains absent.

## 33 Delayed check return

**Question** — What if the final verification transaction returns late?

**Expected** — Give the lease another 0.5 seconds after reservation. Delay the return from the next transaction by one second. The local monotonic deadline must veto dispatch.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_deadline'
```
```text
status=403 sends=0 confirmed=0 pending=0
call=b8338add89614d6d83094bc162e9e35f unsent released=0.200 available=1
.
1 passed in 1.91s
exit=0
```

**Decision** — Require 403, an unsent ID and no cost even though the server sample was valid when taken.

## 34 Keep previous timeout

**Question** — Can a later veto erase an unresolved earlier call?

**Expected** — Time out the first send. Withdraw admission after the second reservation commits. Keep the first 0.20 pending and refuse settlement on the second ID.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_preserve_pending'
```
```text
attempt=A call=3692c9a92de141e4b9c9e7d87d322557 reserved=0.200
confirmed=0 pending=0.200 available=0.800 frozen=False
confirmed=0 pending=0.200 available=0.800 frozen=False
one timeout pending, next reservation released, unsent ID refuses settlement
.
1 passed in 0.91s
exit=0
```

**Decision** — Check exactly one send, 0.20 still pending and 0.80 available. The test verifies that only the second reservation was retired.
