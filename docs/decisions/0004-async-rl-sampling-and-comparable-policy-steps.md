# ADR-0004: Async RL Sampling and Comparable Policy Steps

Status: Accepted · Date: 2026-12-26

## Decision

`src/sprout_ext` supports asynchronous RL trajectory collection (`rl/policy.py`, `rl/sampling.py`, `rl/search.py`, `rl/trainer.py`) with strict data-contract guarantees:

1. **Token-level provenance**: forwarding injects `logprobs` and `return_token_ids` when enabled and binds every generated token to the serving engine's verified policy version and training step.
2. **Immutable deliveries & insertions**: inserted assistant/user messages retain `inserted` status; prefill rescoring is metered, frozen per call, and never mutates previously delivered training records.
3. **Bounded staleness & idempotent consumption**: consumers discard trajectories older than the configured step lag and survive crashes without duplicate training updates or cross-consumer interference.
4. **Per-search isolation**: external search callers receive readers bound to a single search and cannot observe sibling searches.

## Consequences

- Async RL training pipelines can consume completed rollouts while slower trials and policy hot-reloads run concurrently.
- Enforced by `tests/extension/test_policy.py`, `tests/extension/test_sampling.py`, `tests/extension/test_search.py`, and `tests/extension/test_live_policy_steps.py`.
