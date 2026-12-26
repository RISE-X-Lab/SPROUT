<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/figures/logo-dark.svg">
    <img src="docs/figures/logo.svg" width="420" alt="sprout: branch an agent rollout from any step"/>
  </picture>
</p>

<p align="center">
  <b>Snapshot, resume, and scale Harbor coding-agent rollouts.</b><br>
  Save progress at every step on Podman and btrfs. Resume or branch from any step, or scale across hosts with PostgreSQL-backed coordination and async RL sampling.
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

SPROUT is structured in two clean layers under `src/`:

- **Core (`src/sprout` + `src/sprout_sandbox`)**: Pure-Python Harbor plugin and CLI that captures a read-only btrfs snapshot and agent conversation at every model reply, letting you resume, branch, inject messages, and export raw trajectories on a single host with zero extra database dependencies.
- **Optional Extension (`src/sprout_ext`)**: PostgreSQL-backed multi-host experiment coordination, fenced leases, budget metering, disk capacity management, and async RL trajectory sampling (`pip install -e '.[ext]'`).

## Quick start

You need a Linux host with Python 3.12+, rootless Podman, and a btrfs store mounted with `user_subvol_rm_allowed`. No Go toolchain is needed.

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
# Add the optional multi-host extension dependencies when using sprout_ext:
pip install -e '.[ext]'
sprout doctor
```

### 2. Run, inspect, resume, and clean up trials (Core)

```bash
export LLM_BASE_URL=https://provider.example/v1 LLM_API_KEY=<key>

# Run a trial with per-step snapshots (pass --agent-kwarg snapshots=false to turn snapshots off)
harbor trial start --path <task directory> \
    --env sprout.harbor:PodmanEnvironment \
    --agent sprout.harbor:SproutOpenHandsSDK \
    --model openai/<model>

# List SPROUT steps and resumable snapshots
sprout snapshots <trial directory>

# Resume from step 2 (plain, with --no-snapshots, or with a JSON --message-file)
sprout resume <trial directory> --step 2
sprout resume <trial directory> --step 2 --message-file <message.json> --no-snapshots

# Export raw model requests and responses (joining the parent chain) as JSONL
sprout export <trial directory> -o out.jsonl

# Clean up snapshots (dry run by default; --yes deletes) and dead-process sandboxes
sprout sweep <trial directory> --yes
sprout reap --dry-run
```

`--message-file` takes one UTF-8 JSON Chat Completions message object: `"role": "user"` delivers `"content"` verbatim after step `k` (or wakes an ended final step), and `"role": "assistant"` inserts one reply locally through the gateway with zero upstream calls.

External Python packages can also call the top-level `async` API directly (`import sprout`: `run`, `list_snapshots`, `resume`, `export`, `sweep`).

## Documentation & Governance

| Guide | What it covers |
| --- | --- |
| [Harbor plugin](docs/HARBOR_PLUGIN.md) | Core CLI, per-step snapshots, `--message-file`, raw export, Python async API, and live validation |
| [Multi-host extension](docs/EXTENSION.md) | `src/sprout_ext` multi-host coordination, PostgreSQL leases/metering, and async RL sampling |
| [Architecture](docs/ARCHITECTURE.md) | Product boundaries, enforceable invariants, package layering, and PR risk tiers |
| [Rule index](docs/RULE_INDEX.md) | Path-to-rule lookup (`python3 gate/rules.py for <paths>`) used by contributors and agents |
| [Decisions](docs/decisions/README.md) | Active architecture decisions (ADRs) |
| [Gate](gate/README.md) | Static architecture, test hygiene, layout, lint, and type gates run by `./gate/run.sh` |
| [Agent guide](AGENTS.md) | Contributor & coding-agent workflow, commands, and non-negotiable redlines |
| [Review guide](REVIEW.md) | Code & repro review rubric: what to focus on and what CI already enforces |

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
