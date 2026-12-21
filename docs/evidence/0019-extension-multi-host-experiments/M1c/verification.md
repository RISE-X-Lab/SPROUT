# Reproduce

## Prepare the environment

On 2026-12-20 we ran the Quick Demo and each case separately on [the #24 implementation](https://github.com/RISE-X-Lab/SPROUT/tree/e3595205388fdd7752a6282bcff933f663e1e3be). This version includes [the PostgreSQL integration base](https://github.com/RISE-X-Lab/SPROUT/tree/454f6afef1b570ebdf2730951c5cbc1dbd5b06d6). The evidence commit updates the manual and figures only.

Start in the SPROUT root on `feat/0019-m1c-submission` in a fresh Bash shell. Use Ubuntu 24.04 x86_64, Git, Python 3.12 with venv, PostgreSQL 16 client libraries and access to PyPI and Ubuntu packages. Use an ordinary account without database or provider credentials. Do not use an existing database or Podman store.

Run this block once. It checks that the Extension and tests match the measured revision, creates a virtual environment and extracts PostgreSQL tools into a private directory. Leave the environment active. Stop if the revision check shows a diff or the tool versions are missing.

```bash
set -euo pipefail
test "$(id -u)" -ne 0
git diff --exit-code e3595205388fdd7752a6282bcff933f663e1e3be -- sprout_ext tests/extension
sandbox=$(mktemp -d "${M1C_SCRATCH:-/tmp}/m1c.XXXXXXXX")
sandbox=$(realpath "$sandbox")
/usr/bin/python3.12 -m venv "$sandbox/venv"
source "$sandbox/venv/bin/activate"
python3 -m pip install -q -e '.[dev]' -r sprout_ext/requirements.txt
(
  cd "$sandbox"
  apt-get download postgresql-16
  dpkg-deb -x postgresql-16_*.deb tools
)
export PATH="$sandbox/tools/usr/lib/postgresql/16/bin:$PATH"
mkdir "$sandbox/home"
export HOME="$sandbox/home" SPROUT_PODMAN_BIN="$sandbox/no-bin" SPROUT_PODMAN_STORE="$sandbox/no-store"
export PYTHONDONTWRITEBYTECODE=1 LITELLM_LOCAL_MODEL_COST_MAP=True
unset PYTEST_ADDOPTS
postgres --version
python3 - <<'PY'
import platform
from importlib.metadata import version
print(platform.python_version(), platform.machine())
for name in ("pytest", "httpx", "harbor", "psycopg", "psycopg-pool"):
    print(name, version(name))
PY
```

Observed versions, exit 0. Package download progress omitted.

```text
postgres (PostgreSQL) 16.16 (Ubuntu 16.16-0ubuntu0.24.04.1)
3.12.3 x86_64
pytest 9.2.0
httpx 0.28.1
harbor 0.22.0
psycopg 3.3.10
psycopg-pool 3.3.4
```

The fixture uses `tests/fixtures/harbor/shell-task`, the message `first`, Linux amd64 and a synthetic image digest. `openai/scripted` is a model label. There is no registry pull or paid inference. PostgreSQL runs on a private Unix socket. HTTPX calls the WSGI app in process with a simulated HTTPS scheme. No TLS handshake occurs.

![Frozen bundle and request fields](input-layout.svg)

## Run any case independently

Use the prepared shell at the repository root. Each command creates and closes its own database. No case consumes an earlier task or ID. `cluster.__wrapped__` and `accounts.__wrapped__` expose the test fixtures to standalone Python examples. They are internal setup helpers. The researcher entry points are `Client.submit` and `Client.reopen`.

Cases 2 and 3 use search label `s1`. Cases that use default options have no search label, so their request digests can differ even when the bundle digest matches. Compare complete IDs within one run. For pytest commands require one pass and no skips. Each log below is the actual output of its own command.

## Case 1 reopen after exit

**Question** · Does the task survive the submitter, the server and the original task directory?

**Expected behavior** · One interpreter submits. PostgreSQL stops immediately and restarts. A second interpreter retries. After the source copy is removed, a third opens the experiment and stages the stored bytes.

**Command and observed output** · Exit 0

```bash
python3 -m pytest -q -s -rs -p no:cacheprovider tests/extension/test_submission.py::test_exit_retry_and_reopen_by_experiment
```

```text
submit=0 retry=0 reopen=0 {"digest": "sha256:0a17f7a7c0ab7bc48f3d7f99cf3d8b2e69319dd323acf9a1c7ad3ee54b71f517", "execution": "sha256:cfb303b494b48ba4ec413709f8062dfeab1c54d6e912985e8755158a2ca6060f", "experiment": "study", "request_digest": "sha256:3eba38db533052c9826bb341adbf96102965dc9b1f785436045d751782ac8504", "source": "sha256:ea0d28902a2f1bca27da12b42cc1fb726da3c304a5736d543c0d38d4e2c2dda5", "state": "queued", "task_id": "efe9787968084cb4a89fc18339a70307"}
.
1 passed in 2.26s
```

**How to judge** · Require all three process codes to be 0 and one passing test. Each process starts its own service. The test compares the complete receipts and both Harbor hashes across processes. The source and execution hashes differ because the synthetic image reference is pinned in the execution copy.

## Case 2 repeat the same key

**Question** · If a researcher repeats a submission before reading the experiment, will it queue another task?

**Expected behavior** · Repeat the exact frozen bundle and options for experiment `study`, subject `author` and key `k`. Both calls must return the same receipt. The reader must find exactly one task.

**Command and observed output** · Exit 0

```bash
python3 - <<'PY'
from contextlib import closing, contextmanager
import httpx, pytest
from sprout_ext.client import Client, RootOptions, SubmissionApp, SubmissionConflict
from sprout_ext.store import Store
from tests.extension.conftest import cluster
from tests.extension.test_submission import accounts, pack, WRITER, READER

with pytest.MonkeyPatch.context() as env, contextmanager(cluster.__wrapped__)(env) as pg:
    with closing(Store(pg.directory)) as store:
        service, tokens = accounts.__wrapped__(store)
        transport = httpx.WSGITransport(app=SubmissionApp(service))
        with httpx.Client(transport=transport, base_url="https://store.test") as http:
            writer = Client(http, tokens[WRITER])
            reader = Client(http, tokens[READER])
            bundle = pack()
            opts = RootOptions(search="s1")
            first = writer.submit("study", "k", bundle, options=opts)
            print("submit", first.state, first.task_id, first.request_digest)
            print("bundle", first.digest)
            again = writer.submit("study", "k", bundle, options=opts)
            print("retry", again.task_id, again.request_digest)
            assert again == first
            (saved,) = reader.reopen("study")
            assert saved == first
            print("reopen", saved.task_id, saved.request_digest)
PY
```

```text
submit queued 537c877483534ef6b9350d15720a1e79 sha256:5ecb9dcd128d6daf96d64a6129c533f7819d5e1f12ff958cddc7a8a09fa925ce
bundle sha256:0a17f7a7c0ab7bc48f3d7f99cf3d8b2e69319dd323acf9a1c7ad3ee54b71f517
retry 537c877483534ef6b9350d15720a1e79 sha256:5ecb9dcd128d6daf96d64a6129c533f7819d5e1f12ff958cddc7a8a09fa925ce
reopen 537c877483534ef6b9350d15720a1e79 sha256:5ecb9dcd128d6daf96d64a6129c533f7819d5e1f12ff958cddc7a8a09fa925ce
```

**How to judge** · Match the task ID and request digest on all three lines. Tuple unpacking rejects any count other than one. A new ID in an independent run is normal.

## Case 3 change one option

**Question** · Can the caller silently change the requested output under the same key?

**Expected behavior** · Keep the bundle and search label fixed. Switch only `generated_logprobs` from false to true. The service must return HTTP 409 and the client must raise `SubmissionConflict`. The reader must still find the original request.

**Command and observed output** · Exit 0

```bash
python3 - <<'PY'
from contextlib import closing, contextmanager
import httpx, pytest
from sprout_ext.client import Client, RootOptions, SubmissionApp, SubmissionConflict
from sprout_ext.store import Store
from tests.extension.conftest import cluster
from tests.extension.test_submission import accounts, pack, WRITER, READER

with pytest.MonkeyPatch.context() as env, contextmanager(cluster.__wrapped__)(env) as pg:
    with closing(Store(pg.directory)) as store:
        service, tokens = accounts.__wrapped__(store)
        transport = httpx.WSGITransport(app=SubmissionApp(service))
        with httpx.Client(transport=transport, base_url="https://store.test") as http:
            writer = Client(http, tokens[WRITER])
            reader = Client(http, tokens[READER])
            bundle = pack()
            opts = RootOptions(search="s1")
            first = writer.submit("study", "k", bundle, options=opts)
            print("submit", first.state, first.task_id, first.request_digest)
            print("bundle", first.digest)
            try:
                writer.submit("study", "k", bundle, options=RootOptions(search="s1", generated_logprobs=True))
            except SubmissionConflict as error:
                print("change", type(error).__name__)
            else:
                raise AssertionError("changed request accepted")
            (saved,) = reader.reopen("study")
            assert saved == first
            print("reopen", saved.task_id, saved.request_digest)
PY
```

```text
submit queued 06a5699d6cb846cd9a6f63fc5ed66864 sha256:5ecb9dcd128d6daf96d64a6129c533f7819d5e1f12ff958cddc7a8a09fa925ce
bundle sha256:0a17f7a7c0ab7bc48f3d7f99cf3d8b2e69319dd323acf9a1c7ad3ee54b71f517
change SubmissionConflict
reopen 06a5699d6cb846cd9a6f63fc5ed66864 sha256:5ecb9dcd128d6daf96d64a6129c533f7819d5e1f12ff958cddc7a8a09fa925ce
```

**How to judge** · The command catches only the expected conflict. Compare the first and last IDs and request digests. A zero exit means the rejection preserved the original task. No inference was requested from a provider.

## Case 4 race four callers

**Question** · When four connections submit the same request concurrently, which task survives a restart?

**Expected behavior** · Four callers share one submitter identity. A barrier synchronizes four PostgreSQL connections. The service must return one ID four times. A second key should get a distinct ID.

**Command and observed output** · Exit 0

```bash
python3 -m pytest -q -s -rs -p no:cacheprovider tests/extension/test_submission.py::test_concurrent_retries_commit_one_task
```

```text
connections=4 ids= ['e0c2988d728f4fa0844b8aebe5a1e66f', 'e0c2988d728f4fa0844b8aebe5a1e66f', 'e0c2988d728f4fa0844b8aebe5a1e66f', 'e0c2988d728f4fa0844b8aebe5a1e66f'] sha256:3eba38db533052c9826bb341adbf96102965dc9b1f785436045d751782ac8504
after_restart= e0c2988d728f4fa0844b8aebe5a1e66f fc3dbbce254942c4b6e71d64e739a5fa
.
1 passed in 1.38s
```

**How to judge** · Check that the four IDs match the first ID after restart. The second restart ID belongs to the second key. The test checks submission order and replays the winning request after restart.

## Case 5 disconnect before commit

**Question** · Can a lost database connection leave a task without its input, or an orphan input?

**Expected behavior** · An after-insert trigger terminates its own database connection before commit. The client must receive HTTP 503 and both tables must stay empty. Remove the trigger in the disposable database and retry.

**Command and observed output** · Exit 0

```bash
python3 -m pytest -q -s -rs -p no:cacheprovider tests/extension/test_submission.py::test_precommit_disconnect_rolls_back_bundle
```

```text
before_commit=503 tasks=0 bundles=0 replay= Task(experiment='study', task_id='7518c10c6f9a48c192e5d9a5b0e7d55a', digest='sha256:0a17f7a7c0ab7bc48f3d7f99cf3d8b2e69319dd323acf9a1c7ad3ee54b71f517', state='queued', request_digest='sha256:3eba38db533052c9826bb341adbf96102965dc9b1f785436045d751782ac8504')
.
1 passed in 0.94s
```

**How to judge** · Read `before_commit=503 tasks=0 bundles=0` before the replay receipt. The test retries twice and checks that only one task is visible. The empty counts apply to this injected failure. A generic 503 alone cannot establish whether a commit occurred.

## Case 6 lose the committed reply

**Question** · What should the researcher do when PostgreSQL committed but the client timed out?

**Expected behavior** · An HTTPX response hook drops the reply after commit. A reader must see the committed row. Repacking a changed file must conflict. Retrying the original frozen bytes must recover the row.

**Command and observed output** · Exit 0

```bash
python3 -m pytest -q -s -rs -p no:cacheprovider tests/extension/test_submission.py::test_lost_response_and_changed_file
```

```text
lost_reply recovered= Task(experiment='study', task_id='7e1f98e848db4944b47317cf30d7fe54', digest='sha256:0a17f7a7c0ab7bc48f3d7f99cf3d8b2e69319dd323acf9a1c7ad3ee54b71f517', state='queued', request_digest='sha256:3eba38db533052c9826bb341adbf96102965dc9b1f785436045d751782ac8504')
.
1 passed in 0.92s
```

**How to judge** · The recovered ID belongs to the row that the reader saw before the retry. The test checks full receipt equality and one visible task. The timeout is simulated. The commit is real.

## Case 7 expire before commit

**Question** · Can an expired session publish a task after inserting the rows?

**Expected behavior** · The synthetic clock advances past the session deadline after insertion. The final authorization check must raise `Unauthorized` and roll back both writes.

**Command and observed output** · Exit 0

```bash
python3 -m pytest -q -s -rs -p no:cacheprovider tests/extension/test_submission.py::test_session_expires_before_commit
```

```text
.
1 passed in 0.91s
```

**How to judge** · The test checks the exception and zero rows in both tables. Require one pass. The clock is controlled, so this case measures no real-world timeout.

## Case 8 separate identities

**Question** · Can two submitters or two experiments accidentally share the same task ID?

**Expected behavior** · Use the same key and input for two subjects in one experiment and one subject in another. Require three task IDs, three request digests and one shared bundle.

**Command and observed output** · Exit 0

```bash
python3 -m pytest -q -s -rs -p no:cacheprovider tests/extension/test_submission.py::test_key_scope_and_input_binding
```

```text
.
1 passed in 0.91s
```

**How to judge** · The test also checks that the study reader sees only its two tasks in order. Reading the other experiment's task through the study binding must raise `KeyError`.

## Case 9 reject unauthorized requests

**Question** · Can a reader write, or a submitter cross experiment boundaries?

**Expected behavior** · Reject an unknown token, a role mismatch and a different experiment. The service must also reject a malformed bundle and a blank key.

**Command and observed output** · Exit 0

```bash
python3 -m pytest -q -s -rs -p no:cacheprovider tests/extension/test_submission.py::test_rejected_requests_publish_nothing
```

```text
.
1 passed in 0.91s
```

**How to judge** · The test checks `Unauthorized`, `Forbidden` and validation errors, an empty reopen list and no input rows. A skip proves none of these protections.
