# ADR-0001: Minimal Pure-Python Core and Strict Downward Layering

Status: Accepted · Date: 2026-12-26

## Decision

SPROUT Core lives in `src/sprout/` and `src/sprout_sandbox/` as a pure-Python package with minimal runtime dependencies (`harbor==0.22.0` and `httpx`). It ships a single `sprout` CLI and a top-level async Python API (`run`, `list_snapshots`, `resume`, `export`, `sweep`) without requiring Go, PostgreSQL, or cluster infrastructure.

Dependencies inside `src/` flow strictly downward:

`sprout_ext` -> `sprout` (`cli` -> `sprout` -> `api` -> `harbor` -> `gateway` -> `_run`) -> `sprout_sandbox`.

## Consequences

- Single-host researchers install and run SPROUT Core with zero database setup.
- `src/sprout/` and `src/sprout_sandbox/` never import `sprout_ext` or `psycopg`.
- `sprout.cli` imports only the public `sprout` API (plus host diagnostics `doctor`/`reap`) so CLI startup stays fast and decoupled from Harbor internals.
- Enforced mechanically by `gate/checks/arch_guards.py`, `tests/repo/test_layering.py`, and `tests/packaging/test_wheel.py`.
