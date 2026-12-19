# Reproduce UC-8 consumer recovery with one delivery

Your sampling job delivers a result. The consumer stops before the sender sees an acknowledgment (ACK). Should you consume the sample again? Follow `d1` below. **If the saved row matches, acknowledge it without adding a second row.**

Before #28, Extension had no external consumer test that could show what survived a crash. P5 adds a [test consumer](https://github.com/RISE-X-Lab/SPROUT/blob/6dacb7f8168cea785d4f3e674eb88f303f30d0db/tests/extension/replay_consumer.py) and a [Python driver](https://github.com/RISE-X-Lab/SPROUT/blob/6dacb7f8168cea785d4f3e674eb88f303f30d0db/tests/extension/test_consumer_replay.py). The test driver sends JSON to real child processes and reads back the file they commit. You can run both locally. This PR adds no public CLI or training API.

- **Version** · Use the reviewed code at `6dacb7f8168cea785d4f3e674eb88f303f30d0db`. This documentation revision leaves both Python files unchanged.
- **Working directory** · Start at the root of a SPROUT clone containing that commit. Use a fresh Bash session and run all seven blocks in order in that session.
- **Environment** · Tested on Ubuntu 24.04.4 x86-64 with Python 3.12.3, Git, tar and Python venv support. Step 1 installs pytest 9.2.0 in a temporary directory. Allow package downloads or use a populated pip cache.
- **Input** · Step 2 creates a synthetic sample with reward zero. Stay in the temporary directory through Step 7. Each new run starts at Step 1.
- **Safety** · Use one writer. Only the child started by the block receives SIGKILL. No credentials, live data, PostgreSQL service, GPU or model calls are needed.

Each block should exit 0. With `set -e` a failing command ends the disposable shell. The two deliberate child exits show `-9`. Stop on an assertion error, a timeout or an unexpected exit. The excerpts below come from a single run on 2026-12-19. They omit long JSON records. PIDs and timings vary. Match a PID to its own connection and exit within a run.

## Step 1. Prepare an isolated copy

Extract the two files directly from Git. This leaves your checkout alone and avoids loading the full repository test environment.

```bash
set -euo pipefail
unset PYTHONOPTIMIZE PYTHONPATH PYTEST_ADDOPTS
rev=6dacb7f8168cea785d4f3e674eb88f303f30d0db
git rev-parse --verify "$rev^{commit}"
lab=$(mktemp -d)
git archive "$rev" tests/extension/{replay_consumer,test_consumer_replay}.py |
  tar -x -C "$lab" --strip-components=2
cd "$lab"
python3.12 -m venv env
source env/bin/activate
python -m pip install -q --disable-pip-version-check pytest==9.2.0
python -V
python -m pytest --version
mkdir sink
```

**Expected** · Check the full commit ID before continuing. The Python patch version can vary. Use Python 3.12 and pytest 9.2.0.

**Observed**

```text
6dacb7f8168cea785d4f3e674eb88f303f30d0db
Python 3.12.3
pytest 9.2.0
```

## Step 2. Save the first delivery

Act as the sender for consumer `consumer-7`, request `fast`, result `result-1`. Keep the first message in `first.json` for every retry.

```bash
python - <<'PY'
import json
from pathlib import Path
from test_consumer_replay import scored_delivery, content_hash
d1 = scored_delivery("r1", {"call":"prefill-1", "scorer":"v103", "logprobs":[-0.2,-0.6]})
Path("first.json").write_text(json.dumps(d1))
print(d1["delivery"], d1["revision"], d1["score"]["scorer"], d1["loss_mask"])
print("text", "".join(d1["tokens"]), content_hash(d1))
PY
```

**Expected** · Expect delivery `d1`, score revision `r1` and scorer `v103`. The four mask entries correspond to A, a space, 雪 and B. A zero excludes that token from loss. The two inserted tokens stay masked. The SHA-256 digest covers only UTF-8 text. Compare scores and mask separately.

**Observed**

```text
d1 r1 v103 [1, 0, 0, 1]
text A 雪B 21afd5dccbd86687006d673858e379e5a1c9b239f5928894871f169d594e53fd
```

## Step 3. Kill the consumer before commit

Send the sample. Wait for the child to stage the write, then kill it before sending the commit command.

```bash
python - <<'PY'
import json, signal
from pathlib import Path
from test_consumer_replay import connect, exchange, records
sink = Path("sink")
d1 = json.loads(Path("first.json").read_text())
with connect(sink, -signal.SIGKILL) as child:
    reply = exchange(child, d1, "staged")
    assert reply["record"] == d1
    print(reply["event"], reply["record"]["delivery"])
    child.kill()
assert records(sink) == []
PY
```

**Expected** · Expect `staged d1`, exit `-9` and an empty disk read. A staging file can survive. Only rows in `sink/consumed.json` count, so it is safe to send the original message again.

**Observed**

```text
{"connect": 3905453}
{"pid": 3905453, "content_sha256": "21afd5dccbd86687006d673858e379e5a1c9b239f5928894871f169d594e53fd"}
staged d1
{"disconnect": 3905453, "exit": -9}
{"disk": []}
```

## Step 4. Retry, commit, rescore and kill before ACK

Restart against the same directory. After the child commits, simulate a new score for the same text. Save it separately and kill the child before it acknowledges anything.

```bash
python - <<'PY'
import json, signal
from pathlib import Path
from test_consumer_replay import connect, exchange, records, scored_delivery, content_hash
sink = Path("sink")
d1 = json.loads(Path("first.json").read_text())
with connect(sink, -signal.SIGKILL) as child:
    exchange(child, d1, "staged")
    exchange(child, "commit", "committed")
    r2 = scored_delivery("r2", {"call":"prefill-2", "scorer":"v104", "logprobs":[-0.7,-0.3]})
    assert r2["tokens"] == d1["tokens"]
    Path("rescore.json").write_text(json.dumps(r2))
    print("unacked", r2["delivery"], r2["revision"], r2["score"], content_hash(r2))
    child.kill()
rows = records(sink)
assert rows == [d1]
print("committed IDs", [row["delivery"] for row in rows])
PY
```

**Expected** · Expect one committed ID after exit `-9`. The simulated revision `r2` has scorer `v104` and different scores. Its text digest must equal Step 2. The sender still lacks an ACK for `d1`.

**Observed**

```text
{"connect": 3905536}
{"pid": 3905536, "content_sha256": "21afd5dccbd86687006d673858e379e5a1c9b239f5928894871f169d594e53fd"}
{"pid": 3905536, "event": "committed", "delivery": "d1"}
unacked d1 r2 {'call': 'prefill-2', 'scorer': 'v104', 'logprobs': [-0.7, -0.3]} 21afd5dccbd86687006d673858e379e5a1c9b239f5928894871f169d594e53fd
{"disconnect": 3905536, "exit": -9}
committed IDs ['d1']
```

## Step 5. Reconnect and lose the first ACK

Resend the original message. Compare the entire reply and the disk row before requesting an ACK. Discard that ACK to simulate a lost reply.

```bash
python - <<'PY'
import json
from pathlib import Path
from test_consumer_replay import connect, exchange, records, content_hash
sink = Path("sink")
d1 = json.loads(Path("first.json").read_text())
with connect(sink) as child:
    reply = exchange(child, d1, "replay")
    row = reply["record"]
    assert row == d1 and records(sink) == [d1]
    print(reply["event"], "before ACK", row["delivery"], row["revision"], row["score"]["scorer"],
          row["score"]["logprobs"], row["loss_mask"], content_hash(row))
    ack = exchange(child, "ack", "ack")
    print("dropped ACK", ack["delivery"])
PY
```

**Expected** · Expect `replay` with `d1/r1/v103`, scores `[-0.2, -0.6]`, the Step 2 mask and the same digest. The sender keeps the first revision by resending `first.json`. The child loads the committed row and returns it only on an exact match. It never selects the latest score.

**Observed**

```text
{"connect": 3905550}
{"pid": 3905550, "content_sha256": "21afd5dccbd86687006d673858e379e5a1c9b239f5928894871f169d594e53fd"}
replay before ACK d1 r1 v103 [-0.2, -0.6] [1, 0, 0, 1] 21afd5dccbd86687006d673858e379e5a1c9b239f5928894871f169d594e53fd
{"pid": 3905550, "event": "ack", "delivery": "d1"}
dropped ACK d1
{"disconnect": 3905550, "exit": 0}
```

## Step 6. Reject changed data, then acknowledge the original twice

Try to substitute the new score for the outstanding delivery. Next change only one mask entry. Finally send the original message and repeat its ACK.

```bash
python - <<'PY'
import json
from pathlib import Path
from test_consumer_replay import connect, exchange, records
sink = Path("sink")
d1 = json.loads(Path("first.json").read_text())
r2 = json.loads(Path("rescore.json").read_text())
with connect(sink) as child:
    for bad in [r2, {**d1, "loss_mask":[1,0,1,1]}]:
        print("try", bad["revision"], bad["loss_mask"])
        exchange(child, bad, "conflict")
        exchange(child, "ack", "refused")
        rows = records(sink)
        assert rows == [d1]
        print("unchanged", len(rows), rows[0]["delivery"], rows[0]["revision"])
    assert exchange(child, d1, "replay")["record"] == d1
    for _ in range(2):
        assert exchange(child, "ack", "ack")["delivery"] == "d1"
rows = records(sink)
assert rows == [d1]
print("final", len(rows), rows[0]["delivery"], rows[0]["revision"], rows[0]["loss_mask"])
PY
```

**Expected** · Each altered message must produce `conflict`, then `refused` on the ACK request. The consumer clears permission to acknowledge and leaves the saved row alone. Both ACKs for the original must name `d1`. The final count must be 1.

**Observed**

```text
{"connect": 3905559}
try r2 [1, 0, 0, 1]
{"pid": 3905559, "event": "conflict"}
{"pid": 3905559, "event": "refused"}
unchanged 1 d1 r1
try r1 [1, 0, 1, 1]
{"pid": 3905559, "event": "conflict"}
{"pid": 3905559, "event": "refused"}
unchanged 1 d1 r1
{"pid": 3905559, "content_sha256": "21afd5dccbd86687006d673858e379e5a1c9b239f5928894871f169d594e53fd"}
{"pid": 3905559, "event": "ack", "delivery": "d1"}
{"pid": 3905559, "event": "ack", "delivery": "d1"}
{"disconnect": 3905559, "exit": 0}
final 1 d1 r1 [1, 0, 0, 1]
```

## Step 7. Check unread results and reward handling

Run the eight repository cases in the isolated copy. Each test uses its own temporary directory. These cases include an unread second result, a dropped ACK with nonzero, zero or absent reward, 11 conflicting replays and separate requests or consumers.

```bash
python -m pytest -q -rs test_consumer_replay.py
```

**Expected** · Require eight passes and zero skips. A failure or an empty selection leaves the check open. The time below is specific to this run.

**Observed**

```text
........                                                                 [100%]
8 passed in 0.33s
```

## What the record proves

For this consumer, request and result, the disk count went **0 → 1 → 1**. The child saved the delivery ID and sample together by replacing one file. The driver checked the full list against `[d1]` after restart and after both conflicts. One dropped ACK and two later ACKs still left one row. A second row, a changed mask or an ACK for a conflicting message would fail the demonstration.

The process exits and disk reads are real. The sender, verifier values, delivery order, score revisions and lost ACK are controlled inputs. The fixture pins the original input here. Production recovery still needs a test against the real Run Store. Live PostgreSQL concurrency, leases, cursor recovery, real verifier and cost reconciliation, engine weights, token alignment, billing and trainer integration remain open. No optimizer ran. One saved row cannot establish exactly one optimizer update.

## Earlier evidence

[Accepted ADR-0021](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md) retains [C10](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md#L116) and adds C11 and C17. The [151 events](https://github.com/RISE-X-Lab/SPROUT/blob/6dacb7f8168cea785d4f3e674eb88f303f30d0db/docs/evidence/0021-async-rl-sampling/P5/events.jsonl) and [check output](https://github.com/RISE-X-Lab/SPROUT/blob/6dacb7f8168cea785d4f3e674eb88f303f30d0db/docs/evidence/0021-async-rl-sampling/P5/checks.txt) came from the separate tests at [d62f6ae](https://github.com/RISE-X-Lab/SPROUT/tree/d62f6aec76d5591047dafafbc4066bd52ae24ec5). Group those records by case before comparing IDs. The lost ACK test uses `d3` and the rescore test uses `d1`. Those logs do not form the continuous run above.

The earlier full suite passed 813 tests, skipped 69 live btrfs cases and reported 76 Harbor deprecation warnings. All 100 Harbor contract checks passed. All seven gates passed with Ubuntu ShellCheck 0.9.0. ShellCheck 0.12.0 reported the same warnings on the Extension base and the P5 code.
