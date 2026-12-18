# ADR-0019: Run experiments across machines on a separate Extension line

Status: Accepted · Date: 2026-12-17

<!-- audience: human | budget: 400 words | no file:line refs -->
## For the reviewer

**Positioning / change (one sentence).** Researchers manage experiments and see machines when connecting one or resolving a failure.

**What changes vs. today**

| Stays | Moves out | Dropped | New |
| --- | --- | --- | --- |
| Harbor trials and local snapshots | Researchers own strategy state and trainers own learning | Whole-search restart on host loss in Extension | Durable submissions, workers pulling tasks, per-machine caches and comparable costs |

**Decisions**
- D1 [DECIDE] Build Extension in stages on a separate line from `refactor`? (EM, Engineer)
  Options: stage / defer / restore legacy services · Decided: build separately from `refactor` in order M1 → M2 → M3. · Revert cost: migrate queued inputs and histories · Gives up: legacy scheduling reuse.
- D2 [CONFIRM] Mengyang Liu said 「我觉得我们需要在一个新的branch上面把extension先实现一下，主要是run store，RL integration, search 策略 @Engineering Manager  先把用户的behavior 体验理清楚」「我觉得都可以按这个推荐的来，然后这里要考虑多个机器的setup问题，每台机器的image cache 的setup 以及 从central run store 拿task」.
  Confirmed: adding machines requires no resubmission. Callers own search strategy and training.
- D3 [DECIDE] Assumption: can branches wait for their original machine? (EM, Engineer)
  Options: prototype first / accept local retention untested / add migration · Decided: retain parent directories and snapshots locally in v1 without migration. Prove waiting and recovery on two real hosts in C4 before relying on it. · Revert cost: migration needs new scope and validated copies of directories and snapshots · Gives up: immediate failover.
- D4 [DECIDE] Which failures may spend more automatically? (EM, Engineer)
  Options: none / up to two funded infrastructure retries per task · Decided: automatically retry only infrastructure failures, at most twice per task within budget. Never retry an unsuccessful solution automatically. · Revert cost: rules change prospectively and charges remain · Gives up: some exploration budget.
- D5 [FYI] Submitted tasks survive Python exit. Continue a search or compare two strategies from one baseline. (Engineer)
- D6 [FYI] Three stages take an estimated 12–20 engineering days including review. Installation guidance is separate. (EM, Engineer)
- D7 [FYI] PM confirmed all eight use cases and clarified pull recovery, branching during continuation and reward fidelity. The two-host prototype remains unrun. (PM)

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

- E12 → D4: `docs/HARBOR_PLUGIN.md:313-320` includes inherited steps in trial totals and describes the gateway. `src/sprout/gateway/routing.py:59-70` can return zero without pricing. Neither total establishes the incremental charge. `src/sprout/gateway/server.py:384-398` and lines 433–446 show the upstream call the Engineer proposes to meter.
- E13 → D3: `src/sprout/api/snapshots.py:36-65` reads checkpoint and sweep records. The planned C4 check also requires the original machine, store and subvolume identities.
- E14 → D6: `.github/workflows/ci.yml:3-7` covers feature branch pushes and names main, dev and refactor as pull request targets. Lines 22–30 run gates, pytest and Harbor contracts. These checks alone cannot demonstrate recovery on two live hosts.
- E15 → D7: PM, group message `511fc83c-87f7-4398-98db-4e9eb801402a`, reviewed [the spec at 0883fd5](https://github.com/RISE-X-Lab/SPROUT/blob/0883fd5f87295904f429f8542a33dcb20a527c1d/docs/decisions/0019-extension-multi-host-experiments.md). Across the two ADRs, 「11 个产品用例全部合理，产品侧确认通过。」 For UC-1 through UC-8, 「PM 需求记录准确。建议补充三项验收细节：」「UC-2：验证镜像拉取失败时的可见原因和恢复操作。」「UC-7：明确验证策略 B 能从策略 A 已探索的节点继续分叉。」「UC-8：明确核对返回给训练框架的奖励值与实际评测结果一致。」
- E16 → D7: PM qualified the review in the same message. 「以上确认针对产品需求与验收设计，双机原型和真实环境验收仍待执行。」 This PM review preceded user approval (E18).
- E17 → D7: At the pinned refactor revision, [trials.py:141–148](https://github.com/RISE-X-Lab/SPROUT/blob/0f6f58504670f4e316dad50db8699d6729768c3b/src/sprout/api/trials.py#L141-L148) copies the verifier's rewards into the trial result or records `None`. [types.py:16–32](https://github.com/RISE-X-Lab/SPROUT/blob/0f6f58504670f4e316dad50db8699d6729768c3b/src/sprout/api/types.py#L16-L32) keeps the optional mapping. The scalar accessor returns the named reward or a sole value, otherwise `None`. A numeric zero remains zero.
- E18 → D1: Mengyang Liu approved all recommendations in [the reviewed version](https://github.com/RISE-X-Lab/SPROUT/blob/09987d31ca6fae6100d258f334b74470549f9fc5/docs/decisions/0019-extension-multi-host-experiments.md) after the decision list, including D2's interpretation and the choices in D3 and D4. SPROUT group message `6bef4c6c-00df-4254-a5fb-becbd5ecc086`, 2026-12-17 (US Pacific), verbatim: 「同意 ADR-0019 和 ADR-0020，全部按推荐方案实施。」

### EM scope verdict

1. **Proceed in stages.** A queued independent trial can use a new machine while the researcher is away (E1, E3, E5).
2. **In** M1 durable work and caches (UC-1–2), M2 recovery and accounting (UC-3–6), M3 search and sampling (UC-7–8). **Out** core API changes, snapshot migration in v1, automatic search replay, training loops, legacy service migration and installation docs.
3. **Conflict.** Keep ADR-0006's liveness, fencing and failure distinction, preserve attempt history and bound spending. Narrow ADR-0007 affinity to actual local inputs. Silence suspends dependent work. Neither accepted record nor main behavior changes.
4. **Simplicity.** Yes, with a separate store and pull worker. Durable coordination needs a shared service and connection settings. Reuse the existing trial, cache and registry paths (E5–E9). A single-host queue is smaller but fails UC-3. No additional recovery service. Each exception below is tied to a UC.
5. **Estimate including review.** M1 5–8 days for submission, claims, heartbeats, cache and cold starts. M2 4–7 for affinity, journals, fault injection and billing. M3 3–5 for two search modes and a sampling round trip. Split each into at most one-day requests by observable check below, separating fixtures, behavior and live evidence as needed. The range assumes two prepared hosts and one external sampler. No trainer-specific integration has been examined. UC-3 is the required prototype gate before relying on local recovery.

### Engineer proposal for review

Source: Engineer, ADR-0019 design dated 2026-12-17, sections 3–8, based on [draft 45c505c](https://github.com/RISE-X-Lab/SPROUT/blob/45c505c8b5370ec6d658d972aefa60e0f368a8a5/docs/decisions/0019-extension-multi-host-experiments.md). E18 records the user’s decision on D1–D4. PM confirmed the use cases. E15 records the subsequent PM additions to C2, C9 and C10. No implementation, prototype, runtime test or provider call is claimed.

| Behavior | Researcher experience proposed by the Engineer |
| --- | --- |
| B1 · UC-1 | Submit once, exit Python and reopen by ID. A new worker can fetch identical inputs. Competing workers receive one valid assignment between them. |
| B2 · UC-2 | See verified image coverage per machine. Prefer warm capacity, permit cold starts and share preparation. Low space pauses new work and protects retained inputs. |
| B3 · UC-3 | While A is offline, read uploaded history and run independent roots on B. A queued branch waits at zero cost and resumes once after A proves its inputs. |
| B4 · UC-4 | See which parent input is missing. Cancel, choose a verified parent or explicitly fund a new root. Reusing a hostname cannot unlock the branch. |
| B5 · UC-5 | Stop isolated work early, distinguish infrastructure faults from unsuccessful solutions, keep actual late charges and accept one outcome with at most one logical sample. |
| B6 · UC-6 | Export the ordered parent prefix and child suffix offline. See missing ranges and withhold incomplete samples. |
| B7 · UC-7 | Continue with the remaining budget or compare isolated strategies with equal extra budgets. See B's incremental spend and count shared work once. |
| B8 · UC-8 | Disconnect and request the same complete result again. Repeated transfers have one logical effect. Only the external caller selects new work and updates the policy. |

**Execution boundary.** The Engineer proposes `feat/extension-multi-host` from the pinned refactor revision, a separate `sprout_ext/` package with type checks, and unchanged core API and wheel. One authenticated Run Store independent of A would own a durable local SQLite database. Clients and pull workers use HTTPS with distinct access rights. This simplifies claim ordering at the cost of throughput and availability. Store outages pause claims and paid dispatch. A repeated submission key returns the same handles for identical input and rejects a changed body. Workers fetch verified task bytes, preserve original sources and execute through the existing trial API.

**Spending boundary.** Before each actual upstream call, the proposed metered route checks the current lease and reserves bounded exposure at frozen rates. Confirmed charges plus outstanding holds and new exposure must fit the account limit. Count only the increase when converting a hold. Missing reliable bounds block paid calls. New forwards receive new call IDs even at the same step. Duplicate receipts have one effect. Keep uncertain exposure reserved, quarantine conflicting receipts and book late charges to the original account even after replacement. Record a confirmed overage in full and freeze further spending. Local insertions cost zero. Never add inherited trial totals to incremental usage.

**Assumptions to prove.** Two prepared Linux worker accounts with isolated stores, an independently reachable durable service, trusted image digest resolution, enforceable provider charge bounds and an external sampler that durably records consumption. Server behavior, credentials, metering and shutdown timing need prototype evidence. Start with a scripted Chat Completions endpoint and compare its dispatch records with the ledger. Return failed isolation, recovery, fencing or accounting assumptions for review before expanding scope.

### Engineer delivery plan

Each proposed request takes at most one engineering day. Split fixtures, behavior or evidence further if needed. Preserve milestone order and require separate execution authorization.

| Stage | Proposed sequence and acceptance evidence |
| --- | --- |
| M1 · 5–8 days | M1a store and sessions, M1b input manifests, M1c submit and reopen, M1d leases and watchdog, M1e cache placement, M1f space controls, M1g scripted root, M1h C1–C3 on both hosts. Hold expired work for M2. Keep paid execution disabled until accounting is ready. |
| M2 · 4–7 days | After M1h, M2a offline history, M2b parent proof and M2c reservations can proceed independently. M2d metering depends on M2c. M2e loss choices depend on M2a–b. M2f combines fencing, classification and retries, then M2g collects C4–C8. **Require the live C4 prototype before relying on local retention under D3.** Verify sample eligibility here. |
| M3 · 3–5 days | After M2g, M3a search views and M3b delivery with an external consumer can proceed independently. M3c combines both, checks reconnect and repeats C6 and C8 against actual sample delivery. |

<!-- audience: agent | role: constraints -->
## Constraints (each becomes a test)

The Engineer proposed the test paths. The PM additions below extend the checks at those same paths. Retain sanitized evidence with revision, environment, test name, exit status, skips and correlated IDs. Keep raw trajectories private. Require applicable gates, pytest and Harbor contracts on each part and the integrated line. A skip, local fixture or simulation cannot satisfy a live check.

### M1 — Central Run Store, Pull Worker and per-machine Image Cache

- C1 (UC-1, PM): Submit a root, exit Python and connect B without A's paths. Check identity, credentials, input digests, rootless Podman, btrfs and capacity. Reject failed preflight. Optionally warm, then pull without resubmission. Exercise B-only pickup separately from two workers racing. Reopen by ID → `tests/extension/test_submission.py` — compare portable input bytes, preflight reports, claim receipts and lease intervals. Require one live lease and one durable result.
- C2 (UC-2, EM from PM onboarding): Check declared images and supported Dockerfile-only bases on A and B after cold starts, warming and eviction. Reinspect stale successes. Prefer eligible idle warm workers and let a lone cold worker proceed. A mirror must match digest and platform. **PM addition:** Force a registry access denial for an uncached image. Verify the worker shows the affected image, the failure reason and how to restore access and retry. Confirm the image stays unready, restore access, follow the displayed steps and verify the retry prepares the expected digest → `tests/extension/test_cache.py` — retain candidate trace, effective wrapper, inspect records, image IDs, read-only bases, overlay results and the redacted error, recovery action and successful retry.
- C3 (UC-2): Race cooperating warm-up and execution processes under shared image and store locks. Cap host pulls, pause admissions on low or unknown space and evict only idle rebuildable cache. Protect active sandboxes, task inputs, trial directories, pending uploads and retained snapshots → `tests/extension/test_capacity.py` — verify one pull and extraction per cold image and store, peak concurrency, space decisions and before/after inventory.

### M2 — Local parents, recovery and actual cost

- C4 (UC-3, PM, D3 prototype): Finish and upload A's baseline, save its local export, add B and isolate A beyond actual lease expiry while the controller and store remain reachable. B finishes an independent root. Central history stays readable. The queued branch waits with no lease, reservation, retry, call or spend. On reconnect authenticate A's new session and match store and filesystem, task digest, parent directory, config, journal, run ID, captured step and unswept read-only snapshot identity. Pin and recheck before resume. Repeated valid proof automatically releases the matching branch once → `tests/extension/test_recovery.py` — require a two-host timeline, offline export, proof fields, parent edge, leases and cost deltas.
- C5 (UC-4, PM): In separate disposable cases remove a snapshot or directory, confirm permanent loss, or return a same-name host. Distinguish missing inputs from silence. Retain history and require a choice after proven loss. Cancel for free, validate an alternate parent or explicitly authorize a new paid root → `tests/extension/test_missing_parent.py` — show identity mismatch, choice receipts, visible history and zero new calls before choice.
- C6 (UC-5, EM): Drop heartbeat acknowledgments including a committed renewal with a lost reply. Prototype defaults are 30-second heartbeats, a 9-minute isolation deadline and a 10-minute lease. Stop child processes and containers before the earliest possible expiry, accounting for clock uncertainty. Reclaim only after the last committed server expiry with fresh authority, eligible inputs and funds. Archive late output without changing the winner → `tests/extension/test_fencing.py` — compare acknowledged send, exit and expiry times, generations, tokens by redacted identity, one accepted outcome and one requested sample in M3.
- C7 (UC-5, PM and EM): Permit at most two funded infrastructure retries per task, three attempts total, using the same frozen inputs. Never retry an unsuccessful solution or exhausted budget automatically. Hold ambiguous and configuration failures for inspection. Inject duplicate, distinct, pending and late charges, including a replaced attempt → `tests/extension/test_accounting.py` — reconcile provider receipts by attempt and call ID with reservations and independent totals. Count each actual forward once and separate failure classes.
- C8 (UC-6, PM and EM): Upload hashed journal chunks with sequence acknowledgments, parent identity, fork step and a terminal manifest. Replay a chunk and omit a range or tail. With A offline compare the central export to the saved local 12-field projection. Include ancestors through each fork and the child suffix once, preserving same-step retries. Show gaps and withhold incomplete history or usage from sampling → `tests/extension/test_history.py` — compare ordered run, step, occurrence and payload hashes, manifest, missing ranges and withheld delivery.

### M3 — Search and external RL sampling

- C9 (UC-7, EM from group direction and PM): Continue a tree with its history and remaining account. **PM addition:** In continuation mode, have strategy B select an accepted node previously explored by strategy A in that tree and branch from it. Verify the resulting child's parent ID and fork step against A's node. **Fair comparison:** Compare two isolated searches over the same frozen baseline, inputs, model, tasks, fork point, limits and equal incremental allowances. Deny B access to A's post-baseline nodes through lookup, parent selection or sampling → `tests/extension/test_search.py` — show the successful continuation edge, visible IDs, rejected cross-strategy lookups in comparison mode, B's own incremental ledger including retries and late costs, pending holds separately and combined spend counting the shared prefix once.
- C10 (UC-8, EM from user request): Disconnect an external sampler mid-work. Repeat the request and acknowledgment after reconnect. Only submitted work and eligible retries continue. Publish complete requested trajectories with lineage, outcome and reconciled usage. Transport may retry with the same delivery ID. The consumer must persist that ID together with consumption so a lost acknowledgment cannot apply a sample twice. Late cost adjustments update only the ledger. **PM addition:** Match the trainer's received reward to the original verifier result for the same accepted trial using result and run IDs, including on redelivery. Check a nonzero reward, an explicit zero and a missing reward separately. Preserve the existing reward semantics without rescoring or running a training loop → `tests/extension/test_sampling.py` — retain the external transcript, paired verifier and trainer values with presence flags, durable consumer IDs, acknowledgments and work and decision counts. Require one logical consumption per consumer and requested accepted result.
