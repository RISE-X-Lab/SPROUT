# ADR-0002: Harbor Per-Step Disk-Only Snapshots, Resume, and Raw Export

Status: Accepted · Date: 2026-12-26

## Decision

SPROUT integrates with Harbor via `--env sprout.harbor:PodmanEnvironment` and `--agent` plugins (`SproutOpenHandsSDK`, `SproutMiniSWEAgent`) without modifying Harbor's code. An embedded HTTP gateway intercepts model completions, captures a read-only btrfs disk snapshot after each model reply, and records raw redacted requests/responses in `agent/trajectory.jsonl`.

Resume restores sandbox disk state and agent conversation from any recorded SPROUT step. Optional `--message-file` supports verbatim `user` message delivery (including waking an ended step) and local `assistant` insertion with zero upstream calls.

## Consequences

- Snapshots are disk-only: background processes and open terminal state are not checkpointed.
- A failed snapshot leaves an empty snapshot ID and is never aliased to an earlier snapshot.
- `sprout export` reconstructs the full parent chain of raw model records with provider credentials redacted.
- Enforced by `tests/harbor/`, `tests/gateway/`, and `tests/run/`.
