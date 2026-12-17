# ADR-0020: Make the refactor Quick Start reproducible from a clean host

Status: Proposed · Stage: draft · Date: 2026-12-17

<!-- audience: human | budget: 400 words | no file:line refs -->
## For the reviewer

**Positioning / change (one sentence).** A researcher following the Harbor Quick Start should reach a first resumable trial whether starting from source or installing a wheel.

**What changes vs. today**

| Stays | Moves out | Dropped | New |
| --- | --- | --- | --- |
| Host checks, Harbor dependency and CLI | Release publishing stays separate | An implicit default branch and unexplained wheel path | Explicit refactor checkout, local wheel build and clean-host verification |

**Decisions**
- D1 [DECIDE] Fix the installation instructions on `refactor` independently of Extension? (Source: EM)
  Options: fix both paths / correct the clone only / defer · Recommended: fix both because a first-time reader may have neither the intended checkout nor a wheel · Revert cost: revise the guide and repeat the walkthrough · Gives up: a shorter Quick Start.
- D2 [DECIDE] What should readers do when they have no verified wheel? (Source: EM)
  Options: build from the chosen refactor revision / wait for a published artifact · Recommended: document the build now and use a download only when its source and revision are verified · Revert cost: replace build directions when distribution changes · Gives up: a checkout-free first install for readers without an artifact.
- D3 [FYI] Both branches identify the package as 0.2.0. A filename alone cannot establish which code will run. Record the revision and artifact checksum. (Source: EM)
- D4 [FYI] Estimate 1–2 engineering days including review. A clean installation and a real trial are separate checks. This proposal neither publishes packages nor authorizes a live run. (Source: EM)

---
<!-- audience: agent | role: evidence | verified-at: 0f6f58504670f4e316dad50db8699d6729768c3b -->
## Evidence (checker agent; reviewer can skip)

Paths refer to [refactor](https://github.com/RISE-X-Lab/SPROUT/tree/0f6f58504670f4e316dad50db8699d6729768c3b) unless marked [main](https://github.com/RISE-X-Lab/SPROUT/tree/6b73b753d27d1829630f0f840e11d749f4f49dac). Only this ADR branch starts on main. All proposed guidance targets refactor.

- E1 → D1: EM handoff, verbatim, 「并列独立需求修正 refactor Quick Start 克隆分支、wheel 获取/构建安装说明和干净环境端到端验收，不假定已有下载包。」 PM source for the related machine experience, 「研究员管理实验，只在接入机器和处理异常时关心机器。」 No installation-specific PM confirmation was supplied. The UCs below are EM proposals. Mengyang Liu's feedback on Extension does not approve this change.
- E2 → D1: `README.md:26-35` identifies the Harbor core and host prerequisites. Lines 47–57 clone without a branch. On 2026-12-17, `git ls-remote --symref https://github.com/RISE-X-Lab/SPROUT.git HEAD` returned refs/heads/main at the comparison commit. An ordinary clone selects the legacy tree.
- E3 → D3: `pyproject.toml:1-18` declares Hatchling, Python 3.12+, sprout 0.2.0, a required Harbor 0.22.0 and the console script. [main's manifest](https://github.com/RISE-X-Lab/SPROUT/blob/6b73b753d27d1829630f0f840e11d749f4f49dac/pyproject.toml#L5-L24) has the same version with optional Harbor and no corresponding script in the project metadata.
- E4 → D2: `README.md:39-45` and `docs/HARBOR_PLUGIN.md:22-26` assume an existing wheel path. On 2026-12-17, `gh api repos/RISE-X-Lab/SPROUT/releases --jq 'length'` returned 0. This observation only covers visible GitHub releases. No download location is assumed.
- E5 → D2: `ops/setup_podman.sh:350-363` can create a checkout-local editable environment. `tests/packaging/test_wheel.py:22-32` builds with pip wheel and no dependencies. Lines 151–215 install the artifact with dependencies in a fresh environment and check imports outside the checkout. Building an artifact and installing its dependencies are distinct steps.
- E6 → D4: `tests/packaging/test_wheel.py:77-129` uses fake tools. Lines 185–196 condition the slow test's exit assertion on host readiness. `src/sprout/cli/host.py:40-50` reports host checks. Neither check exercises the trial, snapshot, resume and export sequence in `README.md:59-78`. `docs/HARBOR_PLUGIN.md:27-47` lists task, network and endpoint requirements.

### EM scope verdict

1. **Proceed independently.** The branch selection and missing artifact provenance can each block a clean start (E2–E4).
2. **In** source selection and host setup (UC-1), obtaining or building a matching wheel and installing it in isolation (UC-2), and end-to-end evidence for both paths (UC-3). **Out** main edits, default branch changes, releases, index uploads, runtime or packaging changes and Extension setup.
3. **Conflict.** The current clone follows main while the examples expect refactor's entry point. Select refactor explicitly and identify the built revision. Preserve the existing package and host contracts (E2–E5).
4. **Simplicity.** Yes. Reuse the Quick Start, Harbor guide, setup script and packaging checks. No new modules, dependencies or configuration. The artifact-present and build-local paths both serve UC-2. A clone-only fix leaves the wheel path unresolved.
5. **Estimate including review.** I1 0.5–1 day for the two documentation paths and provenance check. I2 0.5–1 day for isolated walkthroughs and review of redacted evidence. Each is a separate request. Assumes an available Linux host, task and approved model access. No new runtime assumption requires a prototype. Live outcomes remain unverified.

<!-- audience: agent | role: constraints -->
## Constraints (each becomes a test)

### I1 — Select the intended revision and obtain the package

- C1 (UC-1, EM pending PM): From an empty directory on Linux with Python 3.12+, follow the source instructions including an explicit `--branch refactor`. Record the branch and SHA before setup. Identify privileged host changes, rootless Podman, the btrfs mount with user_subvol_rm_allowed, the activated environment and the resolved sprout command → test: missing, I1 clean checkout transcript showing the advertised revision and environment.
- C2 (UC-2, EM pending PM): With no downloaded package, build a single wheel from that recorded refactor checkout into an empty output directory using pip wheel without dependencies. Record its actual path, SHA-256 and source SHA. If a verified artifact is supplied instead, identify its source and match its checksum and revision before installation. Reject a same-name artifact with mismatched provenance → test: missing, I1 build log and positive and negative provenance checks.
- C3 (UC-2): On a prepared host, install the resulting wheel with dependencies into a second fresh virtual environment, outside the source tree, without an editable install, PYTHONPATH or Go. Verify the executable and module resolve inside it, Harbor is 0.22.0 and the advertised commands exist → test: missing, I2 documented walkthrough plus `tests/packaging/test_wheel.py::test_wheel_full_pip_install_with_dependencies_runs_sprout_doctor_without_go`.

### I2 — Demonstrate the documented paths end to end

- C4 (UC-3, EM pending PM): For both paths independently, use real rootless Podman and btrfs. Require successful doctor output, then run one documented Harbor task with an approved Chat Completions endpoint. List a captured step, resume it and export the child with its parent prefix. Record the task revision, redacted commands, exit codes, trial IDs, chosen step and matching exported lineage. A skip, stub or import alone cannot pass → test: missing, I2 two clean-run transcripts and linked trajectory checks.
