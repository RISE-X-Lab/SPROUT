# ADR-0021: Continuous sampling for fully asynchronous RL

Status: Proposed · Stage: draft · Date: 2026-12-17

<!-- audience: human | budget: 400 words | no file:line refs -->
## For the reviewer

**Change.** Approval would supersede ADR-0019 for continuous, traceable RL sampling.

**What changes vs. today**

| Stays | Moves out | Dropped | New |
| --- | --- | --- | --- |
| ADR-0019 still governs | None | None | UC-8 expansion |

**Decisions**

- D1 [DECIDE] Include continuous delivery, turn-level `policy_version`, cancellation, required-on-request `logprobs` and joint acceptance? (EM, PM)
  Options: expand / narrow / defer · Recommended: review together · Revert cost: revise eligibility · Gives up: smaller scope.
- D2 [CONFIRM] Mengyang Liu asked 「现在run store 里面会存什么东西，能支持我们fully async的training吗」 and 「能做成postgres 的那种吗，然后我觉得policy version需要做一下，甚至来说可能要到turn的granularity。然后允许cancel。然后logprobs 有存吗」. These questions grant no approval.
- D3 [DECIDE] Which single backend? (EM)
  Options: SQLite / PostgreSQL · Recommended: compare restart and concurrency first · Revert cost: migrate data and revalidate transactions · Gives up: immediate selection.
- D4 [DECIDE] Assumption: validate actual weights, token alignment and consumer deduplication before acceptance? (EM)
  Options: prototype first / accept unverified · Recommended: prototype first · Revert cost: revise guarantees · Gives up: earlier commitment.
- D5 [DECIDE] Store trajectory chunks separately? (Cindy)
  Options: separate / keep together · Recommended: measure first · Revert cost: migrate history · Gives up: write isolation.
- D6 [DECIDE] Accept a trusted version response header? (Cindy)
  Options: body only / allow one header · Recommended: verify first · Revert cost: revisit provenance · Gives up: immediate support.
- D7 [FYI] Exclude training loops, policy lag decisions and engine changes. No end-to-end exactly-once training guarantee. (EM)
- D8 [FYI] The 5–10 engineering days include review and exclude prefill and joint checks. (EM)
- D9 [CONFIRM] Mengyang Liu requires `inserted` to persist. Preserve content and origin across forks, export, rescoring and redelivery.
- D10 [DECIDE] Offer optional prefill scoring? (Mengyang Liu, Cindy)
  Options: unscored only / opt-in prefill · Recommended: prototype first · Revert cost: preserve score provenance and charges · Gives up: immediate scores.
- D11 [FYI] PM separates content origin, probability source and eligibility. By default, generated tokens use sampling logprobs and contribute to loss. Unscored insertions remain deliverable as masked context without an upstream call by default. Prefill scores have separate versions, token IDs, logprobs and actual costs. They never represent sampling. Scored insertions stay masked unless the trainer explicitly enables them. Separately, if scores are required, failure or misalignment disqualifies that sample for that request. Never fill gaps with zeros.

---
<!-- audience: agent | role: evidence | verified-at: 81bcc6480f3334a5937fc3e1c2a22c806893273a -->
## Evidence (checker agent; reviewer can skip)

### Authority and sources

- E1 → D1: [ADR-0019, Accepted](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md) governs until superseded. Incorporate all unchanged decisions, scope boundaries and [C1–C10](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md#L95-L116) by reference. Keep the separate Extension line, M1 → M2 → M3 order, portable inputs and caches, local parents with the two-host recovery gate, lease fencing, at most two funded infrastructure retries per task, no automatic retry of unsuccessful solutions, spending controls, offline history and search isolation. UC-8 builds on C10. D3 reopens the backend assumption. This review authorizes no implementation or resumption of M1c–M1e.
- E2 → D2: The first two questions are from Mengyang Liu in the SPROUT group on 2026-12-17, messages `66aee24f-f037-49db-99f3-bbe9b1284a2a` and `d829cfe8-1181-4c72-acbc-53a2274cf4e5` respectively. ADR-0019 E18 records a separate approval.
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

Source and test inspection on 2026-12-17. Extension paths refer to [81bcc64](https://github.com/RISE-X-Lab/SPROUT/tree/81bcc6480f3334a5937fc3e1c2a22c806893273a), core paths to [refactor d0413b5](https://github.com/RISE-X-Lab/SPROUT/tree/d0413b53b56cc734b96f5df9b76b04593ed67f11). The cited core files match across these revisions. This draft branches from [main](https://github.com/RISE-X-Lab/SPROUT/tree/6b73b753d27d1829630f0f840e11d749f4f49dac). No runtime tests or prototypes were run for this review.

- E4 → D3: [ADR-0019's execution boundary](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md#L78-L82) assumes one service with local SQLite. `sprout_ext/store.py:15-62` locks one file exclusively and serializes transactions. `sprout_ext/service.py:137-175` checks role and experiment in the transaction and exposes session operations at `/v1/session`. Revoking a session does not cancel a rollout. This revision has no completed-sample feed. Multiple clients could still share one service. The lock alone cannot establish whether SQLite meets demand.
- E5 → D3: `tests/extension/test_store.py:70-85` checks 32 threaded increments and lines 99–123 check committed data after abrupt exit. `tests/extension/test_sessions.py:78-97` checks access boundaries and rollback. Neither counter integrity nor session recovery demonstrates concurrent delivery, PostgreSQL behavior or recovery of unconsumed samples.
- E6 → D5: Cindy, group message `617bbfa7-ed83-485c-ae19-3a7a37f0b01c`, suggested independent trajectory chunks. ADR-0019 C8 already requires hashed journal chunks, acknowledgments and a terminal manifest. Separate placement could isolate large writes but adds recovery across data locations. Compare delivery delays and recovery with identical histories before choosing. Keep the C8 gap and replay checks either way.
- E7 → D6: The same Cindy message suggested a version response header. `src/sprout/gateway/server.py:458-477` relays selected headers and records redacted bodies in `gateway.raw`. Header relay supplies no durable version record. Only an authoritative value tied to that inference could qualify. Never persist all response headers. The model name or submission version cannot establish which weights served a call.
- E8 → D4: `src/sprout/_run/export.py:116-165` loads the parent prefix and emits a row per raw event with request, response and snapshot reference. `tests/cli/test_export.py:363-378` and lines 656–698 exercise lineage and same-step failures followed by success. They do not check the weights behind each attempt. `src/sprout/gateway/server.py:346-371` marks local replies `inserted` and reports zero tokens.
- E9 → D4: `tests/gateway/test_server.py:830-837` and lines 912–915 preserve two token IDs with one log probability. `tests/cli/test_export.py:243-250` and lines 300–309 do likewise. The [hosted-model export](https://github.com/RISE-X-Lab/SPROUT/blob/d0413b53b56cc734b96f5df9b76b04593ed67f11/docs/evidence/0015-raw-model-records-and-export/part3/UC-1-C5-live-openhands-root-export.txt#L673-L675) includes `"logprobs": null`. These records show why field preservation alone cannot qualify a training sample. They leave explicit engine support open.
- E10 → D1: `src/sprout/_run/control.py:49-61` honors the first stop and lines 91–108 cancel the HTTP task. `src/sprout/gateway/server.py:433-446` passes the control when available. `tests/run/test_control.py:129-148` covers a stalled request and a later blocked call. `tests/gateway/test_server.py:645-659` observes disconnection from a fixture. Provider shutdown, durable cancellation, retained exports and late billing need separate evidence.
- E11 → D7: `src/sprout/api/trials.py:141-148` copies verifier rewards or records absence. `src/sprout/api/types.py:26-32` preserves a named or sole zero. ADR-0019 C10 requires a stable delivery ID and a consumer that persists it together with consumption. A lost acknowledgment can repeat a transfer. Only a participating consumer can demonstrate one logical consumption per requested result. That evidence cannot establish exactly one optimizer update.

### Inserted content and optional scoring

- E12 → D9: Mengyang Liu, SPROUT group message `b8b79d40-32da-4714-9639-b66b8853d2ae`, 2026-12-17, 「logprobs 除了标人工注入，可能也可以填写logprobs，比如说用inference engine去prefill 一次，拿到这个部分的logprobs，但是metadata 还是得标这个是插入的」. The provenance requirement is explicit. Prefill scoring is a suggestion without approval. A score describes how the scoring model evaluates supplied text. It cannot identify a policy that generated a human insertion.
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

### EM scope verdict

1. **Recommendation (D1).** Include these options in scope review so researchers can keep sampling during weight changes and audit the resulting data.
2. **Boundary (D1, D7).** Consider continuous submission and recovery, per-inference provenance, cancellation, token completeness and the joint UC-8 check. Review optional scoring separately under D10. The external framework retains training and staleness decisions. Exclude engine modifications and dual-backend support.
3. **Conflict (D3).** PostgreSQL would replace ADR-0019's SQLite assumption and require revisiting ownership, connection settings, dependencies and transaction tests (E4–E5). SQLite avoids a new database service. Neither choice has workload evidence here.
4. **Simplicity (D4–D6).** Keep one backend and reuse `gateway.raw`, export and `RunControl`. First seek real engine and consumer evidence. Keep extra paths tied to UC-8, including missing data, cancellation and replay. D5 and D6 are independent options from Cindy. The recommendations to defer them pending evidence are review suggestions.
5. **Increment (D8).** EM estimates 5–10 engineering days including review, split by observable behavior. Storage and restart checks cost 2–4 days. Version attribution, cancellation and token validation each cost 1–2 days. Separate fixtures, behavior and live checks into requests of at most one day if authorized. This range excludes the joint case and optional prefill. Both await Engineer estimates.

<!-- audience: agent | role: constraints -->
## Constraints (each becomes a test)

These candidate UC-8 checks extend ADR-0019 C10. Its existing test reference does not establish coverage for the additions. New test paths are unassigned. Compare against independent engine traces, verifier results, provider receipts and durable consumer records. Retain sanitized evidence with revisions and correlated IDs. Scripted responses alone cannot establish engine support.

### Continuous sampling

- C11 (UC-8, PM, D3): Keep one rollout running while several sampling processes submit work. Observe the external consumer take eligible results before the slow rollout finishes. Restart with an unconsumed result and separately lose an acknowledgment after consumption. Recover outstanding results, replay stable delivery IDs and compare durable consumption records per consumer and requested result → test: missing, concurrent submission, early delivery and consumer restart with one logical consumption per result on the candidate backend.
- C12 (UC-8, PM, D4): Change actual serving weights across turns 1–3 (v100), 4–7 (v101) and 8–10 (v103). Compare each inference, including same-step retries, with engine records. Fork and preserve the parent's exact prefix while recording new versions for child calls. Missing evidence yields `unknown` even with a known submission version. Leave lag tolerance to the trainer → test: missing, live weight changes, fork, retry and missing-version cases.
- C13 (UC-8, PM): Cancel queued work twice and verify no execution, upstream calls or inference fees. Cancel running work twice. Observe an attempted interruption, no subsequent inference or automatic retry, and export completed turns with versions, logprobs and available snapshots. Exclude incomplete cancelled samples by default. Match actual charges including delayed receipts once → test: missing, cancellation before dispatch and during inference with export, delivery and cost checks.
- C14 (UC-8, PM): Explicitly require generated-token `logprobs`. Compare every position of the generated sequence, token ID and log probability with engine output. Keep injected content distinct. Null, missing, truncated or misaligned required data makes the sample visibly ineligible for that request. Never pad with zeros → test: missing, real engine alignment and negative cases including E9's two IDs and one probability.
- C15 (UC-8, PM joint case): Update weights during sampling, cancel some rollouts and keep consuming other completed results. Disconnect and reconnect. Reconcile each turn's versions and probabilities, cancellation status, calls and actual costs including late adjustments. Compare rewards by accepted run and result ID, including nonzero, zero and absent values on redelivery. Confirm no duplicate consumption or new delivery from a cost adjustment → test: missing, simultaneous weight changes, cancellation, delivery, reward fidelity and recovery under ADR-0019 C6–C10.

### Inserted content

- C16 (UC-8, PM, D9–D11): Check content origin, probability source and loss eligibility independently. Normal `generated` tokens use sampling probabilities and participate in loss by default. Unscored `inserted` text has no probabilities, makes no upstream call by default and costs zero. Keep it as masked context in an otherwise complete deliverable trajectory even when generated-token logprobs are required → test: missing, mixed generated and unscored content with no insertion scoring requirement.
- C17 (UC-8, optional prefill): Explicitly score the inserted span in the same actual model context. Compare prompt logprobs, token IDs, positions and both span boundaries token by token against a real engine. Record the scoring call's actual `policy_version` or `unknown`. Never assign the insertion a generating policy or treat prefill scores as behavior probabilities. Verify unchanged original content and `inserted` through export, forks, rescoring and redelivery → test: missing, real prompt scoring, alignment, provenance and missing-version checks.
- C18 (UC-8, PM): Vary the request's requirement for insertion scores independently of the trainer's choice to include scored insertions in loss. A valid score alone leaves the span masked. Only explicit trainer opt-in enables it. Show unsupported scoring, failure, missing fields, partial scores and shifted token boundaries without inventing values. If required scores are unavailable or misaligned, flag the sample as ineligible for that request. Never substitute zero → test: missing, cross score requirements and loss choices with valid, unavailable and invalid scores.
- C19 (UC-8, Cindy, D10): Apply ADR-0019's lease, reservation and budget checks before each paid scoring call. Block calls without adequate bounds or funds. Compare independent engine usage and receipts to each actual call, including rescoring and delayed charges. Count duplicate receipts once, keep uncertain exposure reserved and keep the original zero-call insertion separate → test: missing, live scoring usage and billing reconciliation including late fees, duplicate receipts and budget refusal.
- C20 (UC-8, PM joint case): Use the same inserted trajectory unscored, successfully scored by prefill and with scoring failure. Repeat with misaligned token positions. Compare the unchanged trajectory, origin, probability source, actual versions, token-level scores or absence, delivery eligibility, loss mask and actual costs across all paths → test: missing, same-trajectory comparison across three scoring paths and a token misalignment case.

### Independent options

- C21 (UC-8, D5): If evaluating separate trajectory storage, replay and omit chunks under concurrent submissions. Compare recovery, delivery delays and missing-range detection against co-located storage with identical data → test: missing, comparative placement check preserving ADR-0019 C8.
- C22 (UC-8, D6): If evaluating header support, compare the designated trusted value against actual engine weights. Omit the value and supply unrelated headers. Verify `unknown` without authoritative evidence and no unrelated response headers in stored or exported records → test: missing, allowlisted version extraction and header exclusion.
