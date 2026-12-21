# PR #27 Verification · Engine Weights & Per-Token Alignment (`P4`)

> **1 section = 1 command = 1 isolated case.**
> Run every command from the SPROUT repository root (requires Python 3.12+; no network, GPU, or paid inference).

## Input Data Layout

![Input Data Layout](input-data-layout.svg)

All cases below read [`synthetic.json`](synthetic.json) (and [`synthetic-prefill.json`](synthetic-prefill.json) for Cases 5–6) into `tests/extension/engine_probe.py`. Each fault case mutates **exactly one field** in memory so each command verifies one invariant in isolation.

---

## Case 1 · Normal rollout & same-step `503` retry

- **Verifies**: Invariants **I1, I2, I3, I4** on an undamaged multi-turn rollout (`v100 → v101 → inserted → v103`).
- **Expected behavior**:
  - Exit `0`; all 5 rows report `"issues": []`.
  - Step 4 keeps **two** rows: `occurrence=1` (`upstream_503`, no `positions`) and `occurrence=2` (`ok`, `positions=[0, 1]`).
  - Step 5 stays `status="inserted"` with no `policy_version` and no `positions`.
- **Command**:
  ```bash
  python3 tests/extension/engine_probe.py < docs/evidence/0021-async-rl-sampling/P4/synthetic.json
  echo "exit=$?"
  ```
- **Observed result**:
  ```json
  {"issues": [], "occurrence": 1, "policy_version": "v100", "positions": [0, 1], "request": "135b2916aa036093", "run": "2a97516c354b6884", "status": "ok", "step": 3, "weights_sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}
  {"issues": [], "occurrence": 1, "policy_version": "v101", "request": "bac5cf4c2e8789f7", "run": "2a97516c354b6884", "status": "upstream_503", "step": 4, "weights_sha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"}
  {"issues": [], "occurrence": 2, "policy_version": "v101", "positions": [0, 1], "request": "72ebf5b386e16d16", "run": "2a97516c354b6884", "status": "ok", "step": 4, "weights_sha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"}
  {"issues": [], "occurrence": 1, "run": "2a97516c354b6884", "status": "inserted", "step": 5}
  {"issues": [], "occurrence": 1, "policy_version": "v103", "positions": [0, 1], "request": "48af9f7827854fc2", "run": "2a97516c354b6884", "status": "ok", "step": 8, "weights_sha256": "cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc"}
  exit=0
  ```
- **How this proves the expected behavior**:
  - `exit=0` and every row has `"issues": []` → all weights and token-level logprobs agree with engine ground truth.
  - `step: 4` emits `occurrence: 1` (`upstream_503`, no `positions`) and `occurrence: 2` (`ok`, `positions: [0, 1]`) → failed attempts remain auditable without entering the training token sequence.
  - `step: 5` emits only `status: "inserted"` (no `policy_version`, no `positions`) → inserted text stays in context with locked origin and zero fabricated scores.

---

## Case 2 · Missing response `policy_version` must not fall back to request label

- **Verifies**: Invariant **I1** — deleting `response.policy_version` on Step 3 while keeping `request.policy_version = "v100"` must NOT infer `"v100"`.
- **Expected behavior**:
  - Exit `1`.
  - Step 3 reports `"policy_version": "unknown"` and `"issues": ["missing_version"]`.
  - All other 4 rows remain unaffected (`"issues": []`).
- **Command**:
  ```bash
  python3 - docs/evidence/0021-async-rl-sampling/P4/synthetic.json <<'PY' | python3 tests/extension/engine_probe.py
  import json, sys
  d = json.load(open(sys.argv[1]))
  d["events"][0]["response"].pop("policy_version")
  d["events"][0]["request"] = {"policy_version": "v100"}
  print(json.dumps(d))
  PY
  echo "exit=$?"
  ```
- **Observed result**:
  ```json
  {"issues": ["missing_version"], "occurrence": 1, "policy_version": "unknown", "positions": [0, 1], "request": "135b2916aa036093", "run": "2a97516c354b6884", "status": "ok", "step": 3}
  {"issues": [], "occurrence": 1, "policy_version": "v101", "request": "bac5cf4c2e8789f7", "run": "2a97516c354b6884", "status": "upstream_503", "step": 4, "weights_sha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"}
  {"issues": [], "occurrence": 2, "policy_version": "v101", "positions": [0, 1], "request": "72ebf5b386e16d16", "run": "2a97516c354b6884", "status": "ok", "step": 4, "weights_sha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"}
  {"issues": [], "occurrence": 1, "run": "2a97516c354b6884", "status": "inserted", "step": 5}
  {"issues": [], "occurrence": 1, "policy_version": "v103", "positions": [0, 1], "request": "48af9f7827854fc2", "run": "2a97516c354b6884", "status": "ok", "step": 8, "weights_sha256": "cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc"}
  exit=1
  ```
- **How this proves the expected behavior**:
  - Even though the request explicitly carried `"policy_version": "v100"`, Step 3 still outputs `"policy_version": "unknown"`, omits `weights_sha256`, flags `"missing_version"`, and returns `exit=1` → the gate never guesses sampling weights from submission labels.

---

## Case 3 · Response version contradicts engine weights

- **Verifies**: Invariant **I1** — changing Step 8's response label to `"v101"` while the engine actually loaded `v103` (`cccc...`) must be caught as a conflict.
- **Expected behavior**:
  - Exit `1`.
  - Step 8 downgrades to `"policy_version": "unknown"` with `"issues": ["weight_conflict"]`.
  - All other 4 rows remain `"issues": []`.
- **Command**:
  ```bash
  python3 - docs/evidence/0021-async-rl-sampling/P4/synthetic.json <<'PY' | python3 tests/extension/engine_probe.py
  import json, sys
  d = json.load(open(sys.argv[1]))
  d["events"][4]["response"]["policy_version"] = "v101"
  print(json.dumps(d))
  PY
  echo "exit=$?"
  ```
- **Observed result**:
  ```json
  {"issues": [], "occurrence": 1, "policy_version": "v100", "positions": [0, 1], "request": "135b2916aa036093", "run": "2a97516c354b6884", "status": "ok", "step": 3, "weights_sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}
  {"issues": [], "occurrence": 1, "policy_version": "v101", "request": "bac5cf4c2e8789f7", "run": "2a97516c354b6884", "status": "upstream_503", "step": 4, "weights_sha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"}
  {"issues": [], "occurrence": 2, "policy_version": "v101", "positions": [0, 1], "request": "72ebf5b386e16d16", "run": "2a97516c354b6884", "status": "ok", "step": 4, "weights_sha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"}
  {"issues": [], "occurrence": 1, "run": "2a97516c354b6884", "status": "inserted", "step": 5}
  {"issues": ["weight_conflict"], "occurrence": 1, "policy_version": "unknown", "positions": [0, 1], "request": "48af9f7827854fc2", "run": "2a97516c354b6884", "status": "ok", "step": 8}
  exit=1
  ```
- **How this proves the expected behavior**:
  - Step 8 rejects the spoofed `"v101"`, marks `"policy_version": "unknown"` + `"weight_conflict"`, and exits `1` → mismatched policy attribution cannot slip into off-policy RL training.

---

## Case 4 · Short `logprobs` vector (2 token IDs, 1 logprob) must not zero-pad

- **Verifies**: Invariant **I3** — removing the second logprob on Step 4 `occurrence=2` leaves 2 `token_ids` (`[40, 41]`) with only 1 `logprob` (`[-0.1]`).
- **Expected behavior**:
  - Exit `1`.
  - Step 4 `occurrence=2` reports `"issues": ["length"]` and **omits** `positions` (no silent zero-padding).
  - Step 4 `occurrence=1` (`upstream_503`) and all other rows remain unaffected.
- **Command**:
  ```bash
  python3 - docs/evidence/0021-async-rl-sampling/P4/synthetic.json <<'PY' | python3 tests/extension/engine_probe.py
  import json, sys
  d = json.load(open(sys.argv[1]))
  d["events"][2]["response"]["choices"][0]["logprobs"]["content"].pop()
  print(json.dumps(d))
  PY
  echo "exit=$?"
  ```
- **Observed result**:
  ```json
  {"issues": [], "occurrence": 1, "policy_version": "v100", "positions": [0, 1], "request": "135b2916aa036093", "run": "2a97516c354b6884", "status": "ok", "step": 3, "weights_sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}
  {"issues": [], "occurrence": 1, "policy_version": "v101", "request": "bac5cf4c2e8789f7", "run": "2a97516c354b6884", "status": "upstream_503", "step": 4, "weights_sha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"}
  {"issues": ["length"], "occurrence": 2, "policy_version": "v101", "request": "72ebf5b386e16d16", "run": "2a97516c354b6884", "status": "ok", "step": 4, "weights_sha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"}
  {"issues": [], "occurrence": 1, "run": "2a97516c354b6884", "status": "inserted", "step": 5}
  {"issues": [], "occurrence": 1, "policy_version": "v103", "positions": [0, 1], "request": "48af9f7827854fc2", "run": "2a97516c354b6884", "status": "ok", "step": 8, "weights_sha256": "cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc"}
  exit=1
  ```
- **How this proves the expected behavior**:
  - Compared with Case 1, Step 4 `occurrence=2` drops `"positions"`, adds `"issues": ["length"]`, and returns `exit=1` → incomplete token-score vectors are blocked instead of padded.

---

## Case 5 · Opt-in prefill scoring on inserted span (valid byte alignment)

- **Verifies**: Invariant **I4** — attaching [`synthetic-prefill.json`](synthetic-prefill.json) to Step 5 (`" 好"`, tokens `[40, 99]`) records scorer provenance separately without overwriting `inserted`.
- **Expected behavior**:
  - Exit `0`; all 5 rows report `"issues": []`.
  - Step 5 keeps `"status": "inserted"` and **no** `policy_version`, while adding `"scorer_version": "v103"` and `"prompt_positions": [1, 2]`.
- **Command**:
  ```bash
  python3 - docs/evidence/0021-async-rl-sampling/P4 <<'PY' | python3 tests/extension/engine_probe.py
  import json, sys
  from pathlib import Path
  p = Path(sys.argv[1])
  d = json.loads((p / "synthetic.json").read_text())
  s = json.loads((p / "synthetic-prefill.json").read_text())
  d["events"][3]["prefill"] = s["prefill"]
  d["engine"].update(s["engine"])
  print(json.dumps(d))
  PY
  echo "exit=$?"
  ```
- **Observed result**:
  ```json
  {"issues": [], "occurrence": 1, "policy_version": "v100", "positions": [0, 1], "request": "135b2916aa036093", "run": "2a97516c354b6884", "status": "ok", "step": 3, "weights_sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}
  {"issues": [], "occurrence": 1, "policy_version": "v101", "request": "bac5cf4c2e8789f7", "run": "2a97516c354b6884", "status": "upstream_503", "step": 4, "weights_sha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"}
  {"issues": [], "occurrence": 2, "policy_version": "v101", "positions": [0, 1], "request": "72ebf5b386e16d16", "run": "2a97516c354b6884", "status": "ok", "step": 4, "weights_sha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"}
  {"issues": [], "occurrence": 1, "prompt_positions": [1, 2], "request": "e70bc93a56dcbae4", "run": "2a97516c354b6884", "scorer_version": "v103", "status": "inserted", "step": 5, "weights_sha256": "cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc"}
  {"issues": [], "occurrence": 1, "policy_version": "v103", "positions": [0, 1], "request": "48af9f7827854fc2", "run": "2a97516c354b6884", "status": "ok", "step": 8, "weights_sha256": "cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc"}
  exit=0
  ```
- **How this proves the expected behavior**:
  - Step 5 keeps `"status": "inserted"`, never emits `"policy_version"`, records `"scorer_version": "v103"` and exact `"prompt_positions": [1, 2]`, and exits `0` → content origin and prefill scoring stay cleanly separated for downstream RL masking.

---

## Case 6 · Prefill token crosses inserted span byte boundary

- **Verifies**: Invariants **I3, I4** — appending byte `32` (space) to the preceding prompt token (`tokens[0]`) makes it absorb the first byte of `" 好"`, breaking exact span boundaries.
- **Expected behavior**:
  - Exit `1`.
  - Step 5 keeps `"status": "inserted"`, reports `"issues": ["span@0"]`, and **omits** `prompt_positions`.
- **Command**:
  ```bash
  python3 - docs/evidence/0021-async-rl-sampling/P4 <<'PY' | python3 tests/extension/engine_probe.py
  import json, sys
  from pathlib import Path
  p = Path(sys.argv[1])
  d = json.loads((p / "synthetic.json").read_text())
  s = json.loads((p / "synthetic-prefill.json").read_text())
  s["engine"]["score-1"]["tokens"][0]["bytes"].append(32)
  d["events"][3]["prefill"] = s["prefill"]
  d["engine"].update(s["engine"])
  print(json.dumps(d))
  PY
  echo "exit=$?"
  ```
- **Observed result**:
  ```json
  {"issues": [], "occurrence": 1, "policy_version": "v100", "positions": [0, 1], "request": "135b2916aa036093", "run": "2a97516c354b6884", "status": "ok", "step": 3, "weights_sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}
  {"issues": [], "occurrence": 1, "policy_version": "v101", "request": "bac5cf4c2e8789f7", "run": "2a97516c354b6884", "status": "upstream_503", "step": 4, "weights_sha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"}
  {"issues": [], "occurrence": 2, "policy_version": "v101", "positions": [0, 1], "request": "72ebf5b386e16d16", "run": "2a97516c354b6884", "status": "ok", "step": 4, "weights_sha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"}
  {"issues": ["span@0"], "occurrence": 1, "request": "e70bc93a56dcbae4", "run": "2a97516c354b6884", "scorer_version": "v103", "status": "inserted", "step": 5, "weights_sha256": "cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc"}
  {"issues": [], "occurrence": 1, "policy_version": "v103", "positions": [0, 1], "request": "48af9f7827854fc2", "run": "2a97516c354b6884", "status": "ok", "step": 8, "weights_sha256": "cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc"}
  exit=1
  ```
- **How this proves the expected behavior**:
  - Compared with Case 5, `"prompt_positions"` is withheld, `"issues": ["span@0"]` pinpoints the boundary breach, and `exit=1` rejects the misaligned score while preserving `"status": "inserted"`.

---

## Case 7 · Full deterministic unit test suite

- **Verifies**: All 30 deterministic cases in [`tests/extension/test_engine_probe.py`](../../../../tests/extension/test_engine_probe.py) (UTF-8 multi-byte tokens, duplicate keys, orphan engine traces, shifted offsets, non-finite logprobs, absent scorer version).
- **Expected behavior**: `30 passed`, `0 skipped`, exit `0`.
- **Command**:
  ```bash
  python3 -m pytest -q -rs tests/extension/test_engine_probe.py -m 'not slow'
  echo "exit=$?"
  ```
- **Observed result** (archived in [`checks.txt`](checks.txt#L1-L4)):
  ```text
  ..............................                                           [100%]
  30 passed in 0.06s
  exit=0
  ```
- **How this proves the expected behavior**: Every boundary condition and negative case passes deterministically with zero skips. Full local gate logs and environment inventory remain archived in [`checks.txt`](checks.txt) and [`inventory.txt`](inventory.txt).
