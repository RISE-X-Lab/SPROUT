# ADR-0016: A thin public `async` Python API on `refactor`: `run`, `list_snapshots`, `resume`, `export`, `sweep`

Status: Proposed · Stage: draft · Date: 2026-12-13

<!-- audience: human | budget: 400 words | no file:line refs -->
## For the reviewer

**Positioning / change (one sentence).** On `refactor`, `import sprout` gives five `async` functions, and the `sprout` command becomes a thin printer over them.

**What changes vs. today**
| Stays | Moves out | Dropped | New |
| --- | --- | --- | --- |
| Harbor trials, snapshots, `sprout` commands and options | Resume checks and step lookup: from the command into the functions | Nothing | `run`, `list_snapshots`, `resume`, `export`, `sweep`, with result and error types |

**Decisions**
- D1 [DECIDE] Do this (1.5–3 days more), in the same step as the `sprout` command (ADR-0012 step 4), so that the command calls these functions? (Source: EM)
  Options: with step 4 / after step 4 (move the command onto the API later) / defer · Recommended: with step 4 · Revert cost: low · Gives up: step 4 waits for this ADR's acceptance.
- D2 [DECIDE] Assumption: one Python process runs several trials at once with `asyncio.gather`. Code reading supports it (Harbor's job runner does this). Nothing has run. Prototype first? (Source: PM, EM)
  Options: accept, and test two parallel resumes in step 4 / prototype first · Recommended: accept and test · Revert cost: low (one process per trial) · Gives up: a 0.25–0.5 day early check.
- D3 [DECIDE] `export` reuses the raw-record export ADR (ADR-0015, a draft). How do the functions ship? (Source: EM)
  Options: four functions in step 4, `export` with the export ADR's PR / all five after the export ADR · Recommended: four first · Revert cost: low · Gives up: the full UC-1 and UC-2 loop until export lands.
- D4 [CONFIRM] You said: 「我觉得上面的1 和3可以先做一下」「1A 2B 但是要说明parent source step 3B」. Here (PM's request): a thin `async` API, and `export` gives raw records without RL fields, marked with `parent` and `source_step`.
- D5 [FYI] Errors: a resume with both message files, a step that the trial does not have, or a step without a snapshot raises a Python error before a container starts or the model is called. An assistant message at the final step of an ended trial still fails after the run, as in ADR-0013. (Source: PM, EM)
- D6 [FYI] The caller owns concurrency and retries. mini-swe-agent comes with ADR-0014. (Source: PM, EM)
- D7 [FYI] Out: Run Store, task queue, workers, distributed scheduling, search algorithms, failure review, graders, RL trainer protocols, the export format itself, and `main`. (Source: PM)

---
<!-- audience: agent | role: evidence | verified-at: d6a4106b285f945103eb2eb37d454df016524a3d -->
## Evidence (checker agent; reviewer can skip)

Paths without a prefix are on `refactor` at the commit above. `harbor/` paths are in the published
`harbor==0.22.0` package. ADR-0013's code is PR #9, branch `feat/0013-resume-inserts-assistant-message`,
head `a5c85ce` (open). The EM read each path below. Nothing below has run.

- E1 → D1: `src/sprout/__init__.py:1` holds only a docstring, and `pyproject.toml` declares no console script. The `sprout` command does not exist yet: it is ADR-0012 step 4 (Accepted, not started; it waits for PR #9). So the command and the API can share one layer from their first commit, and nothing written must move.
- E2 → D1: ADR-0012 E26 puts the checks of `sprout resume` before Harbor starts (both message files, a missing message file, a step without a captured snapshot; exit 2). Here these checks are in `resume`, which raises. The command turns the error into exit 2. The checks stay in one place.
- E3 → D1: The functions reuse existing parts. `src/sprout/run/sweep.py:38-57` reads a trial's snapshots from its journal, and `:60-122` deletes them. `src/sprout/harbor/environment.py:50-77` takes `snapshot`, `source_run_id` and `source_step`. `src/sprout/harbor/openhands.py:49-55` takes `resume_message_file`, and PR #9 adds `resume_assistant_message_file` (its `openhands.py:54-62`). `run` is new: today a trial starts only with `harbor trial start`.
- E4 → D1: Estimate, on top of ADR-0012 step 4 (Source: EM). `run`, which builds a Harbor trial config from Python arguments and awaits the trial: 0.5–1 day. Result and error types for the other functions: 0.25–0.5 day. A fast test from a package outside the repo, the error tests and a slow test of two parallel resumes: 0.5–1 day. UC-1 and UC-2 in ADR-0012 step 5 (live): 0.25–0.5 day. Total 1.5–3 days.
- E5 → D2: `harbor/trial/queue.py:22-45` runs up to `n_concurrent` trials in one event loop under an `asyncio.Semaphore`. `harbor/trial/trial.py:874-878` gives each trial its own child logger and log file. The process-global writes that a search of `harbor/` finds are in the CLI (`harbor/cli/main.py:59`, `harbor/cli/view.py:45`, `:422-423`) and in other environments (Vercel, Singularity, Tensorlake), not on the path of a trial in `PodmanEnvironment`.
- E6 → D2: `harbor/agents/installed/base.py:590-596` reads an agent variable from the trial's own values first and from `os.environ` last. So two trials with different keys or endpoints in one process pass them through the agent's environment option, not through `os.environ`.
- E7 → D2: `src/sprout/gateway/server.py:88` and `:96` bind each gateway to its own free port (port 0) with its own thread. `src/sprout/harbor/openhands.py:99-132` makes one journal, one policy and one gateway for each `run`. `src/sprout_sandbox/podman_pool.py:193-195` gives each sandbox a new subvolume, a snapshot of the read-only source. `src/sprout_sandbox/podman_images.py:105-139` publishes an image base by rename, and a process that loses the race deletes its copy. `git grep` finds no module-level mutable state and no `os.environ` write in `src/`. Not checked: two snapshots of one read-only source at the same moment.
- E8 → D3: ADR-0012 D7 (branch `adr/0012-refactor-minimal-core`) moves data export to a later ADR. ADR-0015 (raw model records and export, branch `adr/0015-raw-model-records-and-export`) is that ADR. It was drafted at the same time as this one, and is not accepted. PM's request: `export` here reuses ADR-0015, and the two are not one ADR. So `export` takes ADR-0015's record format and its function, and adds no format of its own.
- E9 → D5: ADR-0012 E36 quotes PM: a check before the start for an assistant message at the final step 「不作为 UC-8 的硬性要求」. ADR-0013 C8 makes it an error after the run.
- E10 → D4: PM-SPROUT's questions and options, 2026-12-13, quoted unchanged, behind the user's answer 「1A 2B 但是要说明parent source step 3B」:
  问题 1（原始记录存什么？）：`1A（推荐）`：每步同时存 raw request + raw response（原样保留全部字段，仅保留已有错误体 key 脱敏），附带 `step`、`snapshot_id`、`fork_origin` 与插入消息。`1B`：只存 raw response，不存 request。
  问题 2（对 `resume` 出来的分支跑 `sprout export` 时，默认拼不拼父 trial？）：`2A（推荐）`：默认只导当前分支（带 `fork_origin` 指向父 trial 和 `source_step`），传 `--with-parent` 时才向上拼接第 1..k 步完整链。`2B`：默认就自动向上拼接出完整 1..N 步。（用户选 2B 并补充「但是要说明parent source step」。）
  问题 3（公开 Python 接口形态是同步还是异步？）：`3A（推荐）`：同步函数（一次调用对应一个 trial，并发调度由外部搜索/RL 插件自己管，Core 不再引入队列）。`3B`：提供 `async` 异步接口（方便外部 `asyncio` / RL 框架直接 `await` 并发多个 trial）。
  So the user chose 3B (not the PM's recommended 3A): the functions are `async def` (C1). 1A and 2B are ADR-0015: its records and its default join of the parent chain with `parent` and `source_step` are what `export` returns (D3, C3, C4) (EM).

<!-- audience: agent | role: constraints -->
## Constraints (each becomes a test)

- C1: `import sprout` exposes `run`, `list_snapshots`, `resume`, `export` and `sweep` in `sprout.__all__`, each an `async def`, with their result and error types → test: missing, added by ADR-0012 step 4 (`tests/api/test_public_api.py`)
- C2: The `sprout` command calls only these functions. It adds argument parsing, printing and exit codes, and no check or step lookup of its own → test: missing, added by ADR-0012 step 4 (`tests/repo/test_layering.py::test_cli_imports_only_the_public_api`)
- C3 (UC-1): 在独立插件仓库编写分叉搜索策略的算法研究者，从 SPROUT 仓库之外的独立 Python 包中，使用顶层公开 async API 启动一次 Harbor trial、查询可恢复步骤、从第 2 步并发恢复出两条独立分支（一条直接恢复、一条带插入消息）、读取导出记录并清理快照，不导入任何内部模块。Params: `{caller: external_plugin_repo, api_style: async, ops: [run, list_snapshots, resume, export, sweep], harness: openhands_or_mini_swe_agent, step: 2, parallel_branches: 2, backend: podman}`. Expected: 仅导入顶层公开包即可完成全部操作；两条并发 await 的 resume 分支从同一只读第 2 步快照独立完成并产出 Harbor verifier 评分，源快照只读不变，export 返回含 parent 与 source_step 的完整原始记录，sweep 成功清理快照。 → test: missing. ADR-0012 step 4: `tests/api/test_external_package.py` (a package in a temporary directory outside `src/` imports only `sprout`, and no `sprout.*` submodule is imported by its code). ADR-0012 step 5: `tests/api/test_api_live.py::test_uc1_parallel_resume` (two `resume` calls from step 2 in one `asyncio.gather`, one with a user message; each new trial has a `result.json` with a reward; the step-2 snapshot is read-only and still named by the source journal; `export` records have `parent` and `source_step`; after `sweep`, `<store>/snapshots/` holds no snapshot of the trial). `export` joins when the export ADR's PR merges (D3). OpenHands only until ADR-0014.
- C4 (UC-2): 对接异步 RL 训练框架的后训练工程师，在外部 asyncio 采样循环中并发调用 SPROUT 公开 async 接口跑关闭快照的 baseline 或 resume 叶子分支，并直接获取结构化结果和原始导出记录，在 Core 之外提取训练字段。Params: `{caller: external_rl_plugin, api_style: async, snapshots: false, ops: [run_or_resume, export], harness: openhands_or_mini_swe_agent, backend: podman}`. Expected: 并发 await 多个 trial 正常完成，btrfs snapshots 目录不新增快照，返回值提供结构化 trial 信息与不含 RL 字段的原始导出记录（含 parent 与 source_step），无需解析 CLI 输出文本。 → test: missing. ADR-0012 step 5: `tests/api/test_api_live.py::test_uc2_parallel_no_snapshots` (two `run` calls and one `resume` with `snapshots=False` in one `asyncio.gather`; the entries of `<store>/snapshots/` are counted before and after; each result is a typed object with the trial directory and the reward; no stdout is read).
- C5 (UC-3): 在独立插件仓库集成 SPROUT 的算法研究者，调用公开 async resume 接口时误同时传入 user 消息文件与 assistant 消息文件，或指定了不存在/不可恢复的步骤编号。Params: `{caller: external_plugin_repo, api_style: async, op: resume, invalid_cases: [both_user_and_assistant_message_files, non_existent_or_unresumable_step]}`. Expected: 在启动容器或请求模型前即抛出明确 Python 异常，不残留空容器，不修改源 trial 文件。 → test: missing, added by ADR-0012 step 4 (`tests/api/test_resume_errors.py`: for each case, a `sprout` error type is raised; a fake `podman` records no call; Harbor creates no trial directory; the hashes of the source trial's files are unchanged). An unresumable step is a step that the journal names without a captured snapshot, or whose snapshot is not in the store.
- C6: Every PR of this ADR targets `refactor` → `gh pr list --state all --base main --search "ADR-0016 in:title"` prints nothing
- C7: The PRs pass the repo checks and ADR-0012 C16 → `./gate/run.sh && python3 -m pytest -q`, and `python3 -m pytest tests/api/test_api_live.py -m slow` with an exclusive store
