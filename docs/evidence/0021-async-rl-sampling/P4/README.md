# UC-8 engine evidence · P4

2026-12-18 · [Accepted ADR-0021](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md) · [Tested revision](https://github.com/RISE-X-Lab/SPROUT/tree/73346ac7e8f834e02de410bafae944fd38cbb505)

**All inference data here is synthetic.** We checked the local environment and ran the [offline comparator](../../../../tests/extension/engine_probe.py). We made no inference calls. No live engine capability has passed or failed.

| UC-8 case | Reproduced locally with fixtures | Still needs independent evidence |
| --- | --- | --- |
| C12 | [Two occurrences at step 4](../../../../tests/extension/test_engine_probe.py#L15) survive a 503. The comparator matches the body version to an engine digest. Missing or conflicting versions yield `unknown`. | Real switch log and per-call weights for turns 1 through 10, retry, inherited prefix and child after fork at 7. |
| C14 | [Faults](../../../../tests/extension/test_engine_probe.py#L68) include shifted scores, changed bytes, missing data and wrong IDs. An inserted row has no generated positions. | Compare the selected tokens in a real response, raw event and delivered sample. Check rejection for the requesting consumer. |
| C17 prerequisites | [Optional scoring input](../../../../tests/extension/test_engine_probe.py#L116) keeps `inserted` and records the scorer separately. The span ` 好` has prompt positions 1 and 2 and UTF-8 byte range [1,5). Both crossing boundaries fail. | Authorized prefill, tokenizer and template provenance, score revision replay before ACK, loss masks and independent usage and charge receipts. C18 through C20 and joint C15 remain open. |

## Replay without an engine

Run in the repository root. The CLI needs only Python 3.12. It reads one JSON object from stdin. The [fixture](synthetic.json) contains selected steps, including an injected failure. Run both examples in a shell that allows the second command to exit 1.

```bash
P=docs/evidence/0021-async-rl-sampling/P4
python3 tests/extension/engine_probe.py < "$P/synthetic.json"
python3 - "$P/synthetic.json" <<'PY' | python3 tests/extension/engine_probe.py
import json, sys
capture = json.load(open(sys.argv[1]))
events = capture["events"]
events[0]["response"].pop("policy_version")
events[0]["request"] = {"policy_version": "v100"}
events[2]["response"]["choices"][0]["logprobs"]["content"].pop()
events[4]["response"]["policy_version"] = "v101"
print(json.dumps(capture))
PY
```

Compare stdout to [exit 0](synthetic.out) and [exit 1](faults.out). Exit 0 means the supplied records agreed. Exit 1 identifies missing or inconsistent evidence by row. Exit 2 rejects invalid or ambiguous captures, including duplicate keys, reused IDs and orphan engine records. The CLI never infers completeness of the timeline.

For run `2a97516c354b6884`, step 4 links failure `bac5cf4c2e8789f7` and retry `72ebf5b386e16d16`. The second example leaves IDs [40,41] with one score of -0.1. Only the retry reports `length`. Step 3 lacks a body version despite the submission label. Step 8 conflicts with the trace. Both report `unknown`. Run and request identifiers are the first 16 hex digits of SHA-256 over the UTF-8 ID. The join uses full IDs.

## Replay optional scoring

Add the [synthetic prompt trace](synthetic-prefill.json) to the same local insertion. The [three runs](prefill.out) share scoring ID `e70bc93a56dcbae4`. The first matches. A token that absorbs the leading space reports `span@0`. Removing the version leaves aligned scores and an unknown scorer. All three preserve `inserted`.

```bash
P=docs/evidence/0021-async-rl-sampling/P4
for fault in none cross-boundary absent-version
do
    python3 - "$P" "$fault" <<'PY' | python3 tests/extension/engine_probe.py
import json, sys
from pathlib import Path
folder = Path(sys.argv[1])
data = json.loads((folder / "synthetic.json").read_text())
score = json.loads((folder / "synthetic-prefill.json").read_text())
if sys.argv[2] == "cross-boundary":
    score["engine"]["score-1"]["tokens"][0]["bytes"].append(32)
if sys.argv[2] == "absent-version":
    del score["prefill"]["response"]["policy_version"]
data["events"][3]["prefill"] = score["prefill"]
data["engine"].update(score["engine"])
print(json.dumps(data))
PY
    echo "$fault exit $?"
done
```

## Connect independent records

Use a dedicated, authorized, zero-charge instance with small existing test checkpoints. For the full schedule provide distinct v100, v101 and v103 weights, a child switch, and access to per-request load and selected-token traces. A synthetic prompt and a controlled same-step failure suffice for the first capture. Never switch shared weights. Obtain separate authorization for prefill.

1. Freeze a trusted `weights` manifest from the checkpoint loader. Map each public version label to its lowercase SHA-256 digest. Never derive the manifest from the response.
2. Project the [export](../../../../src/sprout/_run/export.py#L138) into ordered `events`. Keep run ID, step, status and the body fields shown in the fixture. Use one text choice. Include every retry in journal order. Omit headers, credentials and private content. Use only non-sensitive labels. An absent authoritative body version must remain absent.
3. Independently export `engine`, keyed by response ID. Bind each dispatch to run ID, step, one-based occurrence and status. Include the actual loaded weight digest per call. Keep tokens in order with integer ID, zero-based byte offset and byte array. Include the selected token's finite, nonpositive log probability. Preserve precision and bytes, even when a token splits a UTF-8 character. Never reconstruct trace values from the body.
4. Normalize the response into `choices[0].message.content`, `token_ids` and `logprobs.content` as in the fixture. Use exact selected scores and byte arrays. The comparator requires exact numeric agreement and full UTF-8 reconstruction. Unsupported fields stay missing. Do not pad scores or substitute top candidates.
5. For a local insertion, leave `prefill` absent. To check a separately captured score, attach the original rendered prefix, suffix and scoring response as in the [scored fixture](../../../../tests/extension/test_engine_probe.py#L116). Supply full prompt IDs and position-indexed scores. Outside the insertion, scores may be null. Record template and tokenizer identifiers and the full prompt trace under the scoring request ID. Mark its trace status `prefill`. Check both boundaries against the original insertion. A separate scorer version never identifies a generating policy.
6. Pipe the sanitized object into the same command. Keep actual captures outside Git. Compare the returned IDs to the independent dispatch log. Authentication, journal completeness, fork history, training eligibility, cross-delivery replay and billing require separate checks.

## Local resource check

Before installing test dependencies, the active Python was 3.13.13. The [inventory](inventory.txt) shows no matching server executable or engine package there. Seven cache entries matched file patterns. No authorized test checkpoint and dedicated engine pair was identified. File counts cannot establish usability or permission. The scan reads filenames and process names only. It does not inspect endpoints, weights or process arguments.

```bash
python3 - <<'PY'
import importlib.util, os, shutil, subprocess
from pathlib import Path

for name in [
    "vllm",
    "sglang",
    "llama-server",
    "ollama",
    "llama-cli",
    "text-generation-launcher",
    "nvidia-smi",
]:
    print("PATH", name, bool(shutil.which(name)))
for name in ["vllm", "sglang", "llama_cpp", "transformers", "torch", "mlx_lm", "onnxruntime"]:
    print("python", name, bool(importlib.util.find_spec(name)))
home = Path.home()
for label, root in [
    ("HF", Path(os.getenv("HF_HUB_CACHE", Path(os.getenv("HF_HOME", home / ".cache/huggingface")) / "hub"))),
    ("ollama", Path(os.getenv("OLLAMA_MODELS", home / ".ollama/models"))),
    ("llama.cpp", home / ".cache/llama.cpp"),
    ("models", home / "models"),
    ("shared", Path("/opt/models")),
    ("project", Path.cwd()),
]:
    print(
        label,
        "present",
        root.is_dir(),
        "weights or manifests",
        sum(
            1
            for p in root.rglob("*")
            if p.is_file()
            and (p.suffix in (".safetensors", ".gguf", ".bin", ".onnx", ".pt") or "manifests" in p.parts)
        ),
    )
print(
    "engine process names",
    sum(
        any(n in name.lower() for n in ("vllm", "sglang", "llama", "text-generation"))
        for name in subprocess.check_output(["ps", "-eo", "comm="], text=True).splitlines()
    ),
)
PY
```

## Reproduce the local checks

Linux x86_64, CPython 3.12.3, pytest 9.2.0, Harbor 0.22.0, httpx 0.28.1, hatchling 1.33.0, Ruff 0.17.8, mypy 2.5.0. Use a fresh Python environment outside the checkout. Put Ubuntu Noble's ShellCheck 0.9.0 on PATH. Keep the live Podman store isolated.

```bash
python3 -m pip install -e '.[dev]'
export SPROUT_PODMAN_STORE="$(mktemp -d)/unused-podman"
export PYTHONDONTWRITEBYTECODE=1
python3 -m pytest -q -rs tests/extension/test_engine_probe.py
./gate/run.sh
PYTEST_ADDOPTS=-rs python3 -m pytest -q
python3 ops/contracts/ci_check.py --slot harbor
```

[Recorded output](checks.txt) includes the initial gate failure with ShellCheck 0.12.0. Running the same gate in a clean copy at 81bcc6480f3334a5937fc3e1c2a22c806893273a produced identical output. The findings concern unchanged shell scripts. Ubuntu's ShellCheck 0.9.0 passed all gates. No warnings were suppressed.

The full run passed 835 tests. All 69 skips required a live btrfs store. We selected a nonexistent private store to avoid interfering with other workloads. Harbor emitted 76 deprecation warnings. The 30 P4 tests ran without skips.
