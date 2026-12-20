# UC-8 consumer recovery and replay

## What Changed

A training worker can stop after saving a sample but before the sender receives its acknowledgment (ACK). Should the sender retry? **Resend the original delivery. If it matches the saved row, the consumer repeats the ACK without adding another row.**

Before #28, researchers had no local Extension test that showed which sample survived a process crash. P5 adds a [consumer subprocess](../../../../tests/extension/replay_consumer.py) and [replay tests](../../../../tests/extension/test_consumer_replay.py). The Quick Demo runs the consumer over standard input. It shows whether a fresh process can recognize the delivery after an ACK goes missing. A changed score or mask produces `conflict`, then `refused` if the sender asks for an ACK.

This revision adds an illustrated guide and independent commands. The consumer stands in for the training process. No public training API, policy filtering or optimizer step runs here.

### Invariants

1. **I1 · Commit.** Save the delivery ID and sample together. Ignore staging files on restart.
2. **I2 · Retry.** Keep one row per experiment, search, consumer, request and accepted result. A matching retry can repeat the ACK.
3. **I3 · Original record.** Return the saved revision, token content, scores, origins and loss mask on an exact replay.
4. **I4 · Conflict.** A changed record with the same delivery ID or requested result cannot replace the original or receive an ACK.

### Which results survive a crash?

![Before commit retry d1. After commit replay d1. Recover unread d2 in either case.](crash-recovery.svg)

### Where does the consumer run?

![Target Run Store and trainer around the controlled sender and real local consumer](runstore-to-trainer.svg)

The sender supplies synthetic results. The consumer stores committed rows in a local file. PostgreSQL recovery, engine calls and training remain outside this exercise. Counting one saved row cannot establish one optimizer update.

## Quick Demo

Run the block from the SPROUT repository root in Bash on Linux with Python 3.12. No package installation, service, credentials or model calls are needed. Use the checkout containing this guide. The demo reads the synthetic `record` from line 81 of [events.jsonl](events.jsonl). The sender reads the new file directly after both children exit.

![Input d1 has token IDs 10, 20, 21 and 11. The space and 雪 stay masked.](input-layout.svg)

The first child saves `d1`. The sender drops its ACK and sends the same message to a new child. Both children use one fresh temporary directory.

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

**Observed output** · Exit 0 on Ubuntu 24.04.4 with Python 3.12.3. The `<-- new:` notes are annotations. The command prints selected fields. ID means identifier. Here `d1` identifies the delivery and `r1` identifies its score revision.

```text
['staged', 'committed', 'ack'] drop d1  <-- new: commit before the sender loses the ACK
replay d1 r1 [1, 0, 0, 1]  <-- new: retry returns the original revision and mask
{'event': 'ack', 'delivery': 'd1'}  <-- new: the second child repeats the ACK
saved IDs ['d1']  <-- new: one row remains after two transfers
```

Look for `replay` on the second transfer and only one `d1` in the saved IDs. A second commit or a duplicate row fails this check. The two zeros in the mask keep the inserted space and 雪 out of the loss. The sender supplies that mask.

## Verification

[Reproduce each case independently](verification.md). Every row links to one command with its own inputs, expected behavior, captured output and interpretation.

| Case | Invariant | Observed signal |
| --- | --- | --- |
| [1. Normal delivery](verification.md#case-1-normal-delivery) | I1 | One saved d1 |
| [2. Crash before commit](verification.md#case-2-crash-before-commit) | I1 | Empty, then d1 before d2 |
| [3. Crash after commit](verification.md#case-3-crash-after-commit) | I1, I2 | Replay d1, recover d2 |
| [4. Lost acknowledgment](verification.md#case-4-lost-acknowledgment) | I2 | Same ACK, one row |
| [5. Rescore before reconnect](verification.md#case-5-rescore-before-reconnect) | I3 | r1 survives r2 |
| [6. Score conflict](verification.md#case-6-score-conflict) | I4 | Conflict, ACK refused |
| [7. Mask conflict](verification.md#case-7-mask-conflict) | I4 | Conflict, ACK refused |
| [8. Replacement delivery ID](verification.md#case-8-replacement-delivery-id) | I4 | Conflict, ACK refused |
| [9. Separate consumers and requests](verification.md#case-9-separate-consumers-and-requests) | I2 | Three distinct rows |
| [10. Missing and zero rewards](verification.md#case-10-missing-and-zero-rewards) | I1, I2 | Absent stays absent |

## Progress

- [x] Reproduce crashes before and after commit, lost and repeated ACKs, unread results and distinct consumer requests.
- [x] Compare replay with the first delivery after a controlled rescore. Reject changed scores, masks and replacement IDs.
- [x] Run all ten isolated commands and the Quick Demo. The [original event log](events.jsonl) and [earlier check output](checks.txt) document the earlier test run.
- [ ] Live validation still needs the PostgreSQL Run Store, actual engine and verifier records, costs and a participating trainer. The controlled sender pins the first revision in Case 5. Production replay remains unverified.

[Accepted ADR-0021](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md) extends [ADR-0019 C10](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md#L116) with C11 and C17 for UC-8.
