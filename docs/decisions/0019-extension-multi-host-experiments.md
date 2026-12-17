# ADR-0019: Run experiments across machines on a separate Extension line

Status: Proposed · Stage: draft · Date: 2026-12-17

<!-- audience: human | budget: 400 words | no file:line refs -->
## For the reviewer

**Positioning / change (one sentence).** Researchers manage experiments and see machines when connecting one or resolving a failure.

**What changes vs. today**

| Stays | Moves out | Dropped | New |
| --- | --- | --- | --- |
| Harbor trials and local snapshots | Researchers own strategy state and trainers own learning | Whole-search restart on host loss in Extension | Durable submissions, workers pulling tasks, per-machine caches and comparable costs |

**Decisions**
- D1 [DECIDE] Build Extension separately from the minimal core, starting from `refactor`? (Source: EM, PM use case)
  Options: stage it / defer / restore legacy services · Recommended: stage it so adding a machine needs no resubmission · Revert cost: migrate queued work and histories · Gives up: immediate reuse of legacy scheduling.
- D2 [CONFIRM] Mengyang Liu said 「我觉得我们需要在一个新的branch上面把extension先实现一下，主要是run store，RL integration, search 策略 @Engineering Manager  先把用户的behavior 体验理清楚」「我觉得都可以按这个推荐的来，然后这里要考虑多个机器的setup问题，每台机器的image cache 的setup 以及 从central run store 拿task」.
- D3 [DECIDE] Assumption: can branches wait for their original machine in the first release? (Source: EM)
  Options: prototype recovery first / accept local retention now / add migration · Recommended: prove local recovery on two machines first · Revert cost: copy and validate trial directories and snapshots · Gives up: immediate failover.
- D4 [DECIDE] Which failures may spend more budget automatically? (Source: EM)
  Options: none / up to two retries per task for infrastructure failures within budget · Recommended: the latter, never retry an agent's unsuccessful solution automatically · Revert cost: change retry rules, past charges remain · Gives up: some budget for new exploration.
- D5 [FYI] A submitted task survives Python exit. Further decisions wait for the caller. Compare strategies from the same baseline or continue an existing search. (Source: EM synthesis of group feedback)
- D6 [FYI] Three milestones, 12–20 engineering days including review. Installation guidance is independent. (Source: EM)

---
<!-- audience: agent | role: evidence | verified-at: 0f6f58504670f4e316dad50db8699d6729768c3b -->
## Evidence (checker agent; reviewer can skip)

Unqualified paths refer to [refactor](https://github.com/RISE-X-Lab/SPROUT/tree/0f6f58504670f4e316dad50db8699d6729768c3b). The documentation branch starts at [main](https://github.com/RISE-X-Lab/SPROUT/tree/6b73b753d27d1829630f0f840e11d749f4f49dac). These are source observations and proposed checks. No prototype ran.

- E1 → D1: PM, via the EM handoff, 「研究员管理实验，只在接入机器和处理异常时关心机器。」 PM proposed connection checks, optional warm-up and starting claims without resubmission.
- E2 → D2: Mengyang Liu, group message `7c3b2667-0a09-4d0f-8cde-4f7997270b30`, 「我觉得可以」 followed the multi-machine sketch. This is feedback on that sketch only. No ADR decision was requested then.
- E3 → D3: PM, via EM, 「研究员在机器 A 完成 baseline，新增机器 B 后扩展实验。A 离线期间，B 继续执行独立任务；依赖 A 快照的分支等待。A 恢复后，分支自动继续，策略 B 的新增成本独立统计。」 PM also requested access to uploaded history, validation on return and a user choice after deletion.
- E4 → D4: PM, via EM, 「基础设施故障应与 Agent 解题失败分开统计。涉及额外计算的重试也要记录实际成本。」 The retry count comes from EM.
- E5 → D1: `README.md:26-35` separates legacy packages from the core. `src/sprout/__init__.py:5-20` exports local trial operations. [ADR-0016](https://github.com/RISE-X-Lab/SPROUT/blob/98c7b155081939d9358411440e3847f8e27c3a5b/docs/decisions/0016-public-async-python-api.md#L25-L27) leaves scheduling outside the public API.
- E6 → D3: `src/sprout/api/trials.py:176-178` checks the root task directory. Lines 252–287 require the parent configuration, journal, checkpoint, run ID and present snapshot for resume and resolve the task path. `src/sprout_sandbox/btrfs_store.py:3-9` separates bases, writable sandboxes and snapshots.
- E7 → D5: `src/sprout/_run/export.py:116-136` loads a parent by local path through the fork step and rejects missing steps. A central copy of a child journal alone cannot supply that history.
- E8 → D1: `ops/prepull_images.py:35-66` scans docker_image and calls prepare. Lines 111–113 skip earlier successes. `src/sprout/harbor/environment.py:110-117` and lines 134–138 also allow a supported Dockerfile overlay without docker_image. A warm-up log cannot establish current coverage.
- E9 → D1: `src/sprout_sandbox/podman_pool.py:170-181` and lines 212–226 reuse preparation on demand. `src/sprout_sandbox/podman_images.py:44-60` inspects before pulling. Lines 92–144 publish a base by image ID and can discard duplicate extraction. `ops/setup_podman.sh:174-180` selects a registry config in the wrapper.
- E10 → D4: On main, [ADR-0006](https://github.com/RISE-X-Lab/SPROUT/blob/6b73b753d27d1829630f0f840e11d749f4f49dac/docs/decisions/0006-worker-heartbeat-and-rerun-from-scratch.md#L27-L45) renews leases, stops isolated workers, retries from the job definition and deletes failed attempt data. `src/sprout/runstore/store.py:391-403` locks claims and lines 566–575 reject stale writers.
- E11 → D3: On main, [ADR-0007](https://github.com/RISE-X-Lab/SPROUT/blob/6b73b753d27d1829630f0f840e11d749f4f49dac/docs/decisions/0007-search-affinity-and-host-loss.md#L24-L39) binds an entire search, treats ten minutes of silence as loss and permits two whole-search reruns. Those reruns differ from D4's task retries.

### EM scope verdict

1. **Proceed in stages.** A queued independent trial can use a new machine while the researcher is away (E1, E3, E5).
2. **In** M1 durable work and caches (UC-1–2), M2 recovery and accounting (UC-3–6), M3 search and sampling (UC-7–8). **Out** core API changes, snapshot migration in v1, automatic search replay, training loops, legacy service migration and installation docs.
3. **Conflict.** Keep ADR-0006's liveness, fencing and failure distinction, preserve attempt history and bound spending. Narrow ADR-0007 affinity to actual local inputs. Silence suspends dependent work. Neither accepted record nor main behavior changes.
4. **Simplicity.** Yes, with a separate store and pull worker. Durable coordination needs a shared service and connection settings. Reuse the existing trial, cache and registry paths (E5–E9). A single-host queue is smaller but fails UC-3. No additional recovery service. Each exception below is tied to a UC.
5. **Estimate including review.** M1 5–8 days for submission, claims, heartbeats, cache and cold starts. M2 4–7 for affinity, journals, fault injection and billing. M3 3–5 for two search modes and a sampling round trip. Split each into at most one-day requests by observable check below, separating fixtures, behavior and live evidence as needed. The range assumes two prepared hosts and one external sampler. No trainer-specific integration has been examined. UC-3 is the proposed prototype gate before relying on local recovery.

<!-- audience: agent | role: constraints -->
## Constraints (each becomes a test)

### M1 — Central Run Store, Pull Worker and per-machine Image Cache

- C1 (UC-1, PM): Submit a root, exit Python, connect B to the store, verify credentials, task digest, rootless Podman, btrfs and capacity, optionally warm images, then start pulling. B obtains the same task inputs without A's working paths or resubmission. Two free workers racing for it produce one live lease. Reopen the experiment by ID → test: missing, M1 two-worker claim log and durable result after client exit.
- C2 (UC-2, EM from PM onboarding): Under the worker account, compare cold, warm and evicted caches for a declared image and a supported Dockerfile-only base. Detect a stale success log. Prefer warm workers without blocking an eligible cold one. Check the same digest through an optional mirror → test: missing, M1 placement trace, image IDs and read-only bases on both hosts.
- C3 (UC-2): Race prewarming with a cold start on one machine. Share one pull and extraction per image and store, cap concurrent pulls and stop admission at low space. Evict only unused rebuildable cache, preserving active sandboxes, trial directories, pending uploads and retained snapshots → test: missing, M1 pull counts and disk inventory before and after cleanup.

### M2 — Local parents, recovery and cost

- C4 (UC-3, PM): Finish a baseline on A, add B and disconnect A beyond lease expiry. B runs an independent root. A queued branch waits without spending. Uploaded history stays readable. Reconnect A and verify store identity, task, parent directory, run ID, step and snapshot before automatically releasing that branch once → test: missing, M2 two-host timeline, lineage and cost ledger.
- C5 (UC-4, PM): Remove the snapshot or parent directory, or confirm permanent host loss. Keep history, show the missing input and offer cancel, another valid parent or explicit paid rerun. A returning host with the same name alone cannot unblock it → test: missing, M2 zero new calls until user choice.
- C6 (UC-5, EM): Lose heartbeat acknowledgments during execution. Stop the isolated worker before lease expiry. Reclaim eligible work only after expiry with a new token and available budget. Archive a late result without replacing the winner or supplying a second sample → test: missing, M2 lease sequence, one accepted outcome and one sample.
- C7 (UC-5, PM and EM): With sufficient budget, repeated infrastructure failures allow at most three total attempts per task. With exhausted budget or an unsuccessful agent solution, start no retry. Report each failure class separately. Deduplicate repeated usage by attempt and call ID, count distinct retries and late usage, keep unknown charges pending and reserve against them → test: missing, M2 reconcile injected calls, reservations and totals.
- C8 (UC-6, PM and EM): Upload incremental trajectory records, parent ID and fork step. With A offline, export the uploaded parent prefix and child suffix once. Flag gaps and withhold incomplete samples → test: missing, M2 compare exported record IDs with local export and a deliberately incomplete upload.

### M3 — Search and external RL sampling

- C9 (UC-7, EM from group direction and PM): Continue an existing tree or start two isolated searches from one frozen baseline with identical inputs and equal incremental budgets. Strategy B sees no new results from strategy A. Report B's additional costs separately and charge the shared prefix once → test: missing, M3 compare visible lineage, inputs and per-strategy totals.
- C10 (UC-8, EM from user request): An external trainer requests samples and receives complete requested trajectories with lineage and usage once per accepted result. The caller owns policy state, selection, training and updates. Disconnecting it leaves submitted work running and creates no further decisions → test: missing, M3 sampler transcript and task counts across reconnect.
