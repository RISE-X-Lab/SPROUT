# ADR-0023: Validate the multi-machine Extension on one machine

Status: Accepted · Date: 2026-12-21

<!-- audience: human | budget: 400 words | no file:line refs -->
## For the reviewer

**Change.** ADR-0023 supersedes ADR-0019 only for where live evidence runs. Live checks use one worker on one machine. All other ADR-0019 decisions and constraints carry forward.

**What changes vs. today**

| Stays | Moves out | Dropped | New |
| --- | --- | --- | --- |
| Run Store, pull workers, per-worker caches and all ADR-0019 behaviors | None | Live evidence across two machines or two workers | One worker on one machine. Evidence names no machine. |

**Decisions**

Mengyang Liu answered D2 and D3 on 2026-12-21.

- D1 [CONFIRM] Mengyang Liu said 「我觉得不需要双机了」 and 「就说在一台机器上测试了」. The same message asks that pull requests name no machine, account or related identifier. Pull requests and evidence say only that tests ran on one machine.
- D2 [DECIDE] How should the A and B checks run on one machine? (EM)
  Options: two isolated workers, each with its own store, image cache, locks and work directory / one worker only, without the B-only pickup and the two-worker race · Recommended: two isolated workers · Revert cost: rerun the live checks on a second machine · Gives up: separate kernels, disks, clocks and networks. · Decided: One worker only. Live checks drop B-only pickup, the two-worker race and the choice between a warm and a cold worker.
- D3 [DECIDE] Does one machine also apply to the disconnect-and-recover check in M2? (EM)
  Options: yes, cut worker A's connection to the Run Store on the same machine for longer than the lease / keep a second machine for this check only · Recommended: one machine · Revert cost: one live run on a second machine before relying on local recovery · Gives up: a true network partition between machines. · Decided: One machine. With one worker, the check drops the independent root on B.
- D4 [FYI] The code still supports several machines. The evidence cannot show clock skew, separate disks or a real network partition between machines. No additional spending.

---
<!-- audience: agent | role: evidence | verified-at: 73873e2cf06a8e8cd87b9a3b373f7e78bb1735c4 -->
## Evidence (checker agent; reviewer can skip)

- E1 → D1: Mengyang Liu answered the EM question about the A/B arrangement in the EM private chat on 2026-12-21. The two quoted phrases are verbatim. The rest of that message forbids machine, account and related identifiers in pull requests. This ADR does not repeat them.
- E2 → D2: [ADR-0019 C1–C3](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md#L99-L103) name workers A and B. They require B-only pickup without A's paths, a two-worker race, warm and cold placement, and per-store pull and space controls. Each of these needs two isolated worker roots. None needs a second kernel.
- E3 → D2: At [PR #33 head](https://github.com/RISE-X-Lab/SPROUT/blob/73873e2cf06a8e8cd87b9a3b373f7e78bb1735c4/tests/extension/hosts.py), the live fixture configures each worker with its own target, repository, Podman binary, graph root, btrfs store, lock directory and work root. It does not assume separate machines.
- E4 → D3: [ADR-0019 D3](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md#L21-L22) requires proof of waiting and recovery on two real hosts in C4. [C4](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md#L107) isolates A beyond lease expiry while the Run Store stays reachable. D3 replaces "two real hosts" with two isolated workers on one machine.

<!-- audience: agent | role: constraints -->
## Constraints (each becomes a test)

- C1: [ADR-0019 C1–C10](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md#L99-L116) carry forward with one worker on one machine. Live checks omit B-only pickup and the two-worker race (C1), the warm-over-cold worker choice (C2) and B's independent root (C4). Claim exclusivity stays covered by the existing PostgreSQL claim tests → the test paths named in ADR-0019.
- C2: The live configuration names exactly one worker with its own store, graph root, lock directory and work root, separate from the Run Store data. Evidence records the store identity → `tests/extension/hosts.py` configuration checks, revised in M1h.
- C3: Pull request bodies and committed evidence contain no account name, host name, network address or instance name. They state that tests ran on one machine → test: missing, M1h adds a redaction check over the evidence directory against a private identifier list kept outside the repository.
- C4 (D3): The worker loses Run Store access for longer than the actual lease while the Run Store keeps running on the same machine. The queued branch waits with no lease, call or spend. Valid proof after reconnect releases it once → `tests/extension/test_recovery.py`, M2.
