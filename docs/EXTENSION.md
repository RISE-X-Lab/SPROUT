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

| Subpackage | Modules in `src/sprout_ext/` | Responsibility |
| --- | --- | --- |
| **CLI Entrypoint** | `__main__.py` | `python3 -m sprout_ext` worker CLI entrypoint. |
| **Core (`core/`)** | `core/schema.py`, `core/contracts.py`, `core/recovery.py` | Single PostgreSQL DDL owner, shared zero-cycle data models (`Task`, `Evidence`, `Result`), and funded lease recovery. |
| **Coordination (`coord/`)** | `coord/store.py`, `coord/service.py`, `coord/leases.py`, `coord/ledger.py`, `coord/client.py` | PostgreSQL pool, coordinator auth service, fenced leases, budget ledger, and isolated strategy HTTP client. |
| **Host Runtime (`host/`)** | `host/worker.py`, `host/runtime.py`, `host/inputs.py`, `host/cache.py`, `host/capacity.py`, `host/reclaim.py`, `host/parent_inspect.py`, `host/parents.py` | Worker loop, Harbor task input staging, image pull deduplication, btrfs space admission/reclamation, and parent snapshot proofs. |
| **Async RL (`rl/`)** | `rl/history.py`, `rl/meter.py`, `rl/policy.py`, `rl/search.py`, `rl/sampling.py`, `rl/trainer.py` | Trajectory upload/export, metered forwarding with token IDs/logprobs, policy rescoring, per-search isolation, and idempotent trainer delivery. |

## Key Operational Guarantees

- **Fenced execution**: every attempt is protected by a monotonic lease token; stale workers cannot overwrite newer state after timeout or cancellation.
- **Budget safety**: upstream model calls and prefill rescoring flow through `rl/meter.py` and `coord/ledger.py`; cancelled runs stop forwarding and leave zero unsettled reservations.
- **Immutable deliveries**: once a trajectory sample is delivered to a trainer consumer, rescoring or replay never mutates historical deliveries, and inserted messages remain marked `inserted`.
- **Single-machine & multi-host parity**: all PostgreSQL tests run locally against a real temporary PostgreSQL cluster (`initdb` / `pg_ctl`), and live worker verification uses rootless Podman + btrfs.

## Running Extension Tests

With PostgreSQL server binaries (`initdb`, `pg_ctl`) on `PATH` and `.[ext,dev]` installed:

```bash
python3 -m pytest -q tests/extension
```

See [ARCHITECTURE.md](ARCHITECTURE.md) for enforced import/network/SQL boundaries and [decisions/0003-multi-host-extension-and-postgresql-store.md](decisions/0003-multi-host-extension-and-postgresql-store.md) for the design rationale.
