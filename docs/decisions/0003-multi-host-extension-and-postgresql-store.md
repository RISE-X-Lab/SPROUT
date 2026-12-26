# ADR-0003: Optional Multi-Host Extension (`src/sprout_ext`) and PostgreSQL Store

Status: Accepted · Date: 2026-12-26

## Decision

Multi-host experiment orchestration lives in `src/sprout_ext/` as an optional extra (`pip install -e '.[ext]'`) backed by PostgreSQL (`psycopg` + `psycopg-pool`). It provides:

- Shared schema and zero-cycle contracts (`core/schema.py`, `core/contracts.py`, `core/recovery.py`).
- Coordination store, auth, fenced leases, and budget ledger (`coord/store.py`, `coord/service.py`, `coord/leases.py`, `coord/ledger.py`, `coord/client.py`).
- Host worker runtime, image cache, btrfs capacity/reclamation, and parent proofs (`host/worker.py`, `host/runtime.py`, `host/cache.py`, `host/capacity.py`, `host/reclaim.py`, `host/parent_inspect.py`, `host/parents.py`).
- Incremental trajectory upload, offline export, and metered forwarding (`rl/history.py`, `rl/meter.py`).

## Consequences

- Core remains completely independent of PostgreSQL and multi-host semantics.
- All extension HTTP traffic is confined to `coord/client.py` and `rl/meter.py`; host-local helpers (`host/cache.py`, `host/capacity.py`, `host/inputs.py`, `host/parent_inspect.py`, `host/reclaim.py`) never execute SQL directly.
- Extension tests run against a real local PostgreSQL instance in CI, with live Podman + btrfs acceptance validated on dedicated Linux hardware.
- Enforced by `gate/checks/arch_guards.py` and `tests/extension/`.
