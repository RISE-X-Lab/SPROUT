## Reproduce

Use the reviewed revision at the repository root on one machine. The measured test implementation is [8cf75ae](https://github.com/RISE-X-Lab/SPROUT/commit/8cf75aea5c88de4824a8c60109861fa91ff06fc0). One unprivileged worker needs a dedicated btrfs store, a private rootless Podman graph and an active user session. The control service uses PostgreSQL through a private Unix socket. No model credentials are required. Allow installation of the OpenHands dependencies and access to the scripted endpoint. The trial gateway sees only a disposable key.

Measured versions were Python 3.12.16, pytest 9.2.0, Harbor 0.22.0, HTTPX 0.28.1, psycopg 3.3.10, PostgreSQL 16.16 and Podman 6.1.3. Create the environment outside the repository.

```bash
python3.12 -m venv "$PRIVATE/venv"
. "$PRIVATE/venv/bin/activate"
python3 -m pip install -e '.[harbor,dev]' -r sprout_ext/requirements.txt
export LITELLM_LOCAL_MODEL_COST_MAP=True
export SPROUT_M1H_CONFIG="$PRIVATE/live.json"
```

Set `PRIVATE` to an owner-only scratch directory before running the block. Follow the [single-worker isolation instructions](../M1h/hosts.md#isolation) and [configuration template](../M1h/hosts.md#configuration). Supply two separate OCI layouts and initialize the private cluster as in the [cluster fixture](../../../../tests/extension/conftest.py). Disable TCP and leave connection overrides unset. Keep socket paths short enough for the private worker socket alias. The service needs permission to create and remove its own alias in the socket directory.

Replace the M1h case names with `return`, `loss`, `fence`, `costs` and `offline`. Give each its own empty directories and wrapper. The tests share no experiments. Set the disposable flag only after verifying isolation. Run each command once per fresh configuration. Recreate directories, graphs and the database for a second round. Keep only one active worker. For cleanup, stop the private cluster and verify each graph identity and empty container list before deleting only that fixture's subvolumes, images and temporary files. Do not prune a shared graph.

Each section selects one test. Require one pass, zero failures, errors or skips and exit 0. A missing configuration skips the gate. The snippets retain selected output lines, with identifiers shortened. The [two-round transcripts](transcripts.txt) include the corresponding observations. Times are seconds unless specified. All amounts are simulated.

### Snapshot identity

The default M2b command for subvolume details attempted a filesystem-wide tree search and failed without elevated privileges. The live fixture supplies the existing `Local.subvolume` probe. It opens the individual snapshot directory without following symlinks, requires a subvolume root, reads its real UUID through Linux `BTRFS_IOC_GET_SUBVOL_INFO` and verifies read-only status with `btrfs property get`. The fixture uses the Linux amd64 ABI from `linux/btrfs.h` with a 504-byte structure and a 16-byte UUID at offset 296. Three retained snapshots returned distinct identities and all were read-only. This verifies the explicit probe only. The default command remains unsuitable in this environment. Do not grant extra permissions.

## C4 Restore after disconnect

**Question** — Can the controller still read history while a queued branch has no access to the worker?

**Expected** — For longer than 600 seconds every observation must show a waiting branch with no lease, no additional call and no increase in spend. An old session and six incorrect proofs must fail. One matching proof should release the branch exactly once.

**Run and compare** (round 1)

```bash
python3 -u -m pytest -q -s -rs --disable-warnings --tb=short tests/extension -k m2g_live_disconnect
```

```text
offline 601.107 waiting_for_parent leases=0 calls=0 delta=0
C4 control reads 22 branch a1290f7fe6f6 checkpoint b1bd3980634f
C4 rejected=store,task,directory,run,step,snapshot
ordered [('0b8dbf1126', 1, 3, 200, 'a156dcf160fc'), ('37d83a08f8', 2, 4, 200, '0cd4a4cccc96'), ('37d83a08f8', 3, 7, 200, '10215f8bbe7b')]
C4 releases=1 replay=0 cost_delta= 0.02
1 passed, 463 deselected, 2 warnings in 677.24s (0:11:17)
exit=0
```

**Decision** — Check the elapsed time on the final offline observation. The old session cannot prove. Store marker, task bytes, directory, run, step and snapshot are changed one at a time and restored. The child reads a file created by the first parent step. Compare the ordered run, step, sequence, HTTP status and payload hash against the saved local projection. Only new child calls add to the balance.

## C5 Choose after loss

**Question** — What happens when a retained checkpoint disappears?

**Expected** — Refuse another enrollment. Remove a disposable snapshot under the exclusive pin, require a separate permanent loss confirmation, then resolve each dependent once with no new calls.

**Run and compare** (round 1)

```bash
python3 -u -m pytest -q -s -rs --disable-warnings --tb=short tests/extension -k m2g_live_loss
```

```text
other enrollment refused
C5 snapshot removed, permanent loss confirmed sprout-59350
C5 64bf459f4497 cancel calls 3 3 budget None
C5 41376b7e5268 replace calls 3 3 budget None
C5 76fad87ea3be root calls 3 3 budget 1.00
1 passed, 463 deselected, 1 warning in 54.65s
exit=0
```

**Decision** — Check that all three branches report the same cause. Cancel creates no work. Replacement uses the verified second step. A root carries an explicit simulated budget. Replaying each decision returns its original receipt. The parent export is still readable.

## C6 Drop heartbeat replies

**Question** — Can a worker keep executing after losing every renewal acknowledgment?

**Expected** — The supervised group and its container must both stop before the earliest possible expiry. Replacement must wait past the last committed expiry. A late result can only be archived.

**Run and compare** (round 1)

```bash
python3 -u -m pytest -q -s -rs --disable-warnings --tb=short tests/extension -k m2g_live_fence
```

```text
winner sample [('ee79ee103904', 3), ('ee79ee103904', 6), ('ee79ee103904', 9)]
generation=1,2 0936ef14f9e6 e295c7669d20 lost 17
C6 {"archived": 1, "container": 543.5383185159881, "earliest": 600.0013972024608, "last_send": 0, "latest": 630.1004288892436, "process": 540.0201785609825, "replacement": 630.3019490937877, "uncertainty": 0.0001807212, "winners": 1}
1 passed, 463 deselected, 1 warning in 685.69s (0:11:25)
exit=0
```

**Decision** — Read times relative to the claim send. The clock interval brackets a database timestamp with two monotonic reads before and after isolation. Use the highest observed offset for the earliest deadline and the lowest for the latest. Both shutdown confirmations must precede the first bound. A reclaim after the initial deadline but before the renewal deadline must fail. The replacement send and the server grant must come after the second bound. Its sample IDs must be unchanged after the old report.

## C7 Account for retries

**Question** — Do repeated failures, late receipts and unknown usage change the retry budget correctly?

**Expected** — Six scripted forwards must match six distinct ledger calls. The first task reaches the three-attempt limit. An unsuccessful solution and a task without funds for another hold must stop after one attempt each.

**Run and compare** (round 1)

```bash
python3 -u -m pytest -q -s -rs --disable-warnings --tb=short tests/extension -k m2g_live_costs
```

```text
states ['exhausted', 'finished', 'budget_exhausted'] late=settled replay=duplicate available 0.19
C7 {'attempts': [3, 1, 1], 'forwards': 6, 'ledger_calls': 6, 'sum': Decimal('0.21'), 'confirmed': Decimal('0.21'), 'pending': Decimal('0.60')}
1 passed, 463 deselected in 4.38s
exit=0
```

**Decision** — Join by attempt and call ID. Count the late receipt once, the replay zero times and two separate priced responses once each. Three unresolved calls retain their full reservations. Compare the independent sum with the ledger. Available funds must be less than the next reservation.

## C8 Export without worker files

**Question** — Can a reader recover the same forked history after the worker disconnects?

**Expected** — Keep both attempts at step one. Replay one chunk with no change, remove access to the original trial paths, then compare all twelve fields in order. A missing middle sequence or final sequence must withhold the sample.

**Run and compare** (round 1)

```bash
python3 -u -m pytest -q -s -rs --disable-warnings --tb=short tests/extension -k m2g_live_offline
```

```text
replayed seq=2 Manifest(final=10, raw=2, digest='1341169eae')
ordered [('64de694f10', 1, 3, 503, '349cc4a07094'), ('64de694f10', 1, 5, 200, 'ef18ed14bc4f'), ('fcf4abab39', 2, 4, 200, 'dc93f572ec16'), ('fcf4abab39', 3, 7, 200, 'e2958ed7b21e')]
C8 middle ((5, 5),) sample=withheld
C8 tail ((10, 10),) sample=withheld
1 passed, 463 deselected, 2 warnings in 81.47s (0:01:21)
exit=0
```

**Decision** — The endpoint charges the first forward and the test returns a temporary failure to the agent. Compare both occurrences by sequence. The prefix ends at step one, then only child records follow. Only the two path labels are normalized. Each removed sequence must match its reported gap. Restore and verify the intact stream between omissions.
