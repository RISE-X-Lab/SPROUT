"""One consumer operation per process, running only against the D7 test fixture."""

import json
import os
import signal
import sys

import psycopg
from psycopg.types.json import Jsonb


def interrupt(command, point):
    if command["crash"] == point:
        os.kill(os.getpid(), signal.SIGKILL)


def accept(db, item, choice):
    key = item["delivery"]
    identity = [item[k] for k in ("experiment", "search", "consumer", "request", "result")]
    if choice is not None:
        inserted = db.execute(
            """INSERT INTO decisions (delivery,identity,envelope,decision,pending)
               VALUES (%s,%s,%s,%s,true) ON CONFLICT DO NOTHING RETURNING delivery""",
            (key, Jsonb(identity), Jsonb(item), Jsonb(choice)),
        ).fetchone()
        if inserted and choice["outcome"] == "consumed":
            db.execute("INSERT INTO queue VALUES (%s)", (key,))
    rows = db.execute(
        "SELECT envelope = %s, decision, pending FROM decisions WHERE delivery=%s OR identity=%s",
        (Jsonb(item), key, Jsonb(identity)),
    ).fetchall()
    if not rows:
        return None
    if len(rows) != 1 or not rows[0][0]:
        raise SystemExit(3)
    _, saved, pending = rows[0]
    return {"delivery": key, "decision": saved} if pending else None


def operate(db, command):
    if "item" in command:
        return accept(db, command["item"], command["choice"])
    if "recover" in command:
        key = command["recover"]
        row = db.execute("SELECT decision FROM decisions WHERE delivery=%s AND pending", (key,)).fetchone()
        return {"delivery": key, "decision": row[0]} if row else None
    receipt = command["receipt"]
    matched = db.execute(
        "UPDATE decisions SET pending=false WHERE delivery=%s AND decision=%s",
        (receipt["delivery"], Jsonb(receipt["decision"])),
    )
    if not matched.rowcount:
        raise SystemExit(3)
    return None


if __name__ == "__main__":
    command = json.load(sys.stdin)
    with psycopg.connect(host=sys.argv[1], user="sprout", dbname="sprout", autocommit=True) as db:
        with db.transaction():
            result = operate(db, command)
            interrupt(command, "before_commit")
        interrupt(command, "after_commit")
        print(json.dumps(result))
