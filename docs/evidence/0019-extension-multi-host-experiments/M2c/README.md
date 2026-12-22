# UC-5 / C7 · Call budgets and receipt disputes

## What Changed

A researcher can see confirmed cost, pending exposure, available funds and the number of reserved calls per attempt. Trial totals can include earlier steps. The Python adapter `sprout_ext.ledger` instead charges individual forwards at reported amounts or frozen rates.

On the reviewed revision, retrying a lost decision could clear a later dispute. That made a 0.85 request appear affordable on a 1.00 limit. Now `Ledger.reconcile` checks the evidence revision under the same account lock as spending. A retry at revision 2 can confirm its own 0.12 decision. It leaves the revision 3 dispute open, protects 0.18 pending, and keeps the 0.85 request blocked.

`FundedLeases.claim` attaches an initial hold to the new lease. `reserve` converts that hold or funds the next call. Only a fresh `True` from `reserve` authorizes a send. Missing bounds, exhaustion, lease loss, and store errors stop dispatch. A budget refusal has `retryable=False`. `Ledger.settle` retains late receipts under their original attempt and freezes new spending on a confirmed overage.

These server-side Python operations use private PostgreSQL and scripted receipts on one machine. M2d owns the metered route, M2f owns retry classification and same-task winner selection, and M2g owns live fault evidence. No provider, paid dispatch, or trainer runs here.

[ADR-0019](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md) · [ADR-0021](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md) · [ADR-0023](https://github.com/RISE-X-Lab/SPROUT/blob/e9f3725277834cfe821daa281c03494eafd279c0/docs/decisions/0023-one-machine-validation.md)

![A late dispute keeps its pending amount after the earlier decision retries](context.svg)

## Invariants

1. Under the account lock, check confirmed plus all pending holds and calls plus the new exposure. Count only the increase on conversion.
2. Freeze decimal USD rates and require bounds for input, maximum output, and all other priced units.
3. Keep one financial row per attempt and call. Append each distinct receipt once. Ignore inherited totals, cumulative reports, raw and tap events, and unpriced route estimates.
4. Record at most one selection per call and reviewed revision. Replaying a decision never changes a newer dispute.
5. Only an unconverted hold can be released. Unknown cost stays pending. Inserted local replies cost zero.
6. Record a confirmed excess in full and freeze further spending.

![Claim, expiry, late usage and future training](flow.svg)

## Quick Demo

From the repository root use Python 3.12 with `.[harbor,dev]`, `sprout_ext/requirements.txt`, and PostgreSQL 16 tools on `PATH`. Run unprivileged on Linux without provider credentials. Each command creates a private cluster, packs `tests/fixtures/harbor/shell-task` and reserves 0.30 on a synthetic 1.00 limit. The first two cases inject 0.10, 0.12 and 0.29 observations. The third changes the provider reference instead of the amount.

```bash
python3 -m pytest -q -s tests/extension/test_accounting.py::test_lost_reply
python3 -m pytest -q -s tests/extension/test_accounting.py::test_versioned_acknowledgement
python3 -m pytest -q -s 'tests/extension/test_accounting.py::test_interleaved_dispute[ack-identity]'
```

```text
confirmed=0.12 pending=0.180 available=0.700 frozen=False
old replay changed=False pending=0.180 available=0.700 denied 0.85=True  <-- new: refusal survives retry
confirmed=0.12 pending=0.180 available=0.700 frozen=False

restart revision=2 first=True replay=True pending=0.18 available=0.70  <-- new: durable acknowledgement
revision=3 confirmed=0.29 pending=0 old and current acknowledgements stable

identity connections=2 conflict True pending 0.180 retry result True  <-- new: newer dispute survives
confirmed=0.12 pending=0.180 available=0.700 frozen=False
```

Each command passed once and exited 0. The `<-- new:` notes are annotations. Pytest dots and timings are omitted. Amounts are synthetic US dollars (USD). `changed` reports a new write. A versioned `True` acknowledges a decision on that revision only. Read `entries` and `balance` for current state.

![Disjoint units and independently summed receipts](input.svg)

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

### Retry a decision safely

Call `book.open` during provisioning to create the decision table, including when upgrading an earlier fixture database. Before adjudication, read the entry and keep its revision with the chosen receipt. The revision is the length of the append-only, deduplicated evidence list. Retries must reuse the reviewed revision. Reading a newer version and blindly reissuing an old choice would authorize a different decision.

```python
row = next(item for item in book.entries(attempt) if item.call_id == call_id)
# After reviewing every receipt in row.evidence, retain this tuple for retries.
decision = (attempt, call_id, selected_receipt, row.revision)
attempt, call_id, selected, reviewed = decision
accepted = book.reconcile(attempt, call_id, selected, revision=reviewed)
```

The account lock serializes receipt ingestion and adjudication. `ledger_decisions` stores the selected receipt position per attempt, call and revision in the settlement transaction. A matching retry returns the original success even after a database restart. A competing selection or an uncommitted stale decision returns `False`. A fresh review may select any priced observation.

The original three-argument form reports only whether it wrote a decision. It binds the selection to the revision that first introduced that receipt, so it cannot choose an older observation from a newer set. Pass `revision=` for that choice or for a durable acknowledgement. The [earlier charge case](verification.md#37-earlier-high-charge) demonstrates both forms.

## Verification

[Reproduce](verification.md#reproduce) · [Red and green checks](checks.md)

[01 Convert once](verification.md#01-convert-once) · [02 Exhaustion](verification.md#02-exhaustion) · [03 Missing output](verification.md#03-missing-output) · [04 Missing input](verification.md#04-missing-input)

[05 Missing dimension](verification.md#05-missing-dimension) · [06 Negative count](verification.md#06-negative-count) · [07 Float count](verification.md#07-float-count) · [08 Empty ceiling](verification.md#08-empty-ceiling)

[09 Nonfinite count](verification.md#09-nonfinite-count) · [10 Frozen tariff](verification.md#10-frozen-tariff) · [11 Distinct charges](verification.md#11-distinct-charges) · [12 Conflict](verification.md#12-conflict)

[13 Child total](verification.md#13-child-total) · [14 Cumulative usage](verification.md#14-cumulative-usage) · [15 Raw event](verification.md#15-raw-event) · [16 Tap event](verification.md#16-tap-event)

[17 Unknown zero](verification.md#17-unknown-zero) · [18 Late usage](verification.md#18-late-usage) · [19 Overage](verification.md#19-overage) · [20 Local insertion](verification.md#20-local-insertion)

[21 Unresolved forward](verification.md#21-unresolved-forward) · [22 Concurrent conversions](verification.md#22-concurrent-conversions) · [23 Store outage](verification.md#23-store-outage) · [24 Exact amounts](verification.md#24-exact-amounts)

[25 Expired hold](verification.md#25-expired-hold) · [26 Provider identity](verification.md#26-provider-identity) · [27 Smaller request](verification.md#27-smaller-request) · [28 F1 lost reply](verification.md#28-f1-lost-reply)

[29 Amount race](verification.md#29-amount-race) · [30 Identity race](verification.md#30-identity-race) · [31 Amount acknowledgement](verification.md#31-amount-acknowledgement) · [32 Identity acknowledgement](verification.md#32-identity-acknowledgement)

[33 Restart and retry](verification.md#33-restart-and-retry) · [34 Hold guards](verification.md#34-hold-guards) · [35 Durable acknowledgement](verification.md#35-durable-acknowledgement) · [36 Uncommitted stale decision](verification.md#36-uncommitted-stale-decision)

[37 Earlier high charge](verification.md#37-earlier-high-charge)

## Progress

- [x] Reserve each call and verify the original 27 accounting cases.
- [x] Reproduce the lost reply and test 10 additional cases, including two connections and a database restart.
- [ ] Metering, retry policy, and live fault evidence remain in M2d, M2f, and M2g.
