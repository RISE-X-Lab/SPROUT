# Reproduce

Run each command from the repository root on one machine as an unprivileged Linux user. Use a clean checkout at the PR head. The [tested code](https://github.com/RISE-X-Lab/SPROUT/commit/96fc54ae8e4b2f5082901c516c8b4b5321e46b4d) and tests are unchanged in the documentation commit.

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
attempt=A call=2b08fcd8abac48ada12f7a0599d81e8b reserved=0.200
attempt=A call=d34549de56e24b7c8158eb2484d83c56 reserved=0.200
confirmed=0.170 pending=0 available=0.830 frozen=False
step=1 local=1 forwards=2 sources=provider,usage charges=0.07+0.10
.
1 passed in 1.43s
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
attempt=A call=2abf1757d8e541fcb1213e3fddd2f648 reserved=0.200
confirmed=0.19 pending=0 available=0.81 frozen=False
one forward, exact decimal, duplicate ignored, dispute resolved at revision 2
.
1 passed in 0.90s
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
attempt=A call=051acf50fce04ad4b2340216d2f34acf reserved=0.200
confirmed=0 pending=0.200 available=0.800 frozen=False
confirmed=0.17 pending=0 available=0.83 frozen=False
timeout status=502 forwards=1 late receipt after expiry counted once
.
1 passed in 0.90s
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
attempt=A call=600a958c1fc142a5a6d85f5508609680 reserved=0.200
confirmed=0 pending=0.200 available=0.800 frozen=False
confirmed=0.17 pending=0 available=0.83 frozen=False
malformed status=502 forwards=1 late receipt after expiry counted once
.
1 passed in 0.89s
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
attempt=A call=6b174f9c0b474da68d933c2050717f36 reserved=0.200
confirmed=0 pending=0.200 available=0.800 frozen=False
confirmed=0.17 pending=0 available=0.83 frozen=False
redirect status=502 forwards=1 late receipt after expiry counted once
.
1 passed in 0.89s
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
attempt=A call=daecafbfc8214b4391498c0bb335bc27 reserved=0.200
confirmed=0 pending=0.200 available=0.800 frozen=False
confirmed=0.17 pending=0 available=0.83 frozen=False
error status=502 forwards=1 late receipt after expiry counted once
.
1 passed in 0.89s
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
attempt=A call=dd136fb677e3486683c4f1c6d8f07e74 reserved=0.200
confirmed=0 pending=0.200 available=0.800 frozen=False
unattributed report held, provider reference retained
.
1 passed in 0.89s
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
attempt=A call=6f0e515c91754676bd85e7d4ca9be1d8 reserved=0.200
confirmed=0 pending=0.200 available=0.800 frozen=False
unattributed report held, provider reference retained
.
1 passed in 0.88s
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
attempt=A call=e8d3b08fa4a24cc09c2379053790e95a reserved=0.200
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
attempt=A call=6c3787c378d346b89e08aab1de840f3c reserved=0.200
confirmed=0 pending=0.200 available=0.800 frozen=False
unattributed report held, provider reference retained
.
1 passed in 0.96s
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
attempt=A call=548157b689444a7694c5aa0b9ee2cbf2 reserved=0.200
confirmed=0 pending=0.200 available=0.800 frozen=False
unattributed report held, provider reference retained
.
1 passed in 0.96s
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
attempt=A call=45ebc730f52240f181bfee0fe3c12e52 reserved=0.200
confirmed=0 pending=0.200 available=0.800 frozen=False
unattributed report held, provider reference retained
.
1 passed in 0.96s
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
attempt=A call=c8fbffd55eae405bbb07c3efb2f93a1b reserved=1.000
confirmed=0 pending=1.000 available=0 frozen=False
hold=0.30 converted=1.00 increment=0.70 second denied without retry
.
1 passed in 0.95s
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
1 passed in 0.96s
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
attempt=A call=6d1c6b3c794e43258ed87c837e84d731 reserved=0.200
confirmed=0.08 pending=0 available=0.92 frozen=False
worker, prior and closed credentials refused, fresh credential accepted
.
1 passed in 1.00s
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
1 passed in 0.89s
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
1 passed in 0.89s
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
1 passed in 0.87s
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
attempt=A call=15830f0fcb74422c87ff43af895d6ace reserved=0.600
confirmed=0 pending=0.600 available=0.400 frozen=False
two concurrent requests for 0.60 each, one send, one rejection
.
1 passed in 0.89s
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
1 passed in 0.89s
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
attempt=A call=9ec8835c33f347759ffcb5a72a2924e8 reserved=0.200
confirmed=0.07 pending=0 available=0.93 frozen=False
unsafe response withheld, charge recorded once
.
1 passed in 0.89s
exit=0
```

**Decision** — Check the response excludes the key and one call settles for 0.07.
