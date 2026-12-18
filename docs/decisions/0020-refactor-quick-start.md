# ADR-0020: Make the refactor Quick Start reproducible from a clean host

Status: Accepted · Date: 2026-12-17

<!-- audience: human | budget: 400 words | no file:line refs -->
## For the reviewer

**Positioning / change (one sentence).** A researcher following the Harbor Quick Start should reach a first resumable trial whether starting from source or installing a wheel.

**What changes vs. today**

| Stays | Moves out | Dropped | New |
| --- | --- | --- | --- |
| Host checks, Harbor dependency and CLI | Release publishing stays separate | An implicit default branch and unexplained wheel path | Explicit refactor checkout, local wheel build and clean-host verification |

**Decisions**
- D1 [DECIDE] Fix the installation instructions on `refactor` independently of Extension? (Source: EM, Engineer)
  Options: fix both paths / correct the clone only / defer · Decided: correct both the source and wheel instructions on `refactor` independently of Extension. A clone fix leaves wheel users without a verified artifact. Deferral leaves both gaps open. · Revert cost: revise the guide and repeat the walkthroughs · Gives up: a shorter Quick Start.
- D2 [DECIDE] What should readers do when they have no verified wheel? (Source: EM, Engineer)
  Options: build from the reviewed revision / wait for publication · Decided: use a supplied wheel only after matching its source, revision and SHA-256 digest to a trusted build record. Otherwise build locally from the reviewed `refactor` revision. · Revert cost: revise the instructions and repeat provenance checks when distribution changes · Gives up: a checkout-free install for readers without a verified artifact.
- D3 [FYI] Both branches identify the package as 0.2.0. A filename alone cannot establish which code will run. (Source: EM)
- D4 [FYI] Allow 1–2 engineering days including review. Each installation path needs a real trial and a comparison of the resumed export with both journals. Execution requires a separate request. Publishing a wheel remains out of scope. (Source: EM, Engineer)
- D5 [FYI] PM confirmed all three installation use cases with no omissions. Both clean-environment walkthroughs remain unrun. (Source: PM)

---
<!-- audience: agent | role: evidence | verified-at: 0f6f58504670f4e316dad50db8699d6729768c3b -->
## Evidence (checker agent; reviewer can skip)

Paths refer to [refactor](https://github.com/RISE-X-Lab/SPROUT/tree/0f6f58504670f4e316dad50db8699d6729768c3b) unless marked [main](https://github.com/RISE-X-Lab/SPROUT/tree/6b73b753d27d1829630f0f840e11d749f4f49dac). Only this ADR branch starts on main. All proposed guidance targets refactor.

- E1 → D1: EM handoff, verbatim, 「并列独立需求修正 refactor Quick Start 克隆分支、wheel 获取/构建安装说明和干净环境端到端验收，不假定已有下载包。」 PM source for the related machine experience, 「研究员管理实验，只在接入机器和处理异常时关心机器。」 EM proposed the installation use cases for the subsequent PM review recorded in E9. Mengyang Liu's earlier feedback on Extension preceded the explicit approval in E11.
- E2 → D1: `README.md:26-35` identifies the Harbor core and host prerequisites. Lines 47–57 clone without a branch. On 2026-12-17, `git ls-remote --symref https://github.com/RISE-X-Lab/SPROUT.git HEAD` returned refs/heads/main at the comparison commit. An ordinary clone selects the legacy tree.
- E3 → D3: `pyproject.toml:1-18` declares Hatchling, Python 3.12+, sprout 0.2.0, a required Harbor 0.22.0 and the console script. [main's manifest](https://github.com/RISE-X-Lab/SPROUT/blob/6b73b753d27d1829630f0f840e11d749f4f49dac/pyproject.toml#L5-L24) has the same version with optional Harbor and no corresponding script in the project metadata.
- E4 → D2: `README.md:39-45` and `docs/HARBOR_PLUGIN.md:22-26` assume an existing wheel path. On 2026-12-17, `gh api repos/RISE-X-Lab/SPROUT/releases --jq 'length'` returned 0. This observation only covers visible GitHub releases. No download location is assumed.
- E5 → D2: `ops/setup_podman.sh:350-363` can create a checkout-local editable environment. `tests/packaging/test_wheel.py:22-32` builds with pip wheel and no dependencies. Lines 151–215 install the artifact with dependencies in a fresh environment and check imports outside the checkout. Building an artifact and installing its dependencies are distinct steps.
- E6 → D4: `tests/packaging/test_wheel.py:77-129` uses fake tools. Lines 185–196 condition the slow test's exit assertion on host readiness. `src/sprout/cli/host.py:40-50` reports host checks. Neither check exercises the trial, snapshot, resume and export sequence in `README.md:59-78`. `docs/HARBOR_PLUGIN.md:27-47` lists task, network and endpoint requirements.

- E7 → D4: `src/sprout/cli/snapshots.py:52-78` can exit successfully with an empty list. `docs/HARBOR_PLUGIN.md:107-118` distinguishes SPROUT steps from Harbor IDs. `src/sprout/cli/resume.py:64-76` reports the child directory and trial failure.
- E8 → D4: `docs/HARBOR_PLUGIN.md:331-332` identifies the journals and receipt. `src/sprout/_run/export.py:17-31` defines twelve fields. Lines 116–173 join parent and child records. `tests/cli/test_export.py:360-381` checks fixture lineage and `docs/HARBOR_PLUGIN.md:496-500` describes a scripted model. Live verification remains separate.
- E9 → D5: PM, group message `511fc83c-87f7-4398-98db-4e9eb801402a`, reviewed [the spec at 06ff8f3](https://github.com/RISE-X-Lab/SPROUT/blob/06ff8f3adaad616b73df0d1d4ff60455c853cf43/docs/decisions/0020-refactor-quick-start.md). Across the two ADRs, 「11 个产品用例全部合理，产品侧确认通过。」 PM confirmed UC-1 through UC-3 as written. 「记录准确，无缺失用例。」
- E10 → D5: PM specified the limits of that review. 「以上确认针对产品需求与验收设计，双机原型和真实环境验收仍待执行。」 The review covers requirements and acceptance design. The user approved D1 and D2 separately from the PM review.
- E11 → D1: Mengyang Liu approved both D1 and D2 in [the reviewed version](https://github.com/RISE-X-Lab/SPROUT/blob/81966842a7cb5e046444cfa952848d94f5be11d6/docs/decisions/0020-refactor-quick-start.md) after receiving the decision list. SPROUT group message `6bef4c6c-00df-4254-a5fb-becbd5ecc086`, 2026-12-17 (US Pacific), verbatim: 「同意 ADR-0019 和 ADR-0020，全部按推荐方案实施。」

### Engineer proposal — behavior and review scope

Source: Engineer, ADR-0020 design of 2026-12-17, sections 3–8, reviewing [draft 81ec35d](https://github.com/RISE-X-Lab/SPROUT/blob/81ec35dc3472ebda0057cd5dcfed606126fa5ab3/docs/decisions/0020-refactor-quick-start.md). E11 records approval of the recommended options for D1 and D2.

Keep one installation recipe in the README Quick Start. Link to it from the Harbor guide, which carries trial prerequisites, step selection and evidence checks. The reviewed revision connects the editable checkout to the wheel build record. Each installation has a separate trial workspace. Commands, dependencies, runtime, configuration and releases stay unchanged.

| Behavior | Current gap | Proposed experience |
| --- | --- | --- |
| B1 · UC-1 | The default clone selects the legacy tree. | Select refactor, check its revision before host changes, review privileged operations and identify the active source environment. |
| B2 · UC-2 | Both guides assume a file path. Identical filenames can hide different builds. | Build locally or verify the supplied file. Block mismatches before installation and prove the isolated environment supplies the CLI and module. |
| B3 · UC-3 | A fixed example step and a generic export target leave ancestry unverified. | On each path choose a captured, resumable step from a real trial, export the resulting child and compare inherited and new calls against both journals. |

### EM scope verdict

1. **Proceed independently.** The branch selection and missing artifact provenance can each block a clean start (E2–E4).
2. **In** source selection and host setup (UC-1), obtaining or building a matching wheel and installing it in isolation (UC-2), and end-to-end evidence for both paths (UC-3). **Out** main edits, default branch changes, releases, index uploads, runtime or packaging changes and Extension setup.
3. **Conflict.** The current clone follows main while the examples expect refactor's entry point. Select refactor explicitly and identify the built revision. Preserve the existing package and host contracts (E2–E5).
4. **Simplicity.** Yes. Reuse the Quick Start, Harbor guide, setup script and packaging checks. No new modules, dependencies or configuration. The artifact-present and build-local paths both serve UC-2. A clone-only fix leaves the wheel path unresolved.
5. **Estimate including review.** 1–2 days across two sequential requests. No new runtime assumption requires a prototype. Live outcomes remain unverified.

### Engineer delivery plan

| Part | Estimate with review | Deliverable | Prerequisites |
| --- | --- | --- | --- |
| I1 | 0.5–1 day | Correct both paths in `README.md` and `docs/HARBOR_PLUGIN.md`, review host impact and capture C1–C2 including rejected artifacts. | D1/D2 decisions, separate execution request, clean Linux host, setup authorization and build access. |
| I2 | 0.5–1 day | Repeat the source instructions from scratch, install the recorded wheel independently, verify C3 and both C4 runs, review redactions and lineage. | Reviewed I1 instructions, SHA and build record, separate execution request, real prepared host, task, network and approved model access. |

<!-- audience: agent | role: constraints -->
## Constraints (each becomes a test)

PM confirmed UC-1 through UC-3 without changes. The following acceptance paths come from the Engineer. All `I1/` and `I2/` paths are relative to a future review bundle. No walkthrough or test has run for this proposal.

### I1 — Select the intended revision and obtain the package

- C1 (UC-1): Start in an empty Linux directory with Git and Python 3.12+. Clone with `--branch refactor`. Record origin, branch, clean tree and full HEAD. Stop before setup on revision drift. Explain privileged package, subordinate ID, cgroup and btrfs changes before running setup as the regular user. Verify the effective rootless Podman binary, user-owned btrfs mount with `user_subvol_rm_allowed`, overrides and dedicated idle store. Record the activated editable environment, interpreter and resolved sprout executable → `I1/source.txt` with checkout, host checks, setup log and resolved paths.
- C2 (UC-2): Recheck the clean revision. Run an isolated pip wheel build with `--no-deps` into an empty directory outside the checkout. Require exit 0 and exactly one wheel. Bind its path, source and full SHA to its computed SHA-256. Recompute after transfer and verify the supplied copy against an independently retained trusted build record. The local build can supply this positive case. With the same filename, separately reject a wrong revision with matching digest, a wrong digest with matching revision, and missing or incorrect source or provenance. Withhold installation and offer a local build → `I1/build.txt` for the build log and artifact record, `I1/provenance.txt` for expected and observed values, the verified transfer and each rejection before pip install.

### I2 — Verify isolation and both complete trial histories

- C3 (UC-2): Install the verified wheel with dependencies in a fresh Python 3.12+ environment outside the tree. Exclude the source checkout, its environment, editable installs, PYTHONPATH and Go throughout installation and use. Verify environment-local Python, pip, sprout, harbor and `sprout.__file__`, Harbor 0.22.0, both plugin imports and all six help entries → `I2/wheel/install.txt` with environment, install, import and help output, plus a separate passing `tests/packaging/test_wheel.py::test_wheel_full_pip_install_with_dependencies_runs_sprout_doctor_without_go`. The slow test builds its own artifact and restricts PATH after installation. Record its exit code, counts and skips. A skip leaves C3 open.
- C4 (UC-3): Independently complete the procedure below in the fresh source and wheel environments, using distinct trials and outputs → `I2/source/run.txt`, `I2/source/lineage.jsonl`, `I2/wheel/run.txt` and `I2/wheel/lineage.jsonl`. Each transcript must link the snapshot listing, redacted journal excerpts and row comparison for that path.

**C4 comparison for each path (Engineer)**

1. Verify real rootless Podman and the btrfs mount separately. Require doctor exit 0, Podman and store OK, and record keyring warnings. Record task source and revision, prebuilt image identity, model and SDK version. Run a network-enabled OpenHands trial with snapshots, SDK access and an approved Chat Completions endpoint.
2. Record parent directory P and run ID. Choose a non-final SPROUT step k from the listing with `captured=true` and `resumable=true`. Save snapshot ID S. Resume at k and export the distinct reported child C while both journals remain available. Match the child's `fork.origin` source trial, run ID, step and snapshot to P, its ID, k and S. Check the agent receipt if available.
3. Locally compare every 12-field export row in order with `gateway.raw` events from P through k followed by C from k+1. Preserve retries within each step. Require steps 1 through k, no later parent rows and at least one new child call. Compare resolved trial paths, run IDs, steps, status, HTTP status, requests and responses. Match each snapshot to its own checkpoint. Parent rows have `from_parent=true` and step k carries S. Child rows have `from_parent=false`, the child run ID, `parent=P`, `parent_run_id` equal to P's run ID and `source_step=k`.
4. Keep raw payloads private. Record redacted commands, exit codes, consistent aliases, fork metadata, row counts, ordered steps, IDs and payload equality results. Omit secrets, sensitive endpoint details and raw prompts and responses. Stop the affected walkthrough on a failed prerequisite, command, trial, capture or comparison and retain failure evidence. Both paths need traceable lineage. An existing test, stub, import, doctor result or export file alone cannot close C4.
