# UC-8 consumer recovery and replay

The [P5 consumer](../../../../tests/extension/replay_consumer.py) ran in separate Python processes on one Linux host. The [driver](../../../../tests/extension/test_consumer_replay.py) supplied synthetic deliveries over pipes. It read the committed file independently after each interruption.

[Accepted ADR-0021](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md) extends [ADR-0019 C10](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md#L116). The run used [d62f6ae](https://github.com/RISE-X-Lab/SPROUT/tree/d62f6aec76d5591047dafafbc4066bd52ae24ec5) on Extension base `81bcc6480f3334a5937fc3e1c2a22c806893273a`. Only evidence follows that test revision.

## Replay the cases

Use a clean checkout at the test revision with Python 3.12 and the repository's development dependencies. Run these commands at the repository root. The focused suite needs no service, accounts, GPU or model calls.

```sh
python3 -m pytest -q -rs -m "not slow" tests/extension/test_consumer_replay.py
python3 -m pytest -v -s -rs tests/extension/test_consumer_replay.py
```

The verbose run shows each process ID, exit status, delivery, ACK and disk read. Each case starts with a fresh directory. Join [the captured events](events.jsonl) by case first, then by experiment, search, consumer, request and result. The driver adds the process ID to each reply. The capture adds the pytest case name to each JSON line and removes JSON whitespace. All text, scores and IDs in the deliveries are synthetic. Process IDs and times vary.

## What to check

| UC-8 case | Observed in the consumer | Controlled input |
| --- | --- | --- |
| [C11 interruptions](../../../../tests/extension/test_consumer_replay.py#L75) · [events 1 to 38](events.jsonl#L1-L38) | SIGKILL before commit left an empty sink. SIGKILL after commit left one `d1`. Each replacement process ended with one `d1` and one `d2`. Both ACKs for `d1` carried the same ID. | The driver kept both results outstanding until ACK. It withheld `d2` until restart. |
| [C10 lost ACK](../../../../tests/extension/test_consumer_replay.py#L107) · [events 39 to 77](events.jsonl#L39-L77) | Across three independent runs, `run-3/result-3` kept 0.75, explicit 0 and an absent reward respectively. Each replacement emitted the same ACK for `d3`. Each disk read showed one effect. | A fixture supplied verifier values. The driver dropped the first ACK and resent the result. |
| [C17 rescore](../../../../tests/extension/test_consumer_replay.py#L143) · [events 78 to 93](events.jsonl#L78-L93) | Before ACK, processes 263067 and 263069 reported identical `d1/r1`, scorer `v103`, scores `[-0.2,-0.6]`, content digest and mask `[1,0,0,1]`. The space and 雪 retained inserted provenance and no generating policy. | While `d1` was outstanding the driver added `r2` with scorer `v104` and scores `[-0.7,-0.3]` for the same tokens. Its poll fixture pinned the first revision. |
| [C17 conflict checks](../../../../tests/extension/test_consumer_replay.py#L193) · [events 94 to 139](events.jsonl#L94-L139) | The consumer refused ACK for all 11 altered replays. A subsequent unchanged delivery still received its ACK. | Change one field at a time, including the ID, revision, scorer, token order, bytes, provenance, scores and mask. |
| [C10 scope](../../../../tests/extension/test_consumer_replay.py#L223) · [events 140 to 151](events.jsonl#L140-L151) | Another request or consumer could consume the same result independently. | Three scoped deliveries shared `run-1/result-1`. |

The sink has one writer at a time. Its only effect is a row in `consumed.json`. The consumer flushes and syncs a staged snapshot, replaces the file and syncs its directory before accepting an ACK command. A restart ignores any uncommitted staging file. The comparison covers the whole JSON record. A conflicting ID or payload cannot replace an existing row.

## Verification limits

- C10 still needs a real verifier, accepted lineage, work and retry counts, and a late cost correction against the ledger.
- C11 still needs the PostgreSQL Run Store, four submitters, leases, service restart, cursor recovery and a held rollout. The fixture controls outstanding results and ACK handling. No PostgreSQL version, layout or restore point applies to this run.
- C17 still needs a real engine, weight and tokenizer evidence, prompt alignment, fork and missing-version checks, billing and live source replay. The test supplies the per-token mask.
- The joint run with a training consumer remains open. A committed row says nothing about how many optimizer updates ran. No training loop ran here.

## Repository checks

[Commands, versions, times and output](checks.txt) use host alias A. All ordering comes from pipe exchanges and process exits on that host. Wall-clock uncertainty was unmeasured. Local paths are redacted.

Use Ubuntu 24.04 ShellCheck 0.9.0 on PATH as in [M1b](../../0019-extension-multi-host-experiments/M1b/README.md). The separate ShellCheck 0.12.0 run failed with identical output on the base and P5. Compare the scripts with `git diff --exit-code 81bcc64 d62f6ae -- ops/btrfs_store.sh ops/setup_podman.sh`.

```sh
export SPROUT_PODMAN_STORE="$(mktemp -d)/no-live-store"
export PYTEST_ADDOPTS=-rs PYTHONUTF8=1
./gate/run.sh
python3 -m pytest -q
python3 ops/contracts/ci_check.py --slot harbor
```

All eight focused cases passed on the working branch and a clean clone. The full run passed 813 tests. All 69 skips required a live btrfs store. Harbor emitted 76 warnings about the deprecated `Task.checksum`. All 100 Harbor contract checks passed.
