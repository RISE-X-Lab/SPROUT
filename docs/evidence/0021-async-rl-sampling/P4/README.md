# Check a generated answer before training · UC-8, P4

## Why

You want to use a generated answer for training. A request failed and the retry returned two tokens. How can you tell whether each token has the right log probability and which weights produced it?

Before P4, you could inspect the exported response but had to compare it with the engine record by hand. A successful response could contain two token IDs and just one score.

## What changed

PR #27 adds an internal offline tool, `tests/extension/engine_probe.py`. It reads one JSON capture from standard input and reports a row for each attempt. You can see which positions matched, where a score diverged and when the policy version must stay `unknown`.

## Scope

The examples use synthetic records. The commands run the real comparator locally. They do not run inference, switch weights, request scoring or incur charges. No public SPROUT command, API or training behavior changed. The tool reports evidence. It cannot accept a sample for a trainer or prove that the supplied records are authentic.

[Accepted ADR-0021, D4 and D6](https://github.com/RISE-X-Lab/SPROUT/blob/69d68afec170bdcacbb2e8887b12443c02b37418/docs/decisions/0021-async-rl-sampling.md) describes the checks.

## Reproduce UC-8

- **Revision** · Use a clean copy of #27 at `a79ea09ed0aab0d28dbf10ed96f019246193d0f7` or its README-only update. The tool and inputs are identical.
- **Working directory** · Start each block at the SPROUT repository root.
- **Environment** · Linux x86_64, Bash, UTF-8, CPython 3.12.3. Use a shell without `set -e` so the failure examples print their exit codes.
- **Dependencies** · Python 3.12 and its standard library suffice. No package installation is needed.
- **Inputs** · Use the checked-in `synthetic.json` and `synthetic-prefill.json` in `docs/evidence/0021-async-rl-sampling/P4`. Each block reads a fresh copy. Changes stay in memory.
- **Safety** · No credentials, private traces, network, GPU or running service are needed. Do not paste real headers or private prompts.

Read the printed **probe exit** or case exit, since the final `echo` has its own exit status. The eligibility guidance below applies to a request that requires the evidence in question.

### Step 1. Inspect the two tokens in the retry

Read the third event, request `q4-2`. Print each position, token ID, bytes and selected log probability next to the engine token record.

```bash
P=docs/evidence/0021-async-rl-sampling/P4
python3.12 -V
python3.12 -I - "$P/synthetic.json" <<'PY'
import json, sys
with open(sys.argv[1]) as f:
    data = json.load(f)
body = data["events"][2]["response"]
choice = body["choices"][0]
print(body["id"], repr(choice["message"]["content"]))
for i, token in enumerate(data["engine"][body["id"]]["tokens"]):
    score = choice["logprobs"]["content"][i]
    print(i, choice["token_ids"][i], score["bytes"], score["logprob"], token)
PY
```

**Expect** two rows and exit 0. The answer begins with a space.

**Observed** on 2026-12-19

```text
Python 3.12.3
q4-2 ' A'
0 40 [32] -0.1 {'offset': 0, 'id': 40, 'bytes': [32], 'logprob': -0.1}
1 41 [65] -0.2 {'offset': 1, 'id': 41, 'bytes': [65], 'logprob': -0.2}
```

Position 0 is token 40, byte 32 (space), with log probability -0.1. Position 1 is token 41, byte 65 (A), with -0.2. The dictionaries on the right agree. Together the bytes reconstruct ` A` exactly. The next step checks this automatically.

### Step 2. Check the generation and separate the failed attempt (C12, C14)

Run the comparator on the unchanged capture. Look at rollout step 4 and the local insertion at step 5.

```bash
P=docs/evidence/0021-async-rl-sampling/P4
python3.12 -I tests/extension/engine_probe.py < "$P/synthetic.json"
echo "probe exit $?"
```

**Expect** exit 0. Step 4 must have two occurrences with distinct request IDs. Only the successful retry should show `positions`.

**Observed** on 2026-12-19 (excerpt)

```text
{"issues": [], "occurrence": 1, "policy_version": "v101", "request": "bac5cf4c2e8789f7", "run": "2a97516c354b6884", "status": "upstream_503", "step": 4, "weights_sha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"}
{"issues": [], "occurrence": 2, "policy_version": "v101", "positions": [0, 1], "request": "72ebf5b386e16d16", "run": "2a97516c354b6884", "status": "ok", "step": 4, "weights_sha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"}
{"issues": [], "occurrence": 1, "run": "2a97516c354b6884", "status": "inserted", "step": 5}
probe exit 0
```

The 503 remains visible for audit. It produced no usable generation. Occurrence 2 has `status: ok`, empty `issues`, both zero-based positions and version `v101`. It passes these checks. The insertion stays in the context without generated positions or a generating policy. It stays masked by default.

Compare the run, step and occurrence before comparing versions. The tool joins full request IDs. It prints the first 16 hexadecimal digits of SHA-256 for run and request IDs. Other captures will have different IDs. Match the loaded digest to the manifest entry for the response body's version. The repeated letters here are synthetic digests.

### Step 3. Remove a version, truncate the retry and contradict the weights (C12, C14)

Keep the submission label at step 3 but remove the response version. Leave the two retry IDs with only one score. Change step 8's body to `v101` while its trace still points to `v103`.

```bash
P=docs/evidence/0021-async-rl-sampling/P4
python3.12 -I - "$P/synthetic.json" <<'PY' | python3.12 -I tests/extension/engine_probe.py
import json, sys
with open(sys.argv[1]) as f:
    data = json.load(f)
events = data["events"]
events[0]["response"].pop("policy_version")
events[0]["request"] = {"policy_version": "v100"}
events[2]["response"]["choices"][0]["logprobs"]["content"].pop()
events[4]["response"]["policy_version"] = "v101"
print(json.dumps(data))
PY
echo "probe exit $?"
```

**Expect** exit 1 with three different issues. Compare each request to its original row.

**Observed** on 2026-12-19 (excerpt)

```text
{"issues": ["missing_version"], "occurrence": 1, "policy_version": "unknown", "positions": [0, 1], "request": "135b2916aa036093", "run": "2a97516c354b6884", "status": "ok", "step": 3}
{"issues": ["length"], "occurrence": 2, "policy_version": "v101", "request": "72ebf5b386e16d16", "run": "2a97516c354b6884", "status": "ok", "step": 4, "weights_sha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"}
{"issues": ["weight_conflict"], "occurrence": 1, "policy_version": "unknown", "positions": [0, 1], "request": "48af9f7827854fc2", "run": "2a97516c354b6884", "status": "ok", "step": 8}
probe exit 1
```

- Step 3 reports `missing_version`. A submission label cannot establish which weights served a request.
- Step 4 reports `length` for the same retry, `72ebf5b386e16d16`. The response succeeded, but the missing score disqualifies it when generated scores are required. Never pad it with zero.
- Step 8 reports `weight_conflict`. Both steps 3 and 8 retain aligned tokens but fail a known-version requirement. Neither the trace alone nor a header supplies a fallback.

### Step 4. Detect a shifted score even when both vectors have length two (C14)

Swap the two retry log probabilities. Leave the token IDs, bytes and trace unchanged.

```bash
P=docs/evidence/0021-async-rl-sampling/P4
python3.12 -I - "$P/synthetic.json" <<'PY' | python3.12 -I tests/extension/engine_probe.py
import json, sys
with open(sys.argv[1]) as f:
    data = json.load(f)
scores = data["events"][2]["response"]["choices"][0]["logprobs"]["content"]
scores[0]["logprob"], scores[1]["logprob"] = scores[1]["logprob"], scores[0]["logprob"]
print(json.dumps(data))
PY
echo "probe exit $?"
```

**Expect** exit 1 with `logprob@0`. A count check alone would miss this error.

**Observed** on 2026-12-19 (excerpt)

```text
{"issues": ["logprob@0"], "occurrence": 2, "policy_version": "v101", "request": "72ebf5b386e16d16", "run": "2a97516c354b6884", "status": "ok", "step": 4, "weights_sha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"}
probe exit 1
```

The first mismatch is at position 0. Its score is now -0.2 instead of -0.1. The version still matches. Withhold this sample from a request that requires aligned generated scores.

### Step 5. Distinguish inserted text from optional prefill scores (C17 prerequisites)

Attach the existing scoring response to the insertion. Repeat with a token crossing the left edge and then with the scorer version removed. Each case starts from the original text `Q 好!`.

```bash
P=docs/evidence/0021-async-rl-sampling/P4
for fault in none cross-boundary absent-version
do
    python3.12 -I - "$P" "$fault" <<'PY' | python3.12 -I tests/extension/engine_probe.py
import json, sys
from pathlib import Path
folder = Path(sys.argv[1])
data = json.loads((folder / "synthetic.json").read_text(encoding="utf-8"))
score = json.loads((folder / "synthetic-prefill.json").read_text(encoding="utf-8"))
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

**Expect** case exits 0, 1 and 1. Compare the same scoring request and `inserted` status across all three rows.

**Observed** on 2026-12-19 (excerpt)

```text
{"issues": [], "occurrence": 1, "prompt_positions": [1, 2], "request": "e70bc93a56dcbae4", "run": "2a97516c354b6884", "scorer_version": "v103", "status": "inserted", "step": 5, "weights_sha256": "cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc"}
none exit 0
{"issues": ["span@0"], "occurrence": 1, "request": "e70bc93a56dcbae4", "run": "2a97516c354b6884", "scorer_version": "v103", "status": "inserted", "step": 5, "weights_sha256": "cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc"}
cross-boundary exit 1
{"issues": ["missing_version"], "occurrence": 1, "prompt_positions": [1, 2], "request": "e70bc93a56dcbae4", "run": "2a97516c354b6884", "scorer_version": "unknown", "status": "inserted", "step": 5}
absent-version exit 1
```

- `none` matches prompt positions 1 and 2, the space and 好. Their UTF-8 bytes start at offset 1 and end before offset 5. Version `v103` identifies the scorer. The text remains inserted and masked unless the trainer explicitly enables valid scores.
- `span@0` means the token at prompt position 0 also covers the leading space. The score cannot be assigned to the insertion alone. Keep it masked and reject the sample for requests requiring aligned insertion scores.
- `missing_version` leaves the positions intact but the scorer unknown. Do not claim a verified scorer. A request requiring that proof cannot use this result.

Without a scoring requirement, an unscored insertion can remain as masked context. None of these checks initiates a scoring call.

### Step 6. Recognize an unusable capture

Submit a duplicate JSON field to simulate ambiguous input.

```bash
printf '%s\n' '{"events":[],"events":[]}' | python3.12 -I tests/extension/engine_probe.py
echo "probe exit $?"
```

**Expect** exit 2 and a diagnostic on standard error, with no attempt rows.

**Observed** on 2026-12-19

```text
Invalid or ambiguous capture
probe exit 2
```

Stop using this capture. Recover unambiguous records before evaluating any sample. Exit 1 gives individual rows for diagnosis. Neither code authorizes a new inference request.

## Verification

All six steps ran locally on 2026-12-19 with no skips. Steps 2, 3 and 5 reproduced the saved output byte for byte, excluding the added shell exit labels in steps 2 and 3. Steps 1, 4 and 6 show new local observations.

[Normal output](synthetic.out) · [Missing and conflicting evidence](faults.out) · [Prefill cases](prefill.out) · [Tests](../../../../tests/extension/test_engine_probe.py)

The [earlier suite log](checks.txt) covers code revision `73346ac` on 2026-12-18. It records 30 focused passes, 835 full-suite passes, 69 live-store skips, 76 Harbor deprecation warnings and 100 successful Harbor checks. Ubuntu ShellCheck 0.9.0 passed. ShellCheck 0.12.0 reported the same warnings on the base and the P4 branch. These figures describe the earlier run only.

## What still needs a live test

The [original inventory](inventory.txt) did not establish access to a dedicated, authorized engine and test weights. The examples cannot prove real weight switches, complete fork history, delivery to a consumer, replay before acknowledgment, loss masks or billing. Optional prefill needs separate authorization. No live acceptance is claimed.

## Capture requirements for a future authorized run

Use a dedicated, authorized, zero-charge instance with small existing test checkpoints. For the full schedule provide distinct v100, v101 and v103 weights, a child switch, and access to per-request load and selected-token traces. A synthetic prompt and a controlled same-step failure suffice for the first capture. Never switch shared weights. Obtain separate authorization for prefill.

1. Freeze a trusted `weights` manifest from the checkpoint loader. Map each public version label to its lowercase SHA-256 digest. Never derive the manifest from the response.
2. Project the [export](../../../../src/sprout/_run/export.py#L138) into ordered `events`. Keep run ID, step, status and the body fields shown in the fixture. Use one text choice. Include every retry in journal order. Omit headers, credentials and private content. Use only non-sensitive labels. An absent authoritative body version must remain absent.
3. Independently export `engine`, keyed by response ID. Bind each dispatch to run ID, step, one-based occurrence and status. Include the actual loaded weight digest per call. Keep tokens in order with integer ID, zero-based byte offset and byte array. Include the selected token's finite, nonpositive log probability. Preserve precision and bytes, even when a token splits a UTF-8 character. Never reconstruct trace values from the body.
4. Normalize the response into `choices[0].message.content`, `token_ids` and `logprobs.content` as in the fixture. Use exact selected scores and byte arrays. The comparator requires exact numeric agreement and full UTF-8 reconstruction. Unsupported fields stay missing. Do not pad scores or substitute top candidates.
5. For a local insertion, leave `prefill` absent. To check a separately captured score, attach the original rendered prefix, suffix and scoring response as in the [scored fixture](../../../../tests/extension/test_engine_probe.py#L116). Supply full prompt IDs and position-indexed scores. Outside the insertion, scores may be null. Record template and tokenizer identifiers and the full prompt trace under the scoring request ID. Mark its trace status `prefill`. Check both boundaries against the original insertion. A separate scorer version never identifies a generating policy.
6. Pipe the sanitized object into the same command. Keep actual captures outside Git. Compare the returned IDs to the independent dispatch log. Authentication, journal completeness, fork history, training eligibility, cross-delivery replay and billing require separate checks.
