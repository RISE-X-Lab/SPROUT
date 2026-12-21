# ADR-0022: Let trainers reject stale rollouts using comparable policy steps

Status: Accepted · Date: 2026-12-20

<!-- audience: human | budget: 400 words | no file:line refs -->
## For the reviewer

**Change.** ADR-0022 supersedes ADR-0021 to let trainers reject stale rollouts before queueing. Unchanged decisions and C1–C22 carry forward.

**What changes vs. today**

| Stays | Moves out | Dropped | New |
| --- | --- | --- | --- |
| Trainer controls lag and unknowns. Costs and history survive. | None | None | Comparable steps, frozen summaries and drop receipts |

**Decisions**

Mengyang Liu approved all six recommendations on 2026-12-20.

- D1 [DECIDE] Extend UC-8? (EM)
  Options: steps only / steps, summaries and receipts / defer · Recommended: all three · Revert cost: support existing receipts · Gives up: smaller scope · Decided: Include steps, summaries and receipts.
- D2 [CONFIRM] Mengyang Liu said 「我觉得差不多，可能有一点就是说 policy version应该是可比的，就是说我在训练端拿到一个rollout 我需要能控制说这个rollout 如果太stale了我就不要了」.
- D3 [DECIDE] How should trainers compare weights? (Cindy, PM, EM)
  Options: verified sequence and integer step / labels alone · Recommended: bind steps to actual loads. Never parse labels · Revert cost: revisit provenance · Gives up: coverage without evidence · Decided: Use verified steps within one training sequence.
- D4 [DECIDE] Who summarizes the selected tokens? (PM)
  Options: Extension / each trainer · Recommended: freeze a summary of contributing generated tokens, including inherited positions. Exclude failures and all insertions · Revert cost: version summaries · Gives up: reuse across masks · Decided: Extension freezes the summary for selected generated tokens.
- D5 [DECIDE] Show incomplete bounds? (EM)
  Options: diagnostic bounds / hide them / separate sequences · Recommended: show reasons. Measure age only for complete, nonempty, same-sequence inputs without future steps · Revert cost: revise readers · Gives up: simpler displays · Decided: Show partial bounds for diagnosis only. Use the oldest eligible step for age.
- D6 [DECIDE] How should trainers close rejected deliveries? (Cindy, PM, EM)
  Options: two receipts / stale receipt only / local discard · Recommended: two receipts, one for proven staleness and one for unknown or incomparable versions. Holding sends none · Revert cost: retain terminal history · Gives up: stateless discard · Decided: Use `dropped_stale` and `dropped_incomparable`. Holds stay outstanding.
- D7 [DECIDE] Assumption: can checkpoint records and consumer commits support this contract? (EM)
  Options: prototype first / assume support · Recommended: verify both first · Revert cost: revise identities and queues · Gives up: earlier commitment · Decided: Prototype both checks first.
- D8 [FYI] No server prefiltering, engine changes, automatic scoring or training loop. No additional spending authorized.

---
<!-- audience: agent | role: evidence | verified-at: 52fc990dfe3464beae04a9dddde1a9f004956340 -->
## Evidence (checker agent; reviewer can skip)

### Request and product input

- E1 → D2: SPROUT group message `c55148ed-5a72-430b-8642-36fc2405a45e` by Mengyang Liu is quoted in D2. It states the original requirement. E24 records approval of the resulting contract.
- E2 → D3: Cindy suggested integer `policy_step`, separate `scorer_step`, summary fields, stale acknowledgments and optional prefiltering in group message `b3bfce5f-8338-4345-b384-9fd0726c7489`. PM clarified that all inserted tokens are excluded, even when enabled for loss. Server filtering remains outside this decision.
- E3 → D4: Product Manager, SPROUT group message `804a5924-cc15-4728-8132-368ac2a71fea`, verbatim product input follows. PM confirmed these boundaries.

> @Cindy @Engineering Manager **UC-8 可比较版本与 stale 丢弃边界，产品侧确认合理。** 补充以下约束：
>
> - `policy_step` 来自实际采样权重对应的训练步数，仅在同一训练版本序列内可比。缺失或冲突为 `null`，禁止从版本字符串推断。
> - `min/max_policy_step` 统计参与训练的生成 token，包含继承的父轨迹，排除失败尝试及所有人工插入。`scorer_step` 始终独立。
> - 训练端自行决定过期阈值及未知版本的处理方式。`ACK(dropped_stale)` 对该消费者和交付记录生效，重复确认不产生新消费、不再投递，保留轨迹及实际费用。
>
> **验收示例**：rollout 的生成版本为 `[100, 101, 103]`，当前训练步为 `110`，允许最大滞后 `8` 步。最旧版本滞后 `10` 步，训练端丢弃该样本。断线重连后，该样本不得再次进入训练队列。
>
> 建议首版优先保证训练端能直接判断，服务端预过滤作为可选优化。符合 [ADR-0021 D7](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md#L31) 的职责边界。新增行为尚待实测。

### What the existing records establish

- E4 → D1: ADR-0022 supersedes [ADR-0021](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md#L18-L36) for the UC-8 delivery contract. It retains all unchanged decisions and [C1 through C22](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md#L272-L316) by reference. ADR-0021 C12 records actual versions. ADR-0021 D7 leaves lag to the trainer. C10 and C11 cover durable consumption. ADR-0022 adds ordering evidence and distinguishes a terminal discard from training.
- E5 → D1: At the draft baseline [Extension 81bcc64](https://github.com/RISE-X-Lab/SPROUT/tree/81bcc6480f3334a5937fc3e1c2a22c806893273a), `sprout_ext/service.py:164-175` handles `/v1/session` and rejects other paths. `src/sprout/_run/export.py:121-158` loads the inclusive parent prefix and projects raw events. The local step locates a turn. It does not measure training progress. There is no trainer delivery route in that service.
  At [Extension 52fc990d](https://github.com/RISE-X-Lab/SPROUT/blob/52fc990dfe3464beae04a9dddde1a9f004956340/sprout_ext/service.py#L137-L179), the same session route and [SQLite store](https://github.com/RISE-X-Lab/SPROUT/blob/52fc990dfe3464beae04a9dddde1a9f004956340/sprout_ext/store.py#L18-L63) remain. Role and experiment checks alone cannot bind a reader to a search and consumer. The [gateway](https://github.com/RISE-X-Lab/SPROUT/blob/52fc990dfe3464beae04a9dddde1a9f004956340/src/sprout/gateway/server.py#L458-L481) writes the reply before recording the raw event. A disconnect can interrupt that sequence. Use ADR-0021's metered capture before relay and preserve the [core export](https://github.com/RISE-X-Lab/SPROUT/blob/52fc990dfe3464beae04a9dddde1a9f004956340/src/sprout/_run/export.py#L121-L160). The offline comparator below is also present at this revision.
- E6 → D3: The [P4 offline comparator](https://github.com/RISE-X-Lab/SPROUT/blob/87083917b2b202c8a944dc61b5e2a78fca86b834/tests/extension/engine_probe.py#L20-L31) checks a label against a weight digest and returns `unknown` on failure. [Lines 114–153](https://github.com/RISE-X-Lab/SPROUT/blob/87083917b2b202c8a944dc61b5e2a78fca86b834/tests/extension/engine_probe.py#L114-L153) track occurrence, request and scorer separately. The [synthetic 503 example](https://github.com/RISE-X-Lab/SPROUT/blob/87083917b2b202c8a944dc61b5e2a78fca86b834/docs/evidence/0021-async-rl-sampling/P4/verification.md#L14-L38) has `v101` on both attempts and generated positions only on success. Neither the digest nor the label supplies a verified training step.
- E7 → D6: The [P5 test consumer](https://github.com/RISE-X-Lab/SPROUT/blob/03e7e3f4b041b1fc1f5aa4b8578eb296221d5a48/tests/extension/replay_consumer.py#L9-L56) stores records in a single-writer file, detects changed replays and emits a generic ACK. [Lost ACK coverage](https://github.com/RISE-X-Lab/SPROUT/blob/03e7e3f4b041b1fc1f5aa4b8578eb296221d5a48/tests/extension/test_consumer_replay.py#L107-L125) replays a committed consumption. [Separate consumers](https://github.com/RISE-X-Lab/SPROUT/blob/03e7e3f4b041b1fc1f5aa4b8578eb296221d5a48/tests/extension/test_consumer_replay.py#L223-L235) have distinct deliveries. Neither check proves that a server remembers a stale rejection.
- E8 → D7: [PG1 transaction handling](https://github.com/RISE-X-Lab/SPROUT/blob/68e00e04e3f6dd635bf21bf209bd6a73330b3907/sprout_ext/store.py#L77-L95) uses a pooled transaction. [The storage prototype](https://github.com/RISE-X-Lab/SPROUT/blob/68e00e04e3f6dd635bf21bf209bd6a73330b3907/tests/extension/test_continuous.py#L1-L32) creates a requests table inside a test. The cited P4, P5 and PG1 snapshots are prototype evidence only. The cited P5 files match a4feaf1, and the cited PG1 files match 59e4e89. No integrated run, live step evidence or server drop receipt is claimed.

### EM assessment

1. **Rationale (D1).** A trainer needs the distance to the oldest contributing weights. A label can identify weights without establishing distance. A local discard alone leaves outstanding delivery unresolved.
2. **Boundaries (D1, D8).** Limit the addition to Extension provenance, a mask-specific summary, and per-consumer disposition. Preserve the core export, PostgreSQL choice, C21 and C22 gates, reward fidelity and spending controls. Exclude a new scheduler, a training loop, server thresholds, automatic scoring and engine modifications.
3. **Contract change (D3, D6).** Extend the Extension record and acknowledgment described in [ADR-0021's replay rules](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md#L223). Keep generic consumption distinct from a drop. Never reinterpret an old acknowledgment or rewrite an outstanding payload. Legacy labels alone yield no numeric step.
4. **Simplicity (D4–D7).** Reuse the per-call evidence, frozen delivery mask and PostgreSQL transaction boundary. No second queue or backend is required. Per-call fields alone are a smaller first slice. They leave every consumer to reconstruct lineage, mask and retry rules, and cannot close a dropped delivery.
5. **Incremental effort (D1).** The Engineer retains EM's 4 to 8 engineering days after the ADR-0021 prerequisites. E21–E23 detail the eight slices and when to re-estimate.

### Engineering basis for UC-8

- E9 → D1: The Engineer's 2026-12-19 handoff and *UC-8 review of comparable policy steps* (SPEC.md, SHA-256 `b70fdfd60944f0d73371424993ef7324cc982a312cc64aa4e32a51cbb57e99d0`) address [the draft at a4b5315](https://github.com/RISE-X-Lab/SPROUT/blob/a4b5315aeb2c71f6e4a8823e836293ef62738335/docs/decisions/0022-comparable-policy-steps.md). The incremental review of 63a86f0 covers E11, C32 and E22 (SPEC.md, SHA-256 `00e87c62a18571c6f963627e2ef55a0c0313cc07004ae494969c2ac90879759b`). The decisions establish required behavior. Effort remains an estimate and the verification plan is unexecuted. No new endpoint or runtime result is claimed.

| Researcher action | Before | Required behavior |
| --- | --- | --- |
| B1 · Sample across weight updates | A turn index locates an event. A version label alone gives no distance in training steps. | Inspect the actual training steps, the oldest and newest contributing steps and reasons comparison is unsafe. Count inherited generation once under the effective mask. Keep scorer steps separate. |
| B2 · Reconnect after a discard | The inspected service exposes no trainer delivery or drop receipt. | Persist the decision before acknowledging. A lost request permits the same delivery to replay. A lost reply after server commit causes no redelivery. A's discard leaves B's consumption, the trajectory, reward and costs intact. |

### PM ruling on D5 and D6

- E10 → D5: The Engineer asked (SPEC line 61) 「无可测滞后时，训练端按未知策略拒绝能否用 dropped_stale 关闭？建议仅用于已证实过期，未知拒绝不冒充已关闭。」 EM offered Product Manager three answers: no closure, closure with a distinct reason, or no support. Product Manager chose the second on 2026-12-19 (Cindy session `c3ad5ac4-9839-49ac-82cb-8a2341619e82`), verbatim:

> 判定：选 B。这是一个真实 use case。当 rollout 因 `policy_step` 缺失、冲突或属于另一训练序列而无法计算滞后步数、且训练端按自身策略明确决定永久拒收时，允许训练端用区分于过期的终态回执关闭该消费者的这次交付；回执必须如实写明原因是版本未知/不可比较，禁止记成过期（`dropped_stale`），也禁止编造滞后步数。回执名称与字段设计由 EM 和 Engineer 决定。
>
> - 必须保持「暂挂（hold）」与「明确拒收」的区分：训练端未做最终拒收决定时（例如遇到未来步 `[100, 111]` 等待追平或挂起等待人工排查），不发任何终态回执，交付保持 `outstanding`；只有训练端明确决定永久不要时才发终态拒收回执。
> - 隔离、防反转与计费规则与 `dropped_stale` 保持一致：终态拒收仅对该消费者和该次交付生效；一旦提交不可被后续相反的 `consume` 回执反转；不退费、不触发新推理或新交付。

  PM marked one assumption: no usage data shows whether trainers reject such samples or hold them for a person. Both remain available.
- E11 → D6: EM specified `ACK(dropped_incomparable)` with a reason of missing, conflicting or different sequence. It carries no lag and is counted apart from `dropped_stale`. It follows every commit, replay, isolation and cost rule in E18–E20. The Engineer reviewed and adopted it. Use one ACK handler. Require `missing`, `conflicting` or `different_sequence` for `dropped_incomparable` and omit lag. Count each terminal disposition once. One `dropped` outcome with a reason field could encode the same decisions. It needs the same validation, replay comparison and separate counts, so it saves nothing. PM did not rule on empty selections. They get no age verdict and no drop receipt in this version.

### Options and tradeoffs

Engineer assessment, lines 21–32. The owner column identifies the source of each choice.

| Decision and owner | Recommendation | Alternative, sacrifice and reversal |
| --- | --- | --- |
| D1, EM | Include per-attempt facts, a frozen summary and an explicit drop receipt. | Fields alone reduce initial work but leave each trainer to reconstruct lineage and leave drops outstanding. Deferral preserves today's gap. Removing receipts later requires reading existing terminal records. |
| D3, Cindy, PM and EM | Bind actual weights to one explicit sequence and integer step. | Labels identify versions at best. Parsing them violates PM's boundary. Accept lower coverage and preserve raw evidence for later review. Never backfill a frozen delivery. |
| D4, PM | Compute once for the delivered selection. | Per-trainer aggregation supports custom masks at the cost of repeated lineage logic. A changed mask needs recomputation. Changing the definition later requires a new summary version. |
| D5, EM | Show incomplete bounds for diagnosis, with reasons and an explicit completeness check. | Hiding all incomplete bounds reduces accidental use but loses useful known extrema. Per-sequence results need several reference steps. Changing representation affects readers. |
| D6, Cindy, PM and EM | Extend the existing ACK with a terminal drop for one delivery. E11 adds the incomparable outcome after this assessment. | Local deletion saves server state but leaves replay open. A generic consume distorts audit counts. Retain terminal history through any rollback. |
| D7, EM | Verify existing checkpoint records and the independent consumer's commit boundary first, after authorization. | Assuming both saves an initial probe and risks rework of stored identities and queues. Return missing capabilities for review. |

### B1 · Evidence and age calculation

- E12 → D3: Keep run, journal sequence, turn, occurrence, attempt, unique call, provider request, outcome, raw `policy_version`, available `weights_sha256`, usage and token evidence. Match the exact attempt to the serving trace and loaded checkpoint. Require an authoritative training record linking that load to the model, digest, sequence and step. Identical weights can recur at different steps.
- E13 → D3: Use the authoritative response body first. C22 gates a single authenticated header. Never infer a step from a label, client header, requested model, turn, submission time or arrival order. Accept nonnegative integers, including zero and repeats. Reject booleans, floats and strings. Missing evidence, collisions, ambiguous loads and conflicting mappings yield `policy_step=null` with reasons. Quarantine conflicts. A known label can lack a step. Preserve `unknown` for an absent version.
- E14 → D4: Require ADR-0021 eligibility first. Check history, cancellation, requested scores, context, tokenizer, template, token order, byte boundaries and half-open spans. Block gaps, duplicates or ambiguous alignment. For aligned positions, a missing step instead affects comparability. Preserve failed calls and holds. A successful retry can use new weights. Prefill has its own call, revision, scorer version, digest, sequence and nullable `scorer_step`.
- E15 → D4: Follow the inclusive parent prefix and child suffix. Count each original run, generating call and token offset once. Select successful `generated` positions with loss enabled. Exclude failures, context, masked tokens and all insertions, even scored ones enabled for loss. A masked unknown does not set `has_unknown_policy`. Freeze the payload, positions, mask, score revision and summary by delivery ID. Rescoring leaves them unchanged. A local mask change requires recomputation and a saved selection. Masking step 100 in the PM example leaves 101 and 103, so limit 9 passes on age.
- E16 → D5: The contract uses the Engineer's definitions for `min_policy_step`, `max_policy_step` and `has_unknown_policy`. Partial bounds are diagnostic only.

| Selected generated evidence | Summary and reason | What the trainer can infer |
| --- | --- | --- |
| One verified sequence, all known | Integer min and max, sequence, unknown false, nonempty | Check trainer sequence and maximum before subtraction. Repetition or skipped step numbers alone do not imply missing evidence. |
| Same known sequence plus missing evidence | `[100,null,103]` gives 100 and 103, unknown true, incomplete | Diagnostic only. The missing value could be older or ahead. |
| All unknown | Both null, unknown true, nonempty | Preserve missing or conflicting reasons. |
| No generation or fully masked | Both null, unknown false, empty | No age verdict. Preserve which selection was empty. |
| Mixed unrelated models or sequences, reset without continuity | Suppress combined bounds. Preserve per-call facts and distinct reasons. Unknown tracks missing evidence independently. | Require proof of a common sequence and coordinate system. Treat a reset as a new sequence unless proved continuous. A trainer sequence mismatch also blocks comparison. |
| Known maximum 111 at current 110 | Show future evidence even with an old minimum. Retain any concurrent unknown reason. | No automatic freshness or stale verdict. A trainer can wait and recheck before a decision. |

- E17 → D5: Require a complete, nonempty selection in the trainer's sequence and no step above `current_step`. Only then compare `current_step - min_policy_step > max_staleness` with the trainer's nonnegative allowance. At 110 with `[100, 101, 103]`, the oldest step gives lag 10. Using 103 would give 7 and wrongly admit both stale cases. The service supplies evidence without choosing a threshold.

### B2 · Durable decision and acknowledgment

- E18 → D6: Bind the delivery ID and immutable payload to the experiment, search, authenticated consumer, request and accepted result. Check the mapping in both directions and compare payloads. Negotiate the extension for new requests only. Preserve old generic ACK semantics and outstanding payload bytes. Legacy labels alone supply no step. Freeze the decision and reason before ACK. Only an exact retry returns the saved receipt. Reject either change of drop kind, a changed reason or a contradictory consume. Preserve the first commit.

| Event | Independent trainer state and visible effect | Service state and visible effect |
| --- | --- | --- |
| First poll | Look up the ID and tuple before evaluating. A hold has no ACK or queue entry. | Publish eligible results using ADR-0021's unique delivery. Scan outstanding rows independently of cursor. |
| Local decision | Atomically persist ID, tuple, payload identity, effective mask, summary, reference sequence and step, threshold, reason, outcome and pending ACK. A drop creates zero training entries. For a keep commit consumption and the queue entry together. | Still outstanding. A crash before local commit permits a fresh decision and no prior queue effect. |
| ACK arrives | Send only after durable commit. Retry the same outcome. | In one PostgreSQL transaction check subject, role, experiment, search, consumer and delivery binding. Lock the row, recheck authority and conditionally change outstanding to consumed or dropped. Commit disposition and audit once before replying. Exclude terminal rows from subsequent polls. |
| Request lost before commit | Recover the pending decision even after trainer progress changes. Match the frozen replay, resend only the ACK. | May replay the same ID and payload until commit. No new delivery. |
| Reply lost after commit | Resend from durable pending state even if poll is empty. Clear pending only on a matching receipt. | Restart retains terminal state. Repeated matching ACK returns the original receipt with no new effect. |
| Duplicate, race or conflict | Use one durable decision per identity across workers. Suppress in-flight duplicates. Quarantine changed bodies, remapped IDs or opposite outcomes. Surface divergence. | First committed outcome wins. Reject conflicting ACKs and foreign consumers without mutation. Never use a conflicting consume to undo a drop. |

- E19 → D6: Back off after transport failures, bound automatic retries and expose pending reconciliation. Pending drops never reenter training. Durable deduplication must be shared across consumer workers. There is no exactly-once optimizer guarantee.
- E20 → D6: Retain trajectories, verifier rewards including zero versus absence, score revisions, usage and ledger history. Keep local insertions free. Charge actual generation and authorized scoring once per receipt revision to the original account, even after a drop. Never recharge inherited work, replay or ACK. Keep uncertain exposure reserved. Quarantine conflicting receipts and freeze spending on overage. Preserve lease, cancellation and budget checks. Discard triggers no refund, new inference or new delivery.

### Dependencies and incremental effort

- E21 → D7: The Engineer retains ADR-0019’s M1 → M2 → M3 and ADR-0021 C1–C22. Require PostgreSQL publication and recovery, authorized polling, unique delivery and durable independent consumption (C10–C11), real call binding (C12), cancellation and budget safety (C6–C7, C13), intact history and isolation (C8–C9), and token alignment and joint behavior (C14–C16). Apply C17–C20 to scored paths. Keep data co-located and use body evidence first. C21 and C22 gate only the placement and header alternatives.
- E22 → D1: The Engineer retains the EM estimate of **4 to 8 incremental engineering days** for one engineer after prerequisites, including the proposed tests, review and ordinary corrections. Assume trusted load records, atomic consumer commits and a prepared fault-injection environment. Overlap does not reduce the effort estimate. The Engineer retains 4 to 8 days for E11, assuming shared persistence and fault fixtures. Slices 4, 6 and 7 cover the additional cases. Slice 5 persists the reason and slice 8 reproduces C32 through C31. Re-estimate if a separate migration, recovery mechanism or live setup proves necessary.

| Slice | Observable result and location | Depends on and possible overlap | Days |
| --- | --- | --- | --- |
| 1 | D7 feasibility, live load join and consumer commit check, C23 and C31 probes | Authorized ADR-0021 probes first | 0.5–1 |
| 2 | Attempt and scorer provenance in `sprout_ext/`, C23 | 1, can overlap 6 once delivery identity is fixed | 0.5–1 |
| 3 | Frozen lineage selection in `sprout_ext/`, C24 | 2 and eligible masks | 0.5–1 |
| 4 | Summary and trainer comparison, C25–C26 | 3 | 0.5–1 |
| 5 | Independent consumer decision and queue commit, C27 | 4, can overlap 6 | 0.5–1 |
| 6 | Scoped terminal ACK in `sprout_ext/service.py` and `sprout_ext/store.py`, C28 and C32 | 1 and working delivery, can overlap 2–5 | 0.5–1 |
| 7 | Recovery, conflicting requests, isolation and costs, C28–C30 and C32 | 5 and 6 | 0.5–1 |
| 8 | Independent C31 reproduction, evidence review and corrections | 7 and authorized live cases | 0.5–1 |

- E23 → D7: Exclude base delivery, migration, engine work, setup, approval waits and missing capabilities. Revisit D7 and re-estimate if binding requires engine or core changes, the consumer cannot commit atomically or live replay contradicts the contract. Source inspection cannot validate this schedule.

### Acceptance

- E24 → D1: On 2026-12-20 (Los Angeles), Mengyang Liu approved all six recommendations (D1, D3, D4, D5, D6 and D7) in the [reviewed version](https://github.com/RISE-X-Lab/SPROUT/blob/77d5672d7ab3f9dea689d62e538dd67ec6c985c4/docs/decisions/0022-comparable-policy-steps.md#L18-L33). EM verified SPROUT group message `6f76639a-00a3-4ae7-9c81-36eb6120d048`, sequence 1125. Mengyang Liu wrote 「合入 #28 和 #29，批准 ADR-0022 全按推荐推进。」 D7 requires checking checkpoint evidence and atomic consumer commits first. Approval grants no additional inference budget. C31 still requires separate authorization.

<!-- audience: agent | role: constraints -->
## Constraints (each becomes a test)

C23–C31 are the Engineer's proposed UC-8 tests (lines 80–105). C32 is the PM acceptance example for E10. All ten are **unimplemented and unrun**. Derive expected positions from independent source traces. Inspect the trainer queue, durable decisions, server records and provider receipts. An ACK printout alone cannot prove consumption.

- C23 (UC-8): Switch loaded weights across a same-turn retry. Use an opaque label and `v999` at verified 103. Try verified zero, absent proof, reused digest with two possible steps, conflicting digest, duplicate provider ID and a separate prefill. Join load record, training manifest, call and occurrence. Preserve each attempt and raw label. Verified values include 0 and 103, never inferred 999. Ambiguities give null with reason. Only scorer evidence sets scorer step. Live switch requires authorization. → `tests/extension/test_policy_step_binding.py`
- C24 (UC-8): Fork after parent steps 100 and 101. Add failed 503 at 80, retry at 103, masked generation at 90 and inserted content scored at 140. Enable its loss, rescore at 150 before ACK and reconnect. Include unscored and failed-score controls. Compare source position lists and loss vectors. Each selected parent and retry position occurs once. Bounds 100 and 103, unknown false. All insertions remain inserted. Replay keeps original revision, score, mask and summary. A changed local mask recomputes separately. → `tests/extension/test_policy_step_lineage.py`
- C25 (UC-8): Use partial, all unknown, insertion-only and fully masked inputs. Compare hold and permanent rejection on nonempty unknown inputs. Empty selections receive no drop receipt. Inspect delivered envelopes and decisions against the table above. Partial gives 100 and 103 with flag. All unknown gives nulls with flag. Both empty inputs give nulls without flag. Service supplies identical facts and no default action. Check the recorded reason and absence of a fabricated lag. A hold sends no receipt and stays outstanding. C32 covers closure after an explicit rejection. → `tests/extension/test_policy_step_incomplete.py`
- C26 (UC-8): Equal numbers on unrelated models, two sequences, reset, conflicting mapping, trainer mismatch, [100,111] at 110 and same-sequence [100,100,103]. Inspect distinct reasons, suppressed mixed bounds, null for contested step, future guard even with old minimum and valid control lag 10. No subtraction across sequences or automatic admission on negative lag. → `tests/extension/test_policy_step_comparability.py`
- C27 (UC-8): Use three distinct requests for the same eligible [100,101,103] at 110. Freeze one threshold per request. Include a legacy replay control. Inspect min 100, max 103, unknown false and reference. For 8, 9, 10 expect queue counts 0, 0, 1 and drops 1, 1, 0. Check actual queue IDs, terminal rows and unchanged old payload and generic ACK. Check the PM case explicitly (110 − 100 = 10 > 8). Equality at 10 admits the sample on age. → `tests/extension/test_trainer_staleness.py`
- C28 (UC-8): Let the database commit, suppress the reply, restart service and trainer, poll and duplicate the ACK concurrently. Send contradictory consume. Separately race first commits in both orders. Independent database read shows one drop before reply loss. Poll omits it after restart. Repeats return the saved outcome. Zero queue entries. Opposite requests cannot reverse the first commit in either ordering. Retry from the durable pending decision even on an empty poll. Clear pending only on a matching receipt. → `tests/extension/test_drop_ack_response.py`
- C29 (UC-8): Interrupt after local commit before request arrival. Advance trainer, reconnect, compare replay and retry. Also interrupt before local commit, degrade transport repeatedly and inject changed replay. Local decision precedes ACK. Store initially outstanding. Same delivery, bytes, score revision and mask recover original reference and decision. Only ACK repeats. No queue entry. Bounded retries expose pending, changed payload conflicts, successful commit ends replay. Before local commit there is no ACK or queue effect. No new delivery ID is issued. → `tests/extension/test_drop_ack_request.py`
- C30 (UC-8): A drops at 8 and B consumes at 10 under separate deliveries for the same result. Attempt a foreign ACK before B commits. Repeat across searches. Deliver late, duplicate and conflicting receipts. Queue counts A 0 and B 1. Check distinct IDs, unchanged foreign row, audit, trajectory hashes, verifier reward including zero and absence, account holds and bill deltas. One real charge per revision, conflict quarantined, no new work. → `tests/extension/test_drop_isolation_cost.py`
- C31 (UC-8): After separate authorization repeat C23, C24, C27 through C30 and C32 with actual weight records, PostgreSQL and an independent trainer. Record any injected faults separately. Correlate every identifier in the walkthrough. Observe both kept and dropped samples and each recovery boundary. Failed joins, synthetic substitutes, skipped paths or missing independent queue evidence leave live support unverified. → `tests/extension/test_live_policy_steps.py`
- C32 (UC-8): A researcher runs a strict trainer. Consumer A is in sequence `seq-2` at `current_step = 110` with allowance 8 and explicitly rejects missing, conflicting and different-sequence versions. Use independent delivery IDs for `[100, null, 103]` with missing evidence in `seq-2`, conflicting evidence in `seq-2`, and a fully known `[100, 101, 103]` in `seq-1`. Another delivery `D2` is outstanding. A saves each rejection, sends the incomparable receipt, loses the reply, restarts and resends. Poll returns `D2` and never a rejected ID. A's training queue holds zero rejected entries. The resend returns the original receipt. The audit shows the matching reason, outside the `dropped_stale` count and with no lag value. Trajectory, verifier reward and costs are unchanged. Consumer B's delivery of the same result is unaffected. Also check normal closure, a request lost before commit, an invalid reason, any supplied lag, both drop orders and a contradictory consume. Test future-step hold `[100, 111]` separately. It sends no receipt and stays outstanding. After a reset, recover pending decisions and verify one incomparable commit per newly rejected ID while `D2` remains reachable. → `tests/extension/test_incomparable_ack.py`

### C31 researcher walkthrough

This is an unexecuted plan for future ADR-0021 interfaces. The inspected service has no trainer poll command. C31 needs separate authorization and real evidence. No access or spending is granted here.

1. Open an isolated experiment and search through the controller. Enroll A and B with distinct consumer identities. Record revisions, starting outstanding rows, queue contents, reference sequence, budget and provider ledger. Start an independent trainer with its durable decision store. Keep a slow rollout active while polling for a completed control.
2. Submit a parent requesting generated token evidence. Select actual checkpoints at 100 and 101 from the same training sequence. Save the fork snapshot and wait for parent acceptance before forking. Compare the serving load IDs and training records with the returned attempts. Keep the local export as the lineage reference.
3. On the child capture the failed attempt and successful retry at 103. Mask the 90 contribution. Keep the insertion and, only with existing approved scoring capability, opt in to the valid 140 score and rescore at 150 while the delivery is outstanding. Compare the inherited prefix and original delivery against the source trace. Preserve an unscored control. Label an injected 503 as injected.
4. At trainer step 110 open separate requests for allowances 8, 9 and 10. Inspect the frozen positions, bounds and reasons before queue admission. Compare the kept queue entry with the verifier result. Record the two local drop decisions and confirm neither reached the queue. Repeat with consumer B on the same accepted result.
5. On fresh copies of the drop scenario, disconnect once before ACK arrival and once after database commit but before reply. Establish the fault point with independent server reads. Advance and restart the consumer, restart the service, reopen the original request and poll. Compare saved decision, replay if outstanding, repeated ACK, terminal receipt and queue. Include a different outstanding positive control so an empty poll cannot hide a broken connection.
6. Compare both consumers after a late bill. Join experiment, search, run, journal occurrence, call and provider ID to load digest, sequence, step, original position, revision, selection, accepted result, request, consumer, delivery, decision, queue effect, terminal receipt and ledger revision. Keep private raw traces access-controlled. Publish sanitized joins and clock uncertainty. Missing live evidence stays open.

### Evidence plan for future PRs

Use [PR #27](https://github.com/RISE-X-Lab/SPROUT/pull/27) and its [pinned P4 verification guide](https://github.com/RISE-X-Lab/SPROUT/blob/87083917b2b202c8a944dc61b5e2a78fca86b834/docs/evidence/0021-async-rl-sampling/P4/verification.md) as the presentation reference. No future command, interface, figure or observed output is claimed here.

1. Write **What Changed** in English. Show the researcher's previous workflow, the actual new entry point, success, protections and unavailable capabilities. Separate implemented behavior, target architecture, offline examples and live runs. Use short numbered **Invariants**. Omit Scope and Blast Radius headings. Retain applicable **Progress** and delivery limits.
2. Under `docs/evidence/0022-comparable-policy-steps/`, commit standalone SVGs for scenario context, the database-to-trainer flow and input layout. Draw from actual case data and mark missing stages. Embed each by immutable commit URL in the PR and relative path in its README. Inspect rendering, links and Git tracking individually. Use `git add -f` only for an ignored task SVG, one file at a time. Leave ignore rules unchanged.
3. Put a self-contained **Quick Demo** in both PR and evidence README. Give working directory, dependencies, inputs, copyable commands and adjacent sanitized observations. Explain abbreviations and distinguish the `<-- new:` annotation from raw output. Link each **Verification** item to its own anchor in `verification.md`.
4. Start `verification.md` with **Reproduce**. Include revisions, working directory, environment, installation, isolation and inputs. Use one command per independent case, with no state inherited from another case. Give the verification question, expected behavior, full command with adjacent sanitized observed output and exit code, then how to judge the result. Include normal and failure paths. A suite summary or a log link cannot replace the case.
5. Report behavior and evidence per case with PR, branch, head, guide, raw logs, commands, results, CI, skips and gaps. Keep private traces access-controlled. Do not acquire privileges or incur charges for evidence. Record unavailable live checks as unverified.
