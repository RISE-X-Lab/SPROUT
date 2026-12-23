# M2g checks

## Which revision was tested?

The [integration base](https://github.com/RISE-X-Lab/SPROUT/commit/241c0c57802d06e309f817776fa5952bc257bd5a) includes M2a–M2f. The initial [gate tests](https://github.com/RISE-X-Lab/SPROUT/commit/f236c79ca5e7cb31afba9de44437133bc73c606d) all failed before the [gate implementation](https://github.com/RISE-X-Lab/SPROUT/commit/8cf75aea5c88de4824a8c60109861fa91ff06fc0). The [earlier evidence revision](https://github.com/RISE-X-Lab/SPROUT/commit/befc666beed7668536b7bd07ed273ba36244683e) used a fixture-only snapshot reader. Those runs do not qualify the default worker.

The [regression commit](https://github.com/RISE-X-Lab/SPROUT/commit/2ad14c6c15be744b7461533ba5f40aad5263eff6) calls the default reader during C5 and adds three unit cases. On the old implementation `python3 -m pytest -q --tb=short tests/extension/test_recovery.py -k default_snapshot` had 3 failures and 38 deselections, exit 1. The [live loss command](verification.md#c5-choose-after-loss) reached a real trial with reward 1 and then failed in `parents._subvolume` with a subprocess error, 1 failure, 466 deselections, exit 1.

The [fix](https://github.com/RISE-X-Lab/SPROUT/commit/8ef556f54938ab3b5d5325a73553bf2eb825e692) removed the fixture implementation and the override. The same unit selection passed 3 with 38 deselections, exit 0. Both full live rounds used that implementation. We checked the SHA-256 hashes of the five files in each run against the git tree. The evidence commit changes documentation only.

| File | SHA-256 prefix |
| --- | --- |
| `sprout_ext/parents.py` | `1772ab80b16d` |
| `tests/extension/hosts.py` | `de54b2d5708e` |
| `tests/extension/test_recovery.py` | `df3ea16122cc` |
| `tests/extension/test_fencing.py` | `175d8490498f` |
| `tests/extension/test_history.py` | `0a6716d7075e` |

## Why the old probe failed

On one machine, we created a writable subvolume and a read-only snapshot under an unprivileged account. With `SNAPSHOT` pointing to that disposable snapshot, the original command and default call produced the following sanitized observations.

```text
$ btrfs subvolume show "$SNAPSHOT"
ERROR: Could not search B-tree: Operation not permitted
exit=1
```

The old default `Local(root, root).subvolume(snapshot)` raised `CalledProcessError` with exit 1 at the same command. That blocked parent verification even though a nonprivileged kernel read returned a valid UUID. See the [independent comparison](verification.md#default-snapshot-reader).

On this Linux btrfs interface the root inode is 256. A directory inside the subvolume can also return information about the containing subvolume, so the default reader checks the opened directory's inode first. It uses one read-only `BTRFS_IOC_GET_SUBVOL_INFO` operation on that descriptor for the UUID and root flags. We verified the installed kernel header layout (504 bytes, flags at offset 288, UUID at 296, read-only mask 1) and compared both read-only states to the independent property command. There is no tree search or fallback. An unreadable or missing identity fails verification. No additional privileges or host changes were needed.

## Live gate

One machine, one active worker. See [setup and environment](verification.md#reproduce) and [selected output](transcripts.txt). Every selection ran in its own pytest process with a new experiment and empty disposable resources. Each round used a fresh private cluster. One pass per cell, exit 0, no failures, errors or skips. Each round recorded six warnings. Live commands suppressed warning details. No timeouts were shortened.

| Case | Round 1 | Round 2 |
| --- | --- | --- |
| C4 disconnect | 601.107 s, 22 reads, 1 release | 601.107 s, 22 reads, 1 release |
| C5 loss | Default UUID matched, 3 decisions, calls 3 → 3 | Default UUID matched, 3 decisions, calls 3 → 3 |
| C6 isolation | 1 winner, 1 late archive | 1 winner, 1 late archive |
| C7 budget | 6 forwards, 0.21 confirmed, 0.60 pending | 6 forwards, 0.21 confirmed, 0.60 pending |
| C8 history | 4 rows, gaps at 5 and 10 withheld | 4 rows, gaps at 5 and 10 withheld |

The claim send is time zero. The first renewal committed, but all 17 replies were dropped. The supervisor observed group exit and then verified the container was no longer running. The controller refused replacement both immediately after shutdown and after the original expiry. Times below are seconds rounded to three decimals. The assertions compare unrounded values.

| Round | Process | Container | Earliest expiry | Committed expiry upper bound | Replacement lower bound | Clock interval |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 540.020 | 543.588 | 600.001 | 630.146 | 630.347 | 0.184 ms |
| 2 | 540.020 | 543.438 | 600.001 | 630.142 | 630.343 | 0.121 ms |

The initial generation runs a real supervised process and container. Its replacement completes a real trial using scripted replies. Generation 2 is the only accepted result. The pre-expiry checks use observed clock offsets on one machine. They do not establish a bound under arbitrary clock changes.

## Local regression checks

Python 3.13.13, pytest 9.2.0, psycopg 3.3.10 and PostgreSQL 16.16. Run from the repository root with the live variable unset. The local environment excludes live Podman execution. Each command exited 0 with zero failures and errors.

| Command | Passed | Skipped | Notes |
| --- | ---: | ---: | --- |
| `python3 -m pytest -q -s tests/extension -k m2g_live` | 0 | 5 | Disabled opt-in check only |
| `python3 -m pytest -q -rA tests/extension` | 456 | 11 | 6 M1h and 5 M2g disabled |
| `python3 -m pytest -q` | 1209 | 80 | Same 11 plus 69 requiring Podman. 76 Harbor deprecation warnings |
| `./gate/run.sh` | 7 | 0 | Repository gates |
| `python3 ops/contracts/ci_check.py --slot harbor` | 100 | 0 | Contract checks |

These selections overlap and must not be added. CI runs with live selection disabled. Consult the pull request for checks on the final evidence revision.

## Retention

Private run logs contain version details, test selectors, file hashes, start and finish times, experiment and call identifiers, lease generations, clock readings and stop confirmations. The public excerpts shorten identifiers and omit private paths, machine identifiers and credentials. The original logs remain outside the repository. The private regression and acceptance clusters stopped. All temporary graphs, owned subvolumes, layouts and working directories were removed.
