# gate

The gates are the repository checks that each commit must pass. Each gate is an executable file in
`gate/checks/`. `gate/run.sh` runs all of them, and the pre-commit hook and CI run `gate/run.sh`.
Read this page when a gate rejects your commit, or when you add a gate.

## Set up the gates

Do these steps one time in each clone, from the repository root:

1. Install the package with its development tools: `pip install -e '.[ext,dev]'`. This installs
   `ruff`, `mypy`, and the optional extension dependencies.
2. Put `shellcheck` on `PATH`.
3. Enable the hook: `git config core.hooksPath gate/hooks`.

Each Python gate runs with the `python3` on `PATH`. Activate your virtual environment before
committing or running `./gate/run.sh`.

## Run the gates and rule lookup

To query which governance docs and risk tiers govern a set of files:

```bash
python3 gate/rules.py for <path1> <path2>
python3 gate/rules.py changed
```

To run all gates, run `./gate/run.sh`. To run one gate, run its file directly (for example,
`gate/checks/arch_guards.py`).

`run.sh` runs every executable file in `gate/checks/` from the repository root, fails if any gate
is non-executable or exits non-zero, and prints a summary of all failures in one pass.

The CI workflow `.github/workflows/ci.yml` runs `./gate/run.sh` on:

| Event | Branches |
| --- | --- |
| push | `main`, `dev`, `refactor`, `feat/**` |
| pull request | `main`, `dev`, `refactor`, `feat/**` |
| merge_group | GitHub Merge Queue |

## The gates

| Gate | Rejects | Exit codes |
| --- | --- | --- |
| `arch_guards.py` | Package layering inversions, circular imports in `src/sprout_ext/`, scattered SQL DDL outside `core/schema.py`, private Core symbol imports, bypassed HTTP/SQL boundaries, bare/silent broad `except`, literal credentials, or public IPv4 literals. | 0 pass, 1 finding |
| `comment_length.py` | A docstring or comment run over its line limit. | 0 pass, 1 finding |
| `dev_docs_contract.py` | Missing `AGENTS.md`/`REVIEW.md`/`docs/RULE_INDEX.md`, stale rule globs, broken governance links, or missing PR template sections. | 0 pass, 1 finding |
| `doc_length.py` | A tracked markdown document of more than 800 lines. | 0 pass, 1 finding |
| `docs_layout.py` | An image outside `docs/figures/`, an unreferenced image, a non-markdown file in `docs/`, or a doc not linked from `README.md` / `docs/decisions/README.md`. | 0 pass, 1 finding |
| `lint.py` | A finding of `ruff` or `shellcheck`. | 0 pass, 1 finding, 2 tool missing |
| `no_host_paths.py` | A `/home/<user>` or `/Users/<user>` path in a tracked text file. | 0 pass, 1 finding |
| `src_layout.py` | A package under `src/` exceeding depth/file limits (respecting ratchet baselines), non-Python files in `src/`, or files over 1000 lines. | 0 pass, 1 finding |
| `test_hygiene.py` | New undocumented `sleep()` calls or direct `src/` reads in tests above ratchet baselines. | 0 pass, 1 finding |
| `type_hints.py` | Any error reported by `mypy` (`strict = true` across `src/sprout`, `src/sprout_sandbox`, `src/sprout_ext`). | 0 pass, mypy exit code, 2 missing |

## Ratchet baselines (`gate/baselines/`)

Legacy counts that should only decrease over time are recorded in JSON baselines:

- `gate/baselines/test_hygiene.json` — per-file `real_waits` and `source_reads` ceilings.

Architecture guards (`arch_guards.py`) and source layout (`src_layout.py`) currently carry zero
ratchet debt. A PR that increases any ratcheted count fails CI; when you fix an existing site,
lower its baseline entry in the same PR.

## Add a gate

1. Write the check as an executable file in `gate/checks/`.
2. Exit 0 on pass, 1 on findings (printed to stderr), and 2 on a missing external tool.
3. Add unit tests for the check in `tests/ops/test_gate.py`.
4. Run `./gate/run.sh` and update this page.
