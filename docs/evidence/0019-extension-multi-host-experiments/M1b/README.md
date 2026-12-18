# ADR-0019 M1b · Portable inputs

2026-12-17 · [Accepted decision](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md) · [tested source](https://github.com/RISE-X-Lab/SPROUT/tree/b638b8f4706bba1dd9f5eb769f52a2345162d2ec)

| Check | Local observation | Reproduce |
| --- | --- | --- |
| UC-1 / C1 input slice | The publisher exited. The receiver verified the task without its original directory. A modified payload failed before publication. Tests also change inner file bytes, both Harbor hashes, pins, overlay flags, paths and permissions under a recomputed transport hash. | [Cross-process example](#cross-process-example) and [test output](#checks) |
| UC-2 / C2 image slice | The selected base stays fixed across reconstruction. Declared-only, matching FROM, unrelated build FROM, Dockerfile-only COPY/RUN, independent verifier and step contexts are covered. Missing files, unsupported builds and changed overlay selection fail. | [Selection tests](../../../../tests/extension/test_inputs.py) and [test output](#checks) |

These are local Linux tests with synthetic image digests. No real registry, mirror, cache, scheduler, lease, spending or two-host claims. M1h owns C1–C3 on A/B.

## Integration

- M1c calls `pack_task(Path(...), model=..., platform=..., agent=..., snapshots=..., options=..., message=..., resolve=...)`. Pass a dedicated Harbor task directory, JSON options and optional message **bytes**. Pass worker credentials separately. The client reads no message path. Snapshots is a boolean choice. Snapshot data stays local.
- The trusted synchronous resolver receives the selected reference and platform once per distinct mutable reference. Return a repository reference ending in `@sha256:` and 64 lowercase hex digits. A pre-pinned reference needs no lookup. Use a canonical registry name. The resolver owns tag resolution and registry trust.
- Store immutable `bundle.payload` bytes by `bundle.digest` (SHA-256). Bind that digest separately to the authenticated task record. The payload is canonical JSON containing a v1 manifest and original file blobs encoded in base64. Treat payloads as sensitive and limit their size at admission. The implementation buffers a task in memory.
- M1e reads `bundle.manifest["run"]["platform"]` and `bundle.manifest["bases"]`. Each base records context, selected image, whether an image was declared and whether core replays an overlay. Deduplicate by image and platform for warm-up. Verify live platform, registry digest and local image identity separately.
- M1g calls `stage_task(payload, trusted_digest, destination)` with an absent destination under a private, worker-owned directory. Serialize publication per digest. The caller must use the digest from the task record. The function returns the verified manifest after atomic publication. A mismatched digest or manifest raises `ValueError`. Existing targets raise `FileExistsError`. Use the published execution directory for Harbor. Read the run options from `manifest["run"]` and decode a non-null `message` with `base64.b64decode`. Do not forward unchecked options to a trial.
- Source and execution records each contain `harbor_digest`, `tree_digest` and relative `entries` (mode, plus digest for files). Pinning changes the private execution copy only. Worker reconstruction replays the pinned map without registry access and compares the complete canonical bundle.
- Supply only intended public task files. The packer fails closed on non-Harbor root files, ignored files, links, special files, common private filenames, credential patterns and host path options. Pattern checks cannot identify arbitrary secrets in binary or free-form data. Use ordinary `docker_image = "…"` declarations and single-line FROM references for mutable images. Rewrites must preserve parsed TOML values outside selected declarations.

## Cross-process example

Run from the repository root in the activated environment. The example deletes only its own temporary fixture copy.

```bash
set -eu
demo=$(mktemp -d)
cp -R tests/fixtures/harbor/shell-task "$demo/source"
python3 - "$demo" <<'PY'
import sys
from pathlib import Path
from sprout_ext.inputs import pack_task
root = Path(sys.argv[1])
def resolve(image, platform):
    assert (image, platform) == ("python:3.11-slim", "linux/amd64")
    return "docker.io/library/python@sha256:" + "a" * 64
bundle = pack_task(root/"source", model="openai/scripted", platform="linux/amd64",
                   snapshots=False, options={"timeout_multiplier": 2}, resolve=resolve)
(root/"payload").write_bytes(bundle.payload)
(root/"receipt").write_text(bundle.digest)
print("transport", bundle.digest)
print("source", bundle.manifest["source"]["harbor_digest"])
PY
python3 - "$demo" <<'PY'
import sys, shutil
from pathlib import Path
root = Path(sys.argv[1])
shutil.rmtree(root / "source")
PY
python3 - "$demo" <<'PY'
import sys
from pathlib import Path
from harbor.publisher.packager import Packager
from sprout_ext.inputs import stage_task
root = Path(sys.argv[1])
payload = (root/"payload").read_bytes()
receipt = (root/"receipt").read_text()
assert not (root/"source").exists()
try:
    stage_task(payload + b"!", receipt, root/"bad")
except ValueError as error:
    print("rejected", str(error))
else:
    raise AssertionError("expected rejection")
assert not (root/"bad").exists()
manifest = stage_task(payload, receipt, root/"execution")
digest = "sha256:" + Packager.compute_content_hash(root/"execution")[0]
assert digest == manifest["execution"]["harbor_digest"]
print("execution", digest)
print("bases", manifest["bases"])
PY
```

```text
transport sha256:5ba9865d335115083ed2a18c15163b058996c8f6ffaa60a6e6246a61816d7eb9
source sha256:ea0d28902a2f1bca27da12b42cc1fb726da3c304a5736d543c0d38d4e2c2dda5
rejected bundle digest mismatch
execution sha256:cfb303b494b48ba4ec413709f8062dfeab1c54d6e912985e8755158a2ca6060f
bases [{'context': 'environment', 'declared': True, 'image': 'docker.io/library/python@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', 'replay': True}]
exit 0
```

## Checks

Python 3.12.3, Harbor 0.22.0, Ubuntu ShellCheck 0.9.0 on PATH, installed with `pip install -e '.[harbor,dev]'` plus the distribution shellcheck package. Each block below contains command output or the indicated excerpt and its exit status. Paths identifying the local machine are omitted.

```bash
# Use a fresh HOME with no existing live Podman store.
export HOME="$(mktemp -d)"
export SPROUT_PODMAN_STORE="$HOME/no-live-store"
export SPROUT_PODMAN_BIN="$HOME/no-live-podman"
export LITELLM_LOCAL_MODEL_COST_MAP=True PYTEST_ADDOPTS=-rs
```

```text
$ python3 -m pytest -q tests/extension/test_inputs.py
.......................................                                  [100%]
39 passed in 0.33s
exit 0

$ python3 -m pytest -v tests/extension/test_inputs.py
tests/extension/test_inputs.py::test_selection[declared] PASSED          [  2%]
tests/extension/test_inputs.py::test_selection[matching] PASSED          [  5%]
tests/extension/test_inputs.py::test_selection[different] PASSED         [  7%]
tests/extension/test_inputs.py::test_selection[dockerfile] PASSED        [ 10%]
tests/extension/test_inputs.py::test_verifier_reuses_resolution PASSED   [ 12%]
tests/extension/test_inputs.py::test_refuse_unpinned_or_wrong_repo[python:latest] PASSED [ 15%]
tests/extension/test_inputs.py::test_refuse_unpinned_or_wrong_repo[docker.io/library/python@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa] PASSED [ 17%]
tests/extension/test_inputs.py::test_refuse_unpinned_or_wrong_repo[docker.io/library/other@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa] PASSED [ 20%]
tests/extension/test_inputs.py::test_refuse_invalid_overlay[WORKDIR /app] PASSED [ 23%]
tests/extension/test_inputs.py::test_refuse_invalid_overlay[FROM another] PASSED [ 25%]
tests/extension/test_inputs.py::test_refuse_invalid_overlay[COPY missing /tmp] PASSED [ 28%]
tests/extension/test_inputs.py::test_refuse_invalid_overlay[COPY ../task.toml /x] PASSED [ 30%]
tests/extension/test_inputs.py::test_detect_new_overlay_after_pin PASSED [ 33%]
tests/extension/test_inputs.py::test_portable_after_source_removal PASSED [ 35%]
tests/extension/test_inputs.py::test_reject_tampering_before_publish[transport] PASSED [ 38%]
tests/extension/test_inputs.py::test_reject_tampering_before_publish[blob] PASSED [ 41%]
tests/extension/test_inputs.py::test_reject_tampering_before_publish[source] PASSED [ 43%]
tests/extension/test_inputs.py::test_reject_tampering_before_publish[execution] PASSED [ 46%]
tests/extension/test_inputs.py::test_reject_tampering_before_publish[pins] PASSED [ 48%]
tests/extension/test_inputs.py::test_reject_tampering_before_publish[bases] PASSED [ 51%]
tests/extension/test_inputs.py::test_reject_tampering_before_publish[path] PASSED [ 53%]
tests/extension/test_inputs.py::test_reject_tampering_before_publish[mode] PASSED [ 56%]
tests/extension/test_inputs.py::test_host_files[symlink] PASSED          [ 58%]
tests/extension/test_inputs.py::test_host_files[hardlink] PASSED         [ 61%]
tests/extension/test_inputs.py::test_host_files[directory] PASSED        [ 64%]
tests/extension/test_inputs.py::test_host_files[fifo] PASSED             [ 66%]
tests/extension/test_inputs.py::test_host_files[ignored] PASSED          [ 69%]
tests/extension/test_inputs.py::test_host_files[foreign] PASSED          [ 71%]
tests/extension/test_inputs.py::test_private_names[.env] PASSED          [ 74%]
tests/extension/test_inputs.py::test_private_names[tests/.env.local] PASSED [ 76%]
tests/extension/test_inputs.py::test_private_names[environment/.ssh] PASSED [ 79%]
tests/extension/test_inputs.py::test_private_names[environment/id_rsa] PASSED [ 82%]
tests/extension/test_inputs.py::test_credentials_and_external_options PASSED [ 84%]
tests/extension/test_inputs.py::test_rebuild_read_only_dockerfile_without_source_or_registry PASSED [ 87%]
tests/extension/test_inputs.py::test_separate_step_verifier PASSED       [ 89%]
tests/extension/test_inputs.py::test_pre_pinned_task_needs_no_resolver PASSED [ 92%]
tests/extension/test_inputs.py::test_dockerfile_only_rejections[unsupported] PASSED [ 94%]
tests/extension/test_inputs.py::test_dockerfile_only_rejections[missing] PASSED [ 97%]
tests/extension/test_inputs.py::test_dockerfile_only_rejections[absolute] PASSED [100%]
============================== 39 passed in 1.74s ==============================
exit 0

$ MYPYPATH=src mypy --strict sprout_ext/inputs.py
Success: no issues found in 1 source file
exit 0

$ ./gate/run.sh
gate: pass  gate/checks/comment_length.py
gate: pass  gate/checks/doc_length.py
gate: pass  gate/checks/docs_layout.py
gate: pass  gate/checks/lint.py
gate: pass  gate/checks/no_host_paths.py
gate: pass  gate/checks/src_layout.py
Success: no issues found in 45 source files
gate: pass  gate/checks/type_hints.py
exit 0

$ python3 ops/contracts/ci_check.py --slot harbor
100 checks, 0 failures, 0 skipped
exit 0
```

## Initial checks and limitations

The first gate used ShellCheck 0.12.0. Its findings are outside M1b. `git diff --exit-code 0f6f585 -- ops/btrfs_store.sh ops/setup_podman.sh` returned 0. No warning was suppressed.

```text
$ ./gate/run.sh
gate: pass  gate/checks/comment_length.py
gate: pass  gate/checks/doc_length.py
gate: pass  gate/checks/docs_layout.py

In ops/btrfs_store.sh line 59:
if ! findmnt -no OPTIONS "$mount_point" | tr , '\n' | grep -qx user_subvol_rm_allowed; then
                                                      ^-----------------------------^ SC2337 (warning): In pipefail mode, the exit code of grep -q/-m/-L is subject to a race. Use a non-pipe input like '< <(cmd)' or '<<<' instead.


In ops/setup_podman.sh line 117:
        "$BUNDLE/usr/local/bin/podman" --version 2>/dev/null | grep -q " ${VERSION#v}\$"
                                                               ^-----------------------^ SC2337 (warning): In pipefail mode, the exit code of grep -q/-m/-L is subject to a race. Use a non-pipe input like '< <(cmd)' or '<<<' instead.


In ops/setup_podman.sh line 266:
    rm -rf "$PREFIX/root"
           ^------------^ SC2115 (warning): Use "${var:?}" to ensure this never expands to /root .

For more information:
  https://www.shellcheck.net/wiki/SC2115 -- Use "${var:?}" to ensure this nev...
  https://www.shellcheck.net/wiki/SC2337 -- In pipefail mode, the exit code o...
gate: FAIL  gate/checks/lint.py
gate: pass  gate/checks/no_host_paths.py
gate: pass  gate/checks/src_layout.py
Success: no issues found in 45 source files
gate: pass  gate/checks/type_hints.py
exit 1
```

On the first full run at 3bee9a4, unsetting the store variable selected the default local btrfs store. The session interrupted pytest when it noticed live Podman processes. The scripted core API test for parallel resume ran and the next test started. The fixture records an initial inventory and removes additions at teardown. No subsequent manual cleanup or audit of user storage was performed. Residual effects are unverified. This run provides no Extension acceptance evidence.

```text
$ python3 -m pytest -q
!!!!!!!!!!!!!!!!!!!!!!!!!!!!!! KeyboardInterrupt !!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!
1 passed, 7 warnings in 121.86s (0:02:01)
exit 2
```

## Isolated suite

The repeat uses an isolated home and explicitly unavailable Podman paths. The preflight confirmed that the repository live fixture would skip. All 69 skips report the same missing Podman prerequisite. The first and last two entries and summary follow.

```text
$ python3 -m pytest -q
SKIPPED [1] tests/api/test_api_live.py:95: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/api/test_api_live.py:173: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
...
SKIPPED [1] tests/support/test_fakes.py:284: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/support/test_fakes.py:293: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
792 passed, 69 skipped, 76 warnings in 345.33s (0:05:45)
exit 0
```
