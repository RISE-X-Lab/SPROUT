"""Compare sanitized gateway events to independent engine records without making requests."""

import hashlib
import json
import math
import re
import sys
from collections import Counter


def fingerprint(value):
    return hashlib.sha256(value.encode()).hexdigest()[:16]


def check(condition, reason):
    if not condition:
        raise ValueError(reason)


def version(body, trace, weights, issues):
    label = body.get("policy_version")
    digest = trace.get("weights_sha256")
    if not isinstance(label, str) or not label.strip() or label == "unknown":
        issues.append("missing_version")
    elif not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest):
        issues.append("missing_weights")
    elif weights.get(label) != digest:
        issues.append("weight_conflict")
    else:
        return label
    return "unknown"


def compare_tokens(text, ids, scores, tokens):
    if not all(isinstance(v, list) and v for v in (ids, scores, tokens)):
        return "missing_vector"
    if len(ids) != len(tokens) or len(scores) != len(tokens):
        return "length"
    output = text.encode()
    offset = 0
    for i, (token_id, score, token) in enumerate(zip(ids, scores, tokens, strict=True)):
        if not isinstance(score, dict) or not isinstance(token, dict):
            return f"missing_token@{i}"
        if (
            type(token_id) is not int
            or token_id < 0
            or type(token.get("id")) is not int
            or token["id"] != token_id
        ):
            return f"id@{i}"
        if type(token.get("offset")) is not int or token["offset"] != offset:
            return f"offset@{i}"
        for item in (score, token):
            piece = item.get("bytes")
            if (
                not isinstance(piece, list)
                or not piece
                or not all(type(b) is int and 0 <= b <= 255 for b in piece)
            ):
                return f"bytes@{i}"
            p = item.get("logprob")
            if type(p) not in (float, int) or not math.isfinite(p) or p > 0:
                return f"logprob@{i}"
        if token["logprob"] != score["logprob"]:
            return f"logprob@{i}"
        if token["bytes"] != score["bytes"] or not output.startswith(bytes(token["bytes"]), offset):
            return f"bytes@{i}"
        offset += len(token["bytes"])
    if offset != len(output):
        return "output_length"
    return None


def compare(capture):
    weights, events, engine = capture["weights"], capture["events"], capture["engine"]
    check(
        isinstance(events, list) and events and isinstance(engine, dict) and isinstance(weights, dict),
        "shape",
    )
    seen = set()
    attempts = Counter()
    rows = []
    for event in events:
        run, step, status, body = (event[k] for k in ("run_id", "step", "status", "response"))
        check(isinstance(run, str) and run and type(step) is int and step > 0, "identity")
        check(re.fullmatch(r"ok|inserted|upstream_[45][0-9]{2}", status), "status")
        attempts[run, step] += 1
        n = attempts[run, step]
        issues = []
        row = dict(run=fingerprint(run), step=step, occurrence=n, status=status, issues=issues)
        rows.append(row)
        if status == "inserted":
            continue
        key = body.get("id")
        row["policy_version"] = "unknown"
        if not isinstance(key, str) or not key.strip():
            issues.append("missing_id")
            continue
        check(key not in seen, "duplicate_request")
        seen.add(key)
        row["request"] = fingerprint(key)
        trace = engine.get(key, {})
        if (
            (trace.get("run_id"), trace.get("step"), trace.get("occurrence"), trace.get("status"))
            != (run, step, n, status)
            or type(trace.get("step")) is not int
            or type(trace.get("occurrence")) is not int
        ):
            issues.append("unbound_attempt")
            continue
        row["policy_version"] = version(body, trace, weights, issues)
        if status == "ok":
            choices = body.get("choices")
            if not isinstance(choices, list) or len(choices) != 1:
                issues.append("expected_one_choice")
                continue
            choice = choices[0]
            error = compare_tokens(
                choice["message"]["content"],
                choice.get("token_ids"),
                (choice.get("logprobs") or {}).get("content"),
                trace.get("tokens"),
            )
            if error:
                issues.append(error)
            else:
                row["positions"] = list(range(len(trace["tokens"])))
    check(seen and not engine.keys() - seen, "unmatched_engine_records")
    check(any(row["status"] == "ok" for row in rows), "no_generation")
    return rows


def unique_fields(pairs):
    result = dict(pairs)
    check(len(result) == len(pairs), "duplicate_field")
    return result


def main():
    try:
        rows = compare(json.load(sys.stdin, object_pairs_hook=unique_fields))
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        print("Invalid or ambiguous capture", file=sys.stderr)
        return 2
    for row in rows:
        print(json.dumps(row, sort_keys=True))
    return int(any(row["issues"] for row in rows))


if __name__ == "__main__":
    sys.exit(main())
