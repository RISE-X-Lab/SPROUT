# ADR-0003: Optional Multi-Host Extension (`src/sprout_ext`) and PostgreSQL Store

Status: Accepted · Date: 2026-12-26

## Decision

Multi-host experiment orchestration lives in `src/sprout_ext/` as an optional extra (`pip install -e '.[ext]'`) backed by PostgreSQL (`psycopg` + `psycopg-pool`). It provides:

- Fenced worker leases, heartbeats, cancellation, and handback (`leases.py`, `worker.py`, `runtime.py`).
- Deduplicated image caching, btrfs space admission, pinning, and bounded cache reclamation (`cache.py`, `capacity.py`, `reclaim.py`).
- Incremental trajectory upload, offline export, and cross-host parent proofs (`history.py`, `parents.py`).
- Upfront call-budget reservation and late-receipt reconciliation (`ledger.py`, `meter.py`).

## Consequences

- Core remains completely independent of PostgreSQL and multi-host semantics.
- All extension HTTP traffic is confined to `client.py` and `meter.py`; host-local storage helpers (`cache.py`, `capacity.py`, `inputs.py`, `reclaim.py`) never execute SQL directly.
- Extension tests run against a real local PostgreSQL instance in CI, with live Podman + btrfs acceptance validated on dedicated Linux hardware.
- Enforced by `gate/checks/arch_guards.py` and `tests/extension/`.
