# UC-5 / C7 · Meter managed Chat Completions

## What Changed

A researcher can run a managed gateway through the Run Store's authenticated `POST /v1/chat/completions` route. The ledger checks each bounded forward before spending. Two forwards in one step get separate call IDs. Local replies cost zero.

The [reviewed version](https://github.com/RISE-X-Lab/SPROUT/commit/0c38c9cfe359ae77980f03e4f511bdf9330e63c6) checked the lease inside the reservation transaction. A slow commit could consume the remaining lease and still send a request. The Run Store now checks the session, lease, admission and route again in the HTTPX request hook before transport handoff.

With half a second left and a one-second commit delay, the scripted upstream receives zero calls. The meter keeps the ID with an `unsent` receipt and releases 0.20. A timeout after handoff still leaves that call pending. A repeated usage report never sends another request.

This Python integration uses a real gateway, private PostgreSQL and a scripted upstream on one machine. It does not enable paid trials or training. M2f owns fencing and retry policy. M2g owns live recovery.

[ADR-0019](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md) · [ADR-0021](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md) · [ADR-0023](https://github.com/RISE-X-Lab/SPROUT/blob/e9f3725277834cfe821daa281c03494eafd279c0/docs/decisions/0023-one-machine-validation.md)

![Immediate and deferred delays leave different balances](context.svg)

## Invariants

1. Issue a new attempt credential on resume. Check its verifier and the worker's live lease during reservation.
2. Keep the provider key in the Run Store. Only the host gateway receives the attempt credential. The sandbox receives a slot token.
3. Commit one call ID per forward. Convert the first hold once. Include every priced dimension in the bound.
4. Start the Run Store monotonic timer before the fresh database check. Reject if the elapsed time consumes the remaining server lease or session.
5. Release only that call on a pre-transport veto. After handoff keep ambiguous exposure pending. Follow no redirects and never resend a failed POST.
6. Use the original attempt and call ID for late reports. Count a direct charge or disjoint usage once. Ignore cumulative and inherited totals.

![Reservation, timeout, reconciliation and future training](flow.svg)

## Quick Demo

Run from the repository root on unprivileged Linux with Python 3.12, `.[harbor,dev]`, `sprout_ext/requirements.txt` and PostgreSQL 16 tools on `PATH`. No provider credentials are needed. Each command uses a new private database, `tests/fixtures/harbor/shell-task` and a synthetic 1.00 USD limit. Input `abcd` and eight maximum output units reserve 0.20.

```bash
python3 -m pytest -q -s tests/extension/test_accounting.py::test_meter_gateway
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_commit_expiry[immediate]'
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_commit_expiry[deferred]'
python3 -m pytest -q -s tests/extension/test_accounting.py::test_meter_preserve_pending
```

```text
confirmed=0 pending=0.300 available=0.700 frozen=False
attempt=A call=810c4ee85b624cbeaab28ed898259db6 reserved=0.200
attempt=A call=4c4e732e38aa4725a18ef8f4cb4203da reserved=0.200
confirmed=0.170 pending=0 available=0.830 frozen=False
step=1 local=1 forwards=2 sources=provider,usage charges=0.07+0.10  <-- new: two real forwards in one scripted step

status=403 sends=0 confirmed=0 pending=0.300  <-- new: rollback preserves the initial hold

status=403 sends=0 confirmed=0 pending=0
call=66377e4578a14cbf910ea5eac4d050ad unsent released=0.200 available=1  <-- new: expiry at commit prevents dispatch

attempt=A call=3692c9a92de141e4b9c9e7d87d322557 reserved=0.200
confirmed=0 pending=0.200 available=0.800 frozen=False
confirmed=0 pending=0.200 available=0.800 frozen=False
one timeout pending, next reservation released, unsent ID refuses settlement  <-- new: the earlier timeout remains pending
```

All four commands passed individually and exited 0. The `<-- new:` notes are annotations. Pytest markers and timings are omitted. A denotes the test attempt. Call IDs change on rerun. USD denotes US dollars.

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

The hook samples the lease using PostgreSQL time. It subtracts all elapsed time since the local start of that check, including the database round trip. The database transaction ends before provider I/O. The check covers the decision to hand off the request. It cannot recall a send or guarantee arrival before expiry.

A pre-send veto keeps the original reserved amount for audit and clears the pending amount under the account lock. The call no longer counts as a forward. If the store cannot record the release, the reservation stays pending for reconciliation.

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

[22 Before commit](verification.md#22-before-commit) · [23 F1 deferred commit](verification.md#23-f1-deferred-commit) · [24 Expired after commit](verification.md#24-expired-after-commit)

[25 Sealed result](verification.md#25-sealed-result) · [26 Lost generation](verification.md#26-lost-generation) · [27 Context exit](verification.md#27-context-exit)

[28 Rotated route](verification.md#28-rotated-route) · [29 Revoked session](verification.md#29-revoked-session) · [30 Sizing delay](verification.md#30-sizing-delay)

[31 Account lock](verification.md#31-account-lock) · [32 No meter](verification.md#32-no-meter) · [33 Delayed check return](verification.md#33-delayed-check-return)

[34 Keep previous timeout](verification.md#34-keep-previous-timeout)

## Progress

- [x] Run the 21 original scenarios and 13 additional checks independently.
- [x] Reproduce the review failure and verify zero sends and zero charges after the fix.
- [ ] Live recovery and retry policy remain in M2g and M2f.
