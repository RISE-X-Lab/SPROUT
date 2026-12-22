# UC-5 / C7 · Meter managed Chat Completions

## What Changed

Researchers could inspect charges after a trial, but that history could include earlier steps. The M2c ledger could reserve money without seeing an actual gateway send. Now a managed gateway can use the Run Store's `POST /v1/chat/completions` route. Each forward gets a committed reservation before the provider sees the request.

In the scripted example, one step includes a local answer and two forwards. The local answer costs nothing. Two separate calls cost 0.07 and 0.10, leaving 0.83 available. A repeated usage report changes nothing. A timeout keeps funds pending. An exhausted account gets a nonretryable 400 before another send.

The Python integration uses a real gateway, private PostgreSQL and a scripted upstream on one machine. It does not enable paid calls, schedule trials, deliver training samples or implement fencing and retry policy. M2f covers those failure decisions. M2g covers live recovery.

[ADR-0019](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md) · [ADR-0021](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md) · [ADR-0023](https://github.com/RISE-X-Lab/SPROUT/blob/e9f3725277834cfe821daa281c03494eafd279c0/docs/decisions/0023-one-machine-validation.md)

![A local answer and two metered sends at step one](context.svg)

## Invariants

1. Issue a new attempt credential on resume. Check its verifier and the worker's live lease during reservation.
2. Keep the provider key in the Run Store. Only the host gateway receives the attempt credential. The sandbox receives a slot token.
3. Commit one call ID per forward. Convert the first hold once. Include every priced dimension in the bound.
4. Send after commit, without following redirects or repeating a failed POST. Leave ambiguous costs pending.
5. Use the original attempt and call ID for late reports. Count a direct charge or disjoint usage once. Ignore cumulative and inherited totals.

![Reservation, timeout, reconciliation and future training](flow.svg)

## Quick Demo

Run from the repository root with Python 3.12, `.[harbor,dev]`, `sprout_ext/requirements.txt` and PostgreSQL 16 tools on `PATH`. Use an unprivileged Linux environment without model credentials. Each command starts its own private database. The fixture submits `tests/fixtures/harbor/shell-task` with a synthetic 1.00 USD limit. It sends `abcd` with up to eight output units, or 48 in the exhaustion case.

```bash
python3 -m pytest -q -s tests/extension/test_accounting.py::test_meter_gateway
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_ambiguous[timeout]'
python3 -m pytest -q -s tests/extension/test_accounting.py::test_meter_budget
```

```text
confirmed=0 pending=0.300 available=0.700 frozen=False
attempt=A call=2b08fcd8abac48ada12f7a0599d81e8b reserved=0.200
attempt=A call=d34549de56e24b7c8158eb2484d83c56 reserved=0.200
confirmed=0.170 pending=0 available=0.830 frozen=False
step=1 local=1 forwards=2 sources=provider,usage charges=0.07+0.10  <-- new: same step, distinct calls

attempt=A call=051acf50fce04ad4b2340216d2f34acf reserved=0.200
confirmed=0 pending=0.200 available=0.800 frozen=False
confirmed=0.17 pending=0 available=0.83 frozen=False
timeout status=502 forwards=1 late receipt after expiry counted once  <-- new: pending until settlement

attempt=A call=c8fbffd55eae405bbb07c3efb2f93a1b reserved=1.000
confirmed=0 pending=1.000 available=0 frozen=False
hold=0.30 converted=1.00 increment=0.70 second denied without retry  <-- new: no second send
```

Each command passed once and exited 0. The `<-- new:` notes are annotations. Pytest markers and timings are omitted. A denotes the attempt in each independent run. IDs change on rerun. USD denotes US dollars. The script checks each reservation by ID in PostgreSQL before replying.

![Request fields and exact disjoint charges](input.svg)

## Integration

Create one `Meter` on the Run Store service that owns the funded leases. The trusted caller supplies the provider endpoint and credential, the service URL and a function that rejects unsupported requests and bounds every tariff dimension. The first hold comes from `FundedLeases` at claim. The gateway accepts a `ModelRoute` directly. The equivalent host settings for the existing Harbor adapter are `LLM_BASE_URL` and `LLM_API_KEY`.

```python
from sprout_ext.meter import Meter

meter = Meter(
    leases,
    base_url=service_url,
    upstream=provider_url,
    provider_key=provider_key,
    bounds=trusted_bounds,
)
with meter.gateway(worker_session, lease) as route:
    run_host_gateway(base_url=route.base_url, api_key=route.resolve_key())
```

The example names the caller's host launcher. Enter the context again on resume. A process restart drops active credentials and requires reissue. Keep requests on the issuing process. The service trusts the HTTPS scheme from its TLS terminator. The test substitutes an in-process WSGI bridge and HTTPX MockTransport for network transport beyond the gateway.

The scripted provider accepts one nonstreaming text choice. Its input count is specific to the script. Do not apply character counts to live models. The meter sends `X-Client-Request-Id` and records `X-Request-Id` when available. The script reports `usage.cost_usd` or a complete `usage.billable_units` map. A zero estimate alone cannot clear pending exposure. Providers with other units need an agreed mapping and enforceable limits before use.

For a delayed trusted receipt use `leases.book.settle(attempt, call_id, receipt)`. Replay with the same pair. For a dispute pass the reviewed `revision` to `reconcile`. Neither operation makes another provider call.

## Verification

[Reproduce](verification.md#reproduce) · [Red and green checks](checks.md)

[01 Gateway](verification.md#01-gateway) · [02 Replay](verification.md#02-replay) · [03 Timeout](verification.md#03-timeout)

[04 Malformed](verification.md#04-malformed) · [05 Redirect](verification.md#05-redirect) · [06 Unavailable upstream](verification.md#06-unavailable-upstream)

[07 Missing usage](verification.md#07-missing-usage) · [08 Cumulative](verification.md#08-cumulative) · [09 Unpriced zero](verification.md#09-unpriced-zero)

[10 Partial units](verification.md#10-partial-units) · [11 Invalid amount](verification.md#11-invalid-amount) · [12 Inherited totals](verification.md#12-inherited-totals)

[13 Exhaustion](verification.md#13-exhaustion) · [14 Request bounds](verification.md#14-request-bounds) · [15 Resume](verification.md#15-resume)

[16 Expired lease](verification.md#16-expired-lease) · [17 Store outage](verification.md#17-store-outage) · [18 Closed route](verification.md#18-closed-route)

[19 Parallel requests](verification.md#19-parallel-requests) · [20 Missing dimensions](verification.md#20-missing-dimensions) · [21 Provider echo](verification.md#21-provider-echo)

## Progress

- [x] Exercise managed gateway dispatch and the original ledger cases.
- [x] Verify credential rotation, same-step accounting, concurrent pressure and late reports.
- [ ] Live recovery and retry policy remain in M2g and M2f.
