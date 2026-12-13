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
`user_subvol_rm_allowed`.

### 1. Set up the host

```bash
git clone https://github.com/RISE-X-Lab/SPROUT.git sprout && cd sprout
ops/setup_podman.sh
source .venv/bin/activate
```

`ops/setup_podman.sh` installs these items, and skips each one that is already there:

- rootless podman 6, under `~/.local/opt/podman`
- a btrfs store for the sandboxes, at `~/sprout-btrfs`
- `.venv`, with the `harbor` and `dev` extras
- the runtime binary, `runtime/sprout-runtime`

The script uses sudo only for the packages, the btrfs store, and the cgroup and user id settings.

### 2. Run a Harbor OpenHands trial

```bash
export LLM_BASE_URL=<url> LLM_API_KEY=<key>
harbor trial start --path <task directory> \
    --env sprout.harbor:PodmanEnvironment \
    --agent sprout.harbor:SproutOpenHandsSDK \
    --model openai/<model>
```

Each model reply produces one `checkpoint.captured` record in `<trial directory>/agent/trajectory.jsonl`
and a read-only snapshot under `~/sprout-btrfs/snapshots/`. See [Harbor plugin](docs/HARBOR_PLUGIN.md)
for resuming from any step, inserting a user message on resume, admission rules, and validation tests.

## Learn more

| Guide | What it covers |
| --- | --- |
| [Harbor plugin](docs/HARBOR_PLUGIN.md) | Harbor trials on a Sprout Podman + btrfs sandbox: per-step snapshots, resuming from any step, and validation |
| [Runtime](runtime/README.md) | The tools inside each sandbox |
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

[Apache License 2.0](LICENSE), for everything in this repository including the runtime and the
Python SDK. [NOTICE](NOTICE) holds the copyright notice.
