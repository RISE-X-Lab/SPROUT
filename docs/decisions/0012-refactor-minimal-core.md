# ADR-0012: A minimal snapshot and resume core for Harbor, on a separate `refactor` branch

Status: Proposed · Stage: draft · Date: 2026-12-12

<!-- audience: human | budget: 400 words | no file:line refs -->
## For the reviewer

**Positioning / change (one sentence).** On a new `refactor` branch, SPROUT becomes a small Harbor core: per-step snapshots, resume from any step with an optional verbatim message, one `sprout` command, no Go runtime. `main` stays.

**What changes vs. today**
| Stays | Moves out | Dropped | New |
| --- | --- | --- | --- |
| Harbor, OpenHands, Podman, btrfs; microVM, mini-swe-agent (D3–D5) | Only on `main`: worker, Run Store, review, search, experiments, graders, RL | Go runtime, own harness, multi-agent | `refactor`; `sprout snapshots`, `resume`, `sweep`, `doctor`, `reap` |

**Decisions**
- D1 [DECIDE] Build this on `refactor` (5 steps, 5–9 days), replacing ADR-0009? (Source: EM)
  Options: accept / revise / defer · Recommended: accept · Revert cost: low (`main` keeps all) · Gives up: ADR-0009's plugin repo.
- D2 [DECIDE] Assumption: Podman runs Harbor commands without the runtime (user, exit code, timeout, offline, mid-command snapshot). Prototype first? (Source: PM, EM)
  Options: prototype first / accept · Recommended: prototype · Revert cost: low · Gives up: about 1 day.
- D3 [DECIDE] If only Podman drops the runtime, what about microVM? (Source: PM)
  Options: prototype both, defer microVM on failure / keep runtime for microVM / require both · Recommended: the first · Revert cost: low · Gives up: microVM without the runtime in round one.
- D4 [DECIDE] Or: defer microVM and its prototype to a later ADR? (Source: EM)
  Options: yes / no · Recommended: yes; no Harbor microVM path or microVM server exists yet · Revert cost: low · Gives up: an early microVM answer.
- D5 [DECIDE] mini-swe-agent via Harbor: round one or next stage? (Source: PM)
  Options: next stage / round one · Recommended: next stage · Revert cost: low · Gives up: mini-swe-agent at once.
- D6 [DECIDE] Add `pip install`, without a checkout or Go? (Source: PM)
  Options: add it / checkout only · Recommended: add it · Revert cost: low · Gives up: starting without a clone and Go in round one.
- D7 [DECIDE] You wanted data export; none is here. When? (Source: EM)
  Options: later ADR / round one · Recommended: later ADR; Harbor writes trajectories · Revert cost: low · Gives up: raw model replies of earlier trials.
- D8 [DECIDE] Where does `refactor` start? (Source: EM)
  Options: PR #5's branch now / `main` after PR #5 · Recommended: PR #5's branch now · Revert cost: low · Gives up: starting with ADR-0011's repairs.
- D9 [CONFIRM] You said: 「先不要管 main branch」「runtime 的话我们不需要」「那就去掉呗」. Here: only `refactor` changes; no runtime, no `sprout.worker`.
- D10 [FYI] ADR-0010 is the base. PR #5 and ADR-0011 continue to `main`. (Source: EM)

---
<!-- audience: agent | role: evidence | verified-at: 199851eff06f1cdc9ba67332a94054c5a2147e58 -->
## Evidence (checker agent; reviewer can skip)

Paths without a prefix are at the commit above (the head of `feat/0010-harbor-openhands-resume`, PR #5).
`harbor/` paths are in the published `harbor==0.22.0` package. ADR files on other branches name the branch.

- E1 → D1: `docs/decisions/0009-product-positioning.md:16` (branch `adr/0009-product-positioning`, commit `0058cf5`) keeps mini-swe-agent as a direct run, `:30` keeps the runtime, and `:21` decides "checkout now". This ADR changes all three, so it supersedes ADR-0009 once accepted. Only then does ADR-0009's Status line change.
- E2 → D1: The import closure of `sprout.harbor` is 39 modules and 4,316 lines of the 28,244 lines in `src/` (EM's static count at `8af8dd3`, the same tree before the history rewrite). Run Store, queue, search, eval and review are outside it. So most of the work is deletion.
- E3 → D1: Steps, each one request: (1) prototype `podman exec` in place of the runtime, 0.5–1 day; (2) create `refactor`, delete what moves out, rename the reused worker parts, 1–2 days; (3) replace the runtime, 1–1.5 days; (4) the `sprout` command and, with D6, the wheel, 1–2 days; (5) live acceptance of UC-1 to UC-5 with a real model, 0.5–1 day. Steps 3 and 4 change different files and can run in parallel. Each PR targets `refactor`.
- E4 → D2: `src/sprout_sandbox/podman_containers.py:158-160` makes the runtime the entrypoint of each container, and `:184-202` waits until it answers `tools/list`. `src/sprout/harbor/environment.py:229-235` sends each Harbor command to the runtime's `shell` tool. `src/sprout_sandbox/podman_pool.py:64-69` refuses to start without the binary.
- E5 → D2: `src/sprout_sandbox/podman_containers.py:170` serves the runtime on a Unix socket in a mounted directory, so an offline task does not need the container network today. `podman exec` does not need it either. A replacement must also end the process group at a timeout, limit the output size and keep stdout and stderr apart (EM's reading, not tested).
- E6 → D2: `src/sprout_sandbox/podman_pool.py:320-321` takes the snapshot as a read-only btrfs snapshot of the rootfs. This path does not call the runtime. ADR-0010 E23 measured 20 of 20 good snapshots during a running command, with the runtime present.
- E7 → D3, D4: `src/sprout_sandbox/pool.py:47` requires the microVM template to start the runtime. `src/sprout_sandbox/pool.py:53-55` names AgentENV's file service in the guest, which does not use the runtime (a possible replacement, not tested). `src/sprout/harbor/environment.py:75` builds only a `PodmanPool`, and `src/sprout/harbor/openhands.py:150-151` refuses any other environment. So the Harbor path has no microVM today, with or without the runtime.
- E8 → D4: On the development host (checked 2026-12-12), no AgentENV server listens on port 8000 or 18000, and no `firecracker` binary is installed. `/dev/kvm` exists. A microVM prototype must first install that server.
- E9 → D5: `harbor/agents/installed/mini_swe_agent.py:468-473` declares no `SUPPORTS_RESUME`, and `harbor/agents/installed/base.py:1020-1029` refuses `resume` without it. So mini-swe-agent needs a SPROUT agent class like `SproutOpenHandsSDK`, with its own conversation store. `harbor/agents/installed/mini_swe_agent.py:476` sends the model calls to `OPENAI_BASE_URL`, so the gateway can take its per-step snapshots (not tested).
- E10 → D6: `src/sprout/harbor/environment.py:37-38` takes the runtime binary from the source checkout. `pyproject.toml:32-40` ships no binary and declares no console script.
- E11 → D7: `src/sprout/worker/gateway/server.py:296-304` passes the provider's reply to the agent, and `src/sprout/worker/gateway/server.py:345-353` records only the status, model, address, usage and cost. No raw reply is kept. On 3 real Harbor trials (2026-12-12, at `8af8dd3`), `ops.report export` and `sprout.worker atif` exited 0 with empty steps (EM's run).
- E12 → D8: `docs/decisions/0011-key-redaction-and-snapshot-race.md:22` (branch `adr/0011-key-redaction-and-snapshot-race`) starts ADR-0011's work after PR #5 merges. ADR-0011 changes the gateway and the snapshot code, which `refactor` keeps.
- E13 → D9: `docs/HARBOR_PLUGIN.md:86-99` has the user copy three values from `ops.report`. EM ran `harbor trial start -c <trial>/config.json` with the three `--environment-kwarg` values under Harbor's `init=True`, without a container: the resume config was correct, but Harbor kept the source trial's name and ignored `--trial-name`. So `sprout resume` writes a renamed copy of the config. Harbor does not change.
- E14 → D9: `src/sprout/harbor/openhands.py:34-37`, `src/sprout/harbor/checkpoint.py:22-25` and `src/sprout/harbor/environment.py:30-31` are the only imports from `sprout.worker`: the model gateway, the journal, the run control, the Dockerfile overlay and `shell_command`. With `sweep`, `reap` and `doctor`, about 2,000 of the 14,426 lines in `src/sprout/worker/` stay. They move to new package names, and the package `sprout.worker` goes away.
- E15 → D9: `src/sprout/worker/run/reap.py:142-150` reclaims a sandbox that the ledger never saw only with `include_unknown`. A Harbor trial writes no ledger entry (EM's reading). So `sprout reap` must find Harbor's containers by their label.

<!-- audience: agent | role: constraints -->
## Constraints (each becomes a test)

The PM confirmed UC-1 to UC-6. Their parameters are copied from the PM's request of 2026-12-12. "Step <n>" is a step in E3.

- C1: `refactor` has no `runtime/` directory, and no file in `src/` or `pyproject.toml` names `sprout-runtime` → test: missing, added by step 3 (`tests/repo/test_no_runtime.py`)
- C2: No module in `src/` imports `sprout.worker`, `sprout.runstore`, `sprout.services`, `sprout.search`, `sprout.eval` or `sprout.rl_driver`, and these directories do not exist → test: missing, added by step 2 (a new rule in `tests/repo/test_layering.py`)
- C3: No PR of this ADR targets `main` → `gh pr list --state all --base main --search "ADR-0012 in:title"` prints nothing
- C4: `sprout --help` lists exactly `snapshots`, `resume`, `sweep`, `doctor` and `reap` → test: missing, added by step 4 (`tests/cli/test_help.py`)
- C5: `sprout resume` passes Harbor only its documented options, and changes no file of the source trial → test: missing, added by step 4 (`tests/cli/test_resume.py`)
- C6 (with D6): the wheel installs into an empty virtual environment on a host without Go, and `sprout doctor` runs → test: missing, added by step 4 (`tests/packaging/test_wheel.py`)
- C7 (UC-1): An evaluation engineer who uses Harbor to evaluate coding agents, on a Linux host with Podman and a btrfs store, runs a multi-step Harbor task with OpenHands. Each step is saved, and nothing compiles or mounts `sprout-runtime`. Params: `{runner: harbor, harness: openhands, backend: podman, runtime_bin: none, task_type: prebuilt_image_networked, min_steps: 3}`. Expected: the trial ends with Harbor's standard results and a btrfs snapshot record for each step, with no dependency on `sprout-runtime` → `tests/harbor/test_live.py::test_each_model_reply_is_one_step_with_a_snapshot_of_its_own`, run without `runtime/` by step 5
- C8 (UC-2): The same engineer, after an OpenHands trial ends or stops, lists the SPROUT steps that can be resume points with one command, without `ops.report`. Params: `{command: "sprout snapshots", target: "<trial_dir>", backend: podman}`. Expected: exit code 0, and for each step the SPROUT step number, the snapshot ID, whether it can be resumed, and a note on the difference from Harbor's step numbers → test: missing, added by step 4 (`tests/cli/test_snapshots.py`)
- C9 (UC-3): The same engineer sees that a trial went wrong after step k, and resumes from step k with Harbor's verifier, without copying the snapshot, `source_run_id` and `source_step`. Params: `{command: "sprout resume", source_trial: "<trial_dir>", step: 2, message_file: none, backend: podman}`. Expected: the new trial goes on from the snapshot of step 2 with step 3 (steps 1 and 2 do not run again), the source snapshot stays read-only and reusable, and Harbor's verifier writes a new `result.json` score → test: missing, added by step 4 (`tests/cli/test_resume.py`) and step 5 (live)
- C10 (UC-4): An algorithm researcher who debugs failed trajectories of long-horizon coding agents inserts one instruction, unchanged, at step k (or at the final step of an ended trial) and resumes. Params: `{command: "sprout resume", source_trial: "<trial_dir>", step: 2, message_file: "<utf8_message_file>", backend: podman}`. Expected: the bytes of the file arrive one time, 100% unchanged, after the tool result of step 2, the agent goes on, Harbor's verifier scores it, and the source snapshot does not change → `tests/harbor/test_openhands.py::test_a_message_arrives_once_and_unchanged_after_the_history_of_its_step`, plus step 5 (live, through `sprout resume`)
- C11 (UC-5): An evaluation engineer who runs many Harbor resume experiments on one host checks Podman and btrfs before, deletes old trial snapshots after, and reclaims containers of dead processes, without `sprout.worker`. Params: `{commands: ["sprout doctor", "sprout sweep <trial_dir> --yes", "sprout reap --dry-run"], backend: podman, runtime_bin: none}`. Expected: `doctor` passes without `sprout-runtime`. `sweep` is a dry run by default and deletes the snapshots with `--yes`. `reap` lists or reclaims leftover sandboxes and exits 0 → test: missing, added by step 4 (`tests/cli/test_cleanup.py`)
- C12 (UC-6): An evaluation engineer who needs snapshot and resume on microVM isolation or with mini-swe-agent switches the backend to `microvm` or the Harbor agent to `mini-swe-agent`, runs, and resumes at step k, without `sprout.worker` or the Run Store. Params: `{runner: harbor, backend: microvm_or_podman, harness: mini_swe_agent_or_openhands, step: 2, runtime_bin: none}`. Expected: the same per-step snapshot, list and resume behavior as Podman with OpenHands (depends on assumptions 2 and 4) → test: missing, added by the later ADR that D3, D4 and D5 call for
