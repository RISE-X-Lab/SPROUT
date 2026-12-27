"""Thaw a disk whose freeze passed its deadline, when the agent and its helper are both dead.

Run this apart from the agent, for example as another container of the same DaemonSet Pod.
The helper leaves a note before each freeze, and removes it after the thaw. A note that is
past its deadline means that nobody will thaw the disk. A thaw of a disk that is not frozen
does nothing. A thaw that comes at a wrong moment makes the helper reject its clone.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from .freezer import Freezer

INTERVAL = 0.25


def write_note(note: Path, mount_point: str, deadline: float) -> None:
    """Record that a freeze of ``mount_point`` starts now. ``note`` must be on a tmpfs."""
    temporary = note.with_suffix(".new")
    temporary.write_text(json.dumps({"mount": mount_point, "until": time.monotonic() + deadline}))
    temporary.rename(note)


def sweep(notes: Path) -> list[str]:
    """Thaw each disk whose note is past its deadline. Return the disks that were frozen.

    The note of a disk that is not frozen stays, because a slow freeze can still be in progress.
    """
    thawed = []
    for note in notes.glob("*.json"):
        try:
            content = json.loads(note.read_text())
        except FileNotFoundError:
            continue
        if time.monotonic() < content["until"]:
            continue
        try:
            if Freezer.recover(Path(content["mount"])):
                thawed.append(content["mount"])
                note.unlink(missing_ok=True)
        except FileNotFoundError:
            print(f"guard: {content['mount']} is gone", flush=True)
            note.unlink(missing_ok=True)
        except OSError as error:  # One broken disk must not end the watch over the others.
            print(f"guard: {content['mount']}: {error}", flush=True)
    return thawed


def main() -> None:
    notes = Path(sys.argv[1])
    notes.mkdir(parents=True, exist_ok=True)
    while True:
        for mount_point in sweep(notes):
            print(f"guard: thawed {mount_point}", flush=True)
        time.sleep(INTERVAL)


if __name__ == "__main__":
    main()
