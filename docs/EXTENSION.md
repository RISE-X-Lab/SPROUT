# Multi-Host Extension (`src/sprout_ext`)

`src/sprout_ext` is SPROUT's optional multi-host coordination and async RL sampling layer. It builds strictly on top of SPROUT Core (`src/sprout` and `src/sprout_sandbox`) and uses PostgreSQL as the shared coordination store.

## Installation

Install the extension extra alongside SPROUT:

```bash
pip install -e '.[ext]'
```

Inspect the worker CLI entrypoint:

```bash
python3 -m sprout_ext --help
```

## Module Map

| Area | Modules in `src/sprout_ext/` | Responsibility |
| --- | --- | --- |
| **Core Schema & Contracts** | `core/schema.py`, `core/contracts.py`, `core/recovery.py` | Single PostgreSQL DDL owner, shared zero-cycle data models (`Task`, `Evidence`, `Result`), and funded lease recovery. |
| **Store & Service** | `store.py`, `service.py`, `client.py` | PostgreSQL connection pool, coordinator auth service, submissions, and isolated strategy endpoint. |
| **Worker & Leases** | `__main__.py`, `worker.py`, `runtime.py`, `leases.py`, `inputs.py` | Worker loop, attempt leasing, heartbeat/fencing, cancellation, and Harbor task input staging. |
| **Host Storage & Cache** | `cache.py`, `capacity.py`, `reclaim.py` | Local image pull deduplication, btrfs space admission/pinning, and bounded cache reclamation. |
| **History & Parents** | `history.py`, `parents.py` | Incremental trajectory upload, offline export, and parent-result proof for cross-host waiting/resume. |
| **Metering & Policy** | `ledger.py`, `meter.py`, `policy.py` | Budget reservation, late-receipt reconciliation, loopback/upstream forwarding, token-ID/logprob capture, and rescoring. |
| **Search & RL Sampling** | `search.py`, `sampling.py`, `trainer.py` | Per-search read isolation, frozen-baseline continuation, bounded-staleness filtering, and idempotent trainer delivery. |

## Key Operational Guarantees

- **Fenced execution**: every attempt is protected by a monotonic lease token; stale workers cannot overwrite newer state after timeout or cancellation.
- **Budget safety**: upstream model calls and prefill rescoring flow through `meter.py` and `ledger.py`; cancelled runs stop forwarding and leave zero unsettled reservations.
- **Immutable deliveries**: once a trajectory sample is delivered to a trainer consumer, rescoring or replay never mutates historical deliveries, and inserted messages remain marked `inserted`.
- **Single-machine & multi-host parity**: all PostgreSQL tests run locally against a real temporary PostgreSQL cluster (`initdb` / `pg_ctl`), and live worker verification uses rootless Podman + btrfs.

## Running Extension Tests

With PostgreSQL server binaries (`initdb`, `pg_ctl`) on `PATH` and `.[ext,dev]` installed:

```bash
python3 -m pytest -q tests/extension
```

See [ARCHITECTURE.md](ARCHITECTURE.md) for enforced import/network/SQL boundaries and [decisions/0003-multi-host-extension-and-postgresql-store.md](decisions/0003-multi-host-extension-and-postgresql-store.md) for the design rationale.
