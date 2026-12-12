# ADR-0010: Keep the Harbor adapters, and add per-step snapshot and resume for OpenHands

Status: Proposed · Date: 2026-12-11

<!-- audience: human | budget: 400 words | no file:line refs -->
## For the reviewer

**Positioning / change (one sentence).** OpenHands trials in Harbor get a snapshot at every step, and a new trial can start from any step.

**What changes vs. today**
| Stays | Moves out | Dropped | New |
| --- | --- | --- | --- |
| Sprout's worker runs the verifier itself | Nothing | Plan to delete the Harbor adapters | Per-step snapshots, a step list, resume and re-verify |

**Decisions**
- D1 [DECIDE] ADR-0003 plans to delete Sprout's Harbor adapters once rewards match, because no user needed Sprout inside Harbor. Do we now keep them and add per-step snapshot and resume? (Source: Engineer, estimate: EM)
  Options: accept and start / revise first / defer · Recommended: accept and start · Revert cost: medium (code rollback or new ADR) · Gives up: deleting the adapters and the Harbor dependency, plus the exclusions in D6 and D8.
  Accepting this ADR starts the work: 4–7 days. The rest of ADR-0003 stays.
- D2 [DECIDE] Where do live tests and real-model acceptance run, and with which model service? (Source: Engineer, recommendation: EM)
  Options: your local machine, reinstalled / another Linux machine with podman and btrfs · Recommended: local, then remove only packages we installed · Revert cost: low · Gives up: without a machine and a key, neither can finish.
  You said 「在本机吧，记得清理」 for the experiments only. Name an OpenAI-compatible service. Put its key in an environment variable there, not in chat.
- D3 [CONFIRM] You said: 「可以approve」. Users change both `--env` and `--agent`, not Harbor's code.
- D4 [CONFIRM] You said, about inserting a turn: 「它可以是作为一个 interface 一样的一个东西」. Sprout delivers the message verbatim, and never writes or chooses it.
- D5 [FYI] The added message comes from a file. Harbor's command line can change text. (Source: Engineer, FYI by EM)
- D6 [FYI] Resume restores disk and conversation, not background processes or terminal state. Tasks needing background services may score 0. The cost shown includes earlier steps. (Source: Engineer)
- D7 [FYI] If a step's snapshot fails, the trial continues, but that step cannot be resumed. Sprout's step numbers differ from Harbor's. Use Sprout's list. (Source: Engineer)
- D8 [FYI] The first round excludes other agents, offline tasks and Harbor 0.28 (0.22.0 stays). (Source: EM)
- D9 [FYI] All four feasibility experiments passed, with a fake model, a test server and an empty agent. Acceptance must prove the full flow with a real model and gateway. (Source: Engineer)

---
<!-- audience: agent | role: evidence | verified-at: 6b73b753d27d1829630f0f840e11d749f4f49dac -->
## Evidence (checker agent; reviewer can skip)

Paths without a prefix are in this repository at the commit above. `harbor/` paths are in the
published `harbor==0.22.0` package. `experiments/` paths are in the Engineer's workspace, not in this
repository.

- E1 → D1: `docs/decisions/0003-sprout-runs-harbor-verifier.md:20-22` plans to delete the adapters and the dependency after the reward check. Line 28 of the same file rejects "Keep Sprout usable inside Harbor", because no current user needs it. Lines 17-20 of the same file hold the part that stays: the worker runs `tests/test.sh` and reads the reward.
- E2 → D1: `src/sprout/eval/harbor/podman.py:31-36` has no snapshot parameter, and `src/sprout/eval/harbor/podman.py:70-84` always pins the task image. `src/sprout/eval/harbor/environment.py:152` always copies the task's files into the sandbox. So the adapters cannot start a trial from a snapshot today.
- E3 → D1: `src/sprout/worker/gateway/server.py:246-248` gives each model request to a `RequestPolicy` (`src/sprout/worker/gateway/server.py:60-70`) before the gateway forwards it. A capture between two steps can use this hook.
- E4 → D2: `tests/support/live.py:63-73` refuses a live test without podman or a btrfs store, and `tests/support/live.py:78-82` then skips it. A skipped live test proves nothing.
- E5 → D3: `harbor/cli/trials.py:128-133` and `harbor/cli/trials.py:281-286` accept a custom import path for `--agent` and for `--env`. So neither option needs a change in Harbor.
- E6 → D3: `harbor/agents/installed/openhands_sdk_runner.py:274-279` creates the `Conversation` without a persistence directory. So `--env` alone does not save the conversation.
- E7 → D4: `experiments/e3-openhands-resume/artifacts/comparison_report.json:84-101` shows an added message one time, directly after the tool result of step 3, with the earlier messages unchanged.
- E8 → D5: `harbor/cli/utils.py:134` strips the value of an agent option, and `harbor/cli/utils.py:138` parses it as JSON.
- E9 → D6: `src/sprout_sandbox/podman_pool.py:302-305` refuses a podman snapshot that is not disk-only, because a btrfs snapshot holds files and not processes.
- E10 → D6: `experiments/e3-openhands-resume/artifacts/comparison_report.json:216-221` reports 1000 prompt and 140 completion tokens after a resume from step 3. Lines 103-116 give 600 and 90 for steps 1 to 3, and 400 and 50 for step 4.
- E11 → D7: `src/sprout/worker/checkpoint/checkpointer.py:8` says that the worker reuses the last snapshot after a failed capture. The Harbor path must not copy this behavior.
- E12 → D7: `harbor/agents/installed/openhands_sdk_runner.py:89-98` gives the user message a number, and `harbor/agents/installed/openhands_sdk_runner.py:152-153` numbers every entry again. So these numbers do not count model replies only.
- E13 → D7: `ops/report/views.py:1555-1557` finds no steps for a Harbor trial that has no `agent/trajectory.jsonl`.
- E14 → D8: `pyproject.toml:21` pins `harbor==0.22.0`.
- E15 → D9: `experiments/e124-podman-harbor/artifacts/e1_report.json:19-24`: 20 of 20 snapshots succeeded during one running command, and the restored sandbox had each file that was synced before the snapshot.
- E16 → D9: `experiments/e124-podman-harbor/artifacts/e2_report.json:9-13`: two sandboxes with a token got 200, and one without a token got 401. The server was a `ThreadingHTTPServer` (`experiments/e124-podman-harbor/run_e2.py:90`), not `GatewayServer`.
- E17 → D9: `experiments/e3-openhands-resume/artifacts/comparison_report.json:52-83`: the first request after a resume had the same messages as the held request, and step 3 ran one time. The only other difference was the workspace path in the `tools` field. The model was a mock HTTP server (`experiments/e3-openhands-resume/run_e3.py:4`).
- E18 → D9: `experiments/e124-podman-harbor/artifacts/e4_report.json:14-19`: the shared and the separate verifier each gave reward 1.0 from one snapshot. The agent was `nop` (`experiments/e124-podman-harbor/run_e4.py:227`).

<!-- audience: agent | role: constraints -->
## Constraints (each becomes a test)

The PM confirmed UC-1, UC-2 and UC-3. Their parameters are copied from section 5 of the R-20261211-1
spec (`specs/R-20261211-1.md` in the Engineer's workspace). "New" marks a test file that does not
exist at the commit above. "Extended" marks a test file that exists without these cases.

- C1: `src/sprout/worker/` and `src/sprout_sandbox/` do not import `sprout.eval`, so they do not import `src/sprout/eval/harbor/` → `tests/repo/test_layering.py::test_each_package_imports_only_the_packages_below_it` (exists)
- C2: The worker's own `harbor` grade stays, and gives the same rewards as Harbor's trials → `tests/sprout_sandbox/test_harbor_grade_live.py` (exists, `slow`)
- C3: A step whose snapshot fails has an empty snapshot ID and is not resumable. It never names an earlier snapshot → `tests/eval/test_harbor_checkpointing.py` (new, added by R-20261211-1) and `tests/ops/test_report_snapshots.py` (extended by R-20261211-1)
- C4: A trial with `snapshot` requires `source_run_id` and `source_step`. If one is missing, it raises `ValueError` → `tests/eval/test_harbor_environment.py` (extended by R-20261211-1)
- C5: The added message reaches the conversation byte for byte, without a strip or a JSON parse → `tests/eval/test_harbor_openhands.py` (new, added by R-20261211-1)
- C6 (UC-1): A Harbor user runs an OpenHands task in Sprout's sandbox. Parameters: `task_dir=tests/fixtures/harbor/shell-task`, `backend=podman`, `env=sprout`, `agent=sprout_openhands`, `harbor_version=0.22.0`; unit payloads covering normal multi-step, parallel tool calls in 1 reply, identical retry, malformed reply, and snapshot failure (`session.snapshot -> None`). Expected: the step increments once per model reply. Parallel tool calls are 1 step, and a malformed reply is 1 step. An identical retry reuses the snapshot. A snapshot failure emits `captured=False`, `reason="failed"`, `snapshot_id=""` (never an earlier snapshot), and forwards without HTTP 400. The final snapshot excludes `/tests/` → `tests/eval/test_harbor_checkpointing.py` (new, added by R-20261211-1)
- C7 (UC-1): The user lists the steps of a finished trial. Parameters: Harbor trial directory with `config.json`, `agent/trajectory.json`, `agent/trajectory.jsonl` containing both `captured` and `failed` gateway checkpoints. Expected: `python -m ops.report snapshots <trial_dir>` exits 0, lists every Sprout step, marks captured steps `branch_point=True`, marks failed steps `branch_point=False` (`-` / not resumable, no earlier snapshot ID), and prints the explicit `SPROUT step != Harbor trajectory.json step_id` warning → `tests/ops/test_report_snapshots.py` (extended by R-20261211-1)
- C8 (UC-1): The trial takes snapshots while a command runs. Parameters: `mode=live`, `backend=podman`, `task_dir=tests/fixtures/harbor/shell-task`: active `exec` + attached snapshot pool; `oracle`/`nop` trials without step checkpointing. Expected: the active `exec` exits 0 while snapshots succeed and contain fsynced files. `forget` leaves the original sandbox intact. `oracle`/`nop` trials without checkpointing leave zero snapshots → `tests/sprout_sandbox/test_podman_live.py` (`slow`, extended by R-20261211-1) and `tests/sprout_sandbox/test_harbor_live.py` (`slow`, the zero-snapshot case exists)
- C9 (UC-2): The user starts a new trial from the snapshot of step k. Parameters: `task_dir=tests/fixtures/harbor/shell-task`, `backend=podman`, `verifier_modes=[shared, separate]`, `step_k=2` (`1<=k<N`) + unit final-step `k=N`, `source_run_id`, `source_step`, missing `source_run_id`/`source_step`, missing snapshot ID. Expected: the agent boots from the snapshot, skipping pull/`_populate()`, and records `snapshot`, `source_run_id`, `source_step` in the upper-layer receipt and `fork.origin` (without mutating `<store>/snapshots/<id>.json`). The `separate` verifier ignores `snapshot`/`source_run_id`/`source_step` (`is_separate_verifier=True`, `ignored_snapshot`) and boots the task image. A missing `source_run_id`, a missing/invalid `source_step`, or a missing snapshot raises `ValueError` → `tests/eval/test_harbor_environment.py` (extended by R-20261211-1)
- C10 (UC-2): The resumed conversation continues without a repeat. Parameters: OpenHands runner + mock LLM server: `step_k=2` (and final step `k=N`), `RESUME_MODE=1`, no `resume_message_file`. Expected: the `messages` of the first resumed request exactly match held request `k+1` (no extra user message, silent on terminal reset). The tools of step `k` do not re-execute. The new `trajectory.json` and the OpenHands native cost/tokens include steps `1..k` → `tests/eval/test_harbor_openhands.py` (new, added by R-20261211-1)
- C11 (UC-2): The user resumes two times from one snapshot, and Harbor's verifier runs again. Parameters: `mode=live`, `task_dir=tests/fixtures/harbor/shell-task`, `backend=podman`, `verifier_modes=[shared, separate]`, `reuse_count=2` (2 independent resumes from the same snapshot). Expected: the `shared` and `separate` trials both produce `result.json` with `reward == 1.0`. The agent's file edits in the snapshot are preserved. The `separate` verifier boots the task image. The original snapshot stays `ro=true` and reusable across both independent trials → `tests/sprout_sandbox/test_harbor_live.py` (`slow`, extended by R-20261211-1)
- C12 (UC-3): The user resumes with one added message. Parameters: `step_k=2` and final step `FINISHED`, `resume_message_file` with 3 verbatim PM samples: (1) `"Stop editing config; inspect tests/test_app.py and fix the failing assertion."`, (2) `'{"hint": true, "step": 2}'`, (3) `"  Re-run pytest -q\nCheck exit code."`; plus negative case `snapshot=None` + `resume_message_file`. Expected: a run that is not a resume raises `ValueError`. Each resumed run delivers its file bytes 100% verbatim via `send_message()` once, immediately after the tool result of step `k` (no strip, no JSON mutation). A final step in state `FINISHED` wakes cleanly. The original snapshot is unchanged → `tests/eval/test_harbor_openhands.py` (new, added by R-20261211-1)
- C13 (UC-1, UC-2, UC-3): The full flow works with a real model. Parameters: `mode=live-e2e`: 1 public networked Harbor task requiring >=3 steps, no persistent background service, with official `tests/test.sh`; any OpenAI-compatible real LLM endpoint supporting tool calling; real SPROUT `GatewayServer`; `step_k=2`; UC-3 sample `"Verify your current changes with a shell command before finishing."`. Expected: the fresh run saves per-step snapshots and Harbor outputs. `ops.report snapshots` lists steps and snapshot IDs. A direct resume from `step_k=2` and a UC-3 injected resume continue without re-running steps `1..2`, keep the `step_k=2` snapshot read-only/reusable, record `source_run_id`/`source_step`, and complete Harbor verification with a verifier score → "Slow E2E acceptance run". No test file exists or is planned. The check is the commands in section 6 of the R-20261211-1 spec, with their output in the pull request of R-20261211-1.
