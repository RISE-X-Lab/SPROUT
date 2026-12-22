# UC-5 / C7 · Funding and settling calls

## What Changed

A researcher could see a trial total that included earlier steps. That total could double count inherited work and arrived too late to prevent an unfunded request. The new server-side Python adapter `sprout_ext.ledger` shows **confirmed**, **pending**, **available**, and the number of upstream reservations per attempt. A local insertion costs zero.

`FundedLeases.claim` commits the first hold with the lease. Before a forward, `reserve` adjusts that hold or funds another call. Only a fresh `True` after commit authorizes a send. A replay returns `False`. Missing bounds, exhausted funds, lost ownership, and store errors stop dispatch. A budget refusal has `retryable=False`.

`Ledger.settle` applies a provider amount or prices attributable usage. It retains conflicting evidence and accepts late usage against the original attempt. Expiry alone never returns funds. A confirmed overage stays on the books and freezes new spending.

This PR adds a trusted Run Store adapter. It exposes no new client endpoint. The existing scripted worker does not send paid requests through it. M2d owns the metered upstream. M2f owns replacement, attempt limits, and failure classification. M2g owns live fault validation. The tests run on one machine with one worker, private PostgreSQL, and scripted receipts. No provider or trainer runs.

[ADR-0019](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md) · [ADR-0021](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md) · [ADR-0023](https://github.com/RISE-X-Lab/SPROUT/blob/e9f3725277834cfe821daa281c03494eafd279c0/docs/decisions/0023-one-machine-validation.md)

![Two concurrent conversions on one budget](context.svg)

## Invariants

1. Lock the account in the claim or dispatch transaction. Keep confirmed plus pending plus the increase within the limit.
2. Freeze decimal USD prices per disjoint unit. Require input, maximum output, and all additional dimensions.
3. Use a new call ID for each real forward. Keep one row per attempt and call ID. Replays cannot authorize another send.
4. Ignore aggregate totals, raw and tap events, and unpriced route estimates. Keep unknown charges pending.
5. A dispute preserves the current booking and protects the difference up to the larger exposure. Only observed, priced evidence can resolve it.
6. Release only an unconverted hold. Booking a confirmed excess never truncates the charge.

![Lease, expiry, late settlement and future training](flow.svg)

## Quick Demo

Run from the repository root on Linux as an unprivileged user. Use Python 3.12 with `.[harbor,dev]` and `sprout_ext/requirements.txt` installed. Put PostgreSQL 16 server tools on `PATH`. No provider credentials or existing database are needed. Each case creates its own private cluster and packs `tests/fixtures/harbor/shell-task`. The synthetic limit is 1 USD. Each initial hold is 0.30 USD.

```bash
python3 -m pytest -q -s tests/extension/test_accounting.py::test_concurrent
python3 -m pytest -q -s tests/extension/test_accounting.py::test_receipts
python3 -m pytest -q -s tests/extension/test_accounting.py::test_unknown_and_late
```

```text
confirmed=0 pending=0.900 available=0.100 frozen=False
connections=2 holds=0.60 requests=2 admitted=1 denied=1  <-- new: one conversion fits

confirmed=0.370 pending=0 available=0.630 frozen=False
call 1=0.12 2=0.13 3=0.12 distinct=3 duplicates=3  <-- new: equal charges on distinct calls count

confirmed=0 pending=0.300 available=0.700 frozen=False
confirmed=0.15 pending=0.300 available=0.550 frozen=False
confirmed=0.250 pending=0 available=0.750 frozen=False
expired pending=0.30 sealed surrogate=0.15 original late=0.10  <-- new: charge the original attempt
```

Each command passed once with exit 0. The `<-- new:` notes are annotations. Only pytest progress and timings are omitted. Amounts are synthetic US dollars (USD). “Surrogate” means a second sealed task. This case tests late attribution independently of same-task winner selection. The concurrency case uses two database connections under the same worker.

![Inputs and independent charge sum](input.svg)

## Integration

`Leases._on_claim` is the only change outside the ledger, tests, and evidence. The existing eligibility predicate runs before the attempt ID exists. The private hook runs after a new lease is inserted and before commit. The base hook does nothing. `FundedLeases` uses it to attach a hold. A failed hold rolls back the lease. A claim replay bypasses the hook.

Use the same `Store` and authenticated `Service` as the root lease path. Install the submission and lease tables first. The trusted caller supplies `admit`, the eligibility predicate, and an enforceable ceiling for each attempt. This example shows the adapter boundary with decimal prices per unit.

```python
from decimal import Decimal
from sprout_ext.ledger import FundedLeases, Ledger, Receipt

book = Ledger(store, budget_id)
book.open(experiment, Decimal("1"), {"input": Decimal(".01"), "output": Decimal(".02")})
leases = FundedLeases(service, admit, book, lambda lease: {"input": 10, "output": 10})
grant = leases.claim(bearer, experiment, task_id, request_id)
if grant and leases.reserve(bearer, grant.lease, call_id, {"input": 10, "output": 10}):
    # A scripted receipt stands in for a response to this one forward.
    book.settle(grant.lease.attempt, call_id, Receipt("provider", Decimal(".12")))
    print(book.balance())
```

Use `entries(attempt)` for bounds, reserved amount, actual, pending amount, receipt source, units, request ID, and conflicting observations. The meter must supply all billable categories as disjoint counts. Split cached input from ordinary input and reasoning from ordinary output when priced separately. Use `Receipt("unknown")` when no charge can be attributed. A gateway fallback of zero cannot substitute for a confirmed provider amount.

Use `release_unused` during live closure or `reconcile_unused` after expiry or sealing. Both require an unconverted hold. Neither clears a reserved forward. A trusted reconciler can select an existing priced observation with `reconcile`. Do not retry an ambiguous send with a fresh ID. The adapter counts authorizations and has no visibility into network delivery.

## Verification

[Reproduce](verification.md#reproduce) · [Red and green checks](checks.md)

[01 Convert once](verification.md#01-convert-once) · [02 Exhaustion](verification.md#02-exhaustion) · [03 Missing output](verification.md#03-missing-output) · [04 Missing input](verification.md#04-missing-input)

[05 Missing dimension](verification.md#05-missing-dimension) · [06 Negative count](verification.md#06-negative-count) · [07 Float count](verification.md#07-float-count) · [08 Empty ceiling](verification.md#08-empty-ceiling)

[09 Nonfinite count](verification.md#09-nonfinite-count) · [10 Frozen tariff](verification.md#10-frozen-tariff) · [11 Distinct charges](verification.md#11-distinct-charges) · [12 Conflict](verification.md#12-conflict)

[13 Child total](verification.md#13-child-total) · [14 Cumulative usage](verification.md#14-cumulative-usage) · [15 Raw event](verification.md#15-raw-event) · [16 Tap event](verification.md#16-tap-event)

[17 Unknown zero](verification.md#17-unknown-zero) · [18 Late usage](verification.md#18-late-usage) · [19 Overage](verification.md#19-overage) · [20 Local insertion](verification.md#20-local-insertion)

[21 Unresolved forward](verification.md#21-unresolved-forward) · [22 Concurrent conversions](verification.md#22-concurrent-conversions) · [23 Store outage](verification.md#23-store-outage) · [24 Exact amounts](verification.md#24-exact-amounts)

[25 Expired hold](verification.md#25-expired-hold) · [26 Provider identity](verification.md#26-provider-identity) · [27 Smaller request](verification.md#27-smaller-request)

## Progress

- [x] Bind funding to claim and reserve each additional forward.
- [x] Verify decimal arithmetic, concurrent reservations, and receipt reconciliation in 27 isolated cases.
- [ ] Metering, retry policy, and live fault evidence remain in M2d, M2f, and M2g.
