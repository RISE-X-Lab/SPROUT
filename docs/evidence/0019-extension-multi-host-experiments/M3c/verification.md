## Reproduce

Use the repository root at the PR revision. [28dbebc](https://github.com/RISE-X-Lab/SPROUT/commit/28dbebc3027da451feadb5263289865bcb59b341) is the tested implementation. The evidence commit changes documentation only. The local cases used Python 3.13.13. The live run used Python 3.12.16 and rootless Podman 6.1.3. Both used PostgreSQL 16.16, pytest 9.2.0, Harbor 0.22.0, HTTPX 0.28.1 and psycopg 3.3.10.

Use a nonprivileged shell with PostgreSQL server tools on PATH. Prepare a private virtual environment outside the repository.

```bash
python3 -m venv ../m3c-venv
. ../m3c-venv/bin/activate
python3 -m pip install -e '.[harbor,dev]' -r sprout_ext/requirements.txt
export LITELLM_LOCAL_MODEL_COST_MAP=True
unset SPROUT_M1H_CONFIG
command -v initdb pg_ctl
```

The [cluster fixture](../../../../tests/extension/conftest.py) creates a fresh Unix-socket database per invocation. The first three examples use the external WSGI application in process. Their inputs are a frozen shell task, scripted journals and synthetic receipts. The next three use the existing M3b database fixtures to isolate reward semantics. The last example drives the complete HTTPS path from separate consumer processes.

Require one pass, zero failures, errors or skips and exit 0 per command. The excerpts omit setup diagnostics. The harness appends exit status. IDs and elapsed times vary. All amounts are simulated USD. No model credentials are needed.

### Live prerequisites

Use one disposable worker on one machine. Follow [isolation](../M1h/hosts.md#isolation) and [configuration](../M1h/hosts.md#configuration) with just the case name `external`. Use fresh empty directories, a private Podman wrapper and graph, a btrfs store separate from the Run Store, two local OCI layouts, and a private PostgreSQL cluster with TCP disabled. Set `LIVE_CONFIG` to the absolute path of that configuration outside the repository. Allow package installation for OpenHands, local scripted traffic and OpenSSL for a disposable TLS certificate.

The consumer fixture starts a second private database for its own decisions. Keep socket paths short. Give each round its own configuration, graph, store, locks and database. Confirm both databases stop, check that the dedicated graph has no containers and remove only that round’s subvolumes, images and directories. Never prune shared storage.

## Batch rollback and replay

**Question** — What survives a bad selection or a concurrent request replay?

**Expected** — Roll back an invalid second selection. Four concurrent copies of a valid two-task request return the same two handles. Changes to parameters, outputs or tasks under that key must return 409.

**Run** — Execute from the repository root.

```bash
python3 -m pytest -q -s tests/extension/test_sampling.py::test_external_atomic
```

```text
rollback=complete concurrent=4 tasks=2 decisions=1 requests=2 calls=0 changed=409
.
1 passed in 1.05s
exit=0
```

**Interpretation** — The three counts are two new tasks, one strategy decision and two requested sample slots. Check that submitting the batch made zero calls.

## Search isolation

**Question** — Can one credential read, request a sample from or select a sibling result?

**Expected** — Return 403 for sibling data and 404 for experiment routes. An internal session must also fail as an external credential. The shared ancestor remains visible.

**Run** — Execute from the repository root.

```bash
python3 -m pytest -q -s tests/extension/test_sampling.py::test_external_scope
```

```text
sibling read,poll,parent,ack=403 coordinator routes=404 frozen=1
.
1 passed in 1.07s
exit=0
```

**Interpretation** — The assertions try both a substituted search and the correct search with a foreign result ID. They check the history reader independently and verify the frozen member remains accessible.

## Retry and acknowledgment

**Question** — Can the old generation win or a sibling confirm the new delivery?

**Expected** — The returned first lease permits one retry. Generation two wins with reward zero. Archive the old result, replay the winning ID, deny the sibling acknowledgment and accept duplicate confirmations.

**Run** — Execute from the repository root.

```bash
python3 -m pytest -q -s tests/extension/test_sampling.py::test_external_delivery
```

```text
retry=2 late=archive new_tasks=0 decisions=0 reward=0 present=true replay=same cross_ack=403 ack=2
.
1 passed in 1.19s
exit=0
```

**Interpretation** — Zero must have a true presence flag. Compare task and decision counts before and after retry. The cross-search confirmation must fail with 403.

## Nonzero reward

**Question** — Does the consumer see the verifier’s nonzero reward again on replay?

**Expected** — Match reward 1 with presence true on the original and redelivered item.

**Run** — Execute from the repository root.

```bash
python3 -m pytest -q -s 'tests/extension/test_sampling.py::test_verifier[one]'
```

```text
verifier={'reward': 1} received=1 present=True paired=2 queue=1
.
1 passed in 1.20s
exit=0
```

**Interpretation** — Both pairings check the selected result and run IDs. There must be one durable queue entry.

## Explicit zero

**Question** — Does the consumer distinguish zero from a missing reward?

**Expected** — Preserve the numeric zero and its true presence flag twice.

**Run** — Execute from the repository root.

```bash
python3 -m pytest -q -s 'tests/extension/test_sampling.py::test_verifier[zero]'
```

```text
verifier={'reward': 0} received=0 present=True paired=2 queue=1
.
1 passed in 1.21s
exit=0
```

**Interpretation** — The fixture compares the verifier map as well as the scalar. One queued decision survives redelivery.

## Absent reward

**Question** — What happens when the verifier did not return a reward?

**Expected** — Preserve absence, including on replay. Never substitute zero.

**Run** — Execute from the repository root.

```bash
python3 -m pytest -q -s 'tests/extension/test_sampling.py::test_verifier[missing]'
```

```text
verifier=None received=None present=False paired=2 queue=1
.
1 passed in 1.20s
exit=0
```

**Interpretation** — The presence flag must be false and the scalar absent. The second observation must reuse the queued item.

## Live disconnect and recovery

**Question** — Can a strategy disconnect during a forward and still recover all accepted work without an extra decision or a second consumption?

**Expected** — Continue the actual root at step 1 and compare two strategies. The external consumer exits during the first forward for B. A controlled handback permits generation two. Only the winner may deliver. Withhold the winner first for a missing middle chunk, then for a missing tail. After restoring both, replay the same decision, item and acknowledgment. All four explicit tasks must reach the consumer once.

**Run** — With the live prerequisites above, execute once for each independently prepared round.

```bash
SPROUT_M1H_CONFIG="$LIVE_CONFIG" python3 -u -m pytest -q -s -rs --disable-warnings --tb=short tests/extension -k m3c_live_external
```

Round one

```text
C10 accepted root 6a4674f2015b 4868d0190bb4 delivery 24a201bf9bfe441098cc56bd842d6d6d ack=1
C10 accepted continue ec4a8390a364 5550878b77c4 delivery facab34f1efe406085ca6fb07cc900a5 ack=1
C9 continue 6a4674f2015b step=1 child ec4a8390a364 available=0.97->0.95
C10 submit 6f942c7d7010 compare parent 6a4674f2015b step=1 handle 5bc0e61613f4
C10 accepted compare 836dc3e52e3c a11f619a1a13 delivery ac0a36c46f964c69988adb08d28625ef ack=1
C10 submit 6b3fcc1568b8 compare parent 6a4674f2015b step=1 handle d46e7c7fb5a6
C10 consumer_exit=0 first_forward=1 work=active
C10 disconnected counts (5, 4, 4) (5, 4, 4) new_tasks=0 new_decisions=0
C6 late b4c189620a83 archived=1 winner ad0526cfc0d8 generation=2
C8 missing 5 of 10 deliveries=0
C8 missing 10 of 10 deliveries=0
C10 requested=4 delivered=4 applied=4 late=0 lost_ack_reply=1
C10 consumer C01 run a03a66f67f19 delivery 188324da6cee4050922a1733d7fc147f verifier=1 received=1 present=true calls=3 replay=same applied=1 ack=2 pending=0
C9 frozen=2 allowance=0.80 each sibling read,poll,ack=403 shared=0.05 A=0.02 B=0.04 SQL=0.11
1 passed, 501 deselected, 5 warnings in 160.92s (0:02:40)
exit=0
```

Round two

```text
C10 accepted root 37cc8e294089 5845252b7542 delivery 3668f5f9e48649c28bbf9b580a51d05a ack=1
C10 accepted continue b43abdfc1154 4de15965f9de delivery bb688839d5c64ecc866a0cf9da419eae ack=1
C9 continue 37cc8e294089 step=1 child b43abdfc1154 available=0.97->0.95
C10 submit 760ef983c1ed compare parent 37cc8e294089 step=1 handle 8f3313c9dd13
C10 accepted compare b639c8e51980 0757a0c66fa3 delivery 09a0cd5582bc412ca6e5ea58c70092b7 ack=1
C10 submit 757ff809e4a4 compare parent 37cc8e294089 step=1 handle 2d71b436e40a
C10 consumer_exit=0 first_forward=1 work=active
C10 disconnected counts (5, 4, 4) (5, 4, 4) new_tasks=0 new_decisions=0
C6 late 750b8b4198ec archived=1 winner f640f97472df generation=2
C8 missing 5 of 10 deliveries=0
C8 missing 10 of 10 deliveries=0
C10 requested=4 delivered=4 applied=4 late=0 lost_ack_reply=1
C10 consumer C01 run 63ea3d3723ae delivery 881d9e3d36bb4012a319b758614f42a3 verifier=1 received=1 present=true calls=3 replay=same applied=1 ack=2 pending=0
C9 frozen=2 allowance=0.80 each sibling read,poll,ack=403 shared=0.05 A=0.02 B=0.04 SQL=0.11
1 passed, 501 deselected, 5 warnings in 161.10s (0:02:41)
exit=0
```

**Interpretation** — Compare the two count triples for submitted tasks, strategy decisions and sample requests. The fifth task is the fixture’s input template. No new decision appears while the consumer is away. C01 is the anonymized consumer ID. The first receipt reply is discarded before local acknowledgment storage. A second acknowledgment closes the same item. The consumer database must contain exactly the root, continuation, A and winning B results with no pending receipt. The SQL total counts the shared calls once and both B attempts. See the [transcripts](transcripts.txt) for request handles, run IDs, timing and ledger checks.
