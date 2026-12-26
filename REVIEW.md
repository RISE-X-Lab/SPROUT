# REVIEW.md

Code and independent reproduction review rubric for `RISE-X-Lab/SPROUT`.

## Do Not Repeat Mechanical Gates

CI and `./gate/run.sh` already enforce formatting (`ruff`), strict typing (`mypy`), package layering (`arch_guards.py` & `tests/repo/test_layering.py`), test hygiene (`test_hygiene.py`), layout limits (`src_layout.py`, `docs_layout.py`, `doc_length.py`, `comment_length.py`), host-path/credential redaction, and doc contract consistency (`dev_docs_contract.py`).

Do not spend review turns restating checks that CI already runs. First run `python3 gate/rules.py changed` (or inspect [docs/RULE_INDEX.md](docs/RULE_INDEX.md)) to see which domain invariants the PR touches.

## Severity Mapping

- **P0 (Blocks merge)**: data loss or silent trajectory corruption, Core↔Extension boundary inversion, unbudgeted/bypassed external calls, credential/host-ID leak, broken sandbox isolation, destructive schema/migration change, or regression in lease/budget/ACK idempotency.
- **P1 (Must fix before merge)**: concrete functional bug, broken invariant from [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), or missing regression test for a newly fixed defect.
- **P2 (Optional polish / style nits)**: **do not report**.

## Focus Areas Machines Cannot Prove Statically

1. **State-machine races & fencing**: stale worker leases, concurrent cancellation vs. handback, duplicate ACK or late completion overwrites.
2. **Budget & billing safety**: reservation, reconciliation, late receipts, and failure paths must never double-charge or leak unbounded upstream calls.
3. **Trajectory & RL data integrity**: delivered training samples must remain immutable under rescoring; inserted messages keep `inserted` status; token IDs, logprobs, and policy versions stay aligned.
4. **Crash recovery & cleanup**: partial failures must leave resumable or cleanly reaped state without silently reusing stale snapshots or leaking containers/processes.
5. **Failure blast radius & simplicity**: rare degradation-only edge cases that lose no data should be documented as known limits rather than bloated with complex speculative machinery.
6. **Intent vs. diff alignment**: verify the final diff matches the stated scope in the PR body and does not silently expand blast radius.

## Promote Recurring Bugs into Gates

Whenever a review catches a structural or recurring defect that can be detected mechanically, add a permanent check under `gate/checks/` (with a unit test in `tests/ops/test_gate.py`) instead of relying on reviewers to catch it again.
