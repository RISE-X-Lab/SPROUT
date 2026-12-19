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


def aligned_positions(text, ids, scores, tokens, span=None):
    check(all(isinstance(v, list) and v for v in (ids, scores, tokens)), "missing_vector")
    check(len(ids) == len(tokens) == len(scores), "length")
    output = text.encode()
    start, end = span if span else (0, len(output))
    positions = []
    offset = 0
    for i, (token_id, score, token) in enumerate(zip(ids, scores, tokens, strict=True)):
        check(isinstance(token, dict), f"missing_token@{i}")
        check(
            type(token_id) is int
            and token_id >= 0
            and type(token.get("id")) is int
            and token["id"] == token_id,
            f"id@{i}",
        )
        check(type(token.get("offset")) is int and token["offset"] == offset, f"offset@{i}")
        piece = token.get("bytes")
        check(
            isinstance(piece, list) and piece and all(type(b) is int and 0 <= b <= 255 for b in piece),
            f"bytes@{i}",
        )
        check(output.startswith(bytes(piece), offset), f"bytes@{i}")
        left = offset
        offset += len(piece)
        if offset <= start or left >= end:
            continue
        check(start <= left and offset <= end, f"span@{i}")
        check(isinstance(score, dict), f"missing_token@{i}")
        actual = score.get("bytes")
        check(actual == piece and all(type(b) is int for b in actual), f"bytes@{i}")
        for item in (score, token):
            p = item.get("logprob")
            check(type(p) in (float, int) and math.isfinite(p) and p <= 0, f"logprob@{i}")
        check(token["logprob"] == score["logprob"], f"logprob@{i}")
        positions.append(i)
    check(offset == len(output), "output_length")
    check(positions, "empty_span")
    return positions


def prefill_positions(event, body, trace):
    for field in ("tokenizer", "template"):
        check(isinstance(trace.get(field), str) and trace[field].strip(), f"missing_{field}")
    prefix = event["prefill"]["prefix"]
    suffix = event["prefill"]["suffix"]
    choices = event["response"]["choices"]
    check(isinstance(choices, list) and len(choices) == 1, "expected_one_choice")
    insertion = choices[0]["message"]["content"]
    start = len(prefix.encode())
    return aligned_positions(
        prefix + insertion + suffix,
        body.get("prompt_token_ids"),
        body.get("prompt_logprobs"),
        trace.get("tokens"),
        (start, start + len(insertion.encode())),
    )


def generation_positions(body, trace):
    choices = body.get("choices")
    check(isinstance(choices, list) and len(choices) == 1, "expected_one_choice")
    choice = choices[0]
    return aligned_positions(
        choice["message"]["content"],
        choice.get("token_ids"),
        (choice.get("logprobs") or {}).get("content"),
        trace.get("tokens"),
    )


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
            if "prefill" not in event:
                continue
            body = event["prefill"]["response"]
            status = "prefill"
        field = "scorer_version" if status == "prefill" else "policy_version"
        row[field] = "unknown"
        key = body.get("id") if isinstance(body, dict) else None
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
        row[field] = version(body, trace, weights, issues)
        if row[field] != "unknown":
            row["weights_sha256"] = trace["weights_sha256"]
        try:
            if status == "prefill":
                row["prompt_positions"] = prefill_positions(event, body, trace)
            elif status == "ok":
                row["positions"] = generation_positions(body, trace)
        except UnicodeError:
            issues.append("invalid_utf8")
        except ValueError as error:
            issues.append(str(error))
        except (AttributeError, KeyError, IndexError, TypeError, OverflowError):
            issues.append("invalid_token_data")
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
