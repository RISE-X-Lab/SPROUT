# ADR-0009: Product positioning and current architecture

- **Status:** Proposed
- **Date:** 2026-12-11
- **Participants:** user, PM, EM, Engineer
- **Revert cost:** documentation only until follow-up PRs change code or interfaces; this ADR sets
  the product boundary that later scope decisions reference.

## Context

The SPROUT repository at commit `6b73b75` combines underlying coding-agent execution and per-step
snapshot infrastructure with paper evaluation workflows and Miles RL training adapters, without a
recorded product positioning decision. During product kick-off, the team (user, PM, EM, Engineer)
aligned on positioning SPROUT as an open-source foundational execution platform, separating core
infrastructure from upper-layer plugins and scenarios in a separate repository, adopting Harbor
integration (1B environment integration as the primary multi-harness onboarding path with 2A
per-step resume), and decoupling core interfaces from RL-specific concepts.

## Positioning

### What the product is

SPROUT is an open-source, low-friction core execution platform for coding agents that provides
reusable per-step disk snapshots and resume from any checkpoint, with generic external interfaces
and optional turn-injection hooks, supporting multiple single-agent harnesses and multiple external
RL trainers or evaluation systems.

### Target users

- **AI researchers and evaluation engineers** who want per-step checkpointing, reproducible
  execution, and arbitrary-step resume for external coding agent harnesses (currently
  `mini-swe-agent`, next validating OpenHands via Harbor 1B integration) with fast onboarding on
  Linux (`README.md:60-75`, `docs/HARBOR_PLUGIN.md:3-14`).
- **Post-training algorithm and systems engineers** using Miles or other RL trainers who consume
  coding-agent rollouts and branched trajectories through a trainer-agnostic interface while keeping
  RL-specific fields (such as `logprob` and `reward`) in upper-layer plugins (`docs/RL_DRIVER.md:4,63`).
- **Researchers and plugin developers** building custom test-time search or branching strategies
  (such as SPROUT failure review, BPO, and Shepherd) in a separate upper-layer plugins repository
  over SPROUT's public interface (`examples/qwen/PROTOCOL.md:3-8`).

### What they use it for

**Core platform (in the SPROUT repository):**

- Per-step disk snapshots and resume from any intermediate step (default backend: rootless Podman
  with btrfs, `src/sprout_sandbox/btrfs_store.py:1-15`; AgentENV microVM path retained,
  `resources/services/services.yaml:149-152`).
- Single-host execution and resume without requiring PostgreSQL (`README.md:60-75`,
  `docs/ARCHITECTURE.md:61-76`, `src/sprout/worker/cli.py:82-107`).
- Running tasks without requiring grading or failure review.
- Harbor 1B environment integration as the primary entry for multi-harness onboarding, starting with
  OpenHands per-step resume (user-confirmed: users switch both `--env` and `--agent` flags without
  modifying Harbor source code, running unmodified OpenHands with conversation persistence enabled),
  while retaining the existing Harbor task reader (`src/sprout/contract/harbor_task.py:8-16`,
  `src/sprout/eval/harbor/`).
- Generic public interfaces for external search strategies and trainer-agnostic callers, and generic
  raw-record / turn-injection extension points without RL-specific semantics.

**Upper-layer plugins and scenarios (to live in a separate repository once public core interfaces
stabilize):**

- SPROUT failure-review branching and controlled evaluation baselines (`bpo`, `shepherd`,
  `examples/qwen/PROTOCOL.md:3-8,37-82`).
- Task grading adapters (including SWE-rebench V2 dual-sandbox grading,
  `resources/rl_driver/config.example.json:17-31`).
- Miles-specific wire protocol (`docs/RL_DRIVER.md:4,63`) and RL training-data / `logprob` /
  `reward` extraction.

**Core boundaries aligned with EM:**

1. Single-host run, checkpoint listing, and resume do not depend on PostgreSQL.
2. Core runs tasks without requiring grading or failure review.
3. Search strategies trigger runs, inspect checkpoints, and branch only through public interfaces.
4. The trainer interface carries no trainer-specific concepts, and core carries no RL-specific
   concepts (`logprob`, `reward`, training export formats).

### What the product does not do

- Does not build a custom coding agent harness (Go `runtime/sprout-runtime` is not a core
  positioning goal; unused tools `grep_files`, `web_fetch`, and `web_search` have no confirmed use
  case on `main`, while runtime removal depends on later engineering work; `runtime/README.md:11-20`,
  `src/sprout/worker/agents/mini_swe/tools.py:15-30`, `src/sprout/worker/agents/oracle.py:89-90`).
- Does not support multi-agent collaboration or orchestration (supports multiple single-agent
  harnesses only; OpenCollab / PR #1 is deferred).
- Does not host upper-layer plugins or scenario logic inside the SPROUT core repository (upper-layer
  plugins belong in a separate repository).
- Does not embed RL trainers, advantage/loss computation, inference engines, or RL-specific fields
  (`logprob`, `reward`) in core.
- Does not distribute benchmark datasets or build task images on the fly; does not support Windows,
  GPU/TPU, Docker Compose multi-container tasks, task-side MCP servers, or network allowlists
  (`docs/HARBOR_PLUGIN.md:181-214`, `src/sprout/contract/harbor_task.py:8-16`).
- Does not restore live background processes or RAM state on Podman+btrfs checkpoints (disk files
  and agent conversation state only; `src/sprout_sandbox/podman_pool.py:302-305`,
  [ADR-0004](0004-grade-in-kept-sandbox.md)).
- Does not provide cross-host shared-storage scheduling (a single search is host-affine,
  [ADR-0007](0007-search-affinity-and-host-loss.md)), multi-tenant auth, or a Web UI
  (`ops/report/cli.py:137-200` is a read-only CLI).

## Current architecture

Recorded by EM against commit 6b73b75:

- Sprout runs as separate processes: Miles → RL driver → Run Store (PostgreSQL) → one worker per host (`docs/decisions/0001-runtime-component-packages.md:11-13`).
- `tests/repo/test_layering.py:28-37` enforces the package import direction. `contract` imports nothing. `runstore` imports `contract`. `worker` and `search` import `contract` and `runstore`. `rl_driver` adds `search`. `eval` adds `search` and `worker`. `services` imports only `contract`.
- All entry points are `python -m` modules. `pyproject.toml` declares no console scripts.
- `sprout.worker start` claims and runs Run Store jobs (`src/sprout/worker/cli.py:262-287`). `sprout.worker run` runs one mini-swe-agent run directly (`src/sprout/worker/cli.py:64-127`).
- `sprout.runstore init|serve` creates the schema or serves the HTTP API (`src/sprout/runstore/__main__.py:13-37`).
- `sprout.rl_driver` serves the Miles adapter (`src/sprout/rl_driver/__main__.py:19-78`).
- `sprout.services` manages local services (`src/sprout/services/__main__.py:643-698`).
- `sprout.eval.evaluate` and `sprout.eval.gate` evaluate tasks and gate them with oracle=1 and nop=0 (`src/sprout/eval/evaluate.py:884`, `src/sprout/eval/gate.py:1-12`).
- `ops.report` is a read-only run viewer (`ops/report/cli.py:137-200`).
- Clients (`rl_driver`, `eval`) submit jobs through `search.Coordinator` (`src/sprout/rl_driver/driver.py:1-6`).
- Run Store accepts 3 job kinds: rollout, grade and review (`src/sprout/runstore/specs.py:414-424`). It stores them in PostgreSQL (`resources/runstore/schema.sql:1-123`).
- Workers claim jobs with `FOR UPDATE SKIP LOCKED`. All jobs with the same affinity key run on the same host (`src/sprout/runstore/store.py:383-405`).
- Each attempt runs in a subprocess `sprout.worker.jobs.rollout`, which gets its payload on stdin (`src/sprout/worker/attempts.py:643-668`). The subprocess writes `outcome.json`, and the worker publishes it (`src/sprout/worker/jobs/rollout.py:413-426`, `src/sprout/worker/attempts.py:583`).
- `Runner` sets up the sandbox, the tools, the model gateway and the agent slot, in that order. Each run ends with a disk snapshot (`src/sprout/worker/run/runner.py:1-17`, `:146-170`).
- Direct path: `sprout.worker run` builds a `RunSpec` and calls `Runner().run()` without Run Store (`src/sprout/worker/cli.py:82-107`).
- Model path: the agent sees only the worker gateway `base_url`. The gateway routes by model name and swaps in upstream credentials (`src/sprout/worker/run/runner.py:338-362`, `src/sprout/worker/gateway/routing.py:1-10`). The upstream can be LiteLLM at `127.0.0.1:4000` (`resources/services/litellm.yaml:1-15`).
- Sandboxes: rootless podman with btrfs snapshots (`src/sprout_sandbox/btrfs_store.py:1-15`), or AgentENV microVM, which is `enabled: false` by default (`resources/services/services.yaml:149-152`).
- In-sandbox tools: Go `runtime/sprout-runtime` serves JSON-RPC `tools/list` and `tools/call` (`runtime/main.go:65-72`).
- RL driver state is a SQLite ledger (`src/sprout/rl_driver/ledger.py:1-11`).
- Checkpoints are per model turn. The first tool call of a turn takes the snapshot of the turn before it (`src/sprout/worker/tools/access.py:9-12`, `:247-261`). If no call could have changed a file, Sprout reuses the last snapshot (`src/sprout/worker/checkpoint/checkpointer.py:105-115`).
- `src/sprout/eval/harbor/` is a Harbor environment on a Sprout podman sandbox. It runs only Harbor's `oracle` and `nop` agents, as the reference for the worker's grades (`docs/HARBOR_PLUGIN.md:3-14`). It takes no snapshots and has no option to start from one (`src/sprout/eval/harbor/podman.py:32-36`). It runs commands through the Go runtime's `shell` tool (`src/sprout/eval/harbor/environment.py:87-88`, `:252-257`).

## Use cases

| ID | User | Situation | Parameters | Expected behavior |
| --- | --- | --- | --- | --- |
| UC-1 | AI researcher / eval engineer running OpenHands on Harbor (Linux) | Runs a Harbor OpenHands task on SPROUT (Podman+btrfs) by switching both `--env` and `--agent` flags without modifying Harbor source code (user-confirmed; unmodified OpenHands with conversation persistence enabled) | `entry=harbor, env=sprout, agent=sprout_openhands, backend=podman, checkpoint=per_model_turn` | Task completes with standard Harbor trial output, captures one checkpoint per model turn containing both disk state and conversation state, and SPROUT lists step IDs and snapshot IDs (SPROUT checkpoint step numbers do not equal Harbor `trajectory.json` `step_id` values; resume always uses the SPROUT step listing). |
| UC-2 | AI researcher / eval engineer with an existing OpenHands run on SPROUT | Resumes the same task from any chosen intermediate step `step_k` | `source_run=<run_id>, step=step_k, backend=podman, readonly_source=true` | OpenHands continues from `step_k` disk state and conversation state without re-running steps `1..k`; after completion, re-runs the task's verifier in a new Harbor trial and produces a scored result; Podman snapshots restore only disk and conversation state and do not restore live background processes (tasks relying on background services started before `step_k` may score 0; [ADR-0004](0004-grade-in-kept-sandbox.md)); by OpenHands default, the new trajectory includes the inherited history of steps `1..k` and OpenHands's native cost accounting includes steps `1..k`, while SPROUT metadata records the source `run_id` and branch point `step_k`; keeps `step_k` reusable. |
| UC-3 | Algorithm researcher or plugin author in the separate upper-layer plugin repository | Passes one externally generated message via SPROUT's resume interface before resuming from `step_k` (core injects the message verbatim without generating or selecting it) | `source_run=<run_id>, step=step_k, append_message=<text>, backend=podman, readonly_source=true` | OpenHands restores `step_k` disk and conversation state, receives the appended message before continuing to completion, re-runs the verifier in a new Harbor trial, records the message in the new trajectory, and keeps `step_k` reusable. |
| UC-4 | First-time open-source evaluator or single-host researcher | Runs one task and resumes from a step snapshot without starting PostgreSQL | `runstore=disabled, backend=podman, sandbox_image=<snapshot_id>` | Agent runs, records per-turn checkpoints locally, and resumes from the selected snapshot with no PostgreSQL dependency. |
| UC-5 | Eval engineer using external grading or plugin author on SPROUT core | Runs an agent with per-turn checkpoints and resume without invoking grading or failure review | `grade=none, review=none, backend=podman` | Core executes the agent and produces checkpoints/resume outputs without grading or review jobs. |
| UC-6 | Algorithm researcher writing custom search strategies (including SPROUT's separate plugin repo) | Drives runs, lists checkpoints, and starts branches/resumes from an external repository | `caller=external_repo, ops=[run, list_checkpoints, resume]` | Search strategy orchestrates runs and multi-branch resumes via public interfaces without importing SPROUT internals. |
| UC-7 | Post-training engineer using Miles or another RL trainer | Submits rollouts/branches through a trainer-agnostic interface and extracts RL fields outside core | `trainer=generic_or_miles, core_rl_fields=none` | Core returns generic execution records without embedded `logprob`/`reward`; external RL plugin extracts training fields. |
| UC-8 | Post-training engineer testing RL driver locally on one trusted host | Runs RL driver bound to loopback `127.0.0.1:11001` without bearer token (`docs/RL_DRIVER.md:4,63`) | `host=127.0.0.1, port=11001, driver_token_env=null` | Local Miles process reaches `/rollout-groups` without auth on loopback only. |
| UC-9 | Post-training engineer training on SWE-rebench V2 with Miles | Grades SWE-rebench V2 rollouts configured via `miles.tasks.<id>.grade` (`resources/rl_driver/config.example.json:17-31`) | `benchmark=swe-rebench-v2, dual_sandbox=true` | Official two-sandbox grader applies diff + hidden test patch and returns resolved reward (upper-layer scenario, candidate to move out of core). |
| UC-10 | Evaluation researcher reproducing SPROUT paper comparisons | Compares `baseline`, `sprout`, `bpo`, and `shepherd` from the same failed parent under equal rollout budget (`examples/qwen/PROTOCOL.md:3-8,37-82`) | `methods=[baseline,sprout,bpo,shepherd], max_rollouts=8` | Evaluator runs each strategy within budget and exports comparable metrics and fork trees (upper-layer scenario, candidate to move to separate plugin repo). |

## Consequences

- **Non-goals constrain future scope:** proposals that add a custom coding-agent harness, multi-agent
  orchestration, upper-layer search/grading plugins, RL-specific fields (`logprob`, `reward`), live
  process/RAM restore on Podman+btrfs, cross-host shared storage, Windows/GPU/multi-container/MCP/network-allowlist
  support, multi-tenant auth, or a Web UI fall outside SPROUT core unless a later ADR supersedes
  this positioning.
- **Conflict with ADR-0003 (paused):** [ADR-0003](0003-sprout-runs-harbor-verifier.md)
  (`docs/decisions/0003-sprout-runs-harbor-verifier.md:10-28`) planned to delete
  `src/sprout/eval/harbor/` because no user needed it. Under the Harbor 1B plugin direction, deletion
  of `src/sprout/eval/harbor/` is **paused**. Whether to formally supersede ADR-0003 will be decided
  after the 1B feasibility and scope verdict.
- **Drift from ADR-0001 (recorded, not superseded):** [ADR-0001](0001-runtime-component-packages.md)
  (`docs/decisions/0001-runtime-component-packages.md:20-29`) omits `search` and states `rl_driver`
  imports only `contract` and `runstore`, whereas current code (`tests/repo/test_layering.py:28-37`)
  includes `search` and `rl_driver -> search`. ADR-0009 records the current state without
  superseding ADR-0001; revising package-layering decisions remains a separate architectural ADR.
- **Unused and candidate-cleanup paths:** runtime tools `grep_files`, `web_fetch`, and `web_search`
  have no confirmed use case on `main` (`runtime/README.md:11-20`,
  `src/sprout/worker/agents/mini_swe/tools.py:15-30`, `src/sprout/worker/agents/oracle.py:89-90`).
  Three RL-specific paths currently in lower layers (`src/sprout/worker/jobs/export.py:174-185`,
  `src/sprout/contract/messages.py:15-16`, `src/sprout/search/outcome.py:50-51`) are candidates to
  move above core after component review.
- **Unconfirmed / pending items:**
  - `origin/feat/sprout-harness` branch (contains `0008-sprout-harness.md` building a custom
    harness, conflicting with "no custom harness"): pending user confirmation on whether to keep
    unmerged/archived.
  - Legacy pre-Run-Store CLI `python -m sprout.worker.jobs.review.leak.judge`
    (`src/sprout/worker/jobs/review/leak/judge.py:12-15`): pending user confirmation on whether
    pre-Run-Store Harbor trial data still needs offline judging.
  - Non-editable wheel installation for running `sprout.worker` (`pyproject.toml:35-40` vs
    `src/sprout/worker/attempts.py:650-661`): pending user confirmation under open-source onboarding
    requirements.
  - Documentation drift noted: `README.md:44` and `pyproject.toml:30` still reference
    `dreamyang-liu/sprout`.

## Links

- [ADR-0001](0001-runtime-component-packages.md), [ADR-0003](0003-sprout-runs-harbor-verifier.md),
  [ADR-0004](0004-grade-in-kept-sandbox.md), [ADR-0007](0007-search-affinity-and-host-loss.md).
- [README.md](../../README.md), [docs/ARCHITECTURE.md](../ARCHITECTURE.md),
  [docs/HARBOR_PLUGIN.md](../HARBOR_PLUGIN.md), [docs/RL_DRIVER.md](../RL_DRIVER.md),
  [examples/qwen/PROTOCOL.md](../../examples/qwen/PROTOCOL.md).
