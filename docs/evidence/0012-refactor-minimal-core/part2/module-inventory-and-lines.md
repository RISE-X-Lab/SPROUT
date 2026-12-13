# ADR-0012 Part 2: Module Inventory and `src/` Line Counts

- **Baseline**: `origin/refactor` (`199851eff06f1cdc9ba67332a94054c5a2147e58`)
- **Code commit**: `cf947a9` (`feat/0012-refactor-minimal-core-part2`)
- **Total `src/` size**: `145` modules / `28,244` lines → `30` modules / `4,136` lines (`-115` modules, `-24,108` lines, `-85.4%`)

## Package Summary (Before vs After)

| Package / File | Before (modules / lines) | After (modules / lines) | Change |
| --- | --- | --- | --- |
| `src/sprout/__init__.py` | 1 / 1 | 1 / 1 | Unchanged |
| `src/sprout/contract/` | 9 / 1,348 | — | Deleted (stays on `main`) |
| `src/sprout/eval/` | 6 / 2,071 | — | Deleted (stays on `main`) |
| `src/sprout/gateway/` | — | 5 / 643 | Renamed / moved from `src/sprout/worker/` |
| `src/sprout/harbor/` | 5 / 671 | 7 / 802 | +2 modules, +131 lines |
| `src/sprout/resource.py` | 1 / 26 | — | Deleted (stays on `main`) |
| `src/sprout/rl_driver/` | 6 / 1,107 | — | Deleted (stays on `main`) |
| `src/sprout/run/` | — | 7 / 889 | Renamed / moved from `src/sprout/worker/` |
| `src/sprout/runstore/` | 9 / 1,998 | — | Deleted (stays on `main`) |
| `src/sprout/search/` | 9 / 1,719 | — | Deleted (stays on `main`) |
| `src/sprout/services/` | 13 / 3,086 | — | Deleted (stays on `main`) |
| `src/sprout/worker/` | 76 / 14,426 | — | Deleted (stays on `main`) |
| `src/sprout_sandbox/` | 10 / 1,791 | 10 / 1,801 | +0 modules, +10 lines |
| **Total (`src/`)** | **145 / 28,244** | **30 / 4,136** | **-115 modules, -24,108 lines (-85.4%)** |

## Renamed and Moved Modules (ADR-0012 E21)

| Before (`199851e`) | After (`cf947a9`) | Scope Note |
| --- | --- | --- |
| `src/sprout/worker/gateway/{__init__,auth,completions,routing,server}.py` | `src/sprout/gateway/` | Imports updated; `endpoint()` inlined into `routing.py`; `completions.py` kept (ADR-0011 E3) |
| `src/sprout/contract/sampling.py::endpoint` | `src/sprout/gateway/routing.py::endpoint` | Inlined directly into `routing.py` |
| `src/sprout/worker/run/{events,journal,control}.py` | `src/sprout/run/{events,journal,control}.py` | Imports updated |
| `src/sprout/worker/run/sweep.py` | `src/sprout/run/sweep.py` | Podman-only; accepts trial dir or `.jsonl` journal |
| `src/sprout/worker/run/reap.py` + `resources.py::_pid_alive` | `src/sprout/run/reap.py` | Podman-only (`PodmanClient`, `parse_duration`, `_pid_alive`); dropped `AgentEnvClient` and `ResourceLedger` |
| `src/sprout/worker/doctor.py` | `src/sprout/run/doctor.py` | Keeps `podman`, `store`, `runtime`, `keyring` checks (Part 3 drops `runtime`) |
| `src/sprout/worker/jobs/harbor/overlay.py` | `src/sprout/harbor/overlay.py` | Keeps `ImageOverlay`, `parse_overlay`, `overlay_for`; deleted unused `replay()` |
| `src/sprout/worker/tools/interceptors/shell_context.py::shell_command` | `src/sprout/harbor/shell.py::shell_command` | Temporary until Part 3 replaces runtime with `podman exec` |
| `src/sprout/contract/backend.py::default_podman_store` | `src/sprout_sandbox/btrfs_store.py::default_podman_store` | Placed beside `BtrfsStore` and `store_problem()` |
| `tests/worker/gateway/` | `tests/gateway/` | Imports updated; added `endpoint()` tests |
| `tests/worker/test_doctor.py`, `tests/worker/run/{test_journal,test_control,test_cleanup_commands,test_podman_client}.py` | `tests/run/` | Imports updated; trimmed worker/ledger/microVM cases |
| `tests/worker/jobs/test_harbor_overlay.py` | `tests/harbor/test_overlay.py` | Kept `parse_overlay` / `overlay_for` tests; dropped `replay()` tests |

## Deleted Top-Level & Non-`src/` Areas (Preserved on `main`)

- `src/sprout/{worker,runstore,services,search,eval,rl_driver,contract}/` and `src/sprout/resource.py`
- `resources/`, `examples/`
- `ops/report/`, `ops/gc_layers.py`, `ops/contracts/mini-swe-agent.yaml`
- `docs/{ARCHITECTURE,EVALUATION,EXPERIMENTS,MODEL_ENDPOINTS,RL_DRIVER,RUNSTORE,SERVICES}.md` and 25 unreferenced SVGs in `docs/figures/` (kept `logo.svg`, `logo-dark.svg`, `btn-*.svg`, `harbor-plugin-networks.svg`)
- `tests/{worker,runstore,services,search,eval,rl_driver,contract,examples}/`, `tests/ops/{test_report_*.py,trees.py,test_gc_layers.py}`, `tests/sprout_sandbox/test_harbor_grade_live.py`, `tests/support/{runstore.py,test_runstore.py}`, `tests/fixtures/inspect/`

## Full `src/` Module Inventory After Part 2 (30 modules, 4,136 lines)

| Module | Lines |
| --- | ---: |
| `src/sprout/gateway/auth.py` | 29 |
| `src/sprout/gateway/completions.py` | 23 |
| `src/sprout/gateway/__init__.py` | 18 |
| `src/sprout/gateway/routing.py` | 157 |
| `src/sprout/gateway/server.py` | 416 |
| `src/sprout/harbor/checkpoint.py` | 111 |
| `src/sprout/harbor/environment.py` | 310 |
| `src/sprout/harbor/__init__.py` | 11 |
| `src/sprout/harbor/openhands.py` | 179 |
| `src/sprout/harbor/openhands_runner.py` | 59 |
| `src/sprout/harbor/overlay.py` | 107 |
| `src/sprout/harbor/shell.py` | 25 |
| `src/sprout/__init__.py` | 1 |
| `src/sprout/run/control.py` | 110 |
| `src/sprout/run/doctor.py` | 127 |
| `src/sprout/run/events.py` | 92 |
| `src/sprout/run/__init__.py` | 11 |
| `src/sprout/run/journal.py` | 172 |
| `src/sprout/run/reap.py` | 255 |
| `src/sprout/run/sweep.py` | 122 |
| `src/sprout_sandbox/backends.py` | 156 |
| `src/sprout_sandbox/btrfs_store.py` | 187 |
| `src/sprout_sandbox/__init__.py` | 22 |
| `src/sprout_sandbox/podman_cli.py` | 91 |
| `src/sprout_sandbox/podman_containers.py` | 293 |
| `src/sprout_sandbox/podman_images.py` | 248 |
| `src/sprout_sandbox/podman_pool.py` | 343 |
| `src/sprout_sandbox/pool.py` | 318 |
| `src/sprout_sandbox/result.py` | 97 |
| `src/sprout_sandbox/sandbox.py` | 46 |
| **Total** | **4136** |

## Full `src/` Module Inventory Before Part 2 (145 modules, 28,244 lines)

| Module | Lines |
| --- | ---: |
| `src/sprout/contract/backend.py` | 85 |
| `src/sprout/contract/continuation.py` | 164 |
| `src/sprout/contract/harbor_task.py` | 468 |
| `src/sprout/contract/__init__.py` | 4 |
| `src/sprout/contract/messages.py` | 158 |
| `src/sprout/contract/mini_history.py` | 274 |
| `src/sprout/contract/run_spec.py` | 77 |
| `src/sprout/contract/sampling.py` | 90 |
| `src/sprout/contract/storage.py` | 28 |
| `src/sprout/eval/evaluate.py` | 913 |
| `src/sprout/eval/gate.py` | 360 |
| `src/sprout/eval/groups.py` | 141 |
| `src/sprout/eval/__init__.py` | 10 |
| `src/sprout/eval/jobs.py` | 338 |
| `src/sprout/eval/policies.py` | 309 |
| `src/sprout/harbor/checkpoint.py` | 111 |
| `src/sprout/harbor/environment.py` | 310 |
| `src/sprout/harbor/__init__.py` | 11 |
| `src/sprout/harbor/openhands.py` | 180 |
| `src/sprout/harbor/openhands_runner.py` | 59 |
| `src/sprout/__init__.py` | 1 |
| `src/sprout/resource.py` | 26 |
| `src/sprout/rl_driver/driver.py` | 121 |
| `src/sprout/rl_driver/__init__.py` | 1 |
| `src/sprout/rl_driver/ledger.py` | 162 |
| `src/sprout/rl_driver/__main__.py` | 82 |
| `src/sprout/rl_driver/messages.py` | 548 |
| `src/sprout/rl_driver/server.py` | 193 |
| `src/sprout/runstore/api.py` | 221 |
| `src/sprout/runstore/client.py` | 99 |
| `src/sprout/runstore/config.py` | 146 |
| `src/sprout/runstore/index.py` | 159 |
| `src/sprout/runstore/__init__.py` | 4 |
| `src/sprout/runstore/__main__.py` | 41 |
| `src/sprout/runstore/payload.py` | 114 |
| `src/sprout/runstore/specs.py` | 435 |
| `src/sprout/runstore/store.py` | 779 |
| `src/sprout_sandbox/backends.py` | 156 |
| `src/sprout_sandbox/btrfs_store.py` | 177 |
| `src/sprout_sandbox/__init__.py` | 22 |
| `src/sprout_sandbox/podman_cli.py` | 91 |
| `src/sprout_sandbox/podman_containers.py` | 293 |
| `src/sprout_sandbox/podman_images.py` | 248 |
| `src/sprout_sandbox/podman_pool.py` | 343 |
| `src/sprout_sandbox/pool.py` | 318 |
| `src/sprout_sandbox/result.py` | 97 |
| `src/sprout_sandbox/sandbox.py` | 46 |
| `src/sprout/search/client.py` | 61 |
| `src/sprout/search/coordinator.py` | 208 |
| `src/sprout/search/group.py` | 219 |
| `src/sprout/search/__init__.py` | 1 |
| `src/sprout/search/outcome.py` | 154 |
| `src/sprout/search/rerun.py` | 90 |
| `src/sprout/search/rounds.py` | 559 |
| `src/sprout/search/spec.py` | 191 |
| `src/sprout/search/stages.py` | 236 |
| `src/sprout/services/health.py` | 277 |
| `src/sprout/services/__init__.py` | 20 |
| `src/sprout/services/__main__.py` | 716 |
| `src/sprout/services/podman.py` | 147 |
| `src/sprout/services/render.py` | 45 |
| `src/sprout/services/secrets.py` | 73 |
| `src/sprout/services/setup/findings.py` | 168 |
| `src/sprout/services/setup/__init__.py` | 7 |
| `src/sprout/services/setup/templates.py` | 86 |
| `src/sprout/services/setup/wizard.py` | 558 |
| `src/sprout/services/spec.py` | 540 |
| `src/sprout/services/state.py` | 102 |
| `src/sprout/services/supervisor.py` | 347 |
| `src/sprout/worker/agents/__init__.py` | 10 |
| `src/sprout/worker/agents/mini_swe/agent.py` | 284 |
| `src/sprout/worker/agents/mini_swe/history.py` | 396 |
| `src/sprout/worker/agents/mini_swe/__init__.py` | 1 |
| `src/sprout/worker/agents/mini_swe/model.py` | 204 |
| `src/sprout/worker/agents/mini_swe/runtime.py` | 256 |
| `src/sprout/worker/agents/mini_swe/sandbox.py` | 199 |
| `src/sprout/worker/agents/mini_swe/slot.py` | 73 |
| `src/sprout/worker/agents/mini_swe/tools.py` | 166 |
| `src/sprout/worker/agents/nop.py` | 24 |
| `src/sprout/worker/agents/oracle.py` | 127 |
| `src/sprout/worker/agents/slot.py` | 73 |
| `src/sprout/worker/attempts.py` | 887 |
| `src/sprout/worker/checkpoint/checkpointer.py` | 202 |
| `src/sprout/worker/checkpoint/__init__.py` | 1 |
| `src/sprout/worker/checkpoint/rollback.py` | 141 |
| `src/sprout/worker/cleanup.py` | 146 |
| `src/sprout/worker/cli.py` | 473 |
| `src/sprout/worker/doctor.py` | 128 |
| `src/sprout/worker/files.py` | 39 |
| `src/sprout/worker/gateway/auth.py` | 30 |
| `src/sprout/worker/gateway/completions.py` | 23 |
| `src/sprout/worker/gateway/__init__.py` | 20 |
| `src/sprout/worker/gateway/routing.py` | 136 |
| `src/sprout/worker/gateway/server.py` | 416 |
| `src/sprout/worker/__init__.py` | 18 |
| `src/sprout/worker/jobs/export.py` | 239 |
| `src/sprout/worker/jobs/grade.py` | 570 |
| `src/sprout/worker/jobs/harbor/files.py` | 102 |
| `src/sprout/worker/jobs/harbor/grade.py` | 319 |
| `src/sprout/worker/jobs/harbor/__init__.py` | 6 |
| `src/sprout/worker/jobs/harbor/overlay.py` | 132 |
| `src/sprout/worker/jobs/__init__.py` | 1 |
| `src/sprout/worker/jobs/review/branching.py` | 822 |
| `src/sprout/worker/jobs/review/branch_plan.py` | 274 |
| `src/sprout/worker/jobs/review/__init__.py` | 1 |
| `src/sprout/worker/jobs/review/job.py` | 734 |
| `src/sprout/worker/jobs/review/leak/__init__.py` | 1 |
| `src/sprout/worker/jobs/review/leak/judge.py` | 590 |
| `src/sprout/worker/jobs/review/leak/terms.py` | 156 |
| `src/sprout/worker/jobs/review/prompts.py` | 129 |
| `src/sprout/worker/jobs/review/request_size.py` | 230 |
| `src/sprout/worker/jobs/review/structured_review.py` | 185 |
| `src/sprout/worker/jobs/review/transport.py` | 265 |
| `src/sprout/worker/jobs/rollout.py` | 429 |
| `src/sprout/worker/kept.py` | 122 |
| `src/sprout/worker/__main__.py` | 4 |
| `src/sprout/worker/manager.py` | 310 |
| `src/sprout/worker/profiles.py` | 83 |
| `src/sprout/worker/run/atif.py` | 251 |
| `src/sprout/worker/run/control.py` | 110 |
| `src/sprout/worker/run/events.py` | 94 |
| `src/sprout/worker/run/__init__.py` | 20 |
| `src/sprout/worker/run/journal.py` | 172 |
| `src/sprout/worker/run/reap.py` | 437 |
| `src/sprout/worker/run/resources.py` | 233 |
| `src/sprout/worker/run/rollout.py` | 128 |
| `src/sprout/worker/run/runner.py` | 488 |
| `src/sprout/worker/run/sweep.py` | 121 |
| `src/sprout/worker/sandbox/backends.py` | 222 |
| `src/sprout/worker/sandbox/commands.py` | 54 |
| `src/sprout/worker/sandbox/image_shell.py` | 53 |
| `src/sprout/worker/sandbox/__init__.py` | 1 |
| `src/sprout/worker/sandbox/session_loop.py` | 76 |
| `src/sprout/worker/sandbox/session.py` | 364 |
| `src/sprout/worker/sandbox/spawn.py` | 93 |
| `src/sprout/worker/sandbox/template_recipe.py` | 195 |
| `src/sprout/worker/sandbox/templates.py` | 371 |
| `src/sprout/worker/tools/access.py` | 307 |
| `src/sprout/worker/tools/__init__.py` | 4 |
| `src/sprout/worker/tools/interceptors/__init__.py` | 44 |
| `src/sprout/worker/tools/interceptors/mutation.py` | 62 |
| `src/sprout/worker/tools/interceptors/shell_context.py` | 60 |
| `src/sprout/worker/tools/pipeline.py` | 174 |
| `src/sprout/worker/tools/result.py` | 77 |
| `src/sprout/worker/tools/schema.py` | 38 |
| **Total** | **28244** |
