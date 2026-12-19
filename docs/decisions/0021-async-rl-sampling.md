# ADR-0021: Continuous sampling for fully asynchronous RL

Status: Accepted · Date: 2026-12-18

<!-- audience: human | budget: 400 words | no file:line refs -->
## For the reviewer

**Change.** ADR-0021 supersedes ADR-0019 to support continuous sampling and per-turn audits in Extension.

**What changes vs. today**

| Stays | Moves out | Dropped | New |
| --- | --- | --- | --- |
| ADR-0019 C1–C10 and the unchanged `refactor` minimal core | None | Backend selection benchmark | Extension-only UC-8 expansion |

**Decisions**

Mengyang Liu approved all six decisions in revision `efabb64` and directed implementation to begin. Additional inference charges, host changes, elevated privileges and merges require separate authorization.

- D1 [DECIDE] Expand UC-8 in Extension?
  Options: full / narrower / defer · Decided: full scope in Extension, including continuous delivery, per-inference `policy_version`, cancellation, requested `logprobs` and joint validation · Revert cost: preserve replay compatibility · Gives up: smaller scope.
- D2 [CONFIRM] Mengyang Liu wrote 「那我觉得D1 都做，D3 直接切换postgreSQL D10也可以做一下，这些都做在extension上」. E24 records the subsequent approval.
- D3 [DECIDE] Switch directly to PostgreSQL?
  Options: PostgreSQL only / defer migration · Decided: PostgreSQL only. Verify concurrency, recovery, leases and migration · Revert cost: transfer and reconcile data · Gives up: SQLite’s simpler deployment.
- D4 [DECIDE] Assumption: verify actual weights, token alignment and consumer deduplication first?
  Options: prototype / accept unverified · Decided: prototype first with the real engine and consumer · Revert cost: revise eligibility · Gives up: earlier commitment.
- D5 [DECIDE] Where should trajectory chunks live?
  Options: together / separate · Decided: store chunks and metadata together in PostgreSQL. Consider separation only if C21 shows substantial delay reductions and equivalent recovery · Revert cost: verify copied history · Gives up: initial write isolation.
- D6 [DECIDE] Which version source?
  Options: body / one trusted header · Decided: authoritative response body first. Consider one header only after C22 verifies binding and filtering · Revert cost: quarantine conflicts · Gives up: some coverage.
- D7 [FYI] Exclude training loops, policy lag decisions and engine changes. No exactly-once training guarantee.
- D8 [FYI] Previous estimates include backend comparison. Revised effort remains unestimated.
- D9 [CONFIRM] Mengyang Liu requires persistent `inserted` provenance.
- D10 [DECIDE] Include optional insertion scoring?
  Options: opt-in prefill / unscored only · Decided: opt-in prefill subject to alignment, stable replay and billing checks · Revert cost: preserve score revisions and charges · Gives up: a simpler export without scoring charges.
- D11 [FYI] Generated tokens contribute to loss by default. Insertions stay masked unless validly scored and explicitly enabled. Requiring scores alone never incurs charges. Missing required scores disqualify the sample only for that request.

---
<!-- audience: agent | role: evidence | verified-at: 81bcc6480f3334a5937fc3e1c2a22c806893273a -->
## Evidence (checker agent; reviewer can skip)

### Authority and sources

- E1 → D1: ADR-0021 supersedes [ADR-0019 as accepted on 2026-12-17](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md) and incorporates all unchanged decisions, scope boundaries and [C1–C10](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md#L95-L116) by reference. Keep the separate Extension line, M1 → M2 → M3 order, portable inputs and caches, local parents with the two-host recovery gate, lease fencing, at most two funded infrastructure retries per task, no automatic retry of unsuccessful solutions, spending controls, offline history and search isolation. UC-8 builds on C10. D3 replaces the local SQLite assumption for Extension only. E24 records the implementation directive. The original ADR remains unchanged.
- E2 → D2: Mengyang Liu asked 「现在run store 里面会存什么东西，能支持我们fully async的training吗」 and 「能做成postgres 的那种吗，然后我觉得policy version需要做一下，甚至来说可能要到turn的granularity。然后允许cancel。然后logprobs 有存吗」 in the SPROUT group on 2026-12-17, messages `66aee24f-f037-49db-99f3-bbe9b1284a2a` and `d829cfe8-1181-4c72-acbc-53a2274cf4e5` respectively. ADR-0019 E18 records a separate approval.
- E3 → D1: PM, SPROUT group message `72923702-3e3a-452f-9961-8a3adeef18d8`, verbatim product recommendation as supplied by EM follows.

> 从 Fully Async RL 研究员的角度，UC-8 需要补齐以下四项产品行为。
>
> ### 1. Run Store 与 PostgreSQL
>
> 支持多个采样进程持续提交、训练进程随时取走已完成样本，无需等待整批 rollout 结束。训练进程重启后，能找回尚未消费的样本，避免重复训练。
>
> ### 2. Turn 级 `policy_version`
>
> 同一条轨迹可能跨越多次模型更新，例如：
>
> | Turn | 实际采样版本 |
> |---|---|
> | 1–3 | v100 |
> | 4–7 | v101 |
> | 8–10 | v103 |
>
> - 每次推理记录实际使用的版本，保留同一步的重试记录。
> - 分叉继承父轨迹原有版本，新增步骤记录自己的版本。
> - 缺失版本标记为 `unknown`，禁止用提交时的版本推断。
> - 由训练框架决定可接受的版本滞后程度。
>
> ### 3. Cancel
>
> | 场景 | 期望行为 |
> |---|---|
> | 排队中取消 | 不再执行，不产生推理费用 |
> | 运行中取消 | 停止后续推理，尝试中断在途请求 |
> | 已完成的 turn | 保留轨迹、版本、logprobs 和可用快照，允许导出 |
> | 已发生的费用 | 如实计入，包括延迟返回的费用 |
> | 训练消费 | 默认排除取消产生的不完整样本 |
> | 重复取消 | 不重复执行，不触发自动重试 |
>
> ### 4. `logprobs`
>
> 已核对[现有记录逻辑](https://github.com/RISE-X-Lab/SPROUT/blob/d0413b53b56cc734b96f5df9b76b04593ed67f11/src/sprout/gateway/server.py#L470-L477)和[导出逻辑](https://github.com/RISE-X-Lab/SPROUT/blob/d0413b53b56cc734b96f5df9b76b04593ed67f11/src/sprout/_run/export.py#L153-L156)。上游返回的响应体能够保留并导出，但尚未验证真实训练所需的逐 token 完整性。
>
> 建议 RL 采样支持显式要求 `logprobs`，验收时逐 token 核对生成序列、token ID 与对应概率，区分模型生成内容和人工注入内容。必需字段缺失时明确标记样本不可用于该训练请求，禁止静默补零。
>
> **建议新增联合验收用例**：采样期间更新模型权重，同时取消部分 rollout，训练端持续消费其他已完成样本。最终核对每个 turn 的实际版本、逐 token 概率、取消状态、奖励及实际成本，并验证断线重连后没有重复消费。
>
> 以上是新增产品行为建议，真实推理引擎对版本和逐 token 数据的支持仍需原型验证。

### What the repository establishes

Source and test inspection on 2026-12-17. Extension paths refer to [81bcc64](https://github.com/RISE-X-Lab/SPROUT/tree/81bcc6480f3334a5937fc3e1c2a22c806893273a), core paths to [refactor d0413b5](https://github.com/RISE-X-Lab/SPROUT/tree/d0413b53b56cc734b96f5df9b76b04593ed67f11). The cited core files match across these revisions. This ADR branches from [main](https://github.com/RISE-X-Lab/SPROUT/tree/6b73b753d27d1829630f0f840e11d749f4f49dac). No runtime tests or prototypes were run for this review.

- E4 → D3: [ADR-0019's execution boundary](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md#L78-L82) assumes one service with local SQLite. `sprout_ext/store.py:15-62` locks one file exclusively and serializes transactions. `sprout_ext/service.py:137-175` checks role and experiment in the transaction and exposes session operations at `/v1/session`. Revoking a session does not cancel a rollout. This revision has no completed-sample feed. Multiple clients could still share one service. The lock alone cannot establish whether SQLite meets demand.
- E5 → D3: `tests/extension/test_store.py:70-85` checks 32 threaded increments and lines 99–123 check committed data after abrupt exit. `tests/extension/test_sessions.py:78-97` checks access boundaries and rollback. Neither counter integrity nor session recovery demonstrates concurrent delivery, PostgreSQL behavior or recovery of unconsumed samples.
- E6 → D5: Cindy, group message `617bbfa7-ed83-485c-ae19-3a7a37f0b01c`, suggested independent trajectory chunks. ADR-0019 C8 already requires hashed journal chunks, acknowledgments and a terminal manifest. Separate placement could isolate large writes but adds recovery across data locations. Compare delivery delays and recovery with identical histories before choosing. Keep the C8 gap and replay checks either way.
- E7 → D6: The same Cindy message suggested a version response header. `src/sprout/gateway/server.py:458-477` relays selected headers and records redacted bodies in `gateway.raw`. Header relay supplies no durable version record. Only an authoritative value tied to that inference could qualify. Never persist all response headers. The model name or submission version cannot establish which weights served a call.
- E8 → D4: `src/sprout/_run/export.py:116-165` loads the parent prefix and emits a row per raw event with request, response and snapshot reference. `tests/cli/test_export.py:363-378` and lines 656–698 exercise lineage and same-step failures followed by success. They do not check the weights behind each attempt. `src/sprout/gateway/server.py:346-371` marks local replies `inserted` and reports zero tokens.
- E9 → D4: `tests/gateway/test_server.py:830-837` and lines 912–915 preserve two token IDs with one log probability. `tests/cli/test_export.py:243-250` and lines 300–309 do likewise. The [hosted-model export](https://github.com/RISE-X-Lab/SPROUT/blob/d0413b53b56cc734b96f5df9b76b04593ed67f11/docs/evidence/0015-raw-model-records-and-export/part3/UC-1-C5-live-openhands-root-export.txt#L673-L675) includes `"logprobs": null`. These records show why field preservation alone cannot qualify a training sample. They leave explicit engine support open.
- E10 → D1: `src/sprout/_run/control.py:49-61` honors the first stop and lines 91–108 cancel the HTTP task. `src/sprout/gateway/server.py:433-446` passes the control when available. `tests/run/test_control.py:129-148` covers a stalled request and a later blocked call. `tests/gateway/test_server.py:645-659` observes disconnection from a fixture. Provider shutdown, durable cancellation, retained exports and late billing need separate evidence.
- E11 → D7: `src/sprout/api/trials.py:141-148` copies verifier rewards or records absence. `src/sprout/api/types.py:26-32` preserves a named or sole zero. ADR-0019 C10 requires a stable delivery ID and a consumer that persists it together with consumption. A lost acknowledgment can repeat a transfer. Only a participating consumer can demonstrate one logical consumption per requested result. That evidence cannot establish exactly one optimizer update.

### Inserted content and optional scoring

- E12 → D9: Mengyang Liu, SPROUT group message `b8b79d40-32da-4714-9639-b66b8853d2ae`, 2026-12-17, 「logprobs 除了标人工注入，可能也可以填写logprobs，比如说用inference engine去prefill 一次，拿到这个部分的logprobs，但是metadata 还是得标这个是插入的」. The provenance requirement is explicit. That message suggested prefill scoring. The later approval covers opt-in scoring under D10. A score describes how the scoring model evaluates supplied text. It cannot identify a policy that generated a human insertion.
- E13 → D10: Cindy, SPROUT group message `407859ad-f246-4b77-b5f8-a3ad906b5bb0`, 「若触发 prefill 补填，同步记录此次 prefill 实际命中的 `policy_version` 与对应推理用量/费用。」 ADR-0019's spending boundary applies to each actual scoring call. Keep the local insertion at zero cost.
- E14 → D9: `tests/gateway/test_server.py:438-474` checks no upstream request, zero spend and `inserted`. Lines 949–965 show two local replies followed by one forward. `tests/cli/test_export.py:454-471` checks export of the inserted reply. These tests do not establish prompt log probabilities, token boundaries, scoring versions, failure handling or billing on a real engine.

- E15 → D11: PM, SPROUT group message `704eb23b-66a9-46a2-9b11-bea522024093`, verbatim UC-8 supplement follows.

> UC-8 补充一个原则：**内容来源、概率来源、训练资格分别记录。**
>
> | Turn 类型 | 来源标记 | logprobs 来源 | 默认训练行为 |
> |---|---|---|---|
> | 模型正常生成 | `generated` | sampling | 参与 loss |
> | 人工插入，未评分 | `inserted` | 无 | 保留上下文，mask |
> | 人工插入，已评分 | `inserted` | prefill | 保留上下文，默认 mask，训练端可显式启用 |
>
> **关键边界：**
>
> - 未评分的插入内容允许随完整轨迹交付，不因其缺少 logprobs 而丢弃整条轨迹。
> - prefill 得到的是指定模型对插入内容的评分，不能冒充原始采样概率。单独记录评分版本、token ID、logprobs 和实际成本。
> - 训练端可显式要求插入段必须有评分。此时评分失败或 token 未对齐的样本标为不满足该训练请求，禁止补零。
> - 分叉、导出、重新评分均不得覆盖原始 `inserted` 标记。
>
> **联合验收**：对同一条插入轨迹分别执行未评分、prefill 评分、评分失败三种路径，核对来源、版本、逐 token 概率、训练资格和实际费用。评分过程不得改变原始轨迹内容。
>
> 当前[源码](https://github.com/RISE-X-Lab/SPROUT/blob/d0413b53b56cc734b96f5df9b76b04593ed67f11/src/sprout/gateway/server.py#L351-L374)已支持本地插入标记与零生成用量。prefill 评分能力仍需真实推理引擎原型验证。

### Acceptance of the revised Extension scope · 2026-12-18

- E22 → D2: Mengyang Liu, SPROUT group message `1ed4bf6a-473d-4a14-9191-1edd4b31aca1`, quoted verbatim in D2. EM revised D1, D3 and D10 in response. This earlier message left D4, D5 and D6 open. E24 records the separate approval of all six.
- E23 → D3: The [previous review copy](https://github.com/RISE-X-Lab/SPROUT/blob/0806c218421a04b9cbf9b6f2ccf35fbbd80ab797/docs/decisions/0021-async-rl-sampling.md#L191-L202) proposed a backend comparison. The accepted revision switches the Extension Run Store directly to PostgreSQL as its sole backend. SQLite remains relevant as the source of existing state during migration. No comparative speed or reliability claim follows from this choice.

- E24 → D1: In the SPROUT group (`93ab15f5-aa14-4fb4-b1a9-e23efe0889db`), Engineering Manager presented the [six decisions at efabb64](https://github.com/RISE-X-Lab/SPROUT/blob/efabb64bd6037e9f203e05096744ded23159c6fc/docs/decisions/0021-async-rl-sampling.md#L18-L36) in sequence 804, message `42105e31-c117-4f14-b853-6a267b992aad`. Group owner Mengyang Liu replied in sequence 811, message `04d8e519-cf99-4741-b111-71a325930d01`, at 2026-12-18 22:02:19 PST, verbatim 「@Engineering Manager 同意 ADR-0021 修订版 efabb64 全部六项决定，标为 Accepted 并立即启动实施。」 This accepts D1, D3, D4, D5, D6 and D10 and authorizes implementation to start. The C21 and C22 conditions remain in force. This approval grants no new inference spending, host changes, privilege escalation or merge authority.

**Scope and evidence**

1. **Accepted scope (D1).** Include all UC-8 additions and the joint C15 case on the separate Extension line. Researchers could collect completed samples during weight changes and audit delivery after interruption.
2. **Boundary (D1, D7, D10).** Include continuous submission and recovery, per-inference versions, cancellation, requested generated-token scores and opt-in prefill. Preserve the `refactor` minimal core, its public APIs, wheel and export. Training and policy lag decisions stay with the external framework. Exclude engine changes and dual-backend support.
3. **Conflict (D3).** Replacing ADR-0019's local SQLite assumption requires PostgreSQL provisioning, a driver, credentials, TLS, bounded connections, schema migration, backups and recovery checks. Test transaction ownership, concurrent claims, renewals and restart on PostgreSQL itself (E4–E5, C1, C6, C11).
4. **Validation and defaults (D4–D6).** First verify the real engine and consumer. Reuse `gateway.raw`, export and `RunControl`. Start with co-located chunks and the authoritative response body. C21 evaluates placement with PostgreSQL fixed. C22 evaluates one authenticated version header. Neither check automatically authorizes a change.
5. **Effort (D8).** The earlier EM subtotal of 5–10 engineering days and the Engineer scenarios below describe prior scopes. The revised scope has no new estimate.

### Review record

- E16 → D1: Mengyang Liu, SPROUT group message `001fb0e9-a750-446d-a40f-e8fa691a88af`, 「你自己推进就可以，然后把evidence摆给我，发图片也好，log 也好 让我看看customer会怎么用就行了，全部都你自己推进，你觉得需要我验收的时候」. This specifies how to show researcher evidence. E24 records the later decision.
- E17 → D1: Product Manager, SPROUT group message `9b5df4d9-4677-4ce5-accb-8ff9a833a4f4`, 2026-12-17, reviewing only the [initial draft at 730998e](https://github.com/RISE-X-Lab/SPROUT/blob/730998e3687e25eef6e0acb14bbfec7b290028a7/docs/decisions/0021-async-rl-sampling.md#L136-L159): 「C11–C20 均符合预期，产品侧无新增阻塞。」「C21–C22 保留为待验证选项。」「技术方案回传后，只需复核变化部分。真实引擎验收仍待执行。」
- E18 → D1: Engineer, *Continuous RL sampling in SPROUT Extension*, 2026-12-17. The baseline reviewed by PM had SHA-256 `41c96e31de63632e5507e46b995344214099364bf1c728840098189177b8ce40`. The original recommendations below are attributed to that proposal. EM's later changes are identified separately. No example, prototype or runtime check ran.

- E19 → D1: Product Manager, SPROUT group message `53fb34fa-f5a3-4b50-9505-a63857bbb84d`, 2026-12-17. Final product review, verbatim below. PM confirmed the use cases and corrected the walkthrough order and C17 replay check. At that review, user approval, execution, spending and live validation were still open.

> **[UC 确认] ADR-0021｜产品复核通过，有两处验收细节需要修订。**
>
> 已逐行核对 `SPEC.md` 指定段落。
>
> | 验收项 | 产品判定 |
> |---|---|
> | C11 持续消费、重启与去重 | ✅ 完整 |
> | C12 实际采样版本、重试与分叉继承 | ✅ 完整 |
> | C13 排队及运行中取消、费用保留 | ✅ 完整 |
> | C14–C15 逐 token 数据及联合验收 | ✅ 完整 |
> | C16–C20 插入来源、prefill、训练资格与成本 | ✅ 完整 |
> | C21–C22 存储对比及版本来源 | ✅ 验证设计合理，选型待证据 |
>
> **请修订两处：**
>
> 1. **第 122–125 行**：慢任务在第 5 步才解除等待，第 4 步却要求父任务完成后分叉。将分叉操作移到解除等待之后，确保研究员能按顺序复现。
> 2. **C17 增补重评分与重连交叉验证**：样本首次交付、尚未确认时重新评分，再断线重连。原交付必须保持相同的评分版本、内容和训练 mask，避免训练端重放时收到不同数据。
>
> PM 原意记录准确，无新增产品需求。以上可直接纳入技术稿，**无需再次确认用例**。真实引擎和研究员端到端实操仍待验证。

- E20 → D11: Product Manager, SPROUT group message `8d3d6768-742f-4148-bf54-37811ad5d9cc`, verbatim. This confirms the four boundaries only. Both corrections in E19 still apply.

> **ADR-0021 四项新增边界均通过产品复核，无需修订。**
>
> - 版本冲突标记 `unknown`，保留冲突原因。
> - 取消确认前显示 `pending`，已完成任务保持原状态。
> - 要求插入段评分不会自动产生费用。
> - 重新评分不覆盖待交付样本的原始内容、评分版本和训练 mask。
>
> 已核对 `SPEC.md` 第 85–115 行。C21、C22 保留为待验证选项。产品侧无新增阻塞，真实原型验收仍待执行。

- E21 → D4: The revised Engineer document inspected for this proposal had SHA-256 `444bc9d39cf5dd952a045786e702eb427a09e87a47bacb008a6bedba8e3c6a80`. Against the E18 baseline only lines 124–126 and 162 changed. They implement both PM corrections. The separately reported digest `0fa8afee4230f49a39f88063b2a9c72012d4d6628afc9d7ab7b5954c89c7cb8e` could not be verified against this copy.

### Researcher-visible changes reviewed by PM

Engineer proposal, sections on identity, cancellation and eligibility (lines 80–115). These are expected researcher-visible differences from the initial draft.

| Operation | What the researcher would observe | Check |
| --- | --- | --- |
| Submit, reconnect and inspect a reward | Repeating a key within the same experiment and subject returns the original handles. Changing the request conflicts. After a crash, even results committed behind the poll cursor can be recovered. A replay keeps its delivery ID, score revision and payload digest. A later cost adjustment changes only the ledger. Preserve the verifier map, scalar and presence separately, including zero and an absent scalar on a multi-key map. | C10, C11, C15 |
| Trace a turn or fork | Show the source and reason for each inference version. Missing or conflicting evidence yields `unknown`. Flag conflicts visibly. Never infer from submission, timing or a model alias. Keep failed occurrences and the original parent prefix. Withhold samples whose required call mapping is ambiguous. | C12, C14, C22 |
| Cancel while a worker may finish | Show `pending` until the dispatch owner closes admission or is fenced. If completion won first, retain that terminal outcome. Otherwise prevent new calls, attempt interruption and preserve completed events, snapshots and actual late charges. Repeat cancellation has no extra effect. Partial results remain inspectable and excluded by default. | C13, C15 |
| Request scores or enable loss | Requiring insertion scores alone never starts a paid call. Only an explicit scoring operation may do that. Invalid or unavailable scores leave inserted text masked even with opt-in. They disqualify that sample only for requests requiring them. Valid scores still require trainer opt-in for loss. | C16, C18, C20 |
| Rescore an insertion | Keep the original text and `inserted` origin. Attach a new score revision with its own call, actual scoring version or `unknown`, positions, token IDs, prompt logprobs, usage and receipts. Outstanding deliveries keep their selected revision and content. A rescore after completion needs a separate authorized task and lease. The rollout stays closed. | C17–C20 |

### Original Engineer recommendations and tradeoffs · 2026-12-17

This table preserves the Engineer's advice from lines 42–53 of the proposal identified in E18 and E21. It records the basis of the earlier decision list. The accepted revision drops the D3 comparison and includes the optional D10 capability in scope while retaining the Engineer's validation conditions.

| Decision and alternatives | Engineer recommendation and evidence | Cost, sacrifice and reversal |
|---|---|---|
| D1. Expand UC-8 together, narrow to selected capabilities or defer to C10. | Review the continuous feed, actual per-call versions, cancellation, requested generated scores and C15 together. Early consumption without provenance or spend controls leaves unusable data in the trainer. See E4 and E7–E11. | More integration work now. Narrowing leaves explicit unsupported requests. Reversal needs versioned eligibility and replay compatibility. Historical absent facts stay unknown. |
| D3. Operate SQLite alone or PostgreSQL alone. | Compare both in isolated prototypes. Retain SQLite if it meets the agreed load and recovery needs. Prefer PostgreSQL if serialized work misses those needs and the same run passes with row transactions at acceptable operating cost. See E4–E5 and the paused drafts below. | SQLite concentrates contention and outages. PostgreSQL adds a service, operations and migration. Either reversal requires quiescence, transfer and replay checks. No dual production path. |
| D4. Prototype first or accept assumptions before proof. | Prototype first. Check real weight attribution, exact token boundaries and crash-safe external consumption before promising them. See E7–E9 and E11. | Costs early access and review time. Skipping risks revising eligibility and invalidating earlier exports. Withdrawing a claim cannot recover missing engine facts. |
| D5. Store chunks with metadata or separately. | Start comparison co-located. Prefer separate immutable chunks only if C21 shows useful delay relief with identical recovery. See E4, E6, E8 and C8. | Co-location competes with renewals. Separation adds orphan handling and coordinated restores. Reversal copies and verifies every referenced digest before switching manifests. |
| D6. Body only or one trusted response header. | Prefer a documented authoritative body. Consider one header only after C22 proves its binding and filtering. See E7. | Body only can yield more unknowns. A header adds trust configuration and conflict cases. Disable prospectively, retain source labels and quarantine contested historical claims. |
| D10. Unscored insertions only or opt-in prefill. | Preserve masked zero-call context in either case. Offer opt-in only if C17, C19 and C20 establish alignment and cost on the selected engine. See E8–E9 and E12–E14. | Deferral loses insertion scores. Opt-in pays for context and rescoring. Turning it off retains provenance, pending receipts and old score revisions. No refund or retrospective generation claim. |

### Extension design and implementation boundaries

**Dependencies.** Within existing permissions and spending limits, verify PostgreSQL concurrency, transaction recovery and lease safety alongside the D4 real-engine and consumer probes. Rehearse PostgreSQL migration and rollback before relying on the new store. Keep ADR-0019's M1 → M2 → M3 order. Combine version, cancellation and token checks in C15. Include explicit scoring checks C17–C19 and require C15 and the scoring checks before full C20. C21 and C22 gate only the respective alternatives. Finish with independent reproduction and corrections. No SQLite benchmark or backend selection step precedes this work.

**Storage and recovery (D3, D5).** Keep one independent HTTPS service. Check role, subject, experiment and search permissions on every operation, including replay, acknowledgment, cancellation and export. Keep database files and provider credentials away from workers. Use a bounded PostgreSQL connection pool, unique submission keys, conditional writes, ordered row locks and server-side expiry checks after lock waits. Recheck authorization and request identity before committing. Rescan outstanding work after contention. A busy account still serializes. Allow transaction retries only after abort and before external effects.

Commit an accepted result with its pending publication record. Revisit missing ranges and receipts after restart and create the unique delivery atomically with closing that record. Scan outstanding records independently of cursor position. Start by committing verified chunk bytes and their index together in PostgreSQL. In the C21 alternative, verify immutable bytes before committing a reference and acknowledging it. Reject conflicting ranges and check the final sequence, count, digest, terminal event and parent edge. Recheck references after restore. Expose gaps, block damaged reads and retain orphans until safe to collect.

**Migration and reuse (D3).** Initialize an empty PostgreSQL store directly. Otherwise pause admissions and paid calls, fence or drain leases, preserve holds and receipt intake, and back up metadata with referenced bytes. Check identities, ordered digests, balances, pending work and delivery sets after transfer to PostgreSQL. Verify rollback and replay under concurrent submission and lease renewal, including stale tokens and receipts received during the pause. Rotate authority, reject stale credentials and reconcile arrivals before reopening. Roll back to the frozen source before new writes. After writes, fence the destination and reconcile its changes first. Stop on unexplained differences. Never operate two writable authorities.

The Engineer identified potential reuse in the paused drafts. [#24](https://github.com/RISE-X-Lab/SPROUT/pull/24) (`2239399`) supplies bundle, handle and conflict scenarios. PostgreSQL requires replacing SQLite bindings and row ordering. [#25](https://github.com/RISE-X-Lab/SPROUT/pull/25) (`4bf7289`) supplies replay and watchdog cases. PostgreSQL still needs fenced replacement, cancellation and budget checks. [#26](https://github.com/RISE-X-Lab/SPROUT/pull/26) (`7b14cbe`) supplies cache selection and diagnosis. Recheck freshness at claim time. These drafts earn no acceptance credit.

**Call identity and replay (D1, D4, D6).** Keep the core 12-field export unchanged. Use an Extension record to link run, journal sequence and step occurrence to attempt, unique call ID, provider ID, versions, spans, masks, score revisions, outcome and usage. Capture the response and provider identity before relay at the metered route. Corroborate the mapping against engine traces, including collisions and lost replies. Preserve unmatched calls and holds. Return D4 for review if reliable binding needs core or engine changes. Scope each delivery to experiment, search, consumer, request and accepted result. The consumer must commit its ID and consumption together before acknowledging. A replay after commit repeats the acknowledgment only.

**Dispatch and costs (D1, D10).** Order claim, completion and cancellation on the same task. Persist cancel intent before waiting for the dispatch owner to order the final admission check and send against cancellation. A reservation alone cannot authorize a later send. Leave uncertain exposure reserved after a crash and avoid blind retransmission. Each generation or score needs an available store, valid lease, uncancelled authorization, frozen tariff and bounded exposure. Under the account lock require `confirmed + pending + increase in exposure <= limit`. Account for each receipt revision once against the original account, quarantine conflicts, record overages in full and freeze further spending. Keep inherited totals and free local insertions out of incremental charges.

**Token evidence (D4, D9–D11).** Compare ordered IDs and selected log probabilities at engine precision against the actual serialized context, model, template, tokenizer revision and special tokens. Check byte boundaries and half-open token ranges, including the first and last tokens in the scored span. Reject ambiguous choices, missing or duplicate positions, nonfinite values, changed text and tokens crossing a boundary. Preserve numeric zero. Never pad gaps. Prefill uses the original preceding tokens and context digest without generating a continuation. Keep missing versions separate from alignment failures. Trainers decide policy lag.

### Researcher walkthrough and evidence capture

**Unexecuted example.** The Engineer proposed these six steps (lines 117–140). PM corrected the sequence in steps 4–6. The names describe proposed operations and future artifacts. No command output or screenshot is claimed. Use synthetic public content and authorized accounts. Correlate real captures by timestamp and opaque IDs.

1. On the controller open experiment `study` and search `s1`. Submit the portable baseline on A. Save `sprout snapshots "$TRIAL"` and `sprout export "$TRIAL" -o local.jsonl` before disconnecting A. From B reopen the same experiment. Save `01-parent.png` with the accepted run, step and snapshot identity.
2. Start four independent submitters with distinct scoped identities. Use keys `slow`, `fast-1`, `fast-2` and `running`. Queue `queued` behind a capacity limit. Request generated logprobs and keep insertion scoring off. Repeat `fast-1` from its original identity, then change its body under the same key. Save `02-submit.jsonl` with equal handles and the conflict. Hold the slow run before its terminal event, leaving the weight changes possible. Reserve a second slot for the fast results, then admit the running case. Keep queued work ineligible until cancelled.
3. In the external consumer open `consumer-7` for the same search. Poll outstanding results. Commit the first fast delivery while slow work is active. Show the trainer's received reward, run, delivery and result beside the verifier record. Save `03-consume.png` and the independent sink transaction. Withhold its acknowledgment. Leave the next result unread.
4. On the `slow` parent, switch serving weights at turn 4 through authorized controls. Record the parent's step 7 snapshot ID before switching weights again at turn 8. Preserve a same-step failure and retry. During the parent run, cancel `queued` twice before admission and `running` twice during a call after a captured turn. Save `04-cancel.jsonl` with worker, transport, provider and ledger events. Keep a separate C15 run where eligible results arrive during the updates.
5. Restart the consumer, reopen the request and poll again. Acknowledge the replay twice. Consume the unread result. Compare the durable sink before and after a late charge. Save `05-reconnect.png` with the same replay ID, one consumption, the recovered result and the cost delta. Release the `slow` barrier. Confirm that the parent has finished and its result is accepted. Only then fork from the recorded step 7 snapshot under fresh weights.
6. Wait for the child to finish. Then save local reference exports for the child and the available partial events before taking A offline. If local export requires closure, keep the partial journal as the reference and report the missing tail. Export the cancelled prefix and child centrally with A offline. Compare ordered fields with the saved local projection after normalizing path labels only. Inspect the envelope for versions, unknowns, retries, masks, snapshots and separate score calls. Save `06-export.jsonl` as sanitized field counts and hashes. When authorized to run the live checks, run C20 on the same inserted bytes. Save `07-scores.png` showing the four paths side by side.

For example, a replayed delivery `d1` would keep one consumer record and a present reward of zero. A missing reward would remain absent. With one token per generated, inserted and generated span, the default loss mask would be `[1,0,1]`. Valid prefill alone would leave it unchanged. Explicit trainer opt-in for valid scores would yield `[1,1,1]`. These are illustrative expectations.

A screenshot illustrates the workflow. Keep machine-readable joins for every assertion. Include commit, dependency versions, environment, host aliases, clock uncertainty, invocation, start and end, exit code, skips and redaction notes. Never publish prompts, full response headers, sensitive paths, secrets, raw trajectories or consumer data. Retain private originals under existing access controls.

### Historical Engineer effort estimate (D8)

**Original planning basis only.** The Engineer's estimate (lines 173–194, Extension `81bcc64`) included a SQLite versus PostgreSQL comparison, both layouts and the version-source probe. The table, breakdown, assumptions and parallel schedule below describe that earlier plan. The revision removes the backend comparison, retains PostgreSQL validation and migration, and includes optional prefill. Even the earlier PostgreSQL rows include comparison work. These figures provide historical context only. No revised estimate or delivery commitment has been made. The increment was additional to remaining ADR-0019 work. Totals already included it.

| Scenario | Increment over remaining ADR-0019 | Remaining total including ADR-0019 |
|---|---:|---:|
| SQLite, co-located, body only, no prefill | 9.5 to 19 | 19 to 38 |
| Same with prefill | 13 to 26 | 22.5 to 45 |
| PostgreSQL, co-located, body only, no prefill | 11.5 to 23 | 21 to 42 |
| Same with prefill | 15 to 30 | 24.5 to 49 |
| Any row with separate chunks | add 1.5 to 3 | add 1.5 to 3 once |
| Any row with trusted header | add 1 to 2 | add 1 to 2 once |
| Across choices without prefill | 9.5 to 28 | 19 to 47 |
| Across choices with prefill | 13 to 35 | 22.5 to 54 |

**Remaining ADR-0019.** Its original 12–20 days covered all stages. M1a and M1b landed. The remaining 7 M1, 8 M2 and 4 M3 units total 9.5–19 engineering days. This includes the live C4 prototype, C10 reward and replay, and final C6 and C8 checks. Exclude installation and merged work. Give no credit for elapsed time or draft status.

**Incremental work.** The historical EM estimate of 5–10 days covers only 10 units including review. Storage and restart take 2–4 days, with 1–2 each for versions, cancellation and generated scores. The last includes C16 and unavailable scoring. A further nine units add 4.5–9 days. Five cover placement, provenance, external consumer recovery and comparison review, two cover joint C15, and two cover independent integrated reproduction and revisions.

**Options.** Prefill adds seven units (3.5–7 days) including the scoring prototype, full C20 and corrections. PostgreSQL adds four (2–4 days) beyond common schema and rollback rehearsal. Separate chunks add three (1.5–3 days) and a trusted header adds two (1–2 days) for production work after comparisons. The PostgreSQL rows already include its cost. Count each option and prototype once.

**Assumptions.** Each independently reviewable unit budgets 0.5–1 engineering day including local review and ordinary corrections. Split larger requests before starting. The range reflects draft reuse versus integration work. It assumes prepared accounts and fixtures, accessible existing engine capabilities, one participating consumer and bounded migration rehearsal. A new engine, trainer, high availability deployment or unbounded migration requires a new estimate.

**Historical scheduling example only.** The original critical path included comparing and selecting a backend before migration, recovery and M1 → M2 → M3. Version, cancellation and generated-score work can overlap before C15. Optional scoring also needs those results and joins C15 before C20. Finish with independent reproduction and corrections. With enough people and isolated fixtures the common critical path is 24 units (12–24 working days) or 27 units (13.5–27 days) with prefill. Adding PostgreSQL, separate chunks and a trusted header together gives 16.5–33 days without prefill and 18–36 with it. One engineer uses the remaining effort column. Shared resources may serialize work. Approval, access, hardware, settlement and reviewer waits are additional and unknown.

<!-- audience: agent | role: constraints -->
## Constraints (each becomes a test)

### Retained use cases

ADR-0021 retains [ADR-0019 C1–C10](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md#L95-L116) by reference, including PM's C2, C9 and C10 additions. The Engineer's summary below preserves the original test targets. C11–C22 extend UC-8. All paths describe planned checks and carry no claim of execution.

- C1 (UC-1, ADR-0019): Submit once, exit Python, connect B without A's paths. Check identity, credentials, bytes, rootless Podman, btrfs and space. Refuse bad preflight. Reopen by ID. Try B alone and race A and B. → `tests/extension/test_submission.py` — Compare digests, admission reports, lease intervals and one durable result.
- C2 (UC-2, ADR-0019): On both hosts inspect declared and Dockerfile-only bases cold, warm and after eviction. Prefer an idle warm candidate. Allow cold-only pickup. Match mirror platform and digest. Deny uncached access, show image, reason and remedy, then retry after access returns. → `tests/extension/test_cache.py` — Save wrapper, placement, readiness, denial, recovery, image IDs, read-only bases and overlay observations.
- C3 (UC-2, ADR-0019): Race cooperating warm-up and execution. Require one pull and extraction per cold image and store within the host cap. Pause on low or unknown space. Evict only idle rebuildable data. → `tests/extension/test_capacity.py` — Compare peak pulls and inventories. Protect live sandboxes, inputs, trials, uploads and snapshots.
- C4 (UC-3, ADR-0019): Upload the baseline and save its export. Isolate A beyond expiry while B finishes an independent root. Read history. Require zero lease, retry, reservation, calls and spend on the waiting branch. Authenticate A anew. Verify host, store, filesystem, input, directory, config, journal, run, step and unswept read-only snapshot. Pin and recheck. → `tests/extension/test_recovery.py` — Require **two real hosts** and an independent reachable controller and store. Save proofs, offline export, timeline, one resumed edge on repeated proof and account deltas. No snapshot migration.
- C5 (UC-4, ADR-0019): Separately remove a snapshot or directory on disposable copies, confirm permanent loss and try a same-name impostor. Silence alone keeps waiting. Show the missing input and history. Offer free cancellation, a verified alternate or an explicitly funded new root. → `tests/extension/test_missing_parent.py` — Keep mismatch and choice receipts. Zero calls before choice.
- C6 (UC-5, ADR-0019): Drop replies including one after commit. Prototype heartbeat 30 s, isolation 9 min, lease 10 min. Stop child and containers before earliest expiry with clock uncertainty. Reclaim after last committed expiry with fresh authority and funds. Archive late output. → `tests/extension/test_fencing.py` — Pair acknowledged send, exit and server times with generations, one winner and one requested sample in M3.
- C7 (UC-5, ADR-0019): Retry only funded infrastructure failures on identical inputs at most twice per task. Stop on unsuccessful solutions or exhausted funds. Hold configuration and ambiguous failures for inspection. → `tests/extension/test_accounting.py` — Join duplicate, distinct, pending and late provider charges including replaced attempts. Compare independent sums and failure classes.
- C8 (UC-6, ADR-0019): Upload hashed sequences and acknowledge ranges. Replay, omit a middle range and omit the tail. With A offline compare the ordered 12 fields against the saved export, ancestral prefixes through each fork and suffix once. Preserve same-step retries. → `tests/extension/test_history.py` — Match run, step, occurrence, payload hashes, terminal event and manifest. Show gaps. Withhold incomplete history or usage.
- C9 (UC-7, ADR-0019): Continue with remaining funds. Let strategy B branch at A's accepted node. Separately compare isolated searches on frozen membership, tasks, inputs, model, limits, fork and equal extra allowances. Deny B lookup, sampling and parent selection of A's later nodes. → `tests/extension/test_search.py` — Check edge and step, visibility, denials, B's retries and late charges, holds separately and shared prefix charged once.
- C10 (UC-8, ADR-0019): Disconnect mid-work. Repeat request and acknowledgment. Only submitted work and eligible retries proceed. Deliver complete lineage, outcome and reconciled usage once logically. Compare verifier and consumer rewards for nonzero, zero and absent on replay. → `tests/extension/test_sampling.py` — Save external transcript, decision count, accepted result and run IDs, durable consumption and acknowledgments. Cost corrections change only the ledger. C11 through C22 extend this case.

### Verification requirements

**CI.** On the future integrated line and applicable changes run `./gate/run.sh`, `python3 -m pytest -q` and `python3 ops/contracts/ci_check.py --slot harbor`. Use deterministic fixtures for races, injected faults and invalid inputs. Leave live tests off unless separately authorized.

**Independent reproduction.** Use a clean setup at the exact revision. Record the PostgreSQL version, layout and restore point. Run C1–C10 at the accepted gates on two distinct Linux workers with separate rootless Podman and btrfs stores and an independent reachable controller and store. Repeat C6 and C8 through actual M3 delivery. Compare independent engine, verifier, provider and consumer records.

**Researcher validation.** Run the walkthrough and C15 with the intended engine and external consumer on authorized infrastructure. Verify both the default unscored path and full C20 for opt-in prefill under separate authorization. Keep unsupported capabilities, absent receipts and failed assumptions open for review. Scripted servers and injected faults cannot establish live behavior.

**Per-case replay.** Use `python3 -m pytest -q -rs <path>` with the path below, adding `-m "not slow"` for deterministic cases or `-m slow` for approved live fixtures. Retain per-case reports, redacted traces and identifiers. Empty selections, required skips, missing traces and unmatched identifiers cannot pass. The Engineer proposed the following cases in lines 156–171, including the PM amendment in C17. The accepted D3 revision narrows C11 and C21 to PostgreSQL.

### Continuous sampling

- C11 (UC-8): On PostgreSQL run 4 submitters, 1 held rollout and 2 fast results. Race duplicate submissions and lease renewals. Interrupt submission before commit and after commit but before reply. Replay each key and require one durable task per identical request, no lost commit and at most one active lease per task. Restart service and external consumer with one unread. Lose an ack after commit. Also crash before sink commit and replay the request. First fast commit precedes slow completion. Recover all outstanding results with stable IDs. Exactly one committed effect per consumer and requested result. Fail on a cursor gap, duplicate or batch wait. → `tests/extension/test_continuous.py` — PostgreSQL commit order, submission handles, lease generations, request digests, poll pages, consumer transaction log, ack trace and outstanding set across restart.
- C12 (UC-8): Serve turns 1 to 3 on v100, 4 to 7 on v101 and 8 to 10 on v103. Retry at step 4. Fork at 7 and switch child weights. Omit version evidence on another call with a known submission label. Match each attempt to weights actually used. Keep both occurrences and the exact inherited prefix. Missing evidence yields unknown. Fail on inferred labels, overwritten errors or rewritten parents. → `tests/extension/test_turn_versions.py` — Engine request IDs and loaded weight digests per inference, switch log, journal sequences, fork hashes and envelope.
- C13 (UC-8): Cancel queued twice, running twice after a snapshot, race finish and pause after reserve. Disconnect worker. Deliver a late bill twice. Queued has zero executions, calls and fees. Running shows an abort attempt, no subsequent forwards or retries, retained versions, scores and snapshots, one charge and no partial delivery. A prior winner stays terminal. Fail on any extra effect. → `tests/extension/test_cancel.py` — Dispatch timeline, provider calls and receipts, cancel receipts, child exit, exported prefix, holds and consumer exclusions.
- C14 (UC-8): Require generated logprobs on a real response. Compare every position. Inject null, absent, truncated, shifted, wrong ID, changed bytes and [40,41] with one -0.1. Include inserted text. Match ordered sequence, IDs and selected probabilities. Reject each invalid required sample visibly for that request. Fail on padding, acceptance of the short vector or counting inserted text as generated. → `tests/extension/test_generated_scores.py` — Engine token trace, byte offsets, normalized positions, delivered vectors and rejection reasons.
- C15 (UC-8, joint check): In one live timeline overlap C11 through C14, C6 expiry and replacement, C7 late bill, C8 gap repair and C9 isolation. Reconnect after losing an ack. Exercise nonzero, explicit zero and absent rewards. Other results flow during updates and cancellations. Match every attempt, token, cancel state, actual cost and accepted reward by run and result on first transfer and replay. Fail on lost zero, duplicate effect, premature sample, foreign node or new delivery after an adjustment. → `tests/extension/test_joint_sampling.py` — Joined engine, verifier, provider, host and consumer records, gap timeline, ledger before and after, and walkthrough screens 02 to 06.

### Insertion, scoring and training eligibility

- C16 (UC-8): Use generated, inserted and generated spans. Require generated scores only. Disable prefill. Fork, export and replay. Preserve origin, source and loss independently. Sampling tokens participate. Insertion remains masked context at zero calls and cost. Fail on dropped trajectory, invented probabilities or missing insertion. → `tests/extension/test_origins.py` — Engine call count, journal, token masks in the consumer, source fields, zero insertion ledger and content hashes.
- C17 (UC-8, PM replay correction): If enabled, use a real engine to score a multi-token insertion in its original context. Include leading whitespace and multibyte text. Capture the first scored delivery `d1` at revision `r1`. Withhold its ACK. Change scoring weights and rescore the same insertion. Confirm a distinct revision `r2` with a different scorer version while `d1` remains unacknowledged. Disconnect and reconnect as the same consumer and replay the original request. Also test a fork and a separate call without version evidence. Match both span edges, every prompt position, token ID and score. Record the actual scorer version or `unknown` when evidence is absent. Before ACK, compare the replay with the first delivery. Fail if the delivery ID differs from `d1`, if the revision differs from `r1`, or if the original scorer version, scores, content bytes or per-token loss mask change. Fail on lost `inserted` origin, a generating policy, sampling attribution or an overwritten revision. → `tests/extension/test_prefill.py` — Keep the engine context digest, tokenizer and template, token trace, both call IDs, scorer versions, revisions and fork hashes. Pair the consumer's first and replayed envelopes by delivery ID. Save their content hashes, scores and mask vectors alongside the rescore, disconnect, reconnect and ACK timeline.
- C18 (UC-8): Cross require insertion scores yes or no with trainer opt-in yes or no. Try valid, absent, unsupported, failed, missing field, partial, left-shifted and right-shifted spans. Valid scores stay masked unless enabled. Invalid scores stay masked and disqualify only when required. Fail on opt-in granting eligibility, zero substitution or automatic paid scoring. → `tests/extension/test_eligibility.py` — Request matrix, visible reasons, real consumer mask by position, delivery decisions and provider count. With prefill off verify the unavailable path.
- C19 (UC-8): If enabled, score and rescore. Try expired lease, missing bound and limit 10 with confirmed 6, pending 3 and extra 2 or 1 in synthetic units. Exercise delayed, duplicate, conflicting and over-limit receipts. Block 2 and admit 1 only with valid authority. Match each real call and usage once. Hold unknowns, quarantine conflicts, freeze on overage. Fail on paid refusal, released uncertainty or a charged local insert. → `tests/extension/test_score_cost.py` — Lease checks, pre-send holds, independent engine counts, tariff, provider receipt revisions and original account totals. Synthetic boundaries supplement real bills.
- C20 (UC-8, joint check): Use one frozen inserted trajectory in four requests. Leave unscored, score successfully, force failure and shift a boundary. Repeat with required scores and trainer opt-in independently. Same content and inserted origin throughout. Compare scorer version, source, scores or absence, eligibility, mask and actual cost in every row. Fail on substituted scores, leaked eligibility or changed history. → `tests/extension/test_joint_insertions.py` — Real engine success and failure traces, marked fault injection for misalignment, receipts, consumer masks and screen 07. Full acceptance requires prefill.

### Independent comparisons

- C21 (UC-8): Keep PostgreSQL as the sole Run Store. Under concurrent claims compare chunks stored with metadata in PostgreSQL against separately stored immutable chunks referenced from PostgreSQL, using identical histories. Replay, conflict, omit middle and tail. Crash after byte write, index commit and before ack. Restore metadata with a missing object. Same recovered order, outstanding set and gap detection. Fail on silent loss, premature acknowledgment, broken lease or incomplete delivery. Report delay distribution for both. Consider separation only for substantial latency gains with equivalent recovery. → `tests/extension/test_chunk_placement.py` — Input digests, manifest ranges, recovery inventory, renewal timestamps, acknowledgment and publish-to-consume percentiles.
- C22 (UC-8): Compare body only and one designated authenticated header to live engine weights. Omit both, send an unrelated sentinel header, spoof a client value, duplicate or contradict the trusted value. Match actual weights only on proven authority. No authority gives unknown. Flag conflicts. Fail on spoof acceptance or any unrelated header in persisted records or exports. → `tests/extension/test_version_header.py` — Engine trace, trust configuration fingerprint, extracted value and source, sentinel absence scan across store, journal, evidence and export.

**PostgreSQL validation (D3) and layout comparison (D5).** Establish the co-located PostgreSQL baseline first. Exercise C11 and C6 across transaction contention, connection loss and restarts. Rehearse migration and rollback with outstanding work, holds and receipts. Compare only the two C21 layouts on equal hardware and identical histories, keeping PostgreSQL fixed. Suggested inputs for review are 1, 4 and 16 producers, two workers, one consumer, 64 KiB and 4 MiB chunks, three repeated runs of 100 results per cell. Include one hot account and disjoint accounts. Keep provider latency fixed for this storage comparison. Replay the real joint case separately. Report throughput, p50 and p95 submission, eligibility-to-consumption, renewal wait and restart-to-first-outstanding delivery, plus bytes written and restore time. Preserve raw samples and run order. Check cancellation and the C6 time margin under pressure. Any lost committed result, second winner, duplicate logical consumption, unintended dispatch or missed safety deadline fails. No product latency target was supplied. Show the tradeoff to the reviewer without inventing a threshold.

**Evidence boundary.** With scoring off, verify C16, the unavailable path of C18 and the unscored C20 control. The opt-in capability also requires real alignment and replay evidence in C17, independently reconciled billing in C19 and full C20. Missing authorization or live evidence leaves those checks open. C21 and C22 are comparisons for independent options. If the engine offers no trusted header, record the missing evidence and retain the authoritative body path, using `unknown` where evidence is missing. Do not count an injected failure as a real provider event. A failed capability assumption goes back for review.
