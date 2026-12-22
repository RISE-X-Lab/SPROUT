# Reproduce

Run from the repository root at this revision, on one machine with an unprivileged Linux user, Python 3.12 and PostgreSQL server tools. Tested with Python 3.12.3, pytest 9.2.0, Harbor 0.22.0, PostgreSQL 16.16, psycopg 3.3.10 and psycopg-pool 3.3.4. The code and tests are from [9a7c8e6](https://github.com/RISE-X-Lab/SPROUT/commit/9a7c8e6dfafdf3ef666c00cc93496277733d7ce6). Later documentation does not change these inputs.

Use a fresh checkout and a disposable environment without provider credentials. The example uses Ubuntu 24.04 with the Python venv package, standard PostgreSQL runtime libraries and package indexes already available. Download and extract tools locally if absent. No system service or elevated privilege is needed.

```bash
work=$(mktemp -d)
python3.12 -m venv "$work/venv"
. "$work/venv/bin/activate"
python3 -m pip install -e '.[harbor,dev]' -r sprout_ext/requirements.txt
( cd "$work" && apt-get download postgresql-16 shellcheck && for pkg in *.deb; do dpkg-deb -x "$pkg" tools; done )
export PATH="$work/tools/usr/lib/postgresql/16/bin:$work/tools/usr/bin:$PATH"
export HOME="$work/home" SPROUT_PODMAN_STORE="$work/no-store" SPROUT_PODMAN_BIN="$work/no-runtime"
mkdir -p "$HOME"
export LITELLM_LOCAL_MODEL_COST_MAP=True PYTEST_ADDOPTS=-rs
initdb --version
pg_ctl --version
```

Each command below creates a new PostgreSQL cluster on a private Unix socket with no TCP listener. It packs `tests/fixtures/harbor/shell-task`, seals a scripted root, stages the task, writes a temporary trial with the real journal writer and records step 2. The tests use the real snapshot listing and advisory lock. A scripted resolver, service clock, filesystem UUID and volume metadata replace external infrastructure. UUID means universally unique identifier. No real model, container, live subvolume or trainer participates.

![Inputs](input.svg)

The session clock jumps 661 seconds against a 600-second lease interval and 660-second session lifetime. The tests never sleep for a lease. A branch is separate from the root queue. Each negative proof case also asserts `waiting_for_parent`. The dot is pytest's pass marker. The harness appends the process exit code. Require one pass and exit 0 per command. Skips do not count.

## 01 Reconnect

**Question** — What happens when the session clock advances beyond the lease?

**Expected** — Expire the proof, admit an independent root and accept one of two reports.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_recovery.py::test_return
```
```text
expired past lease, waiting leases=0 independent=claimed
version=2 concurrent releases=1 replay=0 pinned step=2 next=waiting version=3
.
1 passed in 1.18s
exit=0
```

**Decision** — Check zero branch leases, one release, zero replays and version 3 waiting after rotation.

## 02 Enrollment

**Question** — Can another enrollment use the same files or claim the same display label?

**Expected** — Deny the other worker and the submitter. The adapter never consults a display label.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_recovery.py::test_enrollment
```
```text
same paths and display label, different enrollment denied, submitter denied
.
1 passed in 1.08s
exit=0
```

**Decision** — Both tokens raise Forbidden. The installation is the authenticated subject, independent of any label.

## 03 Sealed baseline

**Question** — Can a replay change the baseline or supply an unsealed result?

**Expected** — An exact replay returns the original reference. A changed config and an unfinished task fail.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_recovery.py::test_sealed
```
```text
sealed input replay stable, overwrite and unsealed task rejected
.
1 passed in 1.10s
exit=0
```

**Decision** — Check that the replay is stable and both writes are rejected.

## 04 Store marker

**Question** — Can the original path now point at a different store marker?

**Expected** — Reject a different marker UUID.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_recovery.py::test_reject[marker]'
```
```text
marker blocked marker
.
1 passed in 1.02s
exit=0
```

**Decision** — Find marker in the reasons.

## 05 Filesystem

**Question** — Can a matching marker hide a different filesystem?

**Expected** — Reject changed filesystem identity.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_recovery.py::test_reject[filesystem]'
```
```text
filesystem blocked filesystem
.
1 passed in 1.02s
exit=0
```

**Decision** — Find filesystem in the reasons.

## 06 Trial config

**Question** — Does a harmless space change the recorded config?

**Expected** — Detect the different bytes despite equivalent JSON.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_recovery.py::test_reject[config]'
```
```text
config blocked config
.
1 passed in 0.99s
exit=0
```

**Decision** — Find config in the reasons.

## 07 Journal digest

**Question** — Does adding a blank line invalidate proof?

**Expected** — Reject the changed journal even though events still parse.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_recovery.py::test_reject[journal]'
```
```text
journal blocked journal
.
1 passed in 0.99s
exit=0
```

**Decision** — Find journal in the reasons.

## 08 Task content

**Question** — Can an edited task definition reuse the parent?

**Expected** — Reject an execution tree that differs from its manifest.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_recovery.py::test_reject[task content]'
```
```text
task content blocked task content
.
1 passed in 1.03s
exit=0
```

**Decision** — Find task content in the reasons.

## 09 Task path

**Question** — Can the trial redirect the task to another directory?

**Expected** — Reject a path outside the original staged task.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_recovery.py::test_reject[task path]'
```
```text
task path blocked task path, trial name, config
.
1 passed in 1.02s
exit=0
```

**Decision** — Look for task path independently of the config digest.

## 10 Checkpoint run

**Question** — Can a checkpoint cite another run at the same step?

**Expected** — Reject a checkpoint run ID different from the run start.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_recovery.py::test_reject[run]'
```
```text
run blocked checkpoint run, journal
.
1 passed in 1.06s
exit=0
```

**Decision** — Check checkpoint run in addition to the journal digest.

## 11 Step

**Question** — Can step 3 stand in for SPROUT step 2?

**Expected** — Require exactly one captured record at the original step.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_recovery.py::test_reject[step]'
```
```text
step blocked step, unavailable checkpoint, journal
.
1 passed in 0.99s
exit=0
```

**Decision** — Check step and unavailable checkpoint.

## 12 Swept

**Question** — Are retained files enough after a sweep event?

**Expected** — Reject the swept journal even when files remain.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_recovery.py::test_reject[swept]'
```
```text
swept blocked swept, unavailable checkpoint, journal
.
1 passed in 1.03s
exit=0
```

**Decision** — Check swept and unavailable checkpoint.

## 13 Snapshot identifier

**Question** — Can a different snapshot be substituted in the journal?

**Expected** — Require the original snapshot ID in the checkpoint.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_recovery.py::test_reject[snapshot id]'
```
```text
snapshot id blocked snapshot id, unavailable checkpoint, journal
.
1 passed in 1.07s
exit=0
```

**Decision** — Find snapshot id in the reasons.

## 14 Volume identity

**Question** — Can a replacement volume reuse the original path?

**Expected** — Compare its UUID against the stored UUID.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_recovery.py::test_reject[snapshot uuid]'
```
```text
snapshot uuid blocked snapshot uuid
.
1 passed in 1.05s
exit=0
```

**Decision** — Check snapshot uuid even with the same snapshot ID.

## 15 Sidecar

**Question** — Can a changed yet readable configuration pass?

**Expected** — Reject a valid JSON sidecar whose digest changed.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_recovery.py::test_reject[sidecar]'
```
```text
sidecar blocked sidecar
.
1 passed in 1.03s
exit=0
```

**Decision** — Check sidecar despite successful parsing.

## 16 Read only

**Question** — Can the original volume be writable?

**Expected** — Require a read-only subvolume on every proof.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_recovery.py::test_reject[read-only]'
```
```text
read-only blocked read-only
.
1 passed in 1.01s
exit=0
```

**Decision** — Check read-only in the reasons.

## 17 Missing volume

**Question** — What if the snapshot moves while its sidecar remains?

**Expected** — Report the missing directory and refuse release.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_recovery.py::test_reject[missing snapshot]'
```
```text
missing snapshot blocked unavailable checkpoint, missing snapshot, snapshot uuid
.
1 passed in 1.09s
exit=0
```

**Decision** — Find missing snapshot. Absence alone leaves the branch waiting.

## 18 Trial escape

**Question** — Can a symlink redirect the recorded trial?

**Expected** — Reject the redirected path before reading the trial.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_recovery.py::test_reject[trial path]'
```
```text
trial path blocked trial path
.
1 passed in 1.02s
exit=0
```

**Decision** — Find trial path in the reasons.

## 19 Missing files

**Question** — Are several missing inputs reported together?

**Expected** — Name config, journal and sidecar on one refusal.

**Command and observed output**

```bash
python3 -m pytest -q -s 'tests/extension/test_recovery.py::test_reject[missing inputs]'
```
```text
missing inputs blocked config, journal, run, journal store, step, sidecar
.
1 passed in 1.01s
exit=0
```

**Decision** — Check all three labels in a single output line.

## 20 Deletion race

**Question** — What if the sidecar disappears after release but before resume?

**Expected** — Reject use, invalidate the version and require a choice only after explicit confirmation.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_recovery.py::test_race
```
```text
deleted after proof, starts=0 waiting version=2 confirmed loss=needs_choice
.
1 passed in 1.05s
exit=0
```

**Decision** — Check zero starts and version 2 waiting. Restoring the file cannot undo confirmed loss.

## 21 Waiting poll

**Question** — Can waiting trigger staging, reservation or paid work?

**Expected** — Two root polls and a guarded dispatch must stop before any work.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_recovery.py::test_waiting_poll
```
```text
waiting polls=2 staging=0 reservations=0 starts=0 scripted calls=0 cost=0
.
1 passed in 1.08s
exit=0
```

**Decision** — Check zero staging, reservations and starts. Zero cost follows from the unreachable scripted call.

## 22 Session race

**Question** — What if the worker logs in again during the volume check?

**Expected** — Reject the old report at commit, accept the fresh one and invalidate it on revocation.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_recovery.py::test_rotation_during_proof
```
```text
rotated during inspection, old report denied, fresh proof accepted, revoked version=2
.
1 passed in 1.03s
exit=0
```

**Decision** — Check the old denial, fresh success and version 2 after explicit revocation.

## 23 Store loss

**Question** — What if the entire store moves before the input pin?

**Expected** — Reject entry and invalidate the release even when locking cannot begin.

**Command and observed output**

```bash
python3 -m pytest -q -s tests/extension/test_recovery.py::test_store_disappears
```
```text
store unavailable before pin, waiting version=2
.
1 passed in 1.05s
exit=0
```

**Decision** — Check waiting at version 2. No permanent loss is inferred.
