# ADR-0009: SPROUT is a snapshot and resume platform for external agent harnesses

Status: Superseded by 0012 · Date: 2026-12-13

<!-- audience: human | budget: 400 words | no file:line refs -->
## For the reviewer

**Positioning / change (one sentence).** SPROUT is an open-source, easy-to-start platform that gives external single-agent coding harnesses per-step snapshots, resume from any step and generic interfaces. Search, review, evaluation and trainer code lives in separate plugins.

**What changes vs. today**

| Stays | Moves out | Dropped | New |
| --- | --- | --- | --- |
| Per-step snapshot and resume | Failure review, BPO, Shepherd, Qwen experiments | Own harness | Harbor integration, rewritten (ADR-0010) |
| Database-free runs | Harbor and SWE-rebench graders | Multi-agent | Generic message insertion |
| mini-swe-agent | Miles adapter | OpenCollab, for now | Public interface, raw records |
| | RL training export | | |

**Decisions**

- D1 [DECIDE] Must the first release support `pip install`, or only a source checkout? (source: PM)
  Options: checkout now, wheel later / both now · Recommended: checkout now · Revert cost: low · Gives up: use without a clone
  Decided: checkout now
- D2 [DECIDE] Two unverified assumptions. (a) Other harnesses, like Claude Code and Codex, can save and resume every step at low cost. (b) An RL plugin can read logprob on Harbor from raw records, without RL code in core. Prototype first? (source: PM, EM)
  Options: prototype now / accept, prototype each later · Recommended: accept · Revert cost: a new ADR narrows harnesses or redesigns records · Gives up: early warning of failure
  Decided: accept
- D3 [DECIDE] What happens to `feat/sprout-harness`, our own RL-training harness? Its ADR-0008 is Accepted. (source: PM, EM)
  Options: keep unmerged / delete / merge · Recommended: keep unmerged · Revert cost: very low · Gives up: its RL experiment on main
  Decided: keep unmerged
- D4 [CONFIRM] User said: 「对接多种 agent harness，但并不是多 agent」「不需要去自建自己的 harness」「runtime 可能不一定需要」. Here: runtime stays for now, every sandbox command needs it.
- D5 [CONFIRM] User said: 「harbor 这种比较popular的通用format」「Portman 和 BTRFS 作为呃默认的」. Here: Harbor comes first, with OpenHands. Podman is default, microVM the alternative.
- D6 [CONFIRM] User said: 「可以去 resume」「作为一个 interface」「上层插件不应该在这个repo里面」. Here: snapshot and resume are core, message insertion only an interface. "Moves out" goes to one plugin repo once the interface is stable.
- D7 [CONFIRM] User said: 「比较 generic 的一个 interface」「保持底层和上层的分离抽象」. Here: all trainers use one interface. Core must hold no logprob or reward.

---
<!-- audience: agent | role: evidence | verified-at: 6b73b753d27d1829630f0f840e11d749f4f49dac -->
## Evidence (checker agent; reviewer can skip)

- E1 → D1: `README.md:43-48` The only documented install starts from a clone.
- E2 → D1: `pyproject.toml:38-40` The wheel adds the tool declaration and `resources`. It does not add the `sprout-runtime` binary, and `src/sprout_sandbox/podman_pool.py:64-69` refuses to start without that binary.
- E3 → D1: `src/sprout/worker/attempts.py:650-661` The worker takes the working directory and the `PYTHONPATH` of each job from the layout of the checkout.
- E4 → D2: `src/sprout/runstore/specs.py:185-186` The Run Store refuses each harness other than `mini-swe-agent`.
- E5 → D2: `src/sprout/worker/tools/access.py:6-12` Only a call through `ToolAccess` starts a per-turn snapshot. A harness that runs its commands another way gets no per-turn snapshot.
- E6 → D2: `src/sprout/worker/gateway/server.py:177-179`, `src/sprout/worker/gateway/server.py:207-214` The model gateway serves only `/v1/chat/completions`, and it refuses streamed requests.
- E7 → D2: `src/sprout/worker/agents/mini_swe/model.py:135-138` The journal keeps the raw model response, but only for mini-swe-agent.
- E8 → D2: `src/sprout/eval/harbor/environment.py:242-257` The Harbor adapter receives shell commands. No model response passes through it.
- E9 → D4: `src/sprout_sandbox/podman_containers.py:157-160` The runtime is the entrypoint of each Podman container. `src/sprout/worker/sandbox/session.py:354-364` sends each tool call to it.
- E10 → D3: `docs/decisions/0008-sprout-harness.md:3` on `origin/feat/sprout-harness` (commit `54e79e9`, not on `main`) That branch records its own harness as an Accepted decision, and it uses the number 0008.
- E11 → D5: `src/sprout/worker/cli.py:333-341` `podman` is the default backend. `resources/services/services.yaml:149-151` disables the microVM server by default.
- E12 → D5: `docs/decisions/0003-sprout-runs-harbor-verifier.md:20-28` ADR-0003 plans to delete the Harbor adapter, because no user needed it. ADR-0010 decides what replaces that plan.
- E13 → D6: Each item in "Moves out" is in this repository today: `src/sprout/worker/jobs/review/job.py:1-9` (failure review), `src/sprout/eval/policies.py:64-93` (BPO and Shepherd), `examples/qwen/run.py:1-5` (experiments), `src/sprout/worker/jobs/grade.py:85-95` (both graders), `src/sprout/rl_driver/messages.py:1-7` (Miles adapter), `src/sprout/worker/jobs/export.py:174-179` (training export).
- E14 → D6: `src/sprout/worker/jobs/rollout.py:92-104`, `src/sprout/worker/profiles.py:19` The worker imports the review and the graders directly, so they cannot move before an interface replaces these imports.
- E15 → D6: `src/sprout/contract/continuation.py:29-32`, `src/sprout/contract/continuation.py:97-106` A branch can insert a message today, but only for mini-swe-agent, and it records the reviewer as the source.
- E16 → D7: `src/sprout/search/outcome.py:50-51` A label function must stay equal to a function in Miles.
- E17 → D7: `src/sprout/runstore/store.py:27` The Run Store writes a reward of 0 for a lost sandbox. In `src/`, only BPO (`src/sprout/eval/policies.py:38-43`) and the Miles adapter (`src/sprout/rl_driver/messages.py:373`) name logprob.
- E18 → D7: `docs/RL_DRIVER.md:421-422` A route without Miles fields exists, but only as an entry point for debugging.

<!-- audience: agent | role: constraints -->
## Constraints (each becomes a test)

UC-1 to UC-3 belong to ADR-0010. The PM reserved R-20261211-2 to R-20261211-5 for the requirements that add the missing tests. Those requirements are not written yet.

- C1: A package imports only the packages below it → `tests/repo/test_layering.py::test_each_package_imports_only_the_packages_below_it`
- C2: The search package and the RL driver reach jobs only over the HTTP API of the Run Store → `tests/search/test_layering.py::test_no_module_of_the_search_package_imports_the_run_store_database_a_worker_or_a_sandbox`, `tests/rl_driver/test_cli.py::test_the_driver_loads_no_code_that_runs_a_job_or_opens_the_run_stores_database`
- C3: A run without a `--backend` flag uses Podman → `tests/worker/test_cli_run.py::test_podman_is_the_default_backend_and_its_store_defaults_to_sprout_podman_store`
- C4: SPROUT refuses a task that needs Windows, a GPU, Compose, task-side MCP servers or a network allowlist → `tests/contract/test_harbor_task.py::test_a_task_that_sprout_cannot_run_is_refused_with_its_file_and_field`, `tests/contract/test_harbor_task.py::test_a_task_with_any_compose_file_is_refused`
- C5 (UC-4): A researcher or an evaluation engineer, on first use or on one host, runs a task on Linux without PostgreSQL. Then they resume from a snapshot. Params: `{runstore: disabled, backend: podman, source_run: "<run_id>", step: "<step_k>"}`. Expected: the run needs no PostgreSQL and records local checkpoints. The resume restores the disk and the conversation. The user does not assemble the history or a checksum by hand → `tests/worker/run/test_point_resume.py::test_a_branch_from_a_point_sends_the_history_of_the_point_unchanged_and_no_new_message` (without a Run Store, on a directory sandbox). For Podman, test: missing, added by R-20261211-2. It covers the same run and resume through `python -m sprout.worker run` on Podman.
- C6 (UC-5): An evaluation or systems engineer with an external grader or plugin uses only core to run an agent, snapshot and resume. Params: `{grade: none, review: none, backend: podman}`. Expected: core completes the run without a dependency on grading or review, and gives checkpoints and a resume result → `tests/worker/run/test_point_resume.py::test_a_branch_from_a_point_has_recovery_points_of_its_own_and_leaves_the_parent_prefix_unchanged` (no grade job and no review job). For the dependency, test: missing, added by R-20261211-3. It covers that no core package imports review or grader code.
- C7 (UC-6): An algorithm researcher writes a search strategy in a separate plugin repo. From there, they start runs, read checkpoints and branch from one checkpoint. Params: `{caller: external_plugin_repo, ops: [run, list_checkpoints, resume]}`. Expected: runs and multi-branch resume work without an import of internal modules → test: missing, added by R-20261211-4. It covers a package outside this repository that does the three operations through the public interface.
- C8 (UC-7): A post-training engineer with Miles or another RL framework submits sampling and branches through a trainer-neutral interface. They extract logprob and reward outside core. Params: `{trainer: generic_or_miles, core_rl_fields: none}`. Expected: core returns generic records without RL fields, and the external RL plugin extracts the training fields → test: missing, added by R-20261211-5. It covers that a core record has no RL field, and that a plugin gets the training fields from that record.
- C9 (UC-8): A post-training engineer debugs the RL driver on one trusted host with a local Miles and no authentication. Params: `{host: "127.0.0.1", port: 11001, driver_token_env: null}`. Expected: loopback requests work without a bearer token → `tests/rl_driver/test_cli.py::test_the_driver_serves_on_its_documented_default_address`, `tests/rl_driver/test_cli.py::test_the_served_app_takes_the_callers_token_from_the_configured_variable` (case `no-authentication`)
- C10 (UC-9): A post-training engineer trains on SWE-rebench V2 with Miles, and configures the official two-sandbox grade in `miles.tasks.<id>.grade`. Params: `{benchmark: swe-rebench-v2, dual_sandbox: true}`. Expected: the grade applies the patch and the hidden tests in isolation, and returns a pass score for the task → `tests/worker/jobs/test_swerebench_grade.py::test_the_diff_of_the_final_snapshot_is_graded_in_a_pristine_sandbox_of_the_task_image`, `tests/rl_driver/test_miles_rollouts.py::test_the_shipped_request_example_returns_the_shipped_result_example`
- C11 (UC-10): An evaluation researcher repeats the experiments of the paper from one failed parent with one budget. Params: `{methods: [baseline, sprout, bpo, shepherd], max_rollouts: 8}`. Expected: each strategy runs within the budget, and the output holds comparable metrics and the branch tree → `tests/examples/test_qwen_run.py::test_an_initial_failure_is_retained_and_each_method_continues_it`, `tests/examples/test_qwen_run.py::test_a_stage_whose_attempts_break_the_protocol_fails` (case `over-budget`), `tests/examples/test_qwen_report.py::test_the_report_of_all_methods_has_the_five_rows_of_the_protocol`, `tests/ops/test_report_task.py::test_mermaid_hangs_the_branch_off_its_step_of_the_parent`
