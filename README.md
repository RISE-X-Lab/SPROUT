<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/figures/logo-dark.svg">
    <img src="docs/figures/logo.svg" width="420" alt="sprout: branch an agent rollout from any step"/>
  </picture>
</p>

<p align="center">
  <b>Snapshot and resume for Harbor coding-agent trials.</b><br>
  Save progress at every step on Podman and btrfs. Resume or branch from any step instead of starting over.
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

Sprout lets a Harbor coding agent return to any step of a trial and continue from there, instead of
starting over. At each model reply, Sprout captures a read-only btrfs snapshot of the sandbox disk
together with the agent's saved conversation, and records each step in `agent/trajectory.jsonl`.
The `refactor` branch holds this minimal Harbor core; the legacy worker, Run Store, evaluation,
search, review, and RL driver packages remain on `main`.

## Quick start

You need a Linux host with Python 3.12+, rootless Podman, and a btrfs store mounted with
`user_subvol_rm_allowed`. No Go toolchain or source checkout is needed to install or run Sprout.

### 1. Install Sprout and set up the host

Install the pure-Python wheel (includes `harbor==0.22.0` and the `sprout` command) into a virtual
environment:

```bash
pip install /path/to/sprout-0.2.0-py3-none-any.whl
sprout doctor
```

From a source checkout, `ops/setup_podman.sh` installs rootless Podman 6 under
`~/.local/opt/podman`, creates a btrfs store at `~/sprout-btrfs`, and builds `.venv` (skipping any
step that is already done; `sudo` is used only for host packages, the btrfs store, and cgroup/user
id settings):

```bash
git clone https://github.com/RISE-X-Lab/SPROUT.git sprout && cd sprout
ops/setup_podman.sh
source .venv/bin/activate
sprout doctor
```

### 2. Run, inspect, resume, and clean up trials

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

# Export raw model requests and responses (always joining the parent chain) as JSONL
sprout export <trial directory> -o trajectory.jsonl

# Clean up snapshots (dry run by default; --yes deletes) and dead-process sandboxes
sprout sweep <trial directory> --yes
sprout reap --dry-run
```

`--message-file` takes one UTF-8 JSON Chat Completions message object: `"role": "user"` delivers
`"content"` verbatim after step `k` (or wakes an ended final step), and `"role": "assistant"`
inserts one reply locally through the gateway with zero upstream calls.

External Python packages can also call the top-level `async` API directly (`import sprout`: `run`,
`list_snapshots`, `resume`, `export`, `sweep`). See [Harbor plugin](docs/HARBOR_PLUGIN.md) for full CLI
options, snapshot switch details, `--message-file` examples, raw trajectory export, the Python API,
admission limits, and validation tests.

## Learn more

| Guide | What it covers |
| --- | --- |
| [Harbor plugin](docs/HARBOR_PLUGIN.md) | Harbor trials on a Sprout Podman + btrfs sandbox: per-step snapshots, resuming from any step, and validation |
| [Gate](gate/README.md) | The checks that every commit must pass |
| [Decisions](docs/decisions/README.md) | The architecture decisions that one revert cannot undo |

## Acknowledgments

Sprout integrates with [Harbor](https://github.com/harbor-framework/harbor) 0.22 and runs sandboxes
on stock rootless [podman](https://podman.io) over [btrfs](https://btrfs.readthedocs.io) snapshots.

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

[Apache License 2.0](LICENSE), for everything in this repository. [NOTICE](NOTICE) holds the
copyright notice.
