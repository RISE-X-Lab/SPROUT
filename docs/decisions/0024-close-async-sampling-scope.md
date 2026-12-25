# ADR-0024: Close the asynchronous sampling scope

Status: Proposed · Stage: ready · Date: 2026-12-24

<!-- audience: human | budget: 400 words | no file:line refs -->
## For the reviewer

**Change.** ADR-0024 supersedes ADR-0022 only for three optional checks and for the evidence standard of the end-to-end live check. All other ADR-0021 and ADR-0022 decisions and constraints carry forward. The Extension code stays on its own line.

**What changes vs. today**

| Stays | Moves out | Dropped | New |
| --- | --- | --- | --- |
| All ADR-0021 and ADR-0022 behaviors. PostgreSQL stores chunks with their metadata. Only the response body supplies a version. | None | The chunk layout comparison, the version header comparison and the migration rehearsal under concurrent writes | The end-to-end live check passes on one machine with one set of weights registered as several training steps |

**Decisions**

- D1 [CONFIRM] Mengyang Liu said 「收尾ADR 但是说先不要合并」. This ADR closes the decision record. The Extension line does not merge into the default branch now. That merge is a later decision.
- D2 [DECIDE] Drop the two comparisons of optional designs? (EM)
  Options: drop both and keep the current design / run both before closing · Recommended: drop both · Revert cost: run the comparison before any switch to separate chunk storage or to a version header · Gives up: evidence that separate chunk storage would cut delay, or that a header would identify more versions.
- D3 [DECIDE] Drop the migration rehearsal under concurrent writes? (EM)
  Options: start the Extension only on an empty PostgreSQL store / rehearse transfer and rollback with outstanding work, holds and receipts · Recommended: empty store only · Revert cost: rehearse before the first transfer of existing runs · Gives up: a tested path to move existing SQLite runs. The offline copy-and-rollback check stays.
- D4 [DECIDE] Accept the one-machine live run as the end-to-end evidence? (EM)
  Options: accept with its limits / require distinct trained checkpoints and real process crashes · Recommended: accept · Revert cost: one rerun when real checkpoints exist · Gives up: proof with different weights, a container snapshot restore and a database process crash. The run injected its failures, disconnects and missing step records.
- D5 [FYI] No acceptance criterion covers parallel inference throughput. This ADR adds none. Training stays out of scope. No spending.

---
<!-- audience: agent | role: evidence | verified-at: 68ef01b13307ff04b103770c3754dbd3ff057ed1 -->
## Evidence (checker agent; reviewer can skip)

- E1 → D1: Mengyang Liu wrote the quoted sentence in the EM private chat on 2026-12-24. It answered the EM question whether to close the ADRs and prepare a merge into the default branch.
- E2 → D2: [ADR-0021 D5 and D6](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md#L27-L30) decide co-located chunks and the response body. They make C21 and C22 conditions for a later switch. [Line 142](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md#L142) states that neither check authorizes a change.
- E3 → D2: `sprout_ext/history.py:103-109` stores chunk bodies as `BYTEA` rows in PostgreSQL. `sprout_ext/policy.py:158-160` reads `weight_version` and `weight_versions` from the response metadata only.
- E4 → D3: [ADR-0021 line 219](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md#L219) initializes an empty PostgreSQL store directly. Its transfer steps apply only to existing state. `tests/extension/test_pg1_migration.py:14` copies a frozen session file and rolls back before writes.
- E5 → D4: [ADR-0022 C31](https://github.com/RISE-X-Lab/SPROUT/blob/fc418124b0aadd1470346dbed2ed9e751f637231/docs/decisions/0022-comparable-policy-steps.md#L176) requires actual weight records and an independent trainer. [PR #46](https://github.com/RISE-X-Lab/SPROUT/pull/46) runs the walkthrough with an independent HTTPS consumer and private PostgreSQL. It registers one weight file as steps of one training sequence. Its body lists the limits.
- E6 → D5: [ADR-0021 D7](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md#L31) excludes training loops. No constraint in ADR-0021 or ADR-0022 names throughput.

<!-- audience: agent | role: constraints -->
## Constraints (each becomes a test)

- C1 (D2): ADR-0021 C21 and C22 do not run. Chunks stay in PostgreSQL rows with their metadata. Only the response body sets a version → `tests/extension/test_history.py`, `tests/extension/test_policy_step_binding.py`.
- C2 (D3): The Extension starts on an empty PostgreSQL store. The offline copy and rollback of a frozen session file stays covered → `tests/extension/test_pg1_migration.py`. A transfer of existing runs needs a new decision → test: missing, a future migration requirement.
- C3 (D4, UC-8): The opt-in live walkthrough passes on one machine and states its limits. CI skips it by default → `tests/extension/test_live_policy_steps.py`.
- C4: Pull request bodies and evidence name no machine → ADR-0023 C3.
