# C10 checks

## Test history

The [M1 and M2 baseline](https://github.com/RISE-X-Lab/SPROUT/commit/eb9bc9bf8066e8bfb4eb2d2ad40c74128cabe96d) predates this delivery path. Its [workflow](https://github.com/RISE-X-Lab/SPROUT/actions/runs/51246323028) is historical context only.

1. [Red](https://github.com/RISE-X-Lab/SPROUT/commit/dab40ca4388586b52f865476f25358c5f1a6636c) — `python3 -m pytest -q tests/extension/test_sampling.py --tb=short` exited 1. All 19 setups reported `ImportError: cannot import name 'sampling' from 'sprout_ext'`. No behavior assertions ran.
2. The first implementation passed 17 cases and failed two. Restart invalidated the old connection pool. A foreign key to the raw chunk prevented the missing-range test from removing a record. The fixture now opens a fresh store after restart. Bindings reference the stream and the call, and publication verifies the exact sequence against the journal.
3. [Green](https://github.com/RISE-X-Lab/SPROUT/commit/e6081023ca3d162eae4f2684d607d4023282f9c3) — the suite also checks binding conflicts and restart between acceptance and publication. See [binding](verification.md#20-immutable-binding) and [restart](verification.md#21-restart-before-publication).

## Local results

On one machine, each command below exited 0 with zero failures, errors and skips. The [manual](verification.md#reproduce) includes the environment and each independent run.

| Command | Result |
| --- | --- |
| `python3 -m pytest -q -s tests/extension/test_sampling.py --tb=short` | 21 passed |
| Individual case commands in the manual | 21 separate processes, one pass each |
| `python3 ops/contracts/ci_check.py --slot harbor` | 100 checks passed |
| `./gate/run.sh` | 7 checks passed |

## Reading the evidence

The case outputs come from separate processes. Their counts overlap the suite and must not be added. The full local and remote checks are reported on the PR at its final head. Disabled live tests are excluded from passing counts.

The consumer crash is intentional. The fixture repeats the same request, checks byte-identical replay and reads the queue after a lost acknowledgment reply. The late-receipt test compares the stored sample count and payload before and after settlement. Only the ledger changes. These checks cover delivery into a durable test queue on a private Unix socket. External service behavior remains for M3c.
