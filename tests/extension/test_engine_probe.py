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
