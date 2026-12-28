# Rule Index

Maps repository paths to the architecture rules, ADRs, and PR risk tiers that govern them.

Before editing files, query the rules that apply to your target paths:

```bash
python3 gate/rules.py for <path1> <path2>
```

Before opening a PR, query every rule triggered by your branch diff:

```bash
python3 gate/rules.py changed
```

CI checks that every path pattern and linked document in this table stays valid (`gate/checks/dev_docs_contract.py`).

## Path-to-Rule Mapping

| Path Pattern | Risk Tier | Read Before Editing | Required Checks |
| --- | --- | --- | --- |
| `src/sprout_sandbox/**` | `touches:core` | [ARCHITECTURE.md](ARCHITECTURE.md), [ADR-0001](decisions/0001-minimal-core-and-layering.md) | `./gate/run.sh`, `python3 -m pytest -q tests/sprout_sandbox tests/repo` |
| `src/sprout/gateway/**` | `touches:security-billing` | [ARCHITECTURE.md](ARCHITECTURE.md), [ADR-0002](decisions/0002-harbor-per-step-snapshot-and-resume.md) | `./gate/run.sh`, `python3 -m pytest -q tests/gateway tests/repo` |
| `src/sprout/harbor/**` | `touches:core` | [HARBOR_PLUGIN.md](HARBOR_PLUGIN.md), [ADR-0002](decisions/0002-harbor-per-step-snapshot-and-resume.md) | `./gate/run.sh`, `python3 -m pytest -q tests/harbor tests/repo` |
| `src/sprout/api/**` | `touches:core` | [ARCHITECTURE.md](ARCHITECTURE.md), [ADR-0001](decisions/0001-minimal-core-and-layering.md) | `./gate/run.sh`, `python3 -m pytest -q tests/api tests/repo` |
| `src/sprout/cli/**` | `touches:core` | [ARCHITECTURE.md](ARCHITECTURE.md), [HARBOR_PLUGIN.md](HARBOR_PLUGIN.md) | `./gate/run.sh`, `python3 -m pytest -q tests/cli tests/repo` |
| `src/sprout/_run/**` | `touches:core` | [ARCHITECTURE.md](ARCHITECTURE.md), [ADR-0002](decisions/0002-harbor-per-step-snapshot-and-resume.md) | `./gate/run.sh`, `python3 -m pytest -q tests/run tests/repo` |
| `src/sprout_ext/core/schema.py` | `touches:schema` | [ARCHITECTURE.md](ARCHITECTURE.md), [ADR-0003](decisions/0003-multi-host-extension-and-postgresql-store.md) | `./gate/run.sh`, `python3 -m pytest -q tests/extension` |
| `src/sprout_ext/coord/store.py` | `touches:schema` | [ARCHITECTURE.md](ARCHITECTURE.md), [ADR-0003](decisions/0003-multi-host-extension-and-postgresql-store.md) | `./gate/run.sh`, `python3 -m pytest -q tests/extension` |
| `src/sprout_ext/coord/leases.py` | `touches:schema` | [ARCHITECTURE.md](ARCHITECTURE.md), [ADR-0003](decisions/0003-multi-host-extension-and-postgresql-store.md) | `./gate/run.sh`, `python3 -m pytest -q tests/extension` |
| `src/sprout_ext/coord/ledger.py` | `touches:security-billing` | [ARCHITECTURE.md](ARCHITECTURE.md), [ADR-0003](decisions/0003-multi-host-extension-and-postgresql-store.md) | `./gate/run.sh`, `python3 -m pytest -q tests/extension/test_accounting.py` |
| `src/sprout_ext/rl/meter.py` | `touches:security-billing` | [ARCHITECTURE.md](ARCHITECTURE.md), [ADR-0004](decisions/0004-async-rl-sampling-and-comparable-policy-steps.md) | `./gate/run.sh`, `python3 -m pytest -q tests/extension/test_accounting.py tests/extension/test_live_worker.py` |
| `src/sprout_ext/rl/policy.py` | `touches:schema` | [EXTENSION.md](EXTENSION.md), [ADR-0004](decisions/0004-async-rl-sampling-and-comparable-policy-steps.md) | `./gate/run.sh`, `python3 -m pytest -q tests/extension/test_policy.py` |
| `src/sprout_ext/rl/sampling.py` | `touches:schema` | [EXTENSION.md](EXTENSION.md), [ADR-0004](decisions/0004-async-rl-sampling-and-comparable-policy-steps.md) | `./gate/run.sh`, `python3 -m pytest -q tests/extension/test_sampling.py` |
| `src/sprout_ext/k8s/**` | `touches:extension` | [EXTENSION.md](EXTENSION.md), [ARCHITECTURE.md](ARCHITECTURE.md), [ADR-0005](decisions/0005-k8s-xfs-chunked-snapshots.md) | `./gate/run.sh`, `python3 -m pytest -q tests/k8s tests/ops/test_k8s_snapshots.py tests/repo` |
| `src/sprout_ext/**` | `touches:extension` | [EXTENSION.md](EXTENSION.md), [ARCHITECTURE.md](ARCHITECTURE.md) | `./gate/run.sh`, `python3 -m pytest -q tests/extension tests/repo` |
| `gate/**` | `touches:gate` | [../gate/README.md](../gate/README.md), [ARCHITECTURE.md](ARCHITECTURE.md) | `./gate/run.sh`, `python3 -m pytest -q tests/ops/test_gate.py` |
| `.github/**` | `touches:gate` | [../AGENTS.md](../AGENTS.md), [../REVIEW.md](../REVIEW.md) | `./gate/run.sh` |
| `pyproject.toml` | `touches:core` | [ARCHITECTURE.md](ARCHITECTURE.md), [ADR-0001](decisions/0001-minimal-core-and-layering.md) | `./gate/run.sh`, `python3 -m pytest -q tests/packaging tests/repo` |
| `docs/**` | `touches:docs-only` | [../gate/README.md](../gate/README.md) | `./gate/run.sh`, `python3 -m pytest -q tests/repo/test_docs.py` |
