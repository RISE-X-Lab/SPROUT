# Multi-Host Extension (`src/sprout_ext`)

`src/sprout_ext` is SPROUT's optional multi-host coordination and async RL trajectory sampling layer. It builds strictly on top of SPROUT Core (`src/sprout` and `src/sprout_sandbox`) and uses PostgreSQL as the shared coordination store.

```text
  External Search / Submitter
        │  submit(bundle, RootOptions)
        ▼
  PostgreSQL Run Store (src/sprout_ext/coord)
    • Scoped principals & sessions (submitter / worker / reader)
    • Fenced attempt leases & upfront budget ledger
    • Immutable trajectory history & sample requests
        │                                    │
        │ claim / heartbeat / upload         │ deliver / commit / confirm
        ▼                                    ▼
  Worker Host (src/sprout_ext/host)    External Trainer (src/sprout_ext/rl)
    • python3 -m sprout_ext <factory>    • register_load() on policy hot-reload
    • Podman + btrfs + image cache       • decide() / Trainer.commit() staleness filter
    • Metered gateway ─► SGLang / vLLM   • Idempotent crash-safe consumption
```

## Prerequisites & Installation

1. Complete the host setup in [README.md](../README.md#1-install-sprout-and-set-up-the-host) (Linux, Python 3.12+, rootless Podman, btrfs store with `user_subvol_rm_allowed`).
2. Install the extension extra:

```bash
pip install -e '.[ext]'
```

3. For running PostgreSQL-backed tests locally, ensure PostgreSQL 16+ server binaries (`initdb`, `pg_ctl`) are on `PATH` and install `.[ext,dev]`.

Verify the worker CLI entrypoint:

```bash
python3 -m sprout_ext --help
```

## End-to-End Walkthrough

### 1. Initialize PostgreSQL store and enroll scoped principals

`Store` connects to a dedicated `sprout` database over a private owner-only Unix socket directory and initializes base schema tables via `src/sprout_ext/core/schema.py`. `Service` authenticates scoped principals (`submitter`, `worker`, `reader`) bound to one experiment:

```python
from pathlib import Path
from sprout_ext.coord.service import Principal, Service
from sprout_ext.coord.store import Store
from sprout_ext.host.worker import initialize_worker
from sprout_ext.rl.history import initialize_history
from sprout_ext.rl.sampling import initialize_sampling

store = Store(Path("/run/sprout-pg"))
initialize_worker(store)
initialize_history(store)
initialize_sampling(store)

service = Service(
    store,
    enrollments={
        Principal("search-1", "submitter", "exp-1"): submitter_secret,
        Principal("worker-1", "worker", "exp-1"): worker_secret,
        Principal("trainer-1", "reader", "exp-1"): reader_secret,
    },
)
```

### 2. Package and submit Harbor tasks

`pack_task` builds a portable, digest-verified Harbor task bundle (pinning container image digests) and `submit` registers an idempotent task under a caller-chosen submission key:

```python
from sprout_ext.coord.client import RootOptions, submit
from sprout_ext.host.inputs import pack_task

bundle = pack_task(Path("path/to/harbor-task"), run={"agent": "mini-swe-agent", "model": "openai/qwen"})
task = submit(
    service,
    submitter_token,
    "exp-1",
    key="task-001",
    bundle=bundle,
    options=RootOptions(search="s1", generated_logprobs=True),
)
```

### 3. Run a worker (`python3 -m sprout_ext`)

Operators expose a zero-argument Python factory returning a configured `Worker` (keeping database handles, tokens, and model credentials out of CLI flags and process listings), then launch:

```bash
# Continuous polling loop
python3 -m sprout_ext my_worker:make_worker

# Poll once and exit (useful for smoke tests or job schedulers)
python3 -m sprout_ext my_worker:make_worker --once
```

Inside each attempt, `host/worker.py` and `host/runtime.py`:
- verify and stage the task bundle under a private worker directory,
- check btrfs capacity admission and deduplicated image cache (`host/cache.py`, `host/capacity.py`, `host/reclaim.py`),
- route all model requests through `rl/meter.py` (enforcing upfront `coord/ledger.py` budget reservations, optional `logprobs` + `return_token_ids` injection for loopback SGLang/vLLM or HTTPS upstreams, and immediate stop on cancellation), and
- upload incremental trajectories (`rl/history.py`) and retain parent proofs (`host/parents.py`) for cross-host branching/resume.

### 4. Policy hot-reload and async RL trainer delivery

When your serving engine loads a new checkpoint, register the verified checkpoint metadata in PostgreSQL so generated tokens bind to a comparable policy sequence and training step:

```python
from sprout_ext.rl.policy import register_load
from sprout_ext.rl.trainer import Trainer

register_load(
    store,
    experiment="exp-1",
    model="qwen",
    version="ckpt-103",
    digest=checkpoint_sha256,
    sequence="run-seq-1",
    step=103,
)

trainer = Trainer(trainer_store)
receipt = trainer.commit(envelope, sequence="run-seq-1", current=110, limit=8)
if receipt is not None:
    # Send receipt back to coordinator, then mark confirmed once ACKed
    trainer.confirm(receipt)
```

- Samples older than `limit` steps are recorded as `dropped_stale`; samples from conflicting or unknown policy versions can be rejected via `reject_unknown=True`.
- `Trainer.commit` persists both the decision and local queue insertion in one transaction so a trainer crash and replay never trains on the same sample twice.

## Module Map

| Subpackage | Modules in `src/sprout_ext/` | Responsibility |
| --- | --- | --- |
| **CLI Entrypoint** | `__main__.py` | `python3 -m sprout_ext` worker CLI entrypoint. |
| **Core (`core/`)** | `core/schema.py`, `core/contracts.py`, `core/recovery.py` | Single PostgreSQL DDL owner, shared zero-cycle data models (`Task`, `Evidence`, `Result`), and funded lease recovery. |
| **Coordination (`coord/`)** | `coord/store.py`, `coord/service.py`, `coord/leases.py`, `coord/ledger.py`, `coord/client.py` | PostgreSQL pool, coordinator auth service, fenced leases, budget ledger, and isolated strategy HTTP client. |
| **Host Runtime (`host/`)** | `host/worker.py`, `host/runtime.py`, `host/inputs.py`, `host/cache.py`, `host/capacity.py`, `host/reclaim.py`, `host/parent_inspect.py`, `host/parents.py` | Worker loop, Harbor task input staging, image pull deduplication, btrfs space admission/reclamation, and parent snapshot proofs. |
| **Async RL (`rl/`)** | `rl/history.py`, `rl/meter.py`, `rl/policy.py`, `rl/search.py`, `rl/sampling.py`, `rl/trainer.py` | Trajectory upload/export, metered forwarding with token IDs/logprobs, policy rescoring, per-search isolation, and idempotent trainer delivery. |

## Operational Guarantees

- **Fenced execution**: every attempt carries a monotonic lease epoch; stale workers cannot overwrite newer state after timeout or cancellation.
- **Budget safety**: upstream model calls and prefill rescoring flow through `rl/meter.py` and `coord/ledger.py`; cancelled runs stop forwarding and leave zero unsettled reservations.
- **Immutable deliveries**: once delivered to a trainer consumer, rescoring or replay never mutates historical deliveries; inserted turns remain marked `inserted` and default out of loss unless opted in and tokenizer-aligned.
- **Per-search isolation**: external search callers receive readers scoped to a single search and cannot observe sibling searches.
- **Enforced architecture**: `gate/checks/arch_guards.py` statically enforces zero import cycles across `src/sprout_ext/`, single-file schema ownership (`src/sprout_ext/core/schema.py`), HTTP confinement (`coord/client.py` and `rl/meter.py`), and zero SQL inside host helpers (`host/cache.py`, `host/capacity.py`, `host/inputs.py`, `host/parent_inspect.py`, `host/reclaim.py`).

## Validated Scope & Known Limits

- **Validated end-to-end**: full PostgreSQL 16 test suite in CI, plus live Linux GPU verification (single host, single worker with concurrent Harbor tasks, rootless Podman + btrfs, offline SGLang serving Qwen3.5-9B, hot weight reload, token-ID/logprob alignment, metered prefill rescoring, cancellation cleanup, and external consumer crash/replay).
- **Intentionally outside SPROUT**: RL optimizer / gradient update loops, model serving deployment, and custom search policies belong in your own training/search code.
- **Not yet benchmarked on hardware**: multi-host / multi-worker concurrent contention under heavy btrfs pressure and parallel high-throughput serving benchmarks.

## Running Extension Tests

With PostgreSQL server binaries (`initdb`, `pg_ctl`) on `PATH` and `.[ext,dev]` installed:

```bash
# Full extension suite
python3 -m pytest -q tests/extension

# Targeted suites by area
python3 -m pytest -q tests/extension/test_fencing.py tests/extension/test_claims.py
python3 -m pytest -q tests/extension/test_accounting.py tests/extension/test_live_worker.py
python3 -m pytest -q tests/extension/test_policy.py tests/extension/test_sampling.py
```

See [ARCHITECTURE.md](ARCHITECTURE.md) for enforced boundaries and [decisions/0003-multi-host-extension-and-postgresql-store.md](decisions/0003-multi-host-extension-and-postgresql-store.md) / [decisions/0004-async-rl-sampling-and-comparable-policy-steps.md](decisions/0004-async-rl-sampling-and-comparable-policy-steps.md) for design rationale.
