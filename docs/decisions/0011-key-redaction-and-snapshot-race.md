# ADR-0011: Hide the provider's key in relayed errors, and take snapshots while files disappear

Status: Proposed · Stage: ready · Date: 2026-12-12

<!-- audience: human | budget: 400 words | no file:line refs -->
## For the reviewer

**Positioning / change (one sentence).** Two core repairs: the sandbox and the journal no longer receive the provider's key from an error, and a step no longer loses its snapshot because a background process deletes files.

**What changes vs. today**
| Stays | Moves out | Dropped | New |
| --- | --- | --- | --- |
| The journal hides a key that a provider repeats. Sprout refuses a snapshot that would miss files. | Nothing | The exception about the key in the Harbor guide | No error shows the key, from a provider or from Sprout. Sprout takes the snapshot first, then checks that copy. |

**Decisions**
- D1 [DECIDE] Do we make both repairs now, in one pull request (0.5–1 day)? (Source: EM)
  Options: both / only the key / defer · Recommended: both · Revert cost: low (code rollback) · Gives up: some speed. The Engineer measured 0.05–0.11 seconds more for each step, because the check reads a new copy.
- D2 [CONFIRM] You said: 「worker 心跳超时应该是extension 应该干的」. This ADR does not change the worker heartbeat. That repair belongs to an extension.
- D3 [FYI] The null-character repair is not in this ADR either. It changes the same task-queue module, and a single direct run does not use that module. (Source: EM)
- D4 [FYI] The key repair helps a person who debugs or shares a trial directory after a provider error. A fake provider showed the leak. Nobody tested a real provider. (Source: PM, Repro Reviewer)
- D5 [FYI] The snapshot repair helps a person who resumes from a step while a build, an install or a service runs in the background. In one test, 2 of 123 steps had no snapshot. (Source: Repro Reviewer)
- D6 [FYI] The work starts after PR #5 merges, because it deletes a paragraph that PR #5 adds. (Source: EM)
- D7 [FYI] Sprout changes only errors. A normal reply passes unchanged, also if it contains the text of a placeholder key such as `EMPTY`. Sprout hides only the complete key, not a masked one. Existing trial files do not change. (Source: PM, EM)
- D8 [FYI] The key repair covers two cases. The provider repeats the key in its error. Or the key contains a line break, for example from a secret file, and Sprout's own error shows it. In the second case the request still fails, with a readable reason. (Source: PM)

---
<!-- audience: agent | role: evidence | verified-at: 6b73b753d27d1829630f0f840e11d749f4f49dac -->
## Evidence (checker agent; reviewer can skip)

Paths are in this repository at the commit above, unless the line names another commit. "The review" is
https://github.com/RISE-X-Lab/SPROUT/pull/5#issuecomment-7663208872.

- E1 → D1: `src/sprout/worker/gateway/server.py:297-305` sends the provider's body to the agent unchanged. Only the journal record gets the redacted text (`src/sprout/worker/gateway/server.py:314`).
- E2 → D1: `src/sprout/worker/gateway/server.py:368-380` already finds the two secrets (the `Authorization` header and the key in it) and replaces each one with `[redacted]`. The repair can use the same secrets and the same replacement on the body, before the gateway computes `Content-Length`. It needs no new module, dependency or option.
- E3 → D1: `src/sprout/worker/gateway/completions.py:1-7` says that OpenRouter can report a provider's failure in a body with status 200. So the status alone does not identify an error. The replacement applies to a body with a status of 400 or more, and to a JSON body with an `error` field. It does not apply to a normal reply: local servers such as vLLM and SGLang are often used with a placeholder key like `EMPTY`, and a replacement in each body would change replies that contain this word (UC-14). This replaces the rule in the Engineer's spec, which changed each body.
- E4 → D1: `src/sprout_sandbox/podman_pool.py:310` searches the running rootfs for nested subvolumes, and `src/sprout_sandbox/podman_pool.py:321` takes the snapshot after that. `src/sprout_sandbox/btrfs_store.py:89-92` runs the search with `find`. `src/sprout_sandbox/podman_cli.py:65-69` raises for each exit code other than 0, and `find` exits 1 when a directory disappears during its walk.
- E5 → D1: A read-only snapshot does not change, so a search in it has no such race. This order also closes a second gap: today, a subvolume that a process makes between the search and the snapshot stays unnoticed.
- E6 → D1: The search cannot move without a change. `src/sprout_sandbox/btrfs_store.py:88-90` looks for inode 256. The manual `btrfs-subvolume(8)`, section "INODE NUMBERS", says that a nested subvolume is an empty directory with inode number 2 in a snapshot. A search for inode 256 in the snapshot finds nothing, and then accepts a snapshot that misses files. The Engineer confirmed this on real btrfs (kernel 7.0.0-44, btrfs-progs 6.6.3): in a read-only snapshot, the search for inode 256 printed nothing, and the search for inode 2 found the nested subvolume, also inside a directory with mode 0700 of another user.
- E7 → D1: `src/sprout_sandbox/btrfs_store.py:103` uses the same search to delete a rootfs. It needs inode 256, and it has no race, because `src/sprout_sandbox/podman_containers.py:265-273` removes the container first. So this search stays.
- E8 → D1: A snapshot shows only the outermost nested subvolume, because that directory is empty in it. So the refusal names `/adv`, and no longer `/adv/deeper` too (`tests/sprout_sandbox/test_podman_pool.py:402-416`).
- E9 → D1: Rejected alternatives for the snapshot: a retry hides the race and can fail again. `find -ignore_readdir_race` failed in 7 of 150 walks, and plain `find` in 5 of 150 (the review, finding 2). To accept exit code 1 would also hide a directory that `find` cannot read.
- E10 → D1: `src/sprout_sandbox/btrfs_store.py:86` gives a tenth of a second for a search in a running rootfs of 100k inodes. The Engineer measured the search plus the snapshot, as the median of 12 runs: 216 ms before and 268 ms after with 131,682 inodes, and 370 ms and 477 ms with 274,324 inodes. The data was a copy of host directories, and the disk cache was warm. With a process that deleted files all the time, the old search failed in 12 of 150 runs, and the new order in 0 of 150. `ops/bench_snapshots.py` times the full snapshot call.
- E11 → D2: The heartbeat is in the queue worker (`src/sprout/worker/manager.py:49-108`) and in the Run Store (`src/sprout/runstore/store.py:312-327`). C10 keeps both out of this change.
- E12 → D3: `src/sprout/worker/cli.py:262-273` opens the Run Store only for `python -m sprout.worker start`. `python -m sprout.worker run` (`src/sprout/worker/cli.py:64-111`) imports no Run Store module.
- E13 → D4: A run of the gateway at this commit, with a fake provider that answers 401 and repeats the key: the agent's body had the full key, and the journal had `[redacted]`. The review, finding 7, found the key in `result.json`, `exception.txt` and `agent/openhands_sdk.txt` of the trial.
- E14 → D5: The review, finding 2: 121 of 123 steps had a snapshot while a background process copied and deleted a directory. An earlier run lost 1 of 83 snapshots, and 1 of 40 during `pip install --force-reinstall`. The failed steps correctly had an empty snapshot ID.
- E15 → D6: `docs/HARBOR_PLUGIN.md:142-145` at commit `8af8dd3` (PR #5) has the paragraph that starts with "There is one exception". ADR-0010 C18 does not let PR #5 change `src/sprout_sandbox/` or the gateway. PR #5 also changes `tests/sprout_sandbox/test_podman_live.py`, which C5 extends.
- E16 → D8: A run of the gateway at this commit with a key that ends in a line break: `httpx` refused the header before it sent a request. `src/sprout/worker/gateway/server.py:261-269` put the text of that exception, with the full key, into the journal and into the 502 body for the agent. The text shows the line break as an escape, so a replacement of the exact key value does not match. The repair must also match the key without the line break.

<!-- audience: agent | role: constraints -->
## Constraints (each becomes a test)

UC-1 is the use case of ADR-0010. The PM gave UC-11 to another case in the review of PR #5. UC-12,
UC-13 and UC-14 are new. The PM confirmed UC-1, UC-12, UC-13 and UC-14 for this ADR, with their parameters.
The PM judged a key in a provider's response header not legitimate, because no real provider does this. So
the response headers do not change. "Added" and "extended" name the work of the ADR-0011 pull request.

- C1 (UC-12, confirmed by the PM): An AI researcher or evaluation engineer who uses Harbor and SPROUT to connect to an OpenAI-compatible model endpoint, and who debugs or shares the trial directory after a failure, when the upstream provider repeats the full API key in its error response. Parameters: `api_key: "sk-FAKE-provider-key-0123456789"`, `upstream_status: [401, 200]`, `upstream_body: {"error": {"message": "Incorrect API key provided: sk-FAKE-provider-key-0123456789"}}`. Expected: the agent gets the same status and body, with `[redacted]` in place of the key → `tests/worker/gateway/test_server.py` (test: missing, added by the ADR-0011 pull request)
- C2 (UC-12, confirmed by the PM): The trial directory of such a failure does not contain the key. Parameters: the commands of finding 7 in the review, with its fake model in the scenario `echo-key` → the commands and their output in the ADR-0011 pull request. `grep -rlF "$LLM_API_KEY" out/key` prints nothing
- C3: A provider's body without the key reaches the agent byte for byte, with its status and its headers → `tests/worker/gateway/test_server.py::test_the_providers_status_body_and_headers_come_back_to_the_agent`
- C4: The journal record of a provider's error keeps its detail and does not contain the key → `tests/worker/gateway/test_server.py::test_a_provider_error_is_journaled_with_its_detail_and_without_the_route_key`
- C5 (UC-1, the PM judged this case legitimate): A Harbor user runs a task whose agent leaves a build, an install or a service in the background, and then resumes from a step. Parameters: `mode=live`, `backend=podman`, 150 snapshots while a background process copies and deletes a directory tree without a pause (in the review, 5 of 150 walks failed). Expected: each snapshot succeeds → `tests/sprout_sandbox/test_podman_live.py` (`slow`; test: missing, added by the ADR-0011 pull request). The test must fail on the commit above
- C6: The pool takes the snapshot first, and searches only that snapshot. It does not search the running rootfs → `tests/sprout_sandbox/test_podman_pool.py` (test: missing, added by the ADR-0011 pull request, from the calls that the fake tools record)
- C7: The pool still refuses a rootfs with a nested subvolume, also inside a directory with mode 0700 of another user. It names the outermost subvolumes, and the refused snapshot does not stay in the store → `tests/sprout_sandbox/test_podman_pool.py::test_a_rootfs_that_holds_subvolumes_is_not_snapshotted` (message updated by the ADR-0011 pull request) and `tests/sprout_sandbox/test_podman_live.py::test_a_subvolume_made_inside_a_sandbox_refuses_its_snapshot` (`slow`)
- C8: The removal of a sandbox still deletes the subvolumes inside it → `tests/support/test_fakes.py::test_discarding_a_rootfs_deletes_the_subvolumes_inside_it` and `tests/sprout_sandbox/test_podman_live.py::test_a_destroy_deletes_a_subvolume_made_inside_the_sandbox` (`slow`)
- C9: The Harbor guide no longer has the exception about the key → `git grep -n "There is one exception" docs/HARBOR_PLUGIN.md` in the ADR-0011 pull request prints nothing
- C10: The task queue does not change → `git diff --stat origin/main...HEAD -- src/sprout/runstore src/sprout/worker/manager.py src/sprout/worker/attempts.py` in the ADR-0011 pull request prints nothing
- C11: The time of a snapshot is known before the merge. Parameters: `ops/bench_snapshots.py --backend podman`, one image with at least 100k inodes, before and after the change → both outputs in the ADR-0011 pull request
- C12 (UC-13, confirmed by the PM): An AI researcher or evaluation engineer who uses Harbor and SPROUT to connect to an OpenAI-compatible model endpoint reads `LLM_API_KEY` from a secret file or an environment variable, and its value ends in a line break. The model request fails, and they read the error, or debug or share the trial directory and the journal. Parameters: `api_key: "sk-FAKE-provider-key-0123456789\n"`, `upstream_url: "http://127.0.0.1:28461/v1"`, `model: "openai/scripted"`. Expected: the provider gets 0 requests. The gateway answers 502 with `error.type` `api_error`, and the journal has an event with status `upstream_error`. The message keeps a readable reason, for example `Illegal header value`, with `[redacted]` in place of the key. No response, trial file or journal contains the key, with or without its line break → `tests/worker/gateway/test_server.py` (test: missing, added by the ADR-0011 pull request), and for the trial files, the commands and their output in the ADR-0011 pull request
- C13 (UC-14, confirmed by the PM): An AI researcher or evaluation engineer runs a coding agent through Harbor and SPROUT on a local vLLM or SGLang server without authentication, with a placeholder API key. The model gives a normal reply that contains the same text as the key. Parameters: `api_key: "EMPTY"`, `upstream_status: 200`, `upstream_body: {id: "chatcmpl-local-1", object: "chat.completion", model: "local-vllm", choices: [{index: 0, message: {role: "assistant", content: "Return EMPTY when the queue has no items."}, finish_reason: "stop"}]}`. Expected: the agent gets status 200 and the body byte for byte, with `EMPTY` unchanged → `tests/worker/gateway/test_server.py` (test: missing, added by the ADR-0011 pull request)
