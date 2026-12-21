# Reproduce

Run each command from the SPROUT repository root at the M1h evidence revision. The [implementation](https://github.com/RISE-X-Lab/SPROUT/commit/901d3852795a94e52b8eded739ce87d8dbea3f56) sits on [7f1227d](https://github.com/RISE-X-Lab/SPROUT/tree/7f1227d867c15722ec20c59a2a1c782c9ad57b4c). Stage 1 observations below are from 2026-12-21. The evidence commit changes documentation only.

Use a new Bash shell and an unprivileged Ubuntu 24.04 x86_64 account. Provide Git, Python 3.12 with venv, PostgreSQL runtime libraries, local Unix sockets, loopback and package sources or cached packages. The local tests use private temporary directories and isolated cluster processes. Do not point the tests at existing data or a live Podman store. Leave the A/B setting unset.

```bash
set -eu
test "$(id -u)" -ne 0
unset SPROUT_M1H_CONFIG
sandbox=$(mktemp -d)
/usr/bin/python3.12 -m venv "$sandbox/venv"
source "$sandbox/venv/bin/activate"
python3 -m pip install -e '.[harbor,dev]' -r sprout_ext/requirements.txt
(
  cd "$sandbox"
  apt-get download postgresql-16 shellcheck
  dpkg-deb -x postgresql-16_*.deb tools
  dpkg-deb -x shellcheck_*.deb tools
)
export PATH="$sandbox/tools/usr/lib/postgresql/16/bin:$sandbox/tools/usr/bin:$PATH"
mkdir "$sandbox/home"
export HOME="$sandbox/home" SPROUT_PODMAN_BIN="$sandbox/no-podman" SPROUT_PODMAN_STORE="$sandbox/no-store"
export LITELLM_LOCAL_MODEL_COST_MAP=True PYTEST_ADDOPTS=-rs
initdb --version
python3 --version
```

The runs used locally extracted PostgreSQL 16.16 and ShellCheck 0.9.0 binaries, Python 3.12.3, Harbor 0.22.0, psycopg 3.3.10, psycopg-pool 3.3.4, HTTPX 0.28.1, pytest 9.2.0, mypy 2.5.0 and Ruff 0.17.8. Archive versions may move. Use the recorded versions for comparison.

## Inputs

The three reservation tests submit the shell task as `study/root` with `openai/scripted`. Each uses real PostgreSQL over a private Unix socket, a fake Podman graph, fake btrfs, controlled space readings and a trial double. Each restores a store reading of 100 data and 20 metadata bytes. The graph has 100 data bytes. The fixture places uploads on the store. The configuration test reads only synthetic JSON. The LRU control uses M1f's temporary cache doubles.

![Local byte plan](input.svg)

Each A/B command below explicitly clears the switch. Its only stage 1 success criterion is a skip with the correct reason. The expected behavior describes what stage 2 must separately establish. No SSH, live Podman, live eviction, model request or training occurred here. See [the operator checklist](hosts.md) for future activation.

## Reading lost after pin

**Question** · Can an image pin outlive a valid capacity reading?

**Expected behavior** · The reading disappears after preparation. Admission must pause and release the pinned base before claim. A fresh reservation after recovery may run the same task once.

**Command and observed output**

```bash
python3 -m pytest -q -s -rs 'tests/extension/test_submission.py::test_m1h_reservation[after_pin]'
echo "exit=$?"
```

```text
after_pin pause=unknown filesystem or metadata queued=1 starts=0 fresh_hold=1 finished=1 released=1
.
1 passed in 1.22s
exit=0
```

**How to check** · Require queued=1 and starts=0 on refusal. Check fresh_hold=1, finished=1 and released=1. The reader verifies the task ID and one result. The test checks for leaked holds.

## One byte short

**Question** · Will the worker overbook the store?

**Expected behavior** · 59 bytes cannot cover 30 for extraction, 10 for the sandbox, 10 for uploads and the 10-byte floor. Pause before preparation. A fresh reservation after recovery may run the same task once.

**Command and observed output**

```bash
python3 -m pytest -q -s -rs 'tests/extension/test_submission.py::test_m1h_reservation[low]'
echo "exit=$?"
```

```text
low pause=store data 59 < 60 queued=1 starts=0 fresh_hold=1 finished=1 released=1
.
1 passed in 1.15s
exit=0
```

**How to check** · Require queued=1 and starts=0 on refusal. Check fresh_hold=1, finished=1 and released=1. The reader verifies the task ID and one result. The test checks for leaked holds.

## Unknown at entry

**Question** · Can a worker claim without a store reading?

**Expected behavior** · A missing store sample must pause before preparation. A fresh reservation after recovery may run the same task once.

**Command and observed output**

```bash
python3 -m pytest -q -s -rs 'tests/extension/test_submission.py::test_m1h_reservation[unknown]'
echo "exit=$?"
```

```text
unknown pause=unknown filesystem or metadata queued=1 starts=0 fresh_hold=1 finished=1 released=1
.
1 passed in 1.19s
exit=0
```

**How to check** · Require queued=1 and starts=0 on refusal. Check fresh_hold=1, finished=1 and released=1. The reader verifies the task ID and one result. The test checks for leaked holds.

## Configuration

**Question** · Can an operator target two accounts on one host and reject invalid setups offline?

**Expected behavior** · Accept distinct addresses on one host. Skip when unset. Reject duplicate targets, a relative store, an option-like target, a network database address, missing owner approval, a floating tag and duplicate image digests.

**Command and observed output**

```bash
python3 -m pytest -q -s -rs tests/extension/test_submission.py::test_m1h_configuration
echo "exit=$?"
```

```text
off=skip same_host_accounts=accepted invalid_configs=7 rejected connections=0
.
1 passed in 0.21s
exit=0
```

**How to check** · Look for seven rejections, an accepted pair, an unset skip and zero connections. No SSH command is part of this test.

## Idle cache control

**Question** · What can the existing M1f owner release?

**Expected behavior** · Select the least recently used eligible object f. Keep pinned a, referenced b, container image c, input d and recently used e.

**Command and observed output**

```bash
python3 -m pytest -q -s -rs tests/extension/test_capacity.py::test_lru
echo "exit=$?"
```

```text
bases=abcdef touch=e pinned=a referenced=b container=c input=d LRU=f
free=69 after-base=79 after-image=10000 bases=abcde admitted
unchanged live retained input trial upload
.
1 passed in 0.48s
exit=0
```

**How to check** · Check abcde remain, all five protected payloads match and the new reservation succeeds. This separate baseline control uses simulated inventory.

## C1 B only

**Question** · Is this case disabled by default? Can B recover the verified input after the submitter exits?

**Expected behavior** · Stage 1 must skip. Stage 2 only · Reject a wrong graph with no lease or dispatch. Use the same queued task on B, compare the digest, execute once and reopen the sealed reward.

**Command and observed output**

```bash
env -u SPROUT_M1H_CONFIG python3 -m pytest -q -s -rs tests/extension/test_submission.py::test_m1h_live_pickup
echo "exit=$?"
```

```text
s
=========================== short test summary info ============================
SKIPPED [1] tests/extension/hosts.py:64: M1h live A/B disabled (SPROUT_M1H_CONFIG unset)
1 skipped in 0.21s
exit=0
```

**How to check** · Require one skip naming the unset switch. Exit 0 with this skip gives no live evidence. Stage 2 requires all observations above and zero skips.

## C1 two claims

**Question** · Is this case disabled by default? Can both prepared workers own the same root?

**Expected behavior** · Stage 1 must skip. Stage 2 only · Synchronize after preparation. Check both claim receipts against one recorded owner and lease interval, one trial, two scripted chat requests and one sealed result.

**Command and observed output**

```bash
env -u SPROUT_M1H_CONFIG python3 -m pytest -q -s -rs tests/extension/test_submission.py::test_m1h_live_race
echo "exit=$?"
```

```text
s
=========================== short test summary info ============================
SKIPPED [1] tests/extension/hosts.py:64: M1h live A/B disabled (SPROUT_M1H_CONFIG unset)
1 skipped in 0.21s
exit=0
```

**How to check** · Require one skip naming the unset switch. Exit 0 with this skip gives no live evidence. Stage 2 requires all observations above and zero skips.

## C2 A registry

**Question** · Is this case disabled by default? Can A recover from denied access as the sole cold candidate?

**Expected behavior** · Stage 1 must skip. Stage 2 only · Require an uncached pinned image, explicit registry denial, account recovery instructions and a queued task. Switch to the authorized wrapper and retry preparation through Worker. Verify digest, platform, base and reward.

**Command and observed output**

```bash
env -u SPROUT_M1H_CONFIG python3 -m pytest -q -s -rs 'tests/extension/test_cache.py::test_m1h_live_denial[A]'
echo "exit=$?"
```

```text
s
=========================== short test summary info ============================
SKIPPED [1] tests/extension/hosts.py:64: M1h live A/B disabled (SPROUT_M1H_CONFIG unset)
1 skipped in 0.18s
exit=0
```

**How to check** · Require one skip naming the unset switch. Exit 0 with this skip gives no live evidence. Stage 2 requires all observations above and zero skips.

## C2 B registry

**Question** · Is this case disabled by default? Can B recover from denied access as the sole cold candidate?

**Expected behavior** · Stage 1 must skip. Stage 2 only · Require an uncached pinned image, explicit registry denial, account recovery instructions and a queued task. Switch to the authorized wrapper and retry preparation through Worker. Verify digest, platform, base and reward.

**Command and observed output**

```bash
env -u SPROUT_M1H_CONFIG python3 -m pytest -q -s -rs 'tests/extension/test_cache.py::test_m1h_live_denial[B]'
echo "exit=$?"
```

```text
s
=========================== short test summary info ============================
SKIPPED [1] tests/extension/hosts.py:64: M1h live A/B disabled (SPROUT_M1H_CONFIG unset)
1 skipped in 0.18s
exit=0
```

**How to check** · Require one skip naming the unset switch. Exit 0 with this skip gives no live evidence. Stage 2 requires all observations above and zero skips.

## C2 A warm declared image

**Question** · Is this case disabled by default? Does idle A with the declared image beat the older cold candidate?

**Expected behavior** · Stage 1 must skip. Stage 2 only · Record both inventories, decision and overlay proof. Match pinned platform, image ID and read-only bases on both accounts. Evict the approved base, recheck both inventories and treat an aged success as unknown.

**Command and observed output**

```bash
env -u SPROUT_M1H_CONFIG python3 -m pytest -q -s -rs 'tests/extension/test_cache.py::test_m1h_live_placement[A-declared]'
echo "exit=$?"
```

```text
s
=========================== short test summary info ============================
SKIPPED [1] tests/extension/hosts.py:64: M1h live A/B disabled (SPROUT_M1H_CONFIG unset)
1 skipped in 0.18s
exit=0
```

**How to check** · Require one skip naming the unset switch. Exit 0 with this skip gives no live evidence. Stage 2 requires all observations above and zero skips.

## C2 A warm Dockerfile only

**Question** · Is this case disabled by default? Does idle A with the Dockerfile only beat the older cold candidate?

**Expected behavior** · Stage 1 must skip. Stage 2 only · Record both inventories, decision and overlay proof. Match pinned platform, image ID and read-only bases on both accounts. Evict the approved base, recheck both inventories and treat an aged success as unknown.

**Command and observed output**

```bash
env -u SPROUT_M1H_CONFIG python3 -m pytest -q -s -rs 'tests/extension/test_cache.py::test_m1h_live_placement[A-dockerfile]'
echo "exit=$?"
```

```text
s
=========================== short test summary info ============================
SKIPPED [1] tests/extension/hosts.py:64: M1h live A/B disabled (SPROUT_M1H_CONFIG unset)
1 skipped in 0.18s
exit=0
```

**How to check** · Require one skip naming the unset switch. Exit 0 with this skip gives no live evidence. Stage 2 requires all observations above and zero skips.

## C2 B warm declared image

**Question** · Is this case disabled by default? Does idle B with the declared image beat the older cold candidate?

**Expected behavior** · Stage 1 must skip. Stage 2 only · Record both inventories, decision and overlay proof. Match pinned platform, image ID and read-only bases on both accounts. Evict the approved base, recheck both inventories and treat an aged success as unknown.

**Command and observed output**

```bash
env -u SPROUT_M1H_CONFIG python3 -m pytest -q -s -rs 'tests/extension/test_cache.py::test_m1h_live_placement[B-declared]'
echo "exit=$?"
```

```text
s
=========================== short test summary info ============================
SKIPPED [1] tests/extension/hosts.py:64: M1h live A/B disabled (SPROUT_M1H_CONFIG unset)
1 skipped in 0.18s
exit=0
```

**How to check** · Require one skip naming the unset switch. Exit 0 with this skip gives no live evidence. Stage 2 requires all observations above and zero skips.

## C2 B warm Dockerfile only

**Question** · Is this case disabled by default? Does idle B with the Dockerfile only beat the older cold candidate?

**Expected behavior** · Stage 1 must skip. Stage 2 only · Record both inventories, decision and overlay proof. Match pinned platform, image ID and read-only bases on both accounts. Evict the approved base, recheck both inventories and treat an aged success as unknown.

**Command and observed output**

```bash
env -u SPROUT_M1H_CONFIG python3 -m pytest -q -s -rs 'tests/extension/test_cache.py::test_m1h_live_placement[B-dockerfile]'
echo "exit=$?"
```

```text
s
=========================== short test summary info ============================
SKIPPED [1] tests/extension/hosts.py:64: M1h live A/B disabled (SPROUT_M1H_CONFIG unset)
1 skipped in 0.18s
exit=0
```

**How to check** · Require one skip naming the unset switch. Exit 0 with this skip gives no live evidence. Stage 2 requires all observations above and zero skips.

## C3 A contention

**Question** · Is this case disabled by default? Do warm-up and execution on A share the same preparation?

**Expected behavior** · Stage 1 must skip. Stage 2 only · Race three processes with two cold images and one pull slot. Require one pull and export per image, peak one, no unfinished pulls and one durable result.

**Command and observed output**

```bash
env -u SPROUT_M1H_CONFIG python3 -m pytest -q -s -rs 'tests/extension/test_capacity.py::test_m1h_live_overlap[A]'
echo "exit=$?"
```

```text
s
=========================== short test summary info ============================
SKIPPED [1] tests/extension/hosts.py:64: M1h live A/B disabled (SPROUT_M1H_CONFIG unset)
1 skipped in 0.18s
exit=0
```

**How to check** · Require one skip naming the unset switch. Exit 0 with this skip gives no live evidence. Stage 2 requires all observations above and zero skips.

## C3 B contention

**Question** · Is this case disabled by default? Do warm-up and execution on B share the same preparation?

**Expected behavior** · Stage 1 must skip. Stage 2 only · Race three processes with two cold images and one pull slot. Require one pull and export per image, peak one, no unfinished pulls and one durable result.

**Command and observed output**

```bash
env -u SPROUT_M1H_CONFIG python3 -m pytest -q -s -rs 'tests/extension/test_capacity.py::test_m1h_live_overlap[B]'
echo "exit=$?"
```

```text
s
=========================== short test summary info ============================
SKIPPED [1] tests/extension/hosts.py:64: M1h live A/B disabled (SPROUT_M1H_CONFIG unset)
1 skipped in 0.18s
exit=0
```

**How to check** · Require one skip naming the unset switch. Exit 0 with this skip gives no live evidence. Stage 2 requires all observations above and zero skips.

## C3 A pressure

**Question** · Is this case disabled by default? Can A pause and recover without losing protected objects?

**Expected behavior** · Stage 1 must skip. Stage 2 only · Refuse an unavailable upload reading and oversized growth. Confirm no claim. Veto cleanup, then allow only the idle base. Compare the running sandbox, retained snapshot and protected files. Retry with a fresh reservation.

**Command and observed output**

```bash
env -u SPROUT_M1H_CONFIG python3 -m pytest -q -s -rs 'tests/extension/test_capacity.py::test_m1h_live_pressure[A]'
echo "exit=$?"
```

```text
s
=========================== short test summary info ============================
SKIPPED [1] tests/extension/hosts.py:64: M1h live A/B disabled (SPROUT_M1H_CONFIG unset)
1 skipped in 0.18s
exit=0
```

**How to check** · Require one skip naming the unset switch. Exit 0 with this skip gives no live evidence. Stage 2 requires all observations above and zero skips.

## C3 B pressure

**Question** · Is this case disabled by default? Can B pause and recover without losing protected objects?

**Expected behavior** · Stage 1 must skip. Stage 2 only · Refuse an unavailable upload reading and oversized growth. Confirm no claim. Veto cleanup, then allow only the idle base. Compare the running sandbox, retained snapshot and protected files. Retry with a fresh reservation.

**Command and observed output**

```bash
env -u SPROUT_M1H_CONFIG python3 -m pytest -q -s -rs 'tests/extension/test_capacity.py::test_m1h_live_pressure[B]'
echo "exit=$?"
```

```text
s
=========================== short test summary info ============================
SKIPPED [1] tests/extension/hosts.py:64: M1h live A/B disabled (SPROUT_M1H_CONFIG unset)
1 skipped in 0.17s
exit=0
```

**How to check** · Require one skip naming the unset switch. Exit 0 with this skip gives no live evidence. Stage 2 requires all observations above and zero skips.
