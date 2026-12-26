<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/figures/logo-dark.svg">
    <img src="docs/figures/logo.svg" width="420" alt="sprout: branch an agent rollout from any step"/>
  </picture>
</p>

<p align="center">
  <b>Per-step snapshots, branching, and async RL rollouts for Harbor coding agents.</b><br>
  Save a read-only btrfs snapshot and conversation checkpoint after every model reply. Resume or branch from any step on one host, or scale across hosts with PostgreSQL-backed coordination.
</p>

<p align="center">
  <a href="https://arxiv.org/abs/2610.14405"><img src="docs/figures/btn-paper.svg" height="40" alt="Paper on arXiv"></a>&nbsp;
  <a href="https://rise-x-lab.github.io/SPROUT/"><img src="docs/figures/btn-project.svg" height="40" alt="Project page"></a>&nbsp;
  <a href="#citation"><img src="docs/figures/btn-citation.svg" height="40" alt="Citation"></a>
</p>

<p align="center">
  <a href="#license"><img src="https://img.shields.io/badge/License-Apache_2.0-4BB85E.svg?style=flat-square&amp;labelColor=1F4A33" alt="License: Apache 2.0"></a>
  <img src="https://img.shields.io/badge/python-3.12%2B-4BB85E.svg?style=flat-square&amp;labelColor=1F4A33" alt="Python 3.12 or later">
  <img src="https://img.shields.io/badge/sandbox-podman%20%2B%20btrfs-4BB85E.svg?style=flat-square&amp;labelColor=1F4A33" alt="Sandbox: rootless podman on btrfs">
  <a href="https://github.com/harbor-framework/harbor"><img src="https://img.shields.io/badge/runner-Harbor-4BB85E.svg?style=flat-square&amp;labelColor=1F4A33" alt="Runner: Harbor"></a>
</p>

Coding-agent rollouts take minutes and thousands of tokens. Instead of restarting from turn 1 when an agent goes off track, SPROUT captures the container's btrfs filesystem and agent history at every model reply so you can **branch from any step**, **inject user or assistant messages**, **export raw token-level trajectories**, and **feed async RL trainers**.

## Choose your mode

SPROUT is split into two layers under `src/`. Pick the smallest layer that fits your workflow:

| Mode | Package(s) & Install | Use it when you want | Dependencies |
| --- | --- | --- | --- |
| **Single-Host Core** | `src/sprout` + `src/sprout_sandbox`<br>`pip install -e .` (or pure-Python wheel) | Per-step btrfs snapshots on Harbor (`OpenHands` or `mini-swe-agent`), branching/resuming, message injection, raw JSONL export, and Python `async` API. | Python 3.12+, Harbor 0.22, rootless Podman + btrfs. **Zero database, zero Go.** |
| **Multi-Host & Async RL Extension** | `src/sprout_ext`<br>`pip install -e '.[ext]'` | Multi-host worker pools, fenced PostgreSQL leases, upfront call-budget caps, image/btrfs capacity management, token-ID/logprob provenance, and idempotent bounded-staleness delivery for RL trainers. | Core + PostgreSQL (`psycopg` / `psycopg-pool`). |

**What SPROUT handles vs. what you bring:**

- **SPROUT handles**: rootless Podman + btrfs sandboxes, per-step snapshots & branching, local zero-cost message injection, raw trajectory export, and (with Extension) fenced multi-host execution, budget metering, disk reclamation, and immutable RL sample delivery.
- **You bring**: Harbor tasks, an OpenAI-compatible Chat Completions endpoint (hosted provider or local SGLang/vLLM), and your own search strategy or RL optimizer loop.

## Quick start

You need a Linux host with Python 3.12+, rootless Podman, and a btrfs store mounted with `user_subvol_rm_allowed`. No Go toolchain is required.

### 1. Install SPROUT and set up the host

Install from a built wheel (Core only):

```bash
pip install /path/to/sprout-0.2.0-py3-none-any.whl
sprout doctor
```

Or from a source checkout (`ops/setup_podman.sh` installs rootless Podman, creates a btrfs store at `~/sprout-btrfs`, and sets up `.venv`):

```bash
git clone https://github.com/RISE-X-Lab/SPROUT.git sprout && cd sprout
ops/setup_podman.sh
source .venv/bin/activate
# Optional: add PostgreSQL multi-host & async RL support
pip install -e '.[ext]'
sprout doctor
```

### 2. Single-host rollouts, branching, and export (Core)

Run a Harbor trial with either `SproutOpenHandsSDK` or `SproutMiniSweAgent`, then inspect, branch, inject a message, or export:

```bash
export LLM_BASE_URL=https://provider.example/v1 LLM_API_KEY=<key>

# Run a trial with per-step snapshots (or use sprout.harbor:SproutMiniSweAgent)
harbor trial start --path <task directory> \
    --env sprout.harbor:PodmanEnvironment \
    --agent sprout.harbor:SproutOpenHandsSDK \
    --model openai/<model>

# List captured steps and resumable snapshots
sprout snapshots <trial directory>

# Resume or branch from step 2 (plain, --no-snapshots, or with a JSON --message-file)
sprout resume <trial directory> --step 2
sprout resume <trial directory> --step 2 --message-file <message.json> --no-snapshots

# Export raw model requests and responses (joining the parent chain) as JSONL
sprout export <trial directory> -o out.jsonl

# Clean up snapshots (dry run by default; --yes deletes) and dead-process sandboxes
sprout sweep <trial directory> --yes
sprout reap --dry-run
```

`--message-file` takes one UTF-8 JSON Chat Completions message object: `"role": "user"` delivers `"content"` verbatim after step `k` (or wakes an ended final step), and `"role": "assistant"` inserts one reply locally through the gateway with zero upstream calls.

You can drive the same workflow from Python via the top-level `async` API:

```python
import sprout

trial = await sprout.run("path/to/task", model="openai/<model>", agent="mini-swe-agent")
snaps = await sprout.list_snapshots(trial.trial_dir)
branch = await sprout.resume(trial.trial_dir, step=2, message_file="hint.json")
await sprout.export(branch.trial_dir, "out.jsonl")
```

See [docs/HARBOR_PLUGIN.md](docs/HARBOR_PLUGIN.md) for all CLI options, agent flags, and live verification details.

### 3. Multi-host workers and async RL sampling (Optional Extension)

When scaling rollouts across workers or collecting token-level trajectories for async RL training, install `.[ext]` and connect your tasks, workers, and trainer through PostgreSQL:

```text
  Submitter / Search ──► PostgreSQL Run Store (src/sprout_ext/coord)
                                │
         ┌──────────────────────┴──────────────────────┐
         ▼                                             ▼
  Worker Pool (src/sprout_ext/host)         Trainer Consumer (src/sprout_ext/rl)
  • Podman + btrfs + cache/reclaim          • Policy version & step provenance
  • Metered gateway ─► SGLang / vLLM        • Bounded staleness & idempotent ACK
```

Verify the extension CLI and run the PostgreSQL-backed test suite (requires `initdb` / `pg_ctl` on `PATH`):

```bash
pip install -e '.[ext,dev]'
python3 -m sprout_ext --help
python3 -m pytest -q tests/extension
```

Start an operator-configured worker (credentials stay in the operator factory, never on the CLI):

```bash
python3 -m sprout_ext my_worker:make_worker
```

See [docs/EXTENSION.md](docs/EXTENSION.md) for the full setup walkthrough (store & role enrollment, task submission, worker factory, policy hot-reload, and trainer consumption) plus validated scope and limits.

## Key guarantees

- **Zero-DB Core**: `src/sprout` and `src/sprout_sandbox` never import `sprout_ext` or `psycopg`.
- **Safe checkpointing**: a failed snapshot never reuses an earlier snapshot ID; assistant message injection runs locally with zero upstream calls.
- **Fenced multi-host execution**: monotonic lease epochs prevent stale workers from overwriting newer state after timeout or cancellation.
- **Hard budget control**: all extension model calls and prefill rescoring flow through `rl/meter.py` and `coord/ledger.py`; cancelled runs stop forwarding and leave zero unsettled reservations.
- **Immutable RL deliveries**: delivered trajectories keep exact token IDs, logprobs, and serving policy steps; rescoring or replay never mutates delivered samples, and inserted turns stay marked `inserted`.

## Documentation

### User & operator guides

| Guide | What it covers |
| --- | --- |
| [Harbor plugin](docs/HARBOR_PLUGIN.md) | Core CLI, `SproutOpenHandsSDK` / `SproutMiniSweAgent`, per-step snapshots, `--message-file`, raw export, Python async API |
| [Multi-host extension](docs/EXTENSION.md) | `src/sprout_ext` end-to-end walkthrough: PostgreSQL store, worker CLI, metering, async RL sampling, and known limits |
| [Architecture](docs/ARCHITECTURE.md) | Product boundaries, `src/` layering, enforceable invariants, and PR risk tiers |

### Contributor & governance docs

| Guide | What it covers |
| --- | --- |
| [Rule index](docs/RULE_INDEX.md) | Path-to-rule lookup (`python3 gate/rules.py for <paths>`) used by contributors and agents |
| [Decisions](docs/decisions/README.md) | Active architecture decisions (ADRs `0001`–`0004`) |
| [Gate](gate/README.md) | Static architecture, layout, test hygiene, lint, and `mypy --strict` gates (`./gate/run.sh`) |
| [Agent guide](AGENTS.md) | Contributor & coding-agent workflow, commands, and non-negotiable redlines |
| [Review guide](REVIEW.md) | Code & repro review rubric: what to verify and what CI already enforces |

## Acknowledgements

SPROUT integrates with [Harbor](https://github.com/harbor-framework/harbor) 0.22 and runs sandboxes on stock rootless [Podman](https://podman.io) over [btrfs](https://btrfs.readthedocs.io) snapshots.

## Citation

```bibtex
@misc{liu2026sproutscalingagenticreinforcement,
  title={SPROUT: Scaling Agentic Reinforcement Learning for Long-Horizon Software Engineering},
  author={Mengyang Liu and Weiming Wang and Haixin Nan and Yu Wu and Peize Li and Shihong Huang and Xuning He and Xue Jiang and Yihong Dong},
  year={2026},
  eprint={2610.14405},
  archivePrefix={arXiv},
  primaryClass={cs.SE},
  url={https://arxiv.org/abs/2610.14405},
}
```

## License

[Apache License 2.0](LICENSE), for everything in this repository. [NOTICE](NOTICE) holds the copyright notice.
