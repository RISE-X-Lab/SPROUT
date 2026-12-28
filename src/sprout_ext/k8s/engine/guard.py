"""Thaw disks whose freeze passed their deadline when both agent and helper died.

Intended to run as an independent sidecar/process alongside the Node Snapshot Agent.
The helper writes a note before freezing and removes it after thawing.
"""

from __future__ import annotations

import json
import logging
import sys
import time
from pathlib import Path

from .freezer import Freezer

INTERVAL = 0.25
log = logging.getLogger("sprout_ext.k8s.guard")


def write_note(note: Path, mount_point: str, deadline: float) -> None:
    """Atomically record that a freeze of ``mount_point`` is starting."""
    temporary = note.with_suffix(".new")
    temporary.write_text(json.dumps({"mount": mount_point, "until": time.monotonic() + deadline}))
    temporary.rename(note)


def sweep(notes: Path) -> list[str]:
    """Thaw every disk whose note passed its deadline and return thawed mount points."""
    thawed: list[str] = []
    for note in notes.glob("*.json"):
        try:
            content = json.loads(note.read_text())
        except FileNotFoundError:
            continue
        except ValueError as error:
            log.warning("guard: discarding corrupt note %s: %s", note, error)
            note.unlink(missing_ok=True)
            continue
        if time.monotonic() < content["until"]:
            continue
        try:
            if Freezer.recover(Path(content["mount"])):
                thawed.append(content["mount"])
                note.unlink(missing_ok=True)
        except FileNotFoundError:
            log.info("guard: %s is gone", content["mount"])
            note.unlink(missing_ok=True)
        except OSError as error:
            log.warning("guard: %s: %s", content["mount"], error)
    return thawed


def main() -> None:
    """Continuously sweep freeze deadline notes in ``sys.argv[1]``."""
    logging.basicConfig(format="%(message)s", level=logging.INFO)
    notes = Path(sys.argv[1])
    notes.mkdir(parents=True, exist_ok=True)
    while True:
        for mount_point in sweep(notes):
            log.warning("guard: thawed %s", mount_point)
        time.sleep(INTERVAL)


if __name__ == "__main__":
    main()
