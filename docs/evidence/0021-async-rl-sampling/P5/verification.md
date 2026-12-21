# Reproduce UC-8 consumer recovery

Run any case on its own. Each command starts with an empty temporary directory and creates its own processes. Only children in the same case share a committed file. Run the cases in any order.

- **Version** · Use the SPROUT tree containing this guide on `feat/0021-p5-consumer-replay`. The consumer and recorded inputs are unchanged from [03e7e3f](https://github.com/RISE-X-Lab/SPROUT/tree/03e7e3f4b041b1fc1f5aa4b8578eb296221d5a48). The outputs here come from new local runs on 2026-12-19.
- **Directory** · Start each block in Bash at the repository root. Leave the checkout untouched. The commands use relative paths and remove their own temporary directories on exit.
- **Environment** · Ubuntu 24.04.4 x86-64, CPython 3.12.3. Use an existing Linux installation with `python3.12` on PATH. The standard library suffices. There is nothing to install with pip.
- **Input** · Read only the synthetic values in [events.jsonl](events.jsonl). Python indexes from zero. Line 81 supplies the first scored record, line 84 the replacement scores and line 38 the unread result. Case 10 uses the three verifier examples on lines 39, 52 and 65 and their records two lines later.
- **Safety** · No network, user data, tokens for authentication, database, model or trainer required. Cases 2 and 3 send SIGKILL only to the disposable child they start. Use a writable local temporary filesystem and one writer at a time.
- **How to read the output** · Each [consumer](../../../../tests/extension/replay_consumer.py) reads one JSON value per line. The commands print selected fields from new replies and disk reads. An ACK is an acknowledgment. An expected child exit of `-9` indicates SIGKILL. The parent command must exit 0. A timeout, assertion failure, unexpected event or wrong row count fails the case.

![The two inserted tokens in d1 retain a zero loss mask](input-layout.svg)

The sender controls the revision and order. The subprocess persists a row by replacing `consumed.json`. This action is the only consumption measured. The exercise does not run PostgreSQL, infer policy age, discard stale policies or update optimizer weights.

## Case 1 normal delivery

**Question** · What does the first successful handoff save?

**Expected behavior** · The child stages the sample, commits the ID with the sample and returns an ACK for d1. A zero reward survives.

**Command and observed output** · Run from the repository root.

```bash
python3.12 -I - <<'PY'
import json, subprocess, sys, tempfile
from pathlib import Path

events = Path("docs/evidence/0021-async-rl-sampling/P5/events.jsonl")
lines = events.read_text().splitlines()
d1 = json.loads(lines[80])["record"]
with tempfile.TemporaryDirectory() as tmp:
    cmd = [sys.executable, "-I", "tests/extension/replay_consumer.py", tmp]
    disk = Path(tmp, "consumed.json")

    def send(*messages):
        data = "".join(json.dumps(m) + "\n" for m in messages)
        run = subprocess.run(cmd, input=data, text=True, capture_output=True,
                             timeout=10, check=True)
        return [json.loads(line) for line in run.stdout.splitlines()]

    result = send(d1, "commit", "ack")
    print([x["event"] for x in result], result[-1]["delivery"])
    rows = json.loads(disk.read_bytes())
    print(len(rows), rows[0]["delivery"], rows[0]["outcome"])
    assert rows == [d1]
PY
```

Observed on Linux, exit 0.

```text
['staged', 'committed', 'ack'] d1
1 d1 {'reward': 0}
```

**How to judge** · Read the first number on the second line as the saved row count. The explicit zero belongs to that row.

## Case 2 crash before commit

**Question** · What if the consumer dies after staging but before commit?

**Expected behavior** · SIGKILL leaves no committed row. A new child can stage and commit the same delivery.

**Command and observed output** · Run from the repository root.

```bash
python3.12 -I - <<'PY'
import json, subprocess, sys, tempfile
from pathlib import Path

events = Path("docs/evidence/0021-async-rl-sampling/P5/events.jsonl")
lines = events.read_text().splitlines()
d1 = json.loads(lines[80])["record"]
with tempfile.TemporaryDirectory() as tmp:
    cmd = [sys.executable, "-I", "tests/extension/replay_consumer.py", tmp]
    disk = Path(tmp, "consumed.json")

    def send(*messages):
        data = "".join(json.dumps(m) + "\n" for m in messages)
        run = subprocess.run(cmd, input=data, text=True, capture_output=True,
                             timeout=10, check=True)
        return [json.loads(line) for line in run.stdout.splitlines()]

    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as child:
        for message in [d1]:
            print(json.dumps(message), file=child.stdin, flush=True)
            print(json.loads(child.stdout.readline())["event"])
        child.kill()
        status = child.wait(timeout=5)
        print("exit", status)
        assert status == -9
    rows = json.loads(disk.read_bytes()) if disk.exists() else []
    print("after crash", [r["delivery"] for r in rows])
    assert rows == []
    retry = send(d1, "commit", "ack")
    print("retry", [x["event"] for x in retry])
    rows = json.loads(disk.read_bytes())
    print("saved IDs", [r["delivery"] for r in rows])
    assert rows == [d1]
    d2 = json.loads(lines[37])["disk"][1]
    print("unread", [x["event"] for x in send(d2, "commit", "ack")])
    rows = json.loads(disk.read_bytes())
    print("final IDs", [r["delivery"] for r in rows])
    assert rows == [d1, d2]
PY
```

Observed on Linux, exit 0.

```text
staged
exit -9
after crash []
retry ['staged', 'committed', 'ack']
saved IDs ['d1']
unread ['staged', 'committed', 'ack']
final IDs ['d1', 'd2']
```

**How to judge** · The child exit of `-9` is intentional. An empty list proves the staged file did not count. The retry must add exactly one d1. The unread d2 gets its own row.

## Case 3 crash after commit

**Question** · Does a committed sample survive a crash while the next result is still unread?

**Expected behavior** · The child dies before ACK. Its replacement recognizes d1 and acknowledges it twice. Only d2 needs a new commit.

**Command and observed output** · Run from the repository root.

```bash
python3.12 -I - <<'PY'
import json, subprocess, sys, tempfile
from pathlib import Path

events = Path("docs/evidence/0021-async-rl-sampling/P5/events.jsonl")
lines = events.read_text().splitlines()
d1 = json.loads(lines[80])["record"]
with tempfile.TemporaryDirectory() as tmp:
    cmd = [sys.executable, "-I", "tests/extension/replay_consumer.py", tmp]
    disk = Path(tmp, "consumed.json")

    def send(*messages):
        data = "".join(json.dumps(m) + "\n" for m in messages)
        run = subprocess.run(cmd, input=data, text=True, capture_output=True,
                             timeout=10, check=True)
        return [json.loads(line) for line in run.stdout.splitlines()]

    d2 = json.loads(lines[37])["disk"][1]
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as child:
        for message in [d1, "commit"]:
            print(json.dumps(message), file=child.stdin, flush=True)
            print(json.loads(child.stdout.readline())["event"])
        child.kill()
        status = child.wait(timeout=5)
        print("exit", status)
        assert status == -9
    rows = json.loads(disk.read_bytes()) if disk.exists() else []
    print("after crash", [r["delivery"] for r in rows])
    assert rows == [d1]
    retry = send(d1, "ack", "ack", d2, "commit", "ack")
    for x in retry:
        print(x["event"], x.get("delivery") or x["record"]["delivery"])
    rows = json.loads(disk.read_bytes())
    print("saved IDs", [r["delivery"] for r in rows])
    assert [x["event"] for x in retry] == ["replay","ack","ack","staged","committed","ack"]
    assert rows == [d1, d2]
PY
```

Observed on Linux, exit 0.

```text
staged
committed
exit -9
after crash ['d1']
replay d1
ack d1
ack d1
staged d2
committed d2
ack d2
saved IDs ['d1', 'd2']
```

**How to judge** · Find d1 on disk before the retry. Only `d2` appears with `committed` after the crash. The driver withholds d2 until restart, so this tests the reader. A database cursor remains untested.

## Case 4 lost acknowledgment

**Question** · Does the consumer need to apply the result again if the sender loses its ACK?

**Expected behavior** · Discard the first reply after reading it. The second process returns the original record and repeats the ACK without a commit.

**Command and observed output** · Run from the repository root.

```bash
python3.12 -I - <<'PY'
import json, subprocess, sys, tempfile
from pathlib import Path

events = Path("docs/evidence/0021-async-rl-sampling/P5/events.jsonl")
lines = events.read_text().splitlines()
d1 = json.loads(lines[80])["record"]
with tempfile.TemporaryDirectory() as tmp:
    cmd = [sys.executable, "-I", "tests/extension/replay_consumer.py", tmp]
    disk = Path(tmp, "consumed.json")

    def send(*messages):
        data = "".join(json.dumps(m) + "\n" for m in messages)
        run = subprocess.run(cmd, input=data, text=True, capture_output=True,
                             timeout=10, check=True)
        return [json.loads(line) for line in run.stdout.splitlines()]

    sent = send(d1, "commit", "ack")
    print([x["event"] for x in sent], "drop", sent[-1]["delivery"])
    retry = send(d1, "ack")
    row = retry[0]["record"]
    print(retry[0]["event"], row["delivery"], row["revision"], row["loss_mask"])
    print(retry[1])
    rows = json.loads(disk.read_bytes())
    print("saved IDs", [r["delivery"] for r in rows])
    assert rows == [d1] and row == d1 and retry[1] == sent[-1]
    assert retry[0]["event"] == "replay" and retry[1]["event"] == "ack"
PY
```

Observed on Linux, exit 0.

```text
['staged', 'committed', 'ack'] drop d1
replay d1 r1 [1, 0, 0, 1]
{'event': 'ack', 'delivery': 'd1'}
saved IDs ['d1']
```

**How to judge** · The first line contains `committed`. The next child reports `replay`. The list of saved IDs contains d1 just once.

## Case 5 rescore before reconnect

**Question** · What happens when the sender adds a score while d1 still awaits acknowledgment?

**Expected behavior** · The sender pins r1 and saves a different r2 for the same text. After reconnect, the consumer must return the full r1 record before ACK.

**Command and observed output** · Run from the repository root.

```bash
python3.12 -I - <<'PY'
import json, subprocess, sys, tempfile
from pathlib import Path

events = Path("docs/evidence/0021-async-rl-sampling/P5/events.jsonl")
lines = events.read_text().splitlines()
d1 = json.loads(lines[80])["record"]
with tempfile.TemporaryDirectory() as tmp:
    cmd = [sys.executable, "-I", "tests/extension/replay_consumer.py", tmp]
    disk = Path(tmp, "consumed.json")
    import hashlib
    pinned = json.loads(json.dumps(d1))
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as child:
        for message in [d1, "commit"]:
            print(json.dumps(message), file=child.stdin, flush=True)
            print(json.loads(child.stdout.readline())["event"])
        scores = json.loads(lines[83])["fixture_rescore"]
        newer = {**d1, "revision": "r2", "score": scores["r2"]}
        print("still unacked", newer["revision"], newer["score"])
        child.stdin.close()
        assert child.wait(timeout=5) == 0
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as child:
        print(json.dumps(pinned), file=child.stdin, flush=True)
        reply = json.loads(child.stdout.readline())
        row = reply["record"]
        print(reply["event"], row["delivery"], row["revision"], row["score"])
        print(row["loss_mask"], hashlib.sha256("".join(row["tokens"]).encode()).hexdigest())
        assert row == d1 and json.loads(disk.read_bytes()) == [d1]
        print('"ack"', file=child.stdin, flush=True)
        ack = json.loads(child.stdout.readline())
        print(ack)
        assert ack == {"event":"ack", "delivery":"d1"}
PY
```

Observed on Linux, exit 0.

```text
staged
committed
still unacked r2 {'call': 'prefill-2', 'scorer': 'v104', 'logprobs': [-0.7, -0.3]}
replay d1 r1 {'call': 'prefill-1', 'scorer': 'v103', 'logprobs': [-0.2, -0.6]}
[1, 0, 0, 1] 21afd5dccbd86687006d673858e379e5a1c9b239f5928894871f169d594e53fd
{'event': 'ack', 'delivery': 'd1'}
```

**How to judge** · Compare the scorer and log probabilities for r2 and r1. The digest checks only UTF-8 text. The full record comparison also checks token IDs, origin and mask before the ACK. The sender supplies the original revision.

## Case 6 score conflict

**Question** · Can the sender replace the committed row with a new revision and scorer?

**Expected behavior** · The child must report conflict and refuse the next ACK, even after a valid replay. A subsequent exact retry can still obtain an ACK.

**Command and observed output** · Run from the repository root.

```bash
python3.12 -I - <<'PY'
import json, subprocess, sys, tempfile
from pathlib import Path

events = Path("docs/evidence/0021-async-rl-sampling/P5/events.jsonl")
lines = events.read_text().splitlines()
d1 = json.loads(lines[80])["record"]
with tempfile.TemporaryDirectory() as tmp:
    cmd = [sys.executable, "-I", "tests/extension/replay_consumer.py", tmp]
    disk = Path(tmp, "consumed.json")

    def send(*messages):
        data = "".join(json.dumps(m) + "\n" for m in messages)
        run = subprocess.run(cmd, input=data, text=True, capture_output=True,
                             timeout=10, check=True)
        return [json.loads(line) for line in run.stdout.splitlines()]

    access = send(d1, "commit")
    assert [x["event"] for x in access] == ["staged", "committed"]
    assert json.loads(disk.read_bytes()) == [d1]
    bad = {**d1, "revision":"r2", "score":json.loads(lines[83])["fixture_rescore"]["r2"]}
    print("try", bad["delivery"], bad["revision"], bad["loss_mask"])
    retry = send(d1, bad, "ack", d1, "ack")
    print([x["event"] for x in retry])
    rows = json.loads(disk.read_bytes())
    print("saved", len(rows), rows[0]["delivery"], rows[0]["revision"], rows[0]["loss_mask"])
    assert rows == [d1]
    assert [x["event"] for x in retry] == ["replay", "conflict", "refused", "replay", "ack"]
    assert retry[-1] == {"event":"ack", "delivery":"d1"}
PY
```

Observed on Linux, exit 0.

```text
try d1 r2 [1, 0, 0, 1]
['replay', 'conflict', 'refused', 'replay', 'ack']
saved 1 d1 r1 [1, 0, 0, 1]
```

**How to judge** · The middle pair must be `conflict` then `refused`. An ACK at that point would accept a changed score. The final ACK belongs to the unchanged d1.

## Case 7 mask conflict

**Question** · Can the sender replace the committed row with a changed mask for the inserted token 雪?

**Expected behavior** · The child must report conflict and refuse the next ACK, even after a valid replay. A subsequent exact retry can still obtain an ACK.

**Command and observed output** · Run from the repository root.

```bash
python3.12 -I - <<'PY'
import json, subprocess, sys, tempfile
from pathlib import Path

events = Path("docs/evidence/0021-async-rl-sampling/P5/events.jsonl")
lines = events.read_text().splitlines()
d1 = json.loads(lines[80])["record"]
with tempfile.TemporaryDirectory() as tmp:
    cmd = [sys.executable, "-I", "tests/extension/replay_consumer.py", tmp]
    disk = Path(tmp, "consumed.json")

    def send(*messages):
        data = "".join(json.dumps(m) + "\n" for m in messages)
        run = subprocess.run(cmd, input=data, text=True, capture_output=True,
                             timeout=10, check=True)
        return [json.loads(line) for line in run.stdout.splitlines()]

    access = send(d1, "commit")
    assert [x["event"] for x in access] == ["staged", "committed"]
    assert json.loads(disk.read_bytes()) == [d1]
    bad = {**d1, "loss_mask":[1, 0, 1, 1]}
    print("try", bad["delivery"], bad["revision"], bad["loss_mask"])
    retry = send(d1, bad, "ack", d1, "ack")
    print([x["event"] for x in retry])
    rows = json.loads(disk.read_bytes())
    print("saved", len(rows), rows[0]["delivery"], rows[0]["revision"], rows[0]["loss_mask"])
    assert rows == [d1]
    assert [x["event"] for x in retry] == ["replay", "conflict", "refused", "replay", "ack"]
    assert retry[-1] == {"event":"ack", "delivery":"d1"}
PY
```

Observed on Linux, exit 0.

```text
try d1 r1 [1, 0, 1, 1]
['replay', 'conflict', 'refused', 'replay', 'ack']
saved 1 d1 r1 [1, 0, 0, 1]
```

**How to judge** · The middle pair must be `conflict` then `refused`. An ACK at that point would accept a changed loss mask. The final ACK belongs to the unchanged d1.

## Case 8 replacement delivery ID

**Question** · Can the sender replace the committed row with a different delivery ID for the same requested result?

**Expected behavior** · The child must report conflict and refuse the next ACK, even after a valid replay. A subsequent exact retry can still obtain an ACK.

**Command and observed output** · Run from the repository root.

```bash
python3.12 -I - <<'PY'
import json, subprocess, sys, tempfile
from pathlib import Path

events = Path("docs/evidence/0021-async-rl-sampling/P5/events.jsonl")
lines = events.read_text().splitlines()
d1 = json.loads(lines[80])["record"]
with tempfile.TemporaryDirectory() as tmp:
    cmd = [sys.executable, "-I", "tests/extension/replay_consumer.py", tmp]
    disk = Path(tmp, "consumed.json")

    def send(*messages):
        data = "".join(json.dumps(m) + "\n" for m in messages)
        run = subprocess.run(cmd, input=data, text=True, capture_output=True,
                             timeout=10, check=True)
        return [json.loads(line) for line in run.stdout.splitlines()]

    access = send(d1, "commit")
    assert [x["event"] for x in access] == ["staged", "committed"]
    assert json.loads(disk.read_bytes()) == [d1]
    bad = {**d1, "delivery":"replacement"}
    print("try", bad["delivery"], bad["revision"], bad["loss_mask"])
    retry = send(d1, bad, "ack", d1, "ack")
    print([x["event"] for x in retry])
    rows = json.loads(disk.read_bytes())
    print("saved", len(rows), rows[0]["delivery"], rows[0]["revision"], rows[0]["loss_mask"])
    assert rows == [d1]
    assert [x["event"] for x in retry] == ["replay", "conflict", "refused", "replay", "ack"]
    assert retry[-1] == {"event":"ack", "delivery":"d1"}
PY
```

Observed on Linux, exit 0.

```text
try replacement r1 [1, 0, 0, 1]
['replay', 'conflict', 'refused', 'replay', 'ack']
saved 1 d1 r1 [1, 0, 0, 1]
```

**How to judge** · The middle pair must be `conflict` then `refused`. An ACK at that point would accept a replacement ID. The final ACK belongs to the unchanged d1.

## Case 9 separate consumers and requests

**Question** · Can independent requests and consumers receive the same result?

**Expected behavior** · Three distinct delivery IDs for the same result survive when the request or consumer changes.

**Command and observed output** · Run from the repository root.

```bash
python3.12 -I - <<'PY'
import json, subprocess, sys, tempfile
from pathlib import Path

events = Path("docs/evidence/0021-async-rl-sampling/P5/events.jsonl")
lines = events.read_text().splitlines()
d1 = json.loads(lines[80])["record"]
with tempfile.TemporaryDirectory() as tmp:
    cmd = [sys.executable, "-I", "tests/extension/replay_consumer.py", tmp]
    disk = Path(tmp, "consumed.json")

    def send(*messages):
        data = "".join(json.dumps(m) + "\n" for m in messages)
        run = subprocess.run(cmd, input=data, text=True, capture_output=True,
                             timeout=10, check=True)
        return [json.loads(line) for line in run.stdout.splitlines()]

    rows = [d1, {**d1, "delivery":"d2", "request":"another"},
            {**d1, "delivery":"d3", "consumer":"consumer-8"}]
    for row in rows:
        print(send(row, "commit", "ack")[-1])
    saved = json.loads(disk.read_bytes())
    for row in saved:
        print(row["consumer"], row["request"], row["result"], row["delivery"])
    assert saved == rows
PY
```

Observed on Linux, exit 0.

```text
{'event': 'ack', 'delivery': 'd1'}
{'event': 'ack', 'delivery': 'd2'}
{'event': 'ack', 'delivery': 'd3'}
consumer-7 fast result-1 d1
consumer-7 another result-1 d2
consumer-8 fast result-1 d3
```

**How to judge** · Compare the first two columns. The result stays fixed while the request or consumer changes. Each row has a distinct ID.

## Case 10 missing and zero rewards

**Question** · Does a missing verifier reward turn into zero after a lost ACK?

**Expected behavior** · Read three independent synthetic verifier outcomes for run-3 and result-3. Each replay must preserve both presence and value.

**Command and observed output** · Run from the repository root.

```bash
python3.12 -I - <<'PY'
import json, subprocess, sys, tempfile
from pathlib import Path

events = Path("docs/evidence/0021-async-rl-sampling/P5/events.jsonl")
lines = events.read_text().splitlines()
with tempfile.TemporaryDirectory() as tmp:
    cmd = [sys.executable, "-I", "tests/extension/replay_consumer.py", tmp]

    def send(*messages):
        data = "".join(json.dumps(m) + "\n" for m in messages)
        run = subprocess.run(cmd, input=data, text=True, capture_output=True,
                             timeout=10, check=True)
        return [json.loads(line) for line in run.stdout.splitlines()]

    for n in [38, 51, 64]:
        verifier = json.loads(lines[n])["fixture_verifier"]
        sample = json.loads(lines[n+2])["record"]
        with tempfile.TemporaryDirectory(dir=tmp) as separate:
            cmd[-1] = separate
            send(sample, "commit", "ack")
            replay = send(sample, "ack")[0]["record"]
            outcome = replay["outcome"]
            assert replay["run"] == verifier["run"] and replay["result"] == verifier["result"]
            assert ("reward" in outcome) == verifier["present"]
            assert outcome.get("reward") == verifier["value"]
            print(replay["delivery"], verifier["present"], outcome)
PY
```

Observed on Linux, exit 0.

```text
d3 True {'reward': 0.75}
d3 True {'reward': 0}
d3 False {}
```

**How to judge** · The second line has a reward key set to zero. The third has no reward key. The three runs use separate directories.
