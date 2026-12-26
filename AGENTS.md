# AGENTS.md

Working rules for contributors and coding agents on `RISE-X-Lab/SPROUT`.

## Repository Map

- `src/sprout/` — SPROUT Core: Harbor adapter (`harbor/`), HTTP gateway (`gateway/`), run journal/export (`_run/`), public async Python API (`api/`), and CLI (`cli/`).
- `src/sprout_sandbox/` — Rootless Podman and btrfs snapshot primitives. Lowest runtime layer.
- `src/sprout_ext/` — Optional multi-host extension: PostgreSQL store/leases/ledger, metered model proxy, capacity/cache/reclaim, search isolation, and async RL sampling.
- `gate/` — Executable repository checks (`gate/checks/*`) run by `./gate/run.sh`, plus `gate/rules.py` and ratchet baselines in `gate/baselines/`.
- `ops/` — Host setup scripts (`setup_podman.sh`, `btrfs_store.sh`), benchmarking, and Harbor upstream contract checks.
- `tests/` — Layered unit, repo-contract, packaging, and extension tests (`tests/extension/` runs against real local PostgreSQL when available).
- `docs/` — Product/architecture references (`ARCHITECTURE.md`, `RULE_INDEX.md`, `HARBOR_PLUGIN.md`, `EXTENSION.md`) and active ADRs (`docs/decisions/`).

## Before Editing

1. Look up the rules and risk tier for every path you plan to touch:

   ```bash
   python3 gate/rules.py for <path1> <path2>
   ```

2. Read [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) before changing package boundaries, DB schema, metering/gateway code, or sandbox isolation.

## Before Submitting a PR

Run the full local gate suite and targeted tests:

```bash
python3 gate/rules.py changed
./gate/run.sh
python3 -m pytest -q
```

Use the PR template in [.github/pull_request_template.md](.github/pull_request_template.md) (`What Changed`, `Verification`, `Risk`) and check [REVIEW.md](REVIEW.md) for what reviewers will verify.

## Hard Redlines

- **Never skip or weaken gates** (`./gate/run.sh`, `mypy --strict`, `ruff`, `arch_guards`, `test_hygiene`) to make a PR pass.
- **Core never depends on Extension**: `src/sprout/` and `src/sprout_sandbox/` must never import `sprout_ext` or `psycopg`.
- **Zero unbudgeted external calls or paid APIs in tests**: tests must use fakes/loopback servers or explicit offline fixtures unless explicitly approved.
- **No host leaks or credentials**: never commit `/home/<user>` paths, machine IPs/hostnames, API keys, or tokens.
- **No one-off evidence dumps in `docs/`**: keep verification reproducible via `tests/` and concise PR summaries, not committed log directories.
- **Merge hygiene**: never merge integration branches into `main` without explicit maintainer approval.
