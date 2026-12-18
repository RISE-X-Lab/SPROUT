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

Use Linux, Git (for source builds), Python 3.12+ with pip and venv, and Bash. Running trials
requires rootless Podman and a user-owned btrfs store mounted with `user_subvol_rm_allowed`.
Neither installation needs Go.

### 1. Install Sprout and set up the host

Choose the full **reviewed refactor commit** from your experiment's trusted instructions.
The [reviewed baseline](https://github.com/RISE-X-Lab/SPROUT/commit/0f6f58504670f4e316dad50db8699d6729768c3b)
is shown below. Use the same revision throughout. A version or filename cannot distinguish
the legacy and refactor builds of 0.2.0.

```bash
repo=https://github.com/RISE-X-Lab/SPROUT.git
revision=0f6f58504670f4e316dad50db8699d6729768c3b
```

#### Check out the source

For an editable install or a local wheel build, start in an empty directory. With a supplied
wheel and a prepared host, skip to [Verify and install a wheel](#verify-and-install-a-wheel).

```bash
git clone --branch refactor "$repo" sprout && cd sprout || exit 1
check_source() {
    git remote get-url origin && git branch --show-current && git rev-parse HEAD &&
    git status --porcelain && test "$(git remote get-url origin)" = "$repo" &&
    test "$(git branch --show-current)" = refactor &&
    test "$(git rev-parse HEAD)" = "$revision" &&
    test -z "$(git status --porcelain)"
}
check_source || exit 1
python3 --version
```

Save the output. Stop before setup or build on a dirty tree or a mismatch. If the branch
has advanced, confirm the new full SHA with the reviewer before changing `revision`.

#### Install from source

Run the helper as your regular user. Review `--check` first. A fresh checkout will report a
missing Python environment. The helper may use sudo to install host packages (apt), allocate
subordinate UIDs/GIDs, delegate cgroup controllers via systemd and create and mount a sparse
btrfs image (200G by default). Get approval for any such changes before proceeding.
Reserve a dedicated idle store and Podman session. The live checks clean up test resources.
On an already prepared host you can set `SPROUT_PODMAN_STORE` to an empty directory on
the existing btrfs mount before running these commands.

```bash
export SPROUT_PODMAN_STORE="${SPROUT_PODMAN_STORE:-$HOME/sprout-btrfs}"
ops/setup_podman.sh --check --store "$SPROUT_PODMAN_STORE"
```

After review, install the checkout in editable mode and check the activated environment.

```bash
ops/setup_podman.sh --store "$SPROUT_PODMAN_STORE" || exit 1
source .venv/bin/activate || exit 1
echo "$VIRTUAL_ENV"
command -v python3 sprout harbor
python3 -c 'import sys, sprout; print(sys.executable, sprout.__file__)'
```

Expect executables under this checkout's `.venv/bin` and the module under `src/sprout`.
Continue with [Check the host](#check-the-host).

#### Build a wheel if needed

Without a trusted wheel, build from the clean checkout above. Keep pip's default build isolation.
Build just Sprout into a new empty directory outside the repository. Save the actual path and
retain the three-line build record (origin, full commit, SHA-256) separately from the wheel.

```bash
check_source || exit 1
dist=$(mktemp -d "$(dirname "$PWD")/sprout-wheel.XXXXXXXX") || exit 1
python3 -m pip wheel --no-deps --wheel-dir "$dist" "$PWD" || exit 1
wheels=("$dist"/*.whl)
[[ ${#wheels[@]} == 1 && -f ${wheels[0]} ]] || exit 1
wheel=${wheels[0]}
digest=$(sha256sum "$wheel") || exit 1
record="$dist/build.txt"
printf '%s\n' "$repo" "$revision" "${digest%% *}" > "$record" || exit 1
printf 'wheel=%s\nrecord=%s\n' "$wheel" "$record"
cat "$record"
```

#### Verify and install a wheel

In a fresh shell outside the source tree, set `repo` and `revision` as above. Set `wheel` to the
absolute path of the transferred file and `record` to the independently trusted build record.
Record who supplied the file and where it came from. A checksum supplied only alongside an
untrusted download cannot authenticate it. Recompute the digest on receipt and compare all
three lines. If the record is unavailable or any value differs, **stop before installation**
and [build locally](#build-a-wheel-if-needed).

```bash
verify_wheel() {
    [[ -n "$repo" && "$revision" =~ ^[0-9a-f]{40}$ && -f "$wheel" && -f "$record" ]] || return 1
    local actual
    actual=$(sha256sum "$wheel") || return 1
    printf '%s\n' "$repo" "$revision" "${actual%% *}" | diff -u "$record" -
}
verify_wheel || exit 1
```

Use a prepared host. Start with no Go or checkout directories on PATH and no active source
environment. Install with dependencies into a new directory. Check that all four commands
and the Sprout module resolve inside the new environment, Harbor is 0.22.0 and help lists
`snapshots`, `resume`, `sweep`, `doctor`, `reap` and `export`.

```bash
unset PYTHONPATH
if command -v go; then exit 1; fi
[[ ! -e wheel-env ]] || exit 1
python3 -m venv wheel-env && source wheel-env/bin/activate || exit 1
python3 -m pip install "$wheel" || exit 1
command -v python3 pip sprout harbor
python3 -c 'import harbor, sprout; from sprout.harbor import PodmanEnvironment, SproutOpenHandsSDK; print(harbor.__version__, sprout.__file__)'
sprout --help
```

#### Check the host

Record both overrides (unset by default), the effective Podman binary and the store.
The helper installs Podman under `~/.local/opt/podman`. Check for rootless mode (`true`),
a user-owned btrfs directory with `user_subvol_rm_allowed` and a successful doctor report.

```bash
echo "SPROUT_PODMAN_BIN=${SPROUT_PODMAN_BIN-unset} SPROUT_PODMAN_STORE=${SPROUT_PODMAN_STORE-unset}"
bin="$HOME/.local/opt/podman/bin/podman"
[[ -x "$bin" ]] || bin=podman
bin=${SPROUT_PODMAN_BIN:-$bin}
store=${SPROUT_PODMAN_STORE:-$HOME/sprout-btrfs}
command -v "$bin"
"$bin" info --format '{{.Host.Security.Rootless}}'
findmnt -no TARGET,FSTYPE,OPTIONS --target "$store"
[[ -O "$store" ]] || exit 1
sprout doctor || exit 1
```

### 2. Run, inspect, resume, and clean up trials

Use a separate working directory for each installation. Follow the
[task and endpoint requirements](docs/HARBOR_PLUGIN.md#run-a-trial). Set `LLM_BASE_URL`
and `LLM_API_KEY` privately for an approved Chat Completions endpoint. Set `TASK` to the
task directory and `MODEL` to the model name without the `openai/` prefix.

```bash
harbor trial start --path "$TASK" \
    --env sprout.harbor:PodmanEnvironment \
    --agent sprout.harbor:SproutOpenHandsSDK \
    --model "openai/$MODEL"
```

Set `P` to the completed trial directory and inspect its snapshots.

```bash
sprout snapshots "$P" --json
```

Choose a non-final SPROUT step with `captured` and `resumable` both true. Set `K` to its
`step` value. An empty list cannot be resumed.

```bash
sprout resume "$P" --step "$K"
```

Set `C` to the **new** `trial_dir` printed by resume. Keep both trial directories intact.
[Check the exported history](docs/HARBOR_PLUGIN.md#verify-a-resumed-export) before cleanup.

```bash
sprout export "$C" -o out.jsonl
```

Optional cleanup after verification (preview only, add `--yes` to sweep to delete snapshots):

```bash
sprout sweep "$P"
sprout reap --dry-run
```

For a variation, use `sprout resume "$P" --step "$K" --message-file <message.json> --no-snapshots`.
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
