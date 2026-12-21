# Submit once and recover the original task

## What Changed

A researcher can now submit a root, exit Python and reopen the experiment by ID. The [base branch](https://github.com/RISE-X-Lab/SPROUT/tree/454f6afef1b570ebdf2730951c5cbc1dbd5b06d6) provided sessions and portable inputs. Researchers still needed a way to queue those inputs and recover the task after a lost reply.

- Submit with `Client.submit("study", "k", bundle, options=opts)`. Keep the frozen bundle and options. A successful reply includes the task ID, input digest, request digest and state.
- In a new Python process, use a reader session and call `Client.reopen("study")`. The returned list includes the original queued task without needing its source directory.
- If the connection fails, retry with the same subject, experiment, key and request. A changed request raises `SubmissionConflict` (HTTP 409). The original task stays readable.

### Invariants

1. **I1 · Durable input.** PostgreSQL commits the verified bytes, request and task together. Reopening needs only reader access and the experiment ID.
2. **I2 · One task per key.** Experiment, authenticated subject and key identify the submission. The full request digest distinguishes changed options even when the bytes match.
3. **I3 · Safe retries.** A failed transaction leaves no partial write. Losing the reply after commit leaves the original task available.
4. **I4 · Authorization.** Check role, experiment and session before publication. Expiry at the final check rolls back both writes.

### The researcher's experiment

![Submit, repeat, reject a changed request and reopen the original task](submission-context.svg)

### From storage to training

![Observed transaction and future worker, delivery and training steps](runstore-to-training.svg)

`queued` means the store accepted the root. No worker has run it. The dashed stages describe [ADR-0021](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md) targets. This change neither calculates scores nor delivers results to a trainer. The search label and output flags are request metadata only.

## Quick Demo

Run from the SPROUT root on the #24 branch. Use Python 3.12, the development dependencies, `sprout_ext/requirements.txt` and PostgreSQL 16 server tools (`initdb`, `pg_ctl`) on PATH. Use an unprivileged account. [Prepare the environment](verification.md#prepare-the-environment) includes installation commands for an isolated run.

The fixture uses `tests/fixtures/harbor/shell-task`, the message `first`, Linux amd64 and a synthetic image digest. `openai/scripted` is a model label. No registry pull or inference occurs. The demo uses the actual submission client with separate submitter and reader sessions through HTTPX's in-process WSGI transport. PostgreSQL runs on a private Unix socket. The HTTPS scheme is simulated. No TLS handshake occurs.

![Input bundle, scoped request and the one flag changed in this demo](input-layout.svg)

The internal fixture helpers create a disposable database and test sessions. In a real client, use the session bearer from `POST /v1/session` with a caller-owned HTTPS connection. The researcher uses `writer.submit` and `reader.reopen`. First repeat the original request. Then change only `generated_logprobs` and check what the reader sees.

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

**Observed output, exit 0.** IDs and SHA-256 digests below show their first eight characters. `<-- new:` marks an editorial explanation. The program prints full values without the notes.

```text
submit queued c6a5788c sha256:5ecb9dcd  <-- new: one committed task
bundle sha256:0a17f7a7  <-- new: digest of the frozen input
retry c6a5788c sha256:5ecb9dcd  <-- new: same ID and request digest
change SubmissionConflict  <-- new: changed flag rejected
reopen c6a5788c sha256:5ecb9dcd  <-- new: reader still finds only the first task
```

Compare the ID and request digest on the first, third and last lines. A second task would also break the single-task unpacking in the reader call. The separate restart case below runs fresh Python interpreters.

## Verification

[Reproduce the independent cases](verification.md#reproduce). Each row links to its own command, expected behavior, output and interpretation. All nine commands exited 0 without skips.

| Scenario | Use case | Invariant | Observed signal |
| --- | --- | --- | --- |
| [Reopen after exit](verification.md#case-1-reopen-after-exit) | UC-1 / C1 | I1 | Three processes exit 0 |
| [Repeat the same key](verification.md#case-2-repeat-the-same-key) | UC-1 / C1 | I2 | One receipt |
| [Change one option](verification.md#case-3-change-one-option) | UC-8 / C11 | I2 | SubmissionConflict |
| [Race four callers](verification.md#case-4-race-four-callers) | UC-8 / C11 | I2 | Four matching IDs |
| [Disconnect before commit](verification.md#case-5-disconnect-before-commit) | UC-8 / C11 | I3 | 503 and zero rows |
| [Lose the committed reply](verification.md#case-6-lose-the-committed-reply) | UC-8 / C11 | I3 | Original task recovered |
| [Expire before commit](verification.md#case-7-expire-before-commit) | UC-8 / C11 | I4 | Both writes roll back |
| [Separate identities](verification.md#case-8-separate-identities) | UC-1 / C1 | I4 | Three distinct tasks |
| [Reject unauthorized requests](verification.md#case-9-reject-unauthorized-requests) | UC-1 / C1 | I4 | No rows published |

## Progress

- [x] Integrated the PostgreSQL submission client with PG1. The Quick Demo and nine cases ran against [e359520](https://github.com/RISE-X-Lab/SPROUT/commit/e3595205388fdd7752a6282bcff933f663e1e3be) with PostgreSQL 16.16 on 2026-12-20.
- [x] Ran `python3 -m pytest -q -rA -p no:cacheprovider tests/extension`. All 108 tests passed with zero skips. The Harbor contract check passed all 100 checks.

This evidence covers the submission parts of [UC-1 / C1](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md#L95-L97) and [UC-8 / C11](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md#L299). Two-host pickup, lease renewal, live inference, end-to-end result delivery and training remain outside this check.

## Integration notes for #25

Call `initialize_submissions(store)` at startup. Wrap the PG1 service in `SubmissionApp(service)`. Use the scoped bearer from `POST /v1/session` with a caller-owned HTTPS client. The wire request and expanded base64 input each have a 32 MiB limit.

Locate tasks by experiment and task ID. Lock the task before reading server time for a future claim. Check the session and task grant before calling `read_input(db, experiment, task_id)` inside the authorized transaction. Verify the worker copy with `stage_task` and the trusted `Task.digest`. The database socket stays with the store. `submission_order` is for display. It can have gaps and cannot establish a result cursor.
