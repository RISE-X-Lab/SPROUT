import hashlib
import json
import select
import signal
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

CONSUMER = Path(__file__).with_name("replay_consumer.py")


def delivery(number, reward):
    return {
        "experiment": "study",
        "search": "s1",
        "consumer": "consumer-7",
        "request": "fast",
        "result": f"result-{number}",
        "run": f"run-{number}",
        "delivery": f"d{number}",
        "outcome": {} if reward is None else {"reward": reward},
    }


def records(directory):
    sink = directory / "consumed.json"
    rows = json.loads(sink.read_bytes()) if sink.exists() else []
    print(json.dumps({"disk": rows}))
    return rows


@contextmanager
def connect(directory, expected_exit=0):
    with subprocess.Popen(
        [sys.executable, "-I", str(CONSUMER), str(directory)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    ) as child:
        print(json.dumps({"connect": child.pid}))
        try:
            yield child
        finally:
            child.stdin.close()
            try:
                code = child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                raise
            print(json.dumps({"disconnect": child.pid, "exit": code}))
            assert code == expected_exit
            assert child.stdout.read() == ""


def content_hash(row):
    return hashlib.sha256("".join(row["tokens"]).encode()).hexdigest()


def exchange(child, message, event):
    print(json.dumps(message), file=child.stdin, flush=True)
    assert select.select([child.stdout], [], [], 5)[0]
    reply = json.loads(child.stdout.readline())
    if "tokens" in reply.get("record", {}):
        print(json.dumps({"pid": child.pid, "content_sha256": content_hash(reply["record"])}))
    print(json.dumps({"pid": child.pid, **reply}))
    assert reply["event"] == event
    return reply


@pytest.mark.parametrize("after_commit", [False, True], ids=["before-commit", "after-commit"])
def test_recover_unacknowledged_and_unread(tmp_path, after_commit):
    first = delivery(1, 0)
    unread = delivery(2, 0.75)
    pending = {row["delivery"]: row for row in (first, unread)}
    with connect(tmp_path, -signal.SIGKILL) as child:
        assert exchange(child, first, "staged")["record"] == first
        if after_commit:
            exchange(child, "commit", "committed")
        child.kill()

    assert records(tmp_path) == ([first] if after_commit else [])
    print(json.dumps({"outstanding": list(pending)}))
    with connect(tmp_path) as child:
        for row in list(pending.values()):
            replay = after_commit and row == first
            assert exchange(child, row, "replay" if replay else "staged")["record"] == row
            if not replay:
                exchange(child, "commit", "committed")
            assert records(tmp_path) == ([first] if row == first else [first, unread])
            ack = exchange(child, "ack", "ack")
            assert ack["delivery"] == row["delivery"]
            assert pending.pop(ack["delivery"]) == row
            if row == first:
                assert exchange(child, "ack", "ack") == ack
                assert pending.pop(ack["delivery"], None) is None
                assert records(tmp_path) == [first]
    print(json.dumps({"outstanding": list(pending)}))
    assert not pending
    assert records(tmp_path) == [first, unread]


@pytest.mark.parametrize("reward", [0.75, 0, None], ids=["nonzero", "zero", "absent"])
def test_lost_ack_preserves_verifier_outcome(tmp_path, reward):
    row = delivery(3, reward)
    verifier = {"run": "run-3", "result": "result-3", "present": reward is not None, "value": reward}
    print(json.dumps({"fixture_verifier": verifier}))
    with connect(tmp_path) as child:
        exchange(child, row, "staged")
        exchange(child, "commit", "committed")
        lost = exchange(child, "ack", "ack")
        print(json.dumps({"dropped_ack": lost["delivery"]}))
    assert records(tmp_path) == [row]
    with connect(tmp_path) as child:
        received = exchange(child, row, "replay")["record"]
        assert received == row
        assert received["run"] == verifier["run"]
        assert received["result"] == verifier["result"]
        assert ("reward" in received["outcome"]) == verifier["present"]
        assert received["outcome"].get("reward") == verifier["value"]
        assert exchange(child, "ack", "ack") == lost == {"event": "ack", "delivery": "d3"}
    assert records(tmp_path) == [row]


def scored_delivery(revision, score):
    tokens = ["A", " ", "雪", "B"]
    return {
        **delivery(1, 0),
        "revision": revision,
        "tokens": tokens,
        "token_ids": [10, 20, 21, 11],
        "origin": ["generated", "inserted", "inserted", "generated"],
        "source": ["sampling", "prefill", "prefill", "sampling"],
        "policy_version": ["v100", None, None, "v101"],
        "loss_mask": [1, 0, 0, 1],
        "score": score,
    }


def test_rescore_while_unacknowledged(tmp_path):
    revisions = {"r1": {"call": "prefill-1", "scorer": "v103", "logprobs": [-0.2, -0.6]}}
    request = ("study", "s1", "consumer-7", "fast")
    pinned = {}

    def poll():
        revision = pinned.setdefault(request, next(reversed(revisions)))
        row = scored_delivery(revision, revisions[revision])
        print(json.dumps({"fixture_poll": request, "revision": revision, "delivery": row["delivery"]}))
        return row

    with connect(tmp_path) as child:
        first = exchange(child, poll(), "staged")["record"]
        assert first["revision"] == "r1"
        assert first["delivery"] == "d1"
        assert first["score"] == revisions["r1"]
        assert first["origin"] == ["generated", "inserted", "inserted", "generated"]
        assert first["policy_version"][1:3] == [None, None]
        assert first["source"][1:3] == ["prefill", "prefill"]
        assert first["token_ids"] == [10, 20, 21, 11]
        assert first["loss_mask"] == [1, 0, 0, 1]
        assert "".join(first["tokens"]).encode() == "A 雪B".encode()
        exchange(child, "commit", "committed")
        assert records(tmp_path) == [first]
        revisions["r2"] = {"call": "prefill-2", "scorer": "v104", "logprobs": [-0.7, -0.3]}
        rescored = scored_delivery("r2", revisions["r2"])
        assert rescored["tokens"] == first["tokens"]
        assert rescored["token_ids"] == first["token_ids"]
        print(
            json.dumps(
                {
                    "fixture_rescore": revisions,
                    "content_sha256": content_hash(rescored),
                    "outstanding": ["d1"],
                }
            )
        )
        assert revisions["r2"]["scorer"] != first["score"]["scorer"]
        assert revisions["r2"]["logprobs"] != first["score"]["logprobs"]

    with connect(tmp_path) as child:
        redelivery = poll()
        assert redelivery == first
        replay = exchange(child, redelivery, "replay")["record"]
        assert replay == first
        assert records(tmp_path) == [first]
        assert exchange(child, "ack", "ack")["delivery"] == "d1"
    assert records(tmp_path) == [first]


def test_reject_changed_replays_without_ack(tmp_path):
    row = scored_delivery("r1", {"call": "prefill-1", "scorer": "v103", "logprobs": [-0.2, -0.6]})
    with connect(tmp_path) as child:
        exchange(child, row, "staged")
        exchange(child, "commit", "committed")
    with connect(tmp_path) as child:
        exchange(child, row, "replay")
        for field, value in {
            "delivery": "replacement",
            "result": "other-result",
            "revision": "r2",
            "tokens": ["A", " ", "雨", "B"],
            "token_ids": [10, 21, 20, 11],
            "loss_mask": [1, 0, 1, 1],
            "origin": ["generated"] * 4,
            "source": ["sampling"] * 4,
            "policy_version": ["v100"] * 4,
            "score": {**row["score"], "scorer": "v104"},
        }.items():
            print(json.dumps({"fixture_changed": field}))
            exchange(child, {**row, field: value}, "conflict")
            exchange(child, "ack", "refused")
        print(json.dumps({"fixture_changed": "logprobs"}))
        exchange(child, {**row, "score": {**row["score"], "logprobs": [-0.2, -0.1]}}, "conflict")
        exchange(child, "ack", "refused")
        assert records(tmp_path) == [row]
        exchange(child, row, "replay")
        assert exchange(child, "ack", "ack")["delivery"] == "d1"


def test_distinct_requests_and_consumers_can_each_consume_the_same_result(tmp_path):
    first = delivery(1, 0)
    rows = [
        first,
        {**first, "delivery": "d2", "request": "another"},
        {**first, "delivery": "d3", "consumer": "consumer-8"},
    ]
    with connect(tmp_path) as child:
        for row in rows:
            exchange(child, row, "staged")
            exchange(child, "commit", "committed")
            assert exchange(child, "ack", "ack")["delivery"] == row["delivery"]
    assert records(tmp_path) == rows
