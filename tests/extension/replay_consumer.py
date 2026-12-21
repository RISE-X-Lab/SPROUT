"""Single-writer test consumer. Read JSON lines and emit one event per command."""

import json
import os
import sys
from operator import itemgetter
from pathlib import Path

requested_result = itemgetter("experiment", "search", "consumer", "request", "result")


def emit(event, **data):
    print(json.dumps({"event": event, **data}), flush=True)


def consume(directory: Path):
    sink = directory / "consumed.json"
    staged = directory / "staged.json"
    records = json.loads(sink.read_bytes()) if sink.exists() else []
    ready = None
    for line in sys.stdin:
        message = json.loads(line)
        if message == "ack":
            if ready is None:
                emit("refused")
            else:
                emit("ack", delivery=ready)
            continue

        ready = None
        key = requested_result(message)
        for record in records:
            if record["delivery"] == message["delivery"] or requested_result(record) == key:
                if json.dumps(record, sort_keys=True) != json.dumps(message, sort_keys=True):
                    emit("conflict")
                else:
                    ready = record["delivery"]
                    emit("replay", record=record)
                break
        else:
            with staged.open("w", encoding="utf-8") as out:
                json.dump([*records, message], out)
                out.flush()
                os.fsync(out.fileno())
            emit("staged", record=message)
            if json.loads(sys.stdin.readline()) != "commit":
                raise ValueError("expected commit")
            staged.replace(sink)
            fd = os.open(directory, os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
            records.append(message)
            ready = message["delivery"]
            emit("committed", delivery=ready)


if __name__ == "__main__":
    consume(Path(sys.argv[1]))
