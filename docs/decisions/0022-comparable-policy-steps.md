# ADR-0022: Let trainers reject stale rollouts using comparable policy steps

Status: Proposed · Stage: draft · Date: 2026-12-19

<!-- audience: human | budget: 400 words | no file:line refs -->
## For the reviewer

**Change.** A trainer could compare the oldest contributing policy with its current step before training. Approval would supersede ADR-0021 to extend its UC-8 delivery contract.

**What changes vs. today**

| Stays | Moves out | Dropped | New |
| --- | --- | --- | --- |
| Trainer owns lag policy. Extension preserves labels, digests, history and costs. | None | None | Comparable steps, rollout summary and an acknowledgment for discarded rollouts |

**Decisions**

- D1 [DECIDE] Extend UC-8? (EM)
  Options: steps only / include summaries and drop receipts / defer · Recommended: include steps, summaries and drop receipts · Revert cost: maintain replay compatibility · Gives up: a smaller change.
- D2 [CONFIRM] Mengyang Liu said 「我觉得差不多，可能有一点就是说 policy version应该是可比的，就是说我在训练端拿到一个rollout 我需要能控制说这个rollout 如果太stale了我就不要了」. The request concerns trainer control. The details below remain proposals.
- D3 [DECIDE] How should trainers compare weights? (Cindy, PM, EM)
  Options: explicit training sequence and integer step / labels alone · Recommended: require trusted sampling evidence, keep missing or conflicting steps null and never parse labels · Revert cost: revisit stored provenance · Gives up: coverage for labels without evidence.
- D4 [DECIDE] Which tokens count? (PM)
  Options: summarize contributing generated tokens / let each trainer aggregate · Recommended: summarize contributing generation including inherited tokens. Exclude failures and every insertion, even scored ones · Revert cost: version summaries · Gives up: reusing one summary across masks.
- D5 [DECIDE] How should trainers handle incomparable data? (EM)
  Options: expose reasons / reject centrally · Recommended: flag mixed sequences, resets, gaps and empty inputs. Let trainers handle unknowns and future steps · Revert cost: revise readers · Gives up: uniform filtering.
- D6 [DECIDE] How should a trainer finish a stale delivery? (Cindy, PM)
  Options: explicit drop acknowledgment / local discard only · Recommended: record `ACK(dropped_stale)` per consumer and delivery · Revert cost: retain terminal records · Gives up: stateless discard.
- D7 [DECIDE] Assumption: can real weight records and consumer commits support this contract? (EM)
  Options: prototype first / assume support · Recommended: prototype first · Revert cost: revise unsupported fields · Gives up: earlier commitment.
- D8 [FYI] Server prefiltering, engine changes and training loops stay outside this draft. No execution or spending is authorized.

---
<!-- audience: agent | role: evidence | verified-at: 81bcc6480f3334a5937fc3e1c2a22c806893273a -->
## Evidence (checker agent; reviewer can skip)

### Request and product input

- E1 → D2: SPROUT group message `c55148ed-5a72-430b-8642-36fc2405a45e` by Mengyang Liu is quoted in D2. It is the only user requirement. The user has not approved the proposed contract.
- E2 → D3: Cindy suggested integer `policy_step`, separate `scorer_step`, summary fields, stale acknowledgments and optional prefiltering in group message `b3bfce5f-8338-4345-b384-9fd0726c7489`. PM clarified that all inserted tokens are excluded, even when enabled for loss. EM proposes leaving server filtering for a separate decision.
- E3 → D4: Product Manager, SPROUT group message `804a5924-cc15-4728-8132-368ac2a71fea`, verbatim product input follows. PM confirmed these boundaries. The implementation and remaining choices are open.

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

- E4 → D1: [Accepted ADR-0021](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md#L18-L36) governs until superseded. Retain all unchanged decisions and [C1 through C22](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md#L272-L316) by reference. C12 records actual versions. D7 leaves lag to the trainer. C10 and C11 cover durable consumption. This draft adds ordering evidence and distinguishes a terminal discard from training.
- E5 → D1: At [Extension 81bcc64](https://github.com/RISE-X-Lab/SPROUT/tree/81bcc6480f3334a5937fc3e1c2a22c806893273a), `sprout_ext/service.py:164-175` handles `/v1/session` and rejects other paths. `src/sprout/_run/export.py:121-158` loads the inclusive parent prefix and projects raw events. The local step locates a turn. It does not measure training progress. There is no trainer delivery route in that service.
- E6 → D3: The [P4 offline comparator](https://github.com/RISE-X-Lab/SPROUT/blob/87083917b2b202c8a944dc61b5e2a78fca86b834/tests/extension/engine_probe.py#L20-L31) checks a label against a weight digest and returns `unknown` on failure. [Lines 114–153](https://github.com/RISE-X-Lab/SPROUT/blob/87083917b2b202c8a944dc61b5e2a78fca86b834/tests/extension/engine_probe.py#L114-L153) track occurrence, request and scorer separately. The [synthetic 503 example](https://github.com/RISE-X-Lab/SPROUT/blob/87083917b2b202c8a944dc61b5e2a78fca86b834/docs/evidence/0021-async-rl-sampling/P4/verification.md#L14-L38) has `v101` on both attempts and generated positions only on success. Neither the digest nor the label supplies a verified training step.
- E7 → D6: The [P5 test consumer](https://github.com/RISE-X-Lab/SPROUT/blob/03e7e3f4b041b1fc1f5aa4b8578eb296221d5a48/tests/extension/replay_consumer.py#L9-L56) stores records in a single-writer file, detects changed replays and emits a generic ACK. [Lost ACK coverage](https://github.com/RISE-X-Lab/SPROUT/blob/03e7e3f4b041b1fc1f5aa4b8578eb296221d5a48/tests/extension/test_consumer_replay.py#L107-L125) replays a committed consumption. [Separate consumers](https://github.com/RISE-X-Lab/SPROUT/blob/03e7e3f4b041b1fc1f5aa4b8578eb296221d5a48/tests/extension/test_consumer_replay.py#L223-L235) have distinct deliveries. Neither check proves that a server remembers a stale rejection.
- E8 → D7: [PG1 transaction handling](https://github.com/RISE-X-Lab/SPROUT/blob/68e00e04e3f6dd635bf21bf209bd6a73330b3907/sprout_ext/store.py#L77-L95) uses a pooled transaction. [The storage prototype](https://github.com/RISE-X-Lab/SPROUT/blob/68e00e04e3f6dd635bf21bf209bd6a73330b3907/tests/extension/test_continuous.py#L1-L32) creates a requests table inside a test. P4, P5 and PG1 are separate source snapshots. No integrated run, live step evidence or drop receipt is claimed here.

### EM assessment

1. **Include for review (D1).** A trainer needs the distance to the oldest contributing weights. A label can identify weights without establishing distance. A local discard alone leaves outstanding delivery unresolved.
2. **Boundaries (D1, D8).** Limit the addition to Extension provenance, a mask-specific summary, and per-consumer disposition. Preserve the core export, PostgreSQL choice, C21 and C22 gates, reward fidelity and spending controls. Exclude a new scheduler, a training loop, server thresholds, automatic scoring and engine modifications.
3. **Contract change (D3, D6).** Extend the Extension record and acknowledgment described in [ADR-0021's replay rules](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md#L223). Keep generic consumption distinct from a drop. Never reinterpret an old acknowledgment or rewrite an outstanding payload. Legacy labels alone yield no numeric step.
4. **Simplicity (D4–D7).** Reuse the per-call evidence, frozen delivery mask and PostgreSQL transaction boundary. No second queue or backend is proposed. Per-call fields alone are a smaller first slice. They leave every consumer to reconstruct lineage, mask and retry rules, and cannot close a dropped delivery.
5. **Incremental estimate (EM, D1).** Allow 4 to 8 engineering days including review and ordinary corrections. This assumes eight slices of 0.5 to 1 day each, on top of working ADR-0021 delivery and with access to existing weight records and one durable consumer. The baseline lacks the delivery route (E5). This estimate excludes building that route, new engine capabilities, environment setup and approval waits. Revisit it if the evidence binding or consumer contract fails.

| Slice | Proposed observable result | Basis |
| --- | --- | --- |
| 1 | Correlate a real weight switch with sequence and step or document the missing source. | E6, C23 |
| 2 | Distinguish verified generation, unknown evidence and scorer steps across retries. | E6, C23 |
| 3 | Reconstruct the generated token set across a fork, masking and rescoring. | E5, C24 |
| 4 | Check summary bounds, gaps and incompatible sequences at the trainer. | C25, C26 |
| 5 | Demonstrate threshold decisions and durable local discard before ACK. | E7, C27 |
| 6 | Verify the server's terminal record and duplicate or conflicting requests. | E8, C28 |
| 7 | Interrupt both sides of the ACK boundary and compare independent consumers and ledger entries. | E7, C29, C30 |
| 8 | Reproduce the integrated cases independently and review researcher evidence. | C31 |

### Proposed delivery behavior

- E9 → D3: For each generated turn, bind the actual inference to a trusted training sequence, training step and weight digest. Carry `policy_step: int | null` per attempt. A verified zero remains zero. Preserve the original `policy_version` and available `weights_sha256`. A step may repeat across calls. Arrival order, turn number, requested label and digits in a name are never evidence. Keep a reason for missing or conflicting data. A separate prefill operation has only its own `scorer_step: int | null`. Never copy it into `policy_step`.
- E10 → D4: Freeze the token selection with the delivery. Include each successful generated position selected for training once, including the inherited prefix through the fork. Use the steps of the calls that produced those positions. Compute `min_policy_step` and `max_policy_step` over known comparable values. Set `has_unknown_policy` when any selected generated position lacks reliable evidence. Treat partial bounds as incomplete. If a trainer changes its mask locally, it must recompute from the selected positions before using the summary.
- E11 → D5: The cases below are EM recommendations for review. The trainer supplies its current step and sequence. Subtract steps only within a shared training sequence. No universal threshold or unknown-data action is implied.

| Open case | Proposed treatment | Alternative and cost |
| --- | --- | --- |
| Different models or training sequences | Require explicit proof of a shared sequence. Otherwise report incomparable and suppress combined bounds. | Per-sequence summaries require multiple trainer reference points. |
| Counter reset | Start a distinct sequence unless continuity is proven. | An explicit mapping needs evidence across the reset. |
| Missing or conflicting provenance | Use `null` for the affected step and surface the reason. Let the trainer choose whether to hold or reject. | Suppress even partial bounds to prevent misuse, losing diagnostics. |
| Any step ahead of the trainer | Compare the maximum to the current step first. Report a future step and let the trainer decide. | Wait for the trainer to catch up, adding delay. |
| No contributing generation | Propose null bounds, `has_unknown_policy=false` and an explicit empty indication. Do not classify as fresh. | Reject the request, losing access to context-only samples. |

- E12 → D6: Keep the experiment, search, consumer, request, accepted result and delivery ID from ADR-0021. The trainer would durably store its decision and delivery ID before sending the ACK. Record the summary, reference step, threshold and reason for audit. The service would commit one terminal disposition for that consumer and delivery. A drop closes delivery without counting a training consumption. Repeating the same ACK returns the recorded disposition. A conflicting disposition must not reverse it. If transport keeps failing, surface the pending decision instead of requeuing it for training or retrying in a tight loop. Preserve the original payload, mask, score revision, reward, audit trail and costs. No exactly-once optimizer guarantee follows.

<!-- audience: agent | role: constraints -->
## Constraints (each becomes a test)

The following UC-8 checks are planned only. Test paths are unassigned. C23 through C31 extend ADR-0021 without renumbering its checks. Keep the input and expected result independent of the implementation.

- C23 (UC-8): Bind steps to actual loaded weights across a switch and a same-turn retry. Use an opaque label, a misleading `v999`, missing evidence and a digest conflict. Retain attempts and raw labels. Require the verified integer or `null` with a reason. Never infer 999. Check a separate prefill scorer → test: missing, live provenance and negative fixtures.
- C24 (UC-8): Fork after parent turns sampled at policy steps 100 and 101. Add a failed 503 attempt at 80, a successful retry at 103, a masked generation at 90 and an insertion scored at 140. Enable the valid insertion for loss and rescore it at 150. Only generated tokens selected for training count. Expect bounds 100 and 103 and no unknowns. Check each included position once. Keep `inserted` and the original delivery stable through replay → test: missing, lineage, token selection and scorer isolation.
- C25 (UC-8): Compare mixed known and unknown generation, all unknown, no generation and a fully masked generation. Under E10 and E11, `[100, null, 103]` has partial bounds 100 and 103 with the flag set. All unknown gives null bounds with the flag set. An empty selection differs from both. Exercise two trainer choices without a service default → test: missing, incomplete and empty summaries.
- C26 (UC-8): Try the same number in unrelated models, a reset, conflicting mappings and a maximum of 111 at current step 110. Report the distinct reasons in E11. Never turn a negative lag into a fresh result. Include a verified same-sequence control → test: missing, comparability and future-step checks.
- C27 (UC-8): For `[100, 101, 103]` and current step 110, expect minimum 100, maximum 103 and `has_unknown_policy=false`. For a complete, comparable summary with no future step, the trainer uses `current_step - min_policy_step > max_staleness`. PM's case gives `110 - 100 = 10 > 8` and drops the rollout. Limit 9 also drops it. Limit 10 keeps it on age alone. Use separate requests and compare actual training queue entries → test: missing, strict threshold boundary and trainer control.
- C28 (UC-8): Commit `ACK(dropped_stale)` in the store, lose the reply and restart. Poll again and repeat the ACK. Expect no redelivery, no training queue entry and one durable discard. Race duplicate ACKs and attempt a contradictory consume. Preserve the first terminal outcome → test: missing, committed ACK with lost response.
- C29 (UC-8): Persist the trainer's discard but prevent the ACK from reaching the store. Reconnect after the trainer advances. Allow replay of the same delivery ID and frozen payload. Recover the prior local decision, resend the same ACK without training, and verify polling stops returning it after commit → test: missing, lost request and bounded replay after recovery.
- C30 (UC-8): Let A drop and B consume the same accepted result under distinct deliveries. Reject cross-consumer acknowledgment. Compare each queue and audit log, original trajectory, reward and ledger. Reconcile late and duplicate charge receipts once with no extra delivery → test: missing, consumer isolation and cost retention.
- C31 (UC-8): After separate authorization, repeat the weight switch, fork, threshold and disconnect cases with actual engine records, PostgreSQL and an independent trainer consumer. Join call, weight, sequence, position, delivery, disposition and receipt evidence. Show both a kept and a discarded sample. A skipped case or synthetic input cannot establish live support → test: missing, integrated researcher validation.

### Evidence plan for future PRs

Use [PR #27](https://github.com/RISE-X-Lab/SPROUT/pull/27) and its [pinned P4 verification guide](https://github.com/RISE-X-Lab/SPROUT/blob/87083917b2b202c8a944dc61b5e2a78fca86b834/docs/evidence/0021-async-rl-sampling/P4/verification.md) as the presentation reference. No future command, interface, figure or observed output is claimed here.

1. Write **What Changed** in English. Show the researcher's previous workflow, the actual new entry point, success, protections and unavailable capabilities. Separate implemented behavior, target architecture, offline examples and live runs. Use short numbered **Invariants**. Omit Scope and Blast Radius headings. Retain applicable **Progress** and delivery limits.
2. Under `docs/evidence/0022-comparable-policy-steps/`, commit standalone SVGs for scenario context, the database-to-trainer flow and input layout. Draw from actual case data and mark missing stages. Embed each by immutable commit URL in the PR and relative path in its README. Inspect rendering, links and Git tracking individually. Use `git add -f` only for an ignored task SVG, one file at a time. Leave ignore rules unchanged.
3. Put a self-contained **Quick Demo** in both PR and evidence README. Give working directory, dependencies, inputs, copyable commands and adjacent sanitized observations. Explain abbreviations and distinguish the `<-- new:` annotation from raw output. Link each **Verification** item to its own anchor in `verification.md`.
4. Start `verification.md` with **Reproduce**. Include revisions, working directory, environment, installation, isolation and inputs. Use one command per independent case, with no state inherited from another case. Give the verification question, expected behavior, full command with adjacent sanitized observed output and exit code, then how to judge the result. Include normal and failure paths. A suite summary or a log link cannot replace the case.
5. Report behavior and evidence per case with PR, branch, head, guide, raw logs, commands, results, CI, skips and gaps. Keep private traces access-controlled. Do not acquire privileges or incur charges for evidence. Record unavailable live checks as unverified.
