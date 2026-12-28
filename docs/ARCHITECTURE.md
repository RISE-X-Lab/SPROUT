# SPROUT Architecture & Invariants

This document defines SPROUT's product boundaries, module ownership, and enforceable architecture invariants. Every invariant here is either enforced mechanically by `./gate/run.sh` and `tests/repo/`, or checked during high-risk review per [REVIEW.md](../REVIEW.md).

## 1. Product Boundaries

| Layer | Package(s) | Responsibility | Hard Boundary |
| --- | --- | --- | --- |
| **Core** | `src/sprout/`, `src/sprout_sandbox/` | Single-host reproducible execution: Podman + btrfs per-step snapshots, Harbor adapter (`CheckpointableEnvironment` runtime contract), HTTP gateway, offline `SnapshotStore` contract/registry (`sprout.snapshot_stores`), resume/injection, raw export, CLI & public async API. | Zero database or cluster dependencies (`harbor==0.22.0` + `httpx` only). Never imports `sprout_ext` or `psycopg`; never dynamically imports journal backend strings. |
| **Extension** | `src/sprout_ext/` | Multi-host experiment coordination, PostgreSQL run store, fenced leases, budget metering, image/disk capacity management, per-search isolation, and async RL trajectory sampling. | Optional extra (`pip install -e '.[ext]'`). Depends downward on Core; never imports `sprout.cli`. |
| **Researcher** | External callers | Search algorithms, reward design, model serving, and RL optimizer/training loops. | Interacts via `sprout` async API or `sprout_ext` client/service interfaces; SPROUT never hardcodes training algorithms. |

## 2. Dependency Direction

```text
  src/sprout_ext          (optional multi-host & async RL layer)
        |
        v
  src/sprout              (cli -> sprout -> api -> harbor -> gateway -> _run)
        |
        v
  src/sprout_sandbox      (rootless Podman + btrfs primitives)
```

Strict import boundaries (enforced by `gate/checks/arch_guards.py` and `tests/repo/test_layering.py`):

- `src/sprout_sandbox/` imports no other SPROUT package.
- `src/sprout/` layers only import layers below them (`_run`, `gateway`, `harbor`, `api`, `sprout`, `cli`) and never import `sprout_ext` or `psycopg`.
- `src/sprout_ext/` never imports `sprout.cli`.
- Within `src/sprout_ext/`, modules are grouped into five domain subpackages (`core/`, `coord/`, `host/`, `rl/`, and the database-free Kubernetes backend `k8s/`).
- `src/sprout_ext/k8s/` never imports `psycopg` or `sprout_ext.{core,coord,host,rl}` (single-trial Kubernetes execution needs no PostgreSQL).
- Within `src/sprout_ext/`, only `coord/client.py`, `rl/meter.py`, and `k8s/transport.py` may import HTTP client libraries (`httpx`, `urllib.request`, `requests`, `aiohttp`, `http.client`), preventing workers or schedulers from bypassing metered/authorized network paths.
- Within `src/sprout_ext/`, host-local helpers (`host/cache.py`, `host/capacity.py`, `host/inputs.py`, `host/parent_inspect.py`, `host/reclaim.py`, `__main__.py`) never execute SQL statements directly.

## 3. Enforceable Invariants

| Invariant | Enforcement |
| --- | --- |
| Core stays free of `sprout_ext` and `psycopg` | `gate/checks/arch_guards.py` (`core_no_ext_imports`, `core_no_psycopg`), `tests/repo/test_layering.py` |
| `sprout_sandbox` stays independent of `sprout` | `gate/checks/arch_guards.py` (`sandbox_no_sprout_imports`), `tests/repo/test_layering.py` |
| Extension never imports `sprout.cli` or private `_` Core symbols | `gate/checks/arch_guards.py` (`ext_no_cli_imports`, `ext_no_core_private_imports`) |
| `src/sprout_ext/` internal imports form a strict DAG (zero cycles) | `gate/checks/arch_guards.py` (`no_ext_import_cycles`) |
| All `src/sprout_ext/` PostgreSQL DDL lives only in `src/sprout_ext/core/schema.py` | `gate/checks/arch_guards.py` (`single_schema_owner`) |
| `src/sprout_ext/k8s/` stays free of `psycopg` and PG extension subpackages | `gate/checks/arch_guards.py` (`k8s_no_psycopg`, `k8s_no_pg_ext_imports`), `tests/repo/test_layering.py` |
| Extension HTTP calls stay in `coord/client.py`, `rl/meter.py`, or `k8s/transport.py` | `gate/checks/arch_guards.py` (`ext_network_boundary`) |
| Host-local helpers do not execute SQL | `gate/checks/arch_guards.py` (`ext_host_helpers_no_sql`) |
| No bare `except:` or silent `except Exception: pass` | `gate/checks/arch_guards.py` (`no_bare_except`, `no_silent_broad_except`) |
| No hardcoded provider keys, non-loopback prod URLs, or `/home/<user>` paths | `gate/checks/arch_guards.py`, `gate/checks/no_host_paths.py`, `tests/repo/test_hygiene.py` |
| No undocumented `sleep()` or brittle source-text assertions in new tests | `gate/checks/test_hygiene.py` (ratchet baseline) |
| Pure-Python Core wheel installs without Go or `psycopg` | `tests/packaging/test_wheel.py`, `tests/repo/test_packaging.py` |
| Failed snapshot never reuses an earlier snapshot ID | `tests/harbor/test_checkpointing.py` |
| Delivered RL trajectories stay immutable on rescore; inserted turns keep `inserted` | `tests/extension/test_policy.py`, `tests/extension/test_sampling.py` |
| Budget reservations, leases, and consumer ACKs are idempotent under retries/fencing | `tests/extension/test_accounting.py`, `tests/extension/test_fencing.py`, `tests/extension/test_claims.py` |

## 4. Risk-Tiered Review & Merge Policy

PR governance (`.github/workflows/pr-governance.yml` and [RULE_INDEX.md](RULE_INDEX.md)) classifies changes by touched path:

- **Low risk (`touches:docs-only`, tests, isolated bugfixes)**: pass CI + `./gate/run.sh` + lightweight review.
- **High risk (`touches:core`, `touches:schema`, `touches:security-billing`, `touches:gate`)**: require explicit invariant check and independent reproduction review before merge.
- **Boundary changes (modifying Core/Extension ownership or deleting an invariant)**: require an ADR update in [decisions/](decisions/README.md) and maintainer sign-off.
