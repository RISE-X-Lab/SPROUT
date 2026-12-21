import json
from pathlib import Path

import pytest

from tests.extension.engine_probe import compare


@pytest.fixture
def capture():
    path = Path(__file__).parents[2] / "docs/evidence/0021-async-rl-sampling/P4/synthetic.json"
    return json.loads(path.read_text())


def test_switch_retry_and_local_insertion(capture):
    rows = compare(capture)
    assert [(r["step"], r["occurrence"], r["status"], r.get("policy_version")) for r in rows] == [
        (3, 1, "ok", "v100"),
        (4, 1, "upstream_503", "v101"),
        (4, 2, "ok", "v101"),
        (5, 1, "inserted", None),
        (8, 1, "ok", "v103"),
    ]
    assert [r.get("positions") for r in rows] == [[0, 1], None, [0, 1], None, [0, 1]]
    assert all(not r["issues"] for r in rows)


@pytest.mark.parametrize("fault", ["absent", "conflict", "unbound", "wrong_attempt"])
def test_no_version_inference(capture, fault):
    event = capture["events"][2]
    body = event["response"]
    event["request"] = {"policy_version": "v101"}
    event["headers"] = {"Authorization": "sentinel", "version": "v101"}
    body["model"] = "v101"
    if fault == "absent":
        del body["policy_version"]
    elif fault == "conflict":
        body["policy_version"] = "v100"
    elif fault == "unbound":
        del capture["engine"]["q4-2"]["weights_sha256"]
    else:
        capture["engine"]["q4-2"]["occurrence"] = 1
    rows = compare(capture)
    assert rows[2]["policy_version"] == "unknown"
    assert rows[2]["issues"]
    assert "sentinel" not in json.dumps(rows)
    assert not rows[-1]["issues"]


@pytest.mark.parametrize(
    ("fault", "reason"),
    [
        ("absent", "missing_vector"),
        ("null", "missing_vector"),
        ("short", "length"),
        ("shift", "logprob@0"),
        ("id", "id@1"),
        ("bytes", "bytes@1"),
        ("output", "bytes@1"),
        ("offset", "offset@1"),
        ("nan", "logprob@1"),
        ("positive", "logprob@1"),
        ("missing", "logprob@1"),
        ("bool", "id@1"),
        ("tail", "output_length"),
    ],
)
def test_reject_only_corrupt_generation(capture, fault, reason):
    choice = capture["events"][2]["response"]["choices"][0]
    scores = choice["logprobs"]["content"]
    match fault:
        case "absent":
            del choice["logprobs"]
        case "null":
            choice["logprobs"] = None
        case "short":
            scores.pop()
        case "shift":
            scores[0]["logprob"], scores[1]["logprob"] = -0.2, -0.1
        case "id":
            choice["token_ids"][1] = 42
        case "bytes":
            scores[1]["bytes"] = [66]
        case "output":
            choice["message"]["content"] = " B"
        case "offset":
            capture["engine"]["q4-2"]["tokens"][1]["offset"] = 0
        case "nan":
            scores[1]["logprob"] = float("nan")
        case "positive":
            scores[1]["logprob"] = 0.1
        case "missing":
            del scores[1]["logprob"]
        case "bool":
            choice["token_ids"][1] = True
        case "tail":
            choice["message"]["content"] += "!"
    rows = compare(capture)
    assert [r["issues"] for r in rows] == [[], [], [reason], [], []]
    assert "positions" not in rows[2]


@pytest.mark.parametrize("fault", ["lost_retry", "duplicate", "empty"])
def test_ambiguous_or_incomplete_capture(capture, fault):
    if fault == "lost_retry":
        capture["events"].pop(1)
    elif fault == "duplicate":
        capture["events"].append(capture["events"][0])
    else:
        capture["events"].clear()
    with pytest.raises(ValueError):
        compare(capture)


@pytest.fixture
def scored(capture):
    event = capture["events"][3]
    event["prefill"] = {
        "prefix": "Q",
        "suffix": "!",
        "response": {
            "id": "score-1",
            "policy_version": "v103",
            "prompt_token_ids": [1, 40, 99, 2],
            "prompt_logprobs": [
                None,
                {"bytes": [32], "logprob": -0.4},
                {"bytes": [229, 165, 189], "logprob": -0.9},
                None,
            ],
        },
    }
    capture["engine"]["score-1"] = {
        "run_id": "demo",
        "step": 5,
        "occurrence": 1,
        "status": "prefill",
        "weights_sha256": "c" * 64,
        "tokenizer": "t1",
        "template": "chat1",
        "tokens": [
            {"offset": 0, "id": 1, "bytes": [81]},
            {"offset": 1, "id": 40, "bytes": [32], "logprob": -0.4},
            {"offset": 2, "id": 99, "bytes": [229, 165, 189], "logprob": -0.9},
            {"offset": 5, "id": 2, "bytes": [33]},
        ],
    }
    return capture


def test_prefill_preserves_insertion(scored):
    row = compare(scored)[3]
    assert row["status"] == "inserted"
    assert row["scorer_version"] == "v103"
    assert "policy_version" not in row
    assert row["prompt_positions"] == [1, 2]
    assert not row["issues"]


@pytest.mark.parametrize(
    "fault", ["prefix", "suffix", "cross_start", "cross_end", "shift", "version", "template"]
)
def test_incomplete_prefill(scored, fault):
    prefill = scored["events"][3]["prefill"]
    trace = scored["engine"]["score-1"]
    if fault in ("prefix", "suffix"):
        prefill[fault] = "?"
    elif fault == "shift":
        prefill["response"]["prompt_logprobs"].pop(0)
    elif fault == "version":
        del prefill["response"]["policy_version"]
    elif fault == "template":
        del trace["template"]
    else:
        i = 0 if fault == "cross_start" else 2
        trace["tokens"][i]["bytes"] += trace["tokens"].pop(i + 1)["bytes"]
        for field in ("prompt_token_ids", "prompt_logprobs"):
            prefill["response"][field].pop(i + 1)
    row = compare(scored)[3]
    assert row["issues"]
    if fault == "version":
        assert row["scorer_version"] == "unknown"
    else:
        assert "prompt_positions" not in row


def test_cli_rejects_short_scores_and_duplicate_keys(capture):
    import subprocess
    import sys

    script = Path(__file__).with_name("engine_probe.py")
    event = capture["events"][2]
    event["headers"] = {"private": "sentinel"}
    event["response"]["choices"][0]["logprobs"]["content"].pop()
    result = subprocess.run(
        [sys.executable, script], input=json.dumps(capture), text=True, capture_output=True
    )
    assert result.returncode == 1
    assert json.loads(result.stdout.splitlines()[2])["issues"] == ["length"]
    assert "sentinel" not in result.stdout + result.stderr
    ambiguous = json.dumps(capture).replace('"id": "q4-2"', '"id": "sentinel", "id": "q4-2"')
    result = subprocess.run([sys.executable, script], input=ambiguous, text=True, capture_output=True)
    assert result.returncode == 2
    assert not result.stdout
    assert "sentinel" not in result.stderr
