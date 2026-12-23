# M2g checks

## Revision and inputs

The [base](https://github.com/RISE-X-Lab/SPROUT/commit/241c0c57802d06e309f817776fa5952bc257bd5a) includes M2a–M2f. The [red commit](https://github.com/RISE-X-Lab/SPROUT/commit/f236c79ca5e7cb31afba9de44437133bc73c606d) selected five new cases. Without configuration they skipped. With the live configuration the same five tests selected by `-k m2g_live` reported five failures because the recovery fixture did not exist. Exit 1.

The [green commit](https://github.com/RISE-X-Lab/SPROUT/commit/8cf75aea5c88de4824a8c60109861fa91ff06fc0) supplies the live fixture. Both rounds used the base archive with only the four test files overlaid. Their SHA-256 prefixes match this revision. The archive and transfers were verified before running. The evidence commit adds documentation only.

| Test file | SHA-256 prefix |
| --- | --- |
| hosts.py | b19ceafa73fd |
| test_recovery.py | bcf10475cf12 |
| test_fencing.py | 175d8490498f |
| test_history.py | 0a6716d7075e |

## Live gate

One machine, one active worker. See [setup and environment](verification.md#reproduce) and [selected output](transcripts.txt). Every selection ran in its own pytest process with a new experiment and empty disposable resources. Each round used a fresh private cluster. One pass per cell, exit 0, no failures, errors or skips. The trial runs produced six warnings per round in total. Detailed live warning output was disabled. No timeouts were shortened.

| Case | Round 1 | Round 2 |
| --- | --- | --- |
| C4 disconnect | 601.107 s, 22 reads, 1 release | 601.107 s, 22 reads, 1 release |
| C5 loss | 3 decisions, 3 calls before and after | 3 decisions, 3 calls before and after |
| C6 isolation | 1 winner, 1 late archive | 1 winner, 1 late archive |
| C7 budget | 6 forwards, 0.21 confirmed, 0.60 pending | 6 forwards, 0.21 confirmed, 0.60 pending |
| C8 history | 4 rows, gaps at 5 and 10 withheld | 4 rows, gaps at 5 and 10 withheld |

The claim send is time zero. The first renewal committed, but all 17 replies were dropped. The supervisor observed group exit and then verified the container was no longer running. The controller refused replacement both immediately after shutdown and after the original expiry. Times below are seconds rounded to three decimals. The assertions compare unrounded values.

| Round | Process | Container | Earliest expiry | Committed expiry upper bound | Replacement lower bound | Clock interval |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 540.020 | 543.538 | 600.001 | 630.100 | 630.302 | 0.181 ms |
| 2 | 540.020 | 543.538 | 600.001 | 630.135 | 630.336 | 0.186 ms |

The initial generation runs a real supervised process and container. Its replacement completes a real trial using scripted replies. Generation 2 is the only accepted result. The pre-expiry checks use observed clock offsets on one machine. They do not establish a bound under arbitrary clock changes.

## Local regression checks

Python 3.13.13, pytest 9.2.0, psycopg 3.3.10 and PostgreSQL 16.16. Run from the repository root with the live variable unset. The local environment excludes live Podman execution. Each command exited 0 with zero failures and errors.

| Command | Passed | Skipped | Notes |
| --- | ---: | ---: | --- |
| `python3 -m pytest -q -s tests/extension -k m2g_live` | 0 | 5 | Disabled opt-in check only |
| `python3 -m pytest -q -rA tests/extension` | 453 | 11 | 6 M1h and 5 M2g disabled |
| `python3 -m pytest -q` | 1206 | 80 | Same 11 plus 69 requiring Podman. 76 Harbor deprecation warnings |
| `./gate/run.sh` | 7 | 0 | Repository gates |
| `python3 ops/contracts/ci_check.py --slot harbor` | 100 | 0 | Contract checks |

These selections overlap and must not be added. CI runs with live selection disabled. Consult the pull request for checks on the final evidence revision.

## Trial setup findings

An early socket directory failed the privacy check. The launcher now sets an owner-only mask before creating it. The default subvolume command could not enumerate filesystem details. The [explicit probe](verification.md#snapshot-identity) reads one snapshot at a time. An initial foreign token used an unrelated registry and failed authentication. The shared registry now verifies both enrollments before rejecting the mismatch. Direct removal of the read-only snapshot failed. The gate uses the existing store deletion method under an exclusive pin. Preliminary runs and an early timing probe do not count toward acceptance.

## Retention

Private run logs contain version details, test selectors, file hashes, start and finish times, experiment and call identifiers, lease generations, clock readings and stop confirmations. The public excerpts shorten identifiers and omit private paths, machine identifiers and credentials. The original logs remain outside the repository. Both private clusters stopped. All temporary graphs, owned subvolumes, layouts and working directories were removed.
