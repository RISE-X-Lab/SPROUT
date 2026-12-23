## Reproduce

Use the repository root at the reviewed revision on one machine. [8ef556f](https://github.com/RISE-X-Lab/SPROUT/commit/8ef556f54938ab3b5d5325a73553bf2eb825e692) is the measured implementation. The final commit changes evidence only. One unprivileged worker needs a dedicated btrfs store, a private rootless Podman graph and an active user session. The control service uses PostgreSQL through a private Unix socket. No model credentials are required. Allow installation of the OpenHands dependencies and access to the scripted endpoint. The trial gateway sees only a disposable key.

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

Each C4–C8 section selects one test. The standalone snapshot check uses its own disposable directories and no worker process. Require one pass, zero failures, errors or skips and exit 0. A missing configuration skips the gate. The snippets retain selected output lines, with identifiers shortened. The [two-round transcripts](transcripts.txt) include the corresponding observations. Times are seconds unless specified. All amounts are simulated.

## Default snapshot reader

**Question** — Can the unprivileged worker verify snapshot identity even when a broad tree search fails?

**Expected** — The default reader must return stable, distinct UUIDs for a writable source and a read-only snapshot. Each flag must agree with the independent property command. A nested directory must be refused.

**Run and compare** — Set `M2G_SCRATCH` to an absolute path inside an empty private btrfs directory with user subvolume removal enabled. This command creates and cleans its own temporary pair. No other test data is needed.

```bash
python3 - <<'PY'
import os, subprocess, tempfile
from pathlib import Path
from uuid import UUID
from sprout_ext.parents import Local

assert os.geteuid() != 0
def btrfs(*args):
    return subprocess.check_output(["btrfs", *args], text=True).strip()

with tempfile.TemporaryDirectory(dir=os.environ["M2G_SCRATCH"]) as tmp:
    root = Path(tmp)
    source, snap = root / "source", root / "snapshot"
    local = Local(root, root)
    try:
        btrfs("subvolume", "create", source)
        (source / "child").mkdir()
        btrfs("subvolume", "snapshot", "-r", source, snap)
        old = subprocess.run(["btrfs", "subvolume", "show", snap], capture_output=True, text=True)
        print("show exit", old.returncode, old.stderr.strip().replace(tmp, "[scratch]"))
        seen = set()
        for path, expected in [(source, False), (snap, True)]:
            uid, ro = local.subvolume(path)
            assert UUID(uid).int and (uid, ro) == local.subvolume(path)
            assert ro is expected
            assert btrfs("property", "get", "-ts", path, "ro") == "ro=" + str(ro).lower()
            seen.add(uid)
            print(path.name, "stable UUID, readonly", ro)
        assert len(seen) == 2
        try:
            local.subvolume(snap / "child")
        except ValueError as error:
            print("nested rejected", error)
        else:
            raise AssertionError("accepted ordinary directory")
    finally:
        for path in (snap, source):
            if path.exists():
                btrfs("property", "set", "-ts", path, "ro", "false")
                btrfs("subvolume", "delete", path)
PY
```

```text
show exit 1 ERROR: Could not search B-tree: Operation not permitted
source stable UUID, readonly False
snapshot stable UUID, readonly True
nested rejected not a subvolume root
exit=0
```

**Decision** — The original command failed at the tree search. The overall command exited 0 because the default reader returned both identities and flags correctly and rejected the nested path. The diagnostic command may succeed elsewhere. The gate does not require it to fail or use its output for admission.

## C4 Restore after disconnect

**Question** — Can the controller still read history while a queued branch has no access to the worker?

**Expected** — For longer than 600 seconds every observation must show a waiting branch with no lease, no additional call and no increase in spend. An old session and six incorrect proofs must fail. One matching proof should release the branch exactly once.

**Run and compare** (round 1)

```bash
python3 -u -m pytest -q -s -rs --disable-warnings --tb=short tests/extension -k m2g_live_disconnect
```

```text
offline 601.107 waiting_for_parent leases=0 calls=0 delta=0
C4 control reads 22 branch c6a5d895f550 checkpoint 172fc2d45506
C4 rejected=store,task,directory,run,step,snapshot
ordered [('1200417fe7', 1, 3, 200, '5fbad403c08a'), ('c1151b4ec7', 2, 4, 200, 'a246567d6769'), ('c1151b4ec7', 3, 7, 200, '607a2f8b6018')]
C4 releases=1 replay=0 cost_delta= 0.02
1 passed, 466 deselected, 2 warnings in 680.79s (0:11:20)
exit=0
```

**Decision** — Check the elapsed time on the final offline observation. The old session cannot prove. Store marker, task bytes, directory, run, step and snapshot are changed one at a time and restored. The child reads a file created by the first parent step. Compare the ordered run, step, sequence, HTTP status and payload hash against the saved local projection. Only new child calls add to the balance.

## C5 Choose after loss

**Question** — What happens when a retained checkpoint disappears?

**Expected** — Require the default Local reader to match the recorded UUID and read-only status and reject the nested directory. Refuse another enrollment. Remove a disposable snapshot under the exclusive pin, require a separate permanent loss confirmation, then resolve each dependent once with no new calls.

**Run and compare** (round 1)

```bash
python3 -u -m pytest -q -s -rs --disable-warnings --tb=short tests/extension -k m2g_live_loss
```

```text
C5 default Local uuid=matched readonly=true nested=refused
other enrollment refused
C5 snapshot removed, permanent loss confirmed sprout-e9495
C5 30ca7777a093 cancel calls 3 3 budget None
C5 b3de8f9783a2 replace calls 3 3 budget None
C5 b5cf64ebfa5f root calls 3 3 budget 1.00
1 passed, 466 deselected, 1 warning in 51.14s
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
winner sample [('ec85a1a72fe1', 3), ('ec85a1a72fe1', 6), ('ec85a1a72fe1', 9)]
generation=1,2 72ef621119c1 b05bdbf895c2 lost 17
C6 {"archived": 1, "container": 543.5883551889856, "earliest": 600.0014691930264, "last_send": 0, "latest": 630.1455302815884, "process": 540.0201720469922, "replacement": 630.3468561749905, "uncertainty": 0.0001840591, "winners": 1}
1 passed, 466 deselected, 1 warning in 682.24s (0:11:22)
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
1 passed, 466 deselected in 4.38s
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
replayed seq=2 Manifest(final=10, raw=2, digest='89bc5b89d2')
ordered [('d64824ae91', 1, 3, 503, '815079c6debc'), ('d64824ae91', 1, 5, 200, 'e2416de38af1'), ('297c0936ce', 2, 4, 200, 'ab4e6a2acdbe'), ('297c0936ce', 3, 7, 200, '2669116f280e')]
C8 middle ((5, 5),) sample=withheld
C8 tail ((10, 10),) sample=withheld
1 passed, 466 deselected, 2 warnings in 84.00s (0:01:24)
exit=0
```

**Decision** — The endpoint charges the first forward and the test returns a temporary failure to the agent. Compare both occurrences by sequence. The prefix ends at step one, then only child records follow. Only the two path labels are normalized. Each removed sequence must match its reported gap. Restore and verify the intact stream between omissions.
