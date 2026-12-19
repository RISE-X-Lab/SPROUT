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
def connect(directory):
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
            assert code in (0, -signal.SIGKILL)
            assert child.stdout.read() == ""


def exchange(child, message, event):
    print(json.dumps(message), file=child.stdin, flush=True)
    assert select.select([child.stdout], [], [], 5)[0]
    reply = json.loads(child.stdout.readline())
    print(json.dumps({"pid": child.pid, **reply}))
    assert reply["event"] == event
    return reply


@pytest.mark.parametrize("after_commit", [False, True], ids=["before-commit", "after-commit"])
def test_recover_unacknowledged_and_unread(tmp_path, after_commit):
    first = delivery(1, 0)
    unread = delivery(2, 0.75)
    pending = {row["delivery"]: row for row in (first, unread)}
    with connect(tmp_path) as child:
        assert exchange(child, first, "staged")["record"] == first
        if after_commit:
            exchange(child, "commit", "committed")
        child.kill()
        assert child.wait(timeout=5) == -signal.SIGKILL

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
