"""Observe a separate consumer through a fresh PostgreSQL connection after each process exits."""

import json
import signal
import subprocess
import sys
from pathlib import Path

import psycopg
import pytest
from psycopg.types.json import Jsonb

WORKER = Path(__file__).with_name("d7_consumer.py")
ITEM = dict(
    experiment="study",
    search="s",
    consumer="A",
    request="r",
    result="sample",
    delivery="D1",
    payload={"mask": [1, 1, 1], "reward": 0},
)
KEEP = dict(outcome="consumed")
STALE = dict(outcome="dropped_stale", lag=10)
UNKNOWN = dict(outcome="dropped_incomparable", reason="missing")


def connect(root):
    return psycopg.connect(host=str(root), user="sprout", dbname="sprout")


@pytest.fixture
def sink(socket_dir):
    with connect(socket_dir) as db:
        db.execute("""
            CREATE TABLE decisions (
                delivery text PRIMARY KEY, identity jsonb UNIQUE NOT NULL,
                envelope jsonb NOT NULL, decision jsonb NOT NULL, pending boolean NOT NULL
            );
            CREATE TABLE queue (delivery text PRIMARY KEY REFERENCES decisions);
            CREATE TABLE peer_receipts (delivery text PRIMARY KEY, receipt jsonb NOT NULL)
        """)
    return socket_dir


def worker(sink, command, *, crash=None, conflict=False):
    result = subprocess.run(
        [sys.executable, WORKER, sink],
        input=json.dumps(dict(command, crash=crash)),
        text=True,
        capture_output=True,
        timeout=15,
    )
    expected = -signal.SIGKILL if crash else 3 if conflict else 0
    assert result.returncode == expected, result.stderr
    if crash or conflict:
        assert not result.stdout
        print(f"{crash or 'conflict'} exit={result.returncode} no ACK")
        return None
    return json.loads(result.stdout)


def observe(sink, phase, decision=None, *, queued=0, pending=0, closed=0):
    with connect(sink) as db:
        decisions = db.execute("SELECT delivery, decision, pending FROM decisions").fetchall()
        queue = db.execute("SELECT delivery FROM queue").fetchall()
        receipts = db.execute("SELECT delivery, receipt FROM peer_receipts").fetchall()
    print(f"{phase} decisions={decisions} queue={queue} receipts={receipts}")
    assert decisions == ([("D1", decision, bool(pending))] if decision else [])
    assert queue == [("D1",)] * queued
    assert receipts == ([("D1", decision)] if closed else [])


def deliver(sink, choice, **kwargs):
    return worker(sink, {"item": ITEM, "choice": choice}, **kwargs)


def peer_commit(sink, ack):
    with connect(sink) as db:
        key = ack["delivery"]
        db.execute(
            "INSERT INTO peer_receipts VALUES (%s,%s) ON CONFLICT DO NOTHING", (key, Jsonb(ack["decision"]))
        )
        original = db.execute("SELECT receipt FROM peer_receipts WHERE delivery=%s", (key,)).fetchone()[0]
    return {"delivery": key, "decision": original}


def poll(sink):
    with connect(sink) as db:
        return db.execute("""SELECT id FROM (VALUES ('D1'),('D2')) AS items(id)
            WHERE NOT EXISTS (SELECT FROM peer_receipts WHERE delivery=id) ORDER BY id""").fetchall()


@pytest.mark.parametrize(
    "choice,queued", [(KEEP, 1), (STALE, 0), (UNKNOWN, 0)], ids=["keep", "stale", "unknown"]
)
def test_crash(sink, choice, queued):
    deliver(sink, choice, crash="before_commit")
    observe(sink, "rollback")
    deliver(sink, choice, crash="after_commit")
    observe(sink, "durable", choice, queued=queued, pending=1)
    opposite = STALE if queued else KEEP
    ack = deliver(sink, opposite)
    assert ack == {"delivery": "D1", "decision": choice}
    observe(sink, "restart", choice, queued=queued, pending=1)
    receipt = peer_commit(sink, ack)
    worker(sink, {"receipt": receipt})
    assert deliver(sink, opposite) is None
    observe(sink, "confirmed", choice, queued=queued, closed=1)


@pytest.mark.parametrize("lost", ["request", "response"])
def test_ack_loss(sink, lost):
    ack = deliver(sink, UNKNOWN)
    assert ack == {"delivery": "D1", "decision": UNKNOWN}
    if lost == "response":
        assert peer_commit(sink, ack) == ack
    observe(sink, lost, UNKNOWN, pending=1, closed=int(lost == "response"))
    outstanding = poll(sink)
    print(f"poll after lost {lost}={outstanding}")
    if lost == "request":
        assert outstanding == [("D1",), ("D2",)]
        retry = deliver(sink, KEEP)
    else:
        assert outstanding == [("D2",)]
        retry = worker(sink, {"recover": "D1"})
    assert retry == ack
    receipt = peer_commit(sink, retry)
    assert receipt == ack and peer_commit(sink, retry) == ack
    worker(sink, {"receipt": receipt})
    assert poll(sink) == [("D2",)]
    assert worker(sink, {"recover": "D1"}) is None
    observe(sink, "reconciled", UNKNOWN, closed=1)


def test_hold(sink):
    assert deliver(sink, None) is None
    observe(sink, "hold")
    assert poll(sink) == [("D1",), ("D2",)]
    assert deliver(sink, KEEP) == {"delivery": "D1", "decision": KEEP}
    observe(sink, "resumed", KEEP, queued=1, pending=1)


@pytest.mark.parametrize(
    "change",
    [{"delivery": "other"}, {"consumer": "B"}, {"payload": {"mask": []}}],
    ids=["delivery", "consumer", "payload"],
)
def test_changed_replay(sink, change):
    deliver(sink, UNKNOWN)
    print(f"changed={change}")
    worker(sink, {"item": ITEM | change, "choice": KEEP}, conflict=True)
    observe(sink, "unchanged", UNKNOWN, pending=1)


@pytest.mark.parametrize(
    "other",
    [KEEP, STALE, UNKNOWN | {"reason": "conflicting"}],
    ids=["consume", "stale", "reason"],
)
def test_wrong_receipt(sink, other):
    deliver(sink, UNKNOWN)
    print(f"wrong receipt={other}")
    worker(sink, {"receipt": {"delivery": "D1", "decision": other}}, conflict=True)
    observe(sink, "unchanged", UNKNOWN, pending=1)


@pytest.mark.parametrize(
    "first,match", [(1, True), (0, False), (True, False)], ids=["exact", "zero", "boolean"]
)
def test_mask_replay(sink, first, match):
    original = deliver(sink, UNKNOWN)
    assert original == {"delivery": "D1", "decision": UNKNOWN}
    payload = ITEM["payload"] | {"mask": [first, 1, 1]}
    print(f"replay={json.dumps(payload)}")
    ack = worker(sink, {"item": ITEM | {"payload": payload}, "choice": KEEP}, conflict=not match)
    assert ack == (original if match else None)
    if match:
        print(f"exit=0 ACK {json.dumps(ack)}")
    with connect(sink) as db:
        assert db.execute("SELECT envelope = %s FROM decisions", (Jsonb(ITEM),)).fetchall() == [(True,)]
    observe(sink, "unchanged", UNKNOWN, pending=1)
