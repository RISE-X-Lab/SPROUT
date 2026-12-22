# UC-5 / C7 · Managed Chat Completions

## What Changed

A researcher can route a managed trial through the Run Store's authenticated `POST /v1/chat/completions` endpoint. Each actual forward has its own committed reservation. A local answer costs zero. Two forwards at the same step have distinct IDs.

Previously a trial could finish while the ownership check was returning. The meter would still send and confirm a charge. Now the meter checks the open reservation first, then holds the task and lease records until the HTTPX transport accepts the request. A finish or replacement that wins first leaves an `unsent` ID and no charge. A valid renewal can proceed.

The scripted provider reports 0.07 for one accepted request. The meter releases the ownership locks before waiting for the reply. A timeout stays pending for reconciliation. The tests use a real gateway, private PostgreSQL and scripted upstream on one machine. They do not run a paid trial, train a model, or implement M2f retry policy and M2g live recovery.

[ADR-0019](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md) · [ADR-0021](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md) · [ADR-0023](https://github.com/RISE-X-Lab/SPROUT/blob/e9f3725277834cfe821daa281c03494eafd279c0/docs/decisions/0023-one-machine-validation.md)

![Renewal and two stale owners at the same return point](context.svg)

## Invariants

1. Give the sandbox only its slot token. Rotate the host gateway credential on resume. Keep provider keys on the service.
2. Convert the first hold once and reserve each bounded call at frozen rates. Check all tariff dimensions.
3. Recheck the current session, lease, route and admission after reservation. Use server time and a conservative monotonic deadline.
4. Order handoff against finish, renewal and generation changes. Do not wait for a provider response with the locks held.
5. Release a vetoed reservation only on a known non-send. Keep uncertain exposure pending. Never follow redirects or blindly resend.
6. Settle one charge or disjoint usage per call. Ignore duplicate reports, inherited totals and cumulative events.

![Database locks through transport entry and the separate response phase](flow.svg)

## Quick Demo

Run from the repository root with Python 3.12, `.[harbor,dev]`, `sprout_ext/requirements.txt` and PostgreSQL 16 tools on `PATH`. Use unprivileged Linux without provider credentials. Each command creates an isolated database and submits `tests/fixtures/harbor/shell-task`. The input `abcd` and eight maximum output units reserve 0.20 on a 1.00 USD limit.

```bash
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_return[renew]'
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_return[finish]'
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_return[generation]'
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_meter_handoff_lock[finish]'
```

```text
renew committed before handoff, sends=0 pending=0.20
attempt=A call=540748328d4c4fe0a16c7a132af60cee reserved=0.200
confirmed=0.07 pending=0 available=0.93 frozen=False  <-- new: valid renewal permits one send

finish committed before handoff, sends=0 pending=0.20
status=403 sends=0 confirmed=0 pending=0
call=4b98c77d588f43a2a82ba51016373c16 unsent released=0.200 available=1  <-- new: finish wins before dispatch

generation committed before handoff, sends=0 pending=0.20
status=403 sends=0 confirmed=0 pending=0
call=8224210e9b7f4c3b8adcc2cb397c4ce7 unsent released=0.200 available=1  <-- new: stale generation refused

finish blocked=True observed_ms=4.9 release_to_writer_ms=2.7 response_still_held_ms=250  <-- new: writer finishes before the response
attempt=A call=2713a05c623f41dca957208772584d3d reserved=0.200
ownership_window_ms=6.4 includes forced handoff pause
confirmed=0.07 pending=0 available=0.93 frozen=False
```

Each command passed once and exited 0. The `<-- new:` notes are annotations. Pytest markers and timings are omitted. A denotes one test attempt. IDs and elapsed milliseconds vary. All USD amounts are synthetic.

![Bounded request and exact charge inputs](input.svg)

## Handoff timing

The Run Store checks the committed call in one short transaction. The next transaction validates the latest ownership under the session and task locks. It also locks the matching `task_leases` row with `FOR SHARE` so even a direct generation update must wait. The local route lock protects credential membership through acceptance.

A dedicated thread sends one prepared HTTPX request. Its transport adapter checks the monotonic deadline and signals acceptance immediately before calling the downstream transport. The owner exits the transaction on that signal or a failed start. It awaits the response outside the transaction. This boundary orders admission, without promising network delivery or recall of an accepted request.

Cases 38–40 deliberately pause the adapter. Another connection observes a blocked writer in PostgreSQL. The test resumes acceptance, waits for the writer to finish, then holds the reply another 250 ms. These measurements include the forced pause and are not latency targets.

| Writer | Ownership context (ms) | Resume to observed writer completion (ms) | Reply still withheld (ms) |
| --- | ---: | ---: | ---: |
| Finish | 6.4 | 2.7 | 250 |
| Renew | 7.3 | 3.9 | 250 |
| Generation change | 7.3 | 2.2 | 250 |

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

After sampling the server lease lifetime, the meter counts elapsed time from before the final check. If the deadline passes before transport acceptance, the request expires. The Run Store never infers authority from a worker clock.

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

[34 Keep previous timeout](verification.md#34-keep-previous-timeout) · [35 Renew during return](verification.md#35-renew-during-return) · [36 Finish during return](verification.md#36-finish-during-return)

[37 Replace during return](verification.md#37-replace-during-return) · [38 Finish at handoff](verification.md#38-finish-at-handoff) · [39 Renew at handoff](verification.md#39-renew-at-handoff)

[40 Generation at handoff](verification.md#40-generation-at-handoff) · [41 Uncertain handoff](verification.md#41-uncertain-handoff) · [42 Extended deadline](verification.md#42-extended-deadline)

## Progress

- [x] Reproduce the delayed return with the original script and verify the three outcomes after the fix.
- [x] Measure lock contention and verify that a slow reply does not block lease operations.
- [x] Run 42 independent scenarios, including the original 34 controls.
- [ ] Live recovery and retry policy remain in M2g and M2f.
