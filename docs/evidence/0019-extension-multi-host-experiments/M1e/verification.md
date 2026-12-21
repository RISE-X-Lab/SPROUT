# Reproduce

Use a checkout of PR #26 on Ubuntu 24.04 x86_64. Run each command from the repository root as an unprivileged user. The [tested implementation](https://github.com/RISE-X-Lab/SPROUT/tree/6d5a31617b235e54c6edeb080fb4ea01d8b68e51) includes [#30](https://github.com/RISE-X-Lab/SPROUT/commit/8cb930fb800b97db97cd476790ebbe98d385819b). Later documentation commits leave the tested sources unchanged.

Use Bash, Git, Python 3.12 with venv, PostgreSQL runtime libraries, Ubuntu package indexes and package download access. Create a fresh private directory. Stop on setup errors. Keep the same environment for each independent command.

```bash
test "$(id -u)" -ne 0
git diff --exit-code 6d5a31617b235e54c6edeb080fb4ea01d8b68e51 -- sprout_ext tests/extension
work=$(mktemp -d)
/usr/bin/python3.12 -m venv "$work/venv"
source "$work/venv/bin/activate"
python3 -m pip install -e '.[harbor,dev]' -r sprout_ext/requirements.txt
(
  cd "$work" || exit 1
  apt-get download postgresql-16 shellcheck
  dpkg-deb -x postgresql-16_*.deb tools
  dpkg-deb -x shellcheck_*.deb tools
)
mkdir "$work/home"
export PATH="$work/tools/usr/lib/postgresql/16/bin:$work/tools/usr/bin:$PATH"
export HOME="$work/home" SPROUT_PODMAN_BIN="$work/no-bin" SPROUT_PODMAN_STORE="$work/no-store"
export LITELLM_LOCAL_MODEL_COST_MAP=True PYTEST_ADDOPTS=-rs
initdb --version
pg_ctl --version
```

Measured on 2026-12-21 with Ubuntu 24.04.4, Python 3.12.3, PostgreSQL 16.16, psycopg and psycopg-binary 3.3.10, psycopg-pool 3.3.4, Harbor 0.22.0, HTTPX 0.28.1, pytest 9.2.0, mypy 2.5.0, Ruff 0.17.8 and ShellCheck 0.9.0. The task venv retained its original editable install. Server tools and ShellCheck were extracted locally.

[Cache cases](../../../../tests/extension/test_cache.py) use temporary files. The fake mirror-wrapper returns a synthetic Python image on linux/amd64. Its digest is 64 a characters. Its image ID is 64 b characters. The fake btrfs command records the read-only flag. Core PodmanPool publishes real sidecar files in the temporary tree. No container runs. Overlay checks read the staged COPY and RUN instructions. They do not execute them.

[PostgreSQL fixtures](../../../../tests/extension/conftest.py) start one private cluster per database case with TCP disabled. Each case submits the [shell task](../../../../tests/fixtures/harbor/shell-task) as study/root with openai/scripted. Worker and submitter sessions use disposable secrets. Capacity and budget checks use fixture approvals. The task and bundle identifiers show eight hex digits. IDs and timings vary. Every case requires one pass, exit 0 and no skip.

![Fixture fields](input.svg)

## Declared image

**Question** · Which image warms without a Dockerfile?

**Expected** · Use the declared Python pin for both contexts.

**Command and observation**

```bash
python3 -m pytest -q -s 'tests/extension/test_cache.py::test_selected_bases_and_replay[declared]'
echo "exit=$?"
```
```text
declared sha256:e2e6833e54b853a1aeab82e9f6083b0d68513fb0bfe88be20381542ebe5df8fb ready, replay False
.
1 passed in 0.35s
exit=0
```

**Interpretation** · ready and replay False show one verified base with no overlay.

## Matching overlay

**Question** · Does a matching FROM retain COPY and RUN?

**Expected** · Prepare one base and keep both instructions.

**Command and observation**

```bash
python3 -m pytest -q -s 'tests/extension/test_cache.py::test_selected_bases_and_replay[matching]'
echo "exit=$?"
```
```text
matching sha256:bf24a488800a727148da320e86a4d1c3880c0a2870746e5003ce091e9623fdcc ready, replay True
.
1 passed in 0.33s
exit=0
```

**Interpretation** · replay True accompanies assertions on the staged path and cat /data command.

## Different build image

**Question** · Does a builder FROM replace the runtime image?

**Expected** · Keep the declared Python pin and ignore builder instructions.

**Command and observation**

```bash
python3 -m pytest -q -s 'tests/extension/test_cache.py::test_selected_bases_and_replay[different]'
echo "exit=$?"
```
```text
different sha256:255a660e732fb382edd8ef2d91084b562d1741372f60ffdc7a4059a93f0a4d63 ready, replay False
.
1 passed in 0.33s
exit=0
```

**Interpretation** · ready and replay False confirm the builder was excluded.

## Dockerfile only

**Question** · Can the main environment omit docker_image?

**Expected** · Take the base from FROM and preserve COPY and RUN.

**Command and observation**

```bash
python3 -m pytest -q -s 'tests/extension/test_cache.py::test_selected_bases_and_replay[dockerfile]'
echo "exit=$?"
```
```text
dockerfile sha256:1ee2119919eaa41bac6a5639c9935344428920c87c78032c730fab6b63b170ce ready, replay True
.
1 passed in 0.33s
exit=0
```

**Interpretation** · replay True and one ready image cover both the main and verifier contexts.

## Warm placement

**Question** · Which idle worker wins?

**Expected** · B beats cold A and newer warm C. A wins alone.

**Command and observation**

```bash
python3 -m pytest -q -s tests/extension/test_cache.py::test_warm_then_oldest_and_lone_cold
echo "exit=$?"
```
```text
[('A', 11, ('absent',)), ('B', 12, ('ready',)), ('C', 13, ('ready',))]
selected B cold alone A
.
1 passed in 0.18s
exit=0
```

**Interpretation** · Compare the poll times and coverage. The test also checks partial coverage for a second image.

## Excluded polls

**Question** · Can stale success reserve work?

**Expected** · Exclude disconnected, busy, expired and incompatible polls.

**Command and observation**

```bash
python3 -m pytest -q -s tests/extension/test_cache.py::test_hard_constraints_and_stale_success
echo "exit=$?"
```
```text
UC2-exclusions ['disconnected', 'busy', 'stale poll', 'wrong platform']
.
1 passed in 0.17s
exit=0
```

**Interpretation** · The four reasons leave no winner. An old observation or a different platform loses warm priority.

## Eviction

**Question** · Does a previous success survive removal?

**Expected** · Inspect five times without a pull.

**Command and observation**

```bash
python3 -m pytest -q -s tests/extension/test_cache.py::test_reinspect_after_eviction
echo "exit=$?"
```
```text
UC2-evict mirror-wrapper [('absent', None), ('image-only', 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb'), ('ready', 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb'), ('image-only', 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb'), ('absent', None)]
.
1 passed in 0.27s
exit=0
```

**Interpretation** · Read the sequence from absent to image-only to ready and back. The test checks the wrapper log for zero pulls.

## Base config

**Question** · What happens after changing the saved OCI config?

**Expected** · Keep the image but withhold ready status.

**Command and observation**

```bash
python3 -m pytest -q -s 'tests/extension/test_cache.py::test_untrusted_base[config]'
echo "exit=$?"
```
```text
config image-only base config mismatch
.
1 passed in 0.25s
exit=0
```

**Interpretation** · Look for image-only with the reason "base config mismatch".

## Base identity

**Question** · What happens after changing the sidecar image ID?

**Expected** · Keep the image but withhold ready status.

**Command and observation**

```bash
python3 -m pytest -q -s 'tests/extension/test_cache.py::test_untrusted_base[digest]'
echo "exit=$?"
```
```text
digest image-only base identity mismatch
.
1 passed in 0.25s
exit=0
```

**Interpretation** · Look for image-only with the reason "base identity mismatch".

## Extraction format

**Question** · What happens after changing the extraction format?

**Expected** · Keep the image but withhold ready status.

**Command and observation**

```bash
python3 -m pytest -q -s 'tests/extension/test_cache.py::test_untrusted_base[extract]'
echo "exit=$?"
```
```text
extract image-only obsolete extraction format
.
1 passed in 0.24s
exit=0
```

**Interpretation** · Look for image-only with the reason "obsolete extraction format".

## Base repository

**Question** · What happens after changing the sidecar repository list?

**Expected** · Keep the image but withhold ready status.

**Command and observation**

```bash
python3 -m pytest -q -s 'tests/extension/test_cache.py::test_untrusted_base[repo_digests]'
echo "exit=$?"
```
```text
repo_digests image-only base repository mismatch
.
1 passed in 0.25s
exit=0
```

**Interpretation** · Look for image-only with the reason "base repository mismatch".

## Damaged sidecar

**Question** · What happens after changing the JSON syntax?

**Expected** · Keep the image but withhold ready status.

**Command and observation**

```bash
python3 -m pytest -q -s 'tests/extension/test_cache.py::test_untrusted_base[malformed]'
echo "exit=$?"
```
```text
malformed image-only invalid sidecar
.
1 passed in 0.24s
exit=0
```

**Interpretation** · Look for image-only with the reason "invalid sidecar".

## Writable base

**Question** · What happens after changing the read-only property?

**Expected** · Keep the image but withhold ready status.

**Command and observation**

```bash
python3 -m pytest -q -s 'tests/extension/test_cache.py::test_untrusted_base[ro]'
echo "exit=$?"
```
```text
ro image-only base is not read-only
.
1 passed in 0.24s
exit=0
```

**Interpretation** · Look for image-only with the reason "base is not read-only".

## Worker identity

**Question** · Can an unexpected graph, account or broken inspect trigger a pull?

**Expected** · Reject each check before a pull.

**Command and observation**

```bash
python3 -m pytest -q -s tests/extension/test_cache.py::test_account_graph_and_inspect_failure
echo "exit=$?"
```
```text
.
1 passed in 0.19s
exit=0
```

**Interpretation** · The passing case catches CacheError for all three faults and finds no pull command.

## Denied pull

**Question** · How does a worker recover from registry denial?

**Expected** · Show the affected pin, reason and remedy without leaking stderr. Restore access and retry.

**Command and observation**

```bash
python3 -m pytest -q -s tests/extension/test_cache.py::test_denial_and_retry
echo "exit=$?"
```
```text
mirror-wrapper absent docker.io/library/python@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa (linux/amd64): registry access denied. Restore pull access for the worker account in its configured registry or mirror, then retry prepare with the same pinned image.
retry ready linux/amd64 bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb ro=true
.
1 passed in 0.32s
exit=0
```

**Interpretation** · The first inspect stays absent with no pin. The second pull returns the expected ID and ro=true. The private error detail is absent.

## Mirror digest

**Question** · Can a mirror return a different or invalid repository digest?

**Expected** · Reject the inspected image before extraction.

**Command and observation**

```bash
python3 -m pytest -q -s 'tests/extension/test_cache.py::test_mirror[RepoDigests-value0-repository digest mismatch]'
echo "exit=$?"
```
```text
mirror-wrapper RepoDigests repository digest mismatch exports=0 pins=0
.
1 passed in 0.25s
exit=0
```

**Interpretation** · The wrapper trace identifies the repository digest fault with zero exports and pins.

## Mirror architecture

**Question** · Can a mirror return a different or invalid CPU architecture?

**Expected** · Reject the inspected image before extraction.

**Command and observation**

```bash
python3 -m pytest -q -s 'tests/extension/test_cache.py::test_mirror[Architecture-arm64-image platform mismatch]'
echo "exit=$?"
```
```text
mirror-wrapper Architecture image platform mismatch exports=0 pins=0
.
1 passed in 0.24s
exit=0
```

**Interpretation** · The wrapper trace identifies the CPU architecture fault with zero exports and pins.

## Mirror variant

**Question** · Can a mirror return a different or invalid platform variant?

**Expected** · Reject the inspected image before extraction.

**Command and observation**

```bash
python3 -m pytest -q -s 'tests/extension/test_cache.py::test_mirror[Variant-v8-image platform mismatch]'
echo "exit=$?"
```
```text
mirror-wrapper Variant image platform mismatch exports=0 pins=0
.
1 passed in 0.25s
exit=0
```

**Interpretation** · The wrapper trace identifies the platform variant fault with zero exports and pins.

## Mirror image ID

**Question** · Can a mirror return a different or invalid image ID path?

**Expected** · Reject the inspected image before extraction.

**Command and observation**

```bash
python3 -m pytest -q -s 'tests/extension/test_cache.py::test_mirror[Id-../bad-invalid image ID]'
echo "exit=$?"
```
```text
mirror-wrapper Id invalid image ID exports=0 pins=0
.
1 passed in 0.24s
exit=0
```

**Interpretation** · The wrapper trace identifies the image ID path fault with zero exports and pins.

## Cold race

**Question** · Can four processes prepare one cold image in two stores?

**Expected** · Pull once and export once per store.

**Command and observation**

```bash
python3 -m pytest -q -s 'tests/extension/test_cache.py::test_prepare_race[False]'
echo "exit=$?"
```
```text
processes=4 aliases=False pulls=1 exports=['one', 'two']
.
1 passed in 0.77s
exit=0
```

**Interpretation** · The barrier releases all four processes. The wrapper records one pull and one export each for one and two. All four return ready.

## Shared image ID

**Question** · Can two local references with different digest locks duplicate an extraction?

**Expected** · Reuse one local image ID per store.

**Command and observation**

```bash
python3 -m pytest -q -s 'tests/extension/test_cache.py::test_prepare_race[True]'
echo "exit=$?"
```
```text
processes=4 aliases=True pulls=0 exports=['one', 'two']
.
1 passed in 0.61s
exit=0
```

**Interpretation** · Zero pulls and two store names confirm the base lock protected each publication.

## Missing policy

**Question** · Can preparation omit the capacity policy?

**Expected** · Require the policy before any external command.

**Command and observation**

```bash
python3 -m pytest -q -s tests/extension/test_cache.py::test_reservation_required
echo "exit=$?"
```
```text
.
1 passed in 0.18s
exit=0
```

**Interpretation** · The passing case observes TypeError and no command log.

## PostgreSQL pickup

**Question** · Can a cold worker claim after a stale success?

**Expected** · Reject the evicted image. Retry after preparation. Recover the same lease. Block renewal after capacity loss.

**Command and observation**

```bash
python3 -m pytest -q -s tests/extension/test_cache.py::test_postgres_pickup
echo "exit=$?"
```
```text
study/root 12d5aa9d sha256:1ddca9f9 A cold selected, evicted before claim, queued
retry ready, leased generation=1, replay=same, capacity lost, renewal refused
.
1 passed in 1.21s
exit=0
```

**Interpretation** · The first reopen reads queued. Generation 1 and unchanged lease identity and expiry prove one grant. The trace checks for no wrapper commands in the transaction. A closed admission window rejects replay.

## Capacity

**Question** · Can the worker claim if we deny capacity?

**Expected** · Refuse the claim without inserting a lease.

**Command and observation**

```bash
python3 -m pytest -q -s 'tests/extension/test_cache.py::test_postgres_refusal[capacity]'
echo "exit=$?"
```
```text
study/root f82cc0b1 capacity leases=0
.
1 passed in 1.10s
exit=0
```

**Interpretation** · The capacity case reads leases=0 from PostgreSQL after the attempt.

## Budget

**Question** · Can the worker claim if we deny the budget?

**Expected** · Refuse the claim without inserting a lease.

**Command and observation**

```bash
python3 -m pytest -q -s 'tests/extension/test_cache.py::test_postgres_refusal[budget]'
echo "exit=$?"
```
```text
study/root 99dfe229 budget leases=0
.
1 passed in 1.10s
exit=0
```

**Interpretation** · The budget case reads leases=0 from PostgreSQL after the attempt.

## Placement

**Question** · Can the worker claim if we withdraw placement approval?

**Expected** · Refuse the claim without inserting a lease.

**Command and observation**

```bash
python3 -m pytest -q -s 'tests/extension/test_cache.py::test_postgres_refusal[placement]'
echo "exit=$?"
```
```text
study/root 80b276b5 placement leases=0
.
1 passed in 1.11s
exit=0
```

**Interpretation** · The placement case reads leases=0 from PostgreSQL after the attempt.

## Cancellation

**Question** · Can the worker claim if we commit cancelled on the task row?

**Expected** · Refuse the claim without inserting a lease.

**Command and observation**

```bash
python3 -m pytest -q -s 'tests/extension/test_cache.py::test_postgres_refusal[cancelled]'
echo "exit=$?"
```
```text
study/root 1839760d cancelled leases=0
.
1 passed in 1.09s
exit=0
```

**Interpretation** · The cancelled case reads leases=0 from PostgreSQL after the attempt.

## Authorization

**Question** · Can the worker claim if we use an invalid bearer or a reader session?

**Expected** · Refuse the claim without inserting a lease.

**Command and observation**

```bash
python3 -m pytest -q -s 'tests/extension/test_cache.py::test_postgres_refusal[auth]'
echo "exit=$?"
```
```text
study/root 7d961167 auth leases=0
.
1 passed in 1.09s
exit=0
```

**Interpretation** · The auth case reads leases=0 from PostgreSQL after the attempt.

## Worker binding

**Question** · Can the worker claim if we claim as B using evidence for A?

**Expected** · Refuse the claim without inserting a lease.

**Command and observation**

```bash
python3 -m pytest -q -s 'tests/extension/test_cache.py::test_postgres_refusal[worker]'
echo "exit=$?"
```
```text
study/root e0abc26f worker leases=0
.
1 passed in 1.12s
exit=0
```

**Interpretation** · The worker case reads leases=0 from PostgreSQL after the attempt.

## Session epoch

**Question** · Can the worker claim if we change the expected worker epoch?

**Expected** · Refuse the claim without inserting a lease.

**Command and observation**

```bash
python3 -m pytest -q -s 'tests/extension/test_cache.py::test_postgres_refusal[epoch]'
echo "exit=$?"
```
```text
study/root 66d8a2cb epoch leases=0
.
1 passed in 1.13s
exit=0
```

**Interpretation** · The epoch case reads leases=0 from PostgreSQL after the attempt.

## Bundle digest

**Question** · Can the worker claim if we change the expected bundle digest?

**Expected** · Refuse the claim without inserting a lease.

**Command and observation**

```bash
python3 -m pytest -q -s 'tests/extension/test_cache.py::test_postgres_refusal[digest]'
echo "exit=$?"
```
```text
study/root 62be3e64 digest leases=0
.
1 passed in 1.06s
exit=0
```

**Interpretation** · The digest case reads leases=0 from PostgreSQL after the attempt.

## Task identity

**Question** · Can the worker claim if we change the task ID in the evidence?

**Expected** · Refuse the claim without inserting a lease.

**Command and observation**

```bash
python3 -m pytest -q -s 'tests/extension/test_cache.py::test_postgres_refusal[task]'
echo "exit=$?"
```
```text
study/root 800ce0ea task leases=0
.
1 passed in 1.05s
exit=0
```

**Interpretation** · The task case reads leases=0 from PostgreSQL after the attempt.

## Experiment

**Question** · Can the worker claim if we change the expected experiment?

**Expected** · Refuse the claim without inserting a lease.

**Command and observation**

```bash
python3 -m pytest -q -s 'tests/extension/test_cache.py::test_postgres_refusal[experiment]'
echo "exit=$?"
```
```text
study/root 9dd700c2 experiment leases=0
.
1 passed in 1.10s
exit=0
```

**Interpretation** · The experiment case reads leases=0 from PostgreSQL after the attempt.

## Expired evidence

**Question** · Can the worker claim if we set the evidence lifetime to zero?

**Expected** · Refuse the claim without inserting a lease.

**Command and observation**

```bash
python3 -m pytest -q -s 'tests/extension/test_cache.py::test_postgres_refusal[expired]'
echo "exit=$?"
```
```text
study/root ce20ab89 expired leases=0
.
1 passed in 1.18s
exit=0
```

**Interpretation** · The expired case reads leases=0 from PostgreSQL after the attempt.

## Missing pin

**Question** · Can the worker claim if we clear the held pins?

**Expected** · Refuse the claim without inserting a lease.

**Command and observation**

```bash
python3 -m pytest -q -s 'tests/extension/test_cache.py::test_postgres_refusal[unpinned]'
echo "exit=$?"
```
```text
study/root afbeb098 unpinned leases=0
.
1 passed in 1.08s
exit=0
```

**Interpretation** · The unpinned case reads leases=0 from PostgreSQL after the attempt.

## Changed image

**Question** · Can the worker claim if we change the local image ID after preparation?

**Expected** · Refuse the claim without inserting a lease.

**Command and observation**

```bash
python3 -m pytest -q -s 'tests/extension/test_cache.py::test_postgres_refusal[changed]'
echo "exit=$?"
```
```text
study/root d8d8b0fa changed leases=0
.
1 passed in 1.05s
exit=0
```

**Interpretation** · The changed case reads leases=0 from PostgreSQL after the attempt.
