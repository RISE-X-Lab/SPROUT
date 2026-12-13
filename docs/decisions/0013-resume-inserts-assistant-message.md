# ADR-0013: A resume inserts one assistant message, and the agent runs its tool calls

Status: Proposed · Stage: draft · Date: 2026-12-13

<!-- audience: human | budget: 400 words | no file:line refs -->
## For the reviewer

**Positioning / change (one sentence).** On a resume from step k, the gateway gives your assistant message as the model's reply, so the agent runs its tool calls as step k+1.

**What changes vs. today**
| Stays | Moves out | Dropped | New |
| --- | --- | --- | --- |
| Resume, snapshots, step numbers | Nothing | Inserted user message (D5) | Assistant-message file |

**Decisions**
- D1 [DECIDE] Do this (1.5–2.5 days)? (Source: EM)
  Options: accept / revise / defer · Recommended: accept · Revert cost: low · Gives up: the user message, unless D5 keeps it.
- D2 [CONFIRM] You said: 「现在不太对，这个插入的是assistant message 然后里面如果有tool call我们是要做执行的」. The agent runs each tool call as if the model sent it. Sprout still passes the message unchanged (ADR-0010 D5).
- D3 [DECIDE] File format? (Source: EM)
  Options: one Chat Completions assistant message as JSON, with `content` and `tool_calls` / a full response / plain text · Recommended: the first, shape checked before the start · Revert cost: low · Gives up: other API formats for now.
- D4 [DECIDE] A message without a tool call? (Source: EM)
  Options: a normal reply (OpenHands ends the run, the verifier scores) / refuse it / mark the turn open (OpenHands only, untested) · Recommended: a normal reply · Revert cost: low · Gives up: text-only steering of the model.
- D5 [DECIDE] Keep the user-message insertion too? (Source: EM)
  Options: delete / keep both · Recommended: delete · Revert cost: low (git keeps the code) · Gives up: user-message insertion.
- D6 [DECIDE] PR #5 (not merged) has the user-message version. What now? (Source: EM)
  Options: A: remove it from PR #5 before the merge; this ADR gets a new PR (0.5 day more, tests again) / B: merge as is; a later PR replaces it (no delay; `main` briefly has a wrong option) / C: hold PR #5 and build this in it (2–3 days more, two ADRs in one PR) · Recommended: A · Revert cost: low · Gives up: a merge of PR #5 today.
- D7 [FYI] Out: insertion at the last step (no model request there; Sprout reports an error), other agents, other API formats. (Source: EM)
- D8 [FYI] The inserted step uses no tokens, and is listed like other steps. (Source: EM)
- D9 [FYI] This replaces ADR-0010 D5, D6, C5, C12 and the message trial of C13. The PM has not confirmed the new use case. (Source: EM)

---
<!-- audience: agent | role: evidence | verified-at: 199851eff06f1cdc9ba67332a94054c5a2147e58 -->
## Evidence (checker agent; reviewer can skip)

Paths without a prefix are at the commit above (the head of `feat/0010-harbor-openhands-resume`, PR #5).
`openhands/sdk/` paths are in the published `openhands-sdk==1.68.0` package, the version that the
tests of PR #5 pin. `harbor/` paths are in the published `harbor==0.22.0` package. ADR-0010 lines are
on branch `adr/0010-harbor-openhands-resume`, commit `339783c`.

- E1 → D1: `src/sprout/harbor/openhands.py:126-135` starts a `GatewayServer` in Harbor's process with a `StepCheckpointPolicy`, and points the sandbox's `LLM_BASE_URL` at it. So each model request of OpenHands goes through the gateway, and the gateway can answer one of them. This part does not depend on OpenHands.
- E2 → D1: The gateway cannot answer a request itself today. `src/sprout/worker/gateway/server.py:60-70` lets a `RequestPolicy` return a payload or raise `ValueError`, and `src/sprout/worker/gateway/server.py:186-195` forwards each admitted request. So this ADR adds one hook: a policy can give the reply. ADR-0010 C18 kept `src/sprout/worker/` unchanged only for the PR of ADR-0010. ADR-0011 also changes this file.
- E3 → D1: `src/sprout/harbor/checkpoint.py:3-5` captures step k when request k+1 arrives, because OpenHands sends it only after it ran each tool call of reply k. `src/sprout/harbor/openhands.py:130` starts a resume at step k+1, and `src/sprout/harbor/checkpoint.py:70` captures nothing on the first request. So if the gateway answers request k+1 with the inserted message, request k+2 captures step k+1 with the results of its tool calls. ADR-0010 C10 (line 85) already requires that the first request of a resume equals request k+1 of the source trial.
- E4 → D1: `src/sprout/harbor/checkpoint.py:73` counts each request, and `src/sprout/harbor/checkpoint.py:91-96` subtracts one for each `gateway.request` record. A local answer must also write one such record, or `close` waits for 10 s (`src/sprout/harbor/checkpoint.py:27-29`, `src/sprout/harbor/checkpoint.py:87-89`).
- E5 → D2: OpenHands runs the tool calls of each reply. `openhands/sdk/agent/agent.py:1052-1058` dispatches on the type of the reply, `openhands/sdk/agent/response_dispatch.py:66-67` gives a reply with tool calls the first rank, and `openhands/sdk/agent/response_dispatch.py:175-200` turns each tool call into an action and runs it. `tests/harbor/test_openhands.py:301-305` already drives the real SDK with scripted replies whose `terminal` calls each write a line to a file. To the agent, an answer from the gateway is the same as such a reply. So no separate prototype is necessary.
- E6 → D3: `src/sprout/worker/gateway/server.py:33` and `src/sprout/worker/gateway/server.py:177-179` serve only `/v1/chat/completions`, and `src/sprout/worker/gateway/server.py:207-214` refuses `stream=true`. `openhands/sdk/llm/llm.py:532-533` does not stream by default. So the gateway's answer is one Chat Completions response, and the file's message becomes its `choices[0].message`. Sprout writes only the envelope: `id`, `model`, `finish_reason` and a zero `usage`.
- E7 → D3: `openhands/sdk/llm/message.py:51-66` requires the type `function` and a `function.name`, and keeps the `id` of a tool call as given. An unknown tool name gives an error event, and the run continues (`openhands/sdk/agent/agent.py:1581-1600`). Arguments that do not validate do the same (`openhands/sdk/agent/agent.py:1626-1675`). OpenHands writes the arguments again as JSON (`openhands/sdk/agent/agent.py:1607-1612`), so request k+2 holds a normalized copy of the message, not the bytes of the file.
- E8 → D3: Without an `id`, litellm makes a random one (`litellm/types/utils.py:1462-1465`, read in litellm 1.113.2; `openhands-sdk==1.68.0` requires a litellm below 1.109, which the EM did not read). So the recommended format requires an `id` on each tool call, and Sprout does not write one.
- E9 → D4: `openhands/sdk/agent/response_dispatch.py:69-70` classifies a reply with text and no tool call as content, and `openhands/sdk/agent/response_dispatch.py:281-286` then marks the conversation `FINISHED`, unless the response has `end_turn: false` (`openhands/sdk/llm/llm_response.py:48-51`). An empty reply gets a corrective user message, and the run continues (`openhands/sdk/agent/response_dispatch.py:306-317`). In the EM's run of 2026-12-12 (real SDK 1.68.0, real gateway, fake provider), a text-only second reply ended the run after two requests.
- E10 → D7: `openhands/sdk/conversation/impl/local_conversation.py:1013-1019` starts a run only from `IDLE`, `PAUSED`, `ERROR` or `STUCK`, and `openhands/sdk/conversation/impl/local_conversation.py:2880-2911` leaves the loop at `FINISHED`. Only a user message changes `FINISHED` to `IDLE` (`openhands/sdk/conversation/impl/local_conversation.py:2606-2615`). `tests/harbor/test_openhands.py:437-442` shows that a resume from the final step sends no request. So the gateway has no request to answer. Support for it needs a change of OpenHands' saved state in the runner, which is code for OpenHands only.
- E11 → D5: The user-message insertion of PR #5 is `src/sprout/harbor/openhands.py:44`, `src/sprout/harbor/openhands.py:50-55`, `src/sprout/harbor/openhands.py:94-98`, `src/sprout/harbor/openhands.py:159-160` and `src/sprout/harbor/openhands_runner.py:49-52`. The rest of `resumed` (`src/sprout/harbor/openhands_runner.py:42-55`) stops a second instruction on each resume, and stays. Tests: `tests/harbor/test_openhands.py:252-257`, the `with_message` case of `tests/harbor/test_openhands.py:260-290`, `tests/harbor/test_openhands.py:307-312`, `tests/harbor/test_openhands.py:446-466` and `tests/harbor/test_openhands.py:478-498`. Docs: `docs/HARBOR_PLUGIN.md:106-107`, `docs/HARBOR_PLUGIN.md:112-124` and `docs/HARBOR_PLUGIN.md:286`. With this ADR, the file stays on the host, where the gateway runs. So the upload and the `chmod` of `src/sprout/harbor/openhands.py:94-98` are not necessary.
- E12 → D6: PR #5 is open at `199851e`. ADR-0010 C13 (line 88) includes a resume with a message in the live acceptance of PR #5. ADR-0012 (branch `adr/0012-refactor-minimal-core`, commit `9a3a78d`, Proposed) starts `refactor` from `199851e` in its D8, and has the user-message version as its UC-4 (C10). With A or C, `refactor` starts from a new head of PR #5. With each option, ADR-0012's UC-4 must change.
- E13 → D9: ADR-0010 has D5 at line 23, D6 at line 24, C5 at line 80, C12 at line 87 and C13 at line 88. The other decisions and constraints of ADR-0010 stay. `main` does not have the index row of ADR-0010 yet, so the README of this branch adds it. Branch `adr/0010-harbor-openhands-resume` adds the same row, so a merge of both resolves one line.
- E14 → D8: Harbor's runner makes an agent step of each `ActionEvent` (`harbor/agents/installed/openhands_sdk_runner.py:354-394`), so `trajectory.json` shows the inserted step with its tool calls. Its token counts come from the `usage` of the model's replies (`harbor/agents/installed/openhands_sdk_runner.py:295-302`), and the gateway's answer has zero usage. `ops.report snapshots` lists the `checkpoint.captured` records of E3, so it shows step k+1 like each other step.
- E15 → D1: Two execution requests. (1) The gateway hook, the policy, the agent option, the shape check and the unit tests: 0.75–1.25 days. (2) The tests on the real SDK, the docs, and one live trial with a real model: 0.75–1.25 days. With D6 = A, 0.5 day before them removes the user message from PR #5. The EM read each path above. Not read: litellm below 1.109.

<!-- audience: agent | role: constraints -->
## Constraints (each becomes a test)

UC-3 below replaces UC-3 of ADR-0010. The EM wrote it from the user's words of 2026-12-13 (D2). The
PM has not confirmed it, and the PM sets its final parameters. "Request 1" and "request 2" are the
execution requests of E15. C1 to C10 assume the recommended options of D3, D4 and D5. The reply file
is the agent option that replaces `resume_message_file`. The spec names it.

- C1: On a resume with a reply file, the provider never gets request k+1. The gateway answers it, and forwards request k+2 and each later request without a change → `tests/harbor/test_checkpointing.py` (extended by request 1)
- C2: The answer's `choices[0].message` equals the JSON object of the file, key for key. Sprout adds only `id`, `object`, `created`, `model`, `finish_reason` (`tool_calls` if the message has tool calls, else `stop`) and a zero `usage` → `tests/worker/gateway/test_server.py` (extended by request 1)
- C3: The inserted answer writes one `gateway.request` record with `status` `inserted` and zero usage. After it, the policy has no open request, and `close` returns without the 10 s wait → `tests/harbor/test_checkpointing.py` (extended by request 1)
- C4: Before the installation of OpenHands, Sprout raises `ValueError` for a reply file that is not one JSON object, whose `role` is not `assistant`, or that has a tool call without `id`, without `type` `function` or without `function.name`. It also raises `ValueError` for a reply file without a resume → `tests/harbor/test_openhands.py` (extended by request 1)
- C5: Sprout reads the reply file on the host, and does not copy it into the sandbox → `tests/harbor/test_openhands.py` (extended by request 1)
- C6 (UC-3, revised, not confirmed by the PM): A researcher resumes from step k with an assistant message that has one tool call. Parameters (EM's proposal): the runner on the real SDK with a scripted model, `step_k=2`, the message `{"role": "assistant", "content": "Check the log first.", "tool_calls": [{"id": "call_inserted_1", "type": "function", "function": {"name": "terminal", "arguments": "{\"command\": \"echo inserted >> log.txt\"}"}}]}`. Expected: the tool runs one time, and `log.txt` has `inserted` after the lines of steps 1 and 2. The first request that reaches the model holds the history of step 2, then the inserted message, then its tool result. Steps 1 and 2 do not run again. The journal captures step 3, and its snapshot holds the new line. The source snapshot does not change → `tests/harbor/test_openhands.py` (`slow`, extended by request 2)
- C7 (UC-3, revised, not confirmed by the PM): The same resume with a message that has text and no tool call. Expected (D4): the run ends after step 3 without a model request, `capture_final` captures step 3, and Harbor's verifier runs → `tests/harbor/test_openhands.py` (`slow`, extended by request 2)
- C8 (UC-3, revised, not confirmed by the PM): A resume from the final step of a finished conversation, with a reply file. Expected: the trial fails with an error that says that the message was not inserted. It does not end as a success → `tests/harbor/test_openhands.py` (`slow`, extended by request 2)
- C9 (with D5 = delete): no file outside `docs/decisions/` names the user-message option → `git grep -nE "resume_message_file|SPROUT_RESUME_MESSAGE_FILE|resume_message.txt" -- src tests docs ':!docs/decisions'` prints nothing in the PR of this ADR
- C10 (UC-3, revised, not confirmed by the PM): The full flow with a real model. Parameters: one public Harbor task that needs 3 or more steps, a hosted model through an OpenAI-compatible endpoint (`--model openai/<model>`), the real `GatewayServer`, `openhands-sdk==1.68.0`, `step_k=2`, and an inserted message with one `terminal` call that writes a marker file. Expected: the snapshot of step 3 holds the marker file. Steps 1 and 2 do not run again. The step-2 snapshot stays read-only and can be used again. Harbor's verifier writes a score → "Slow E2E acceptance run" of request 2. No test file exists or is planned. The check is its commands, with their output in the PR of this ADR.
