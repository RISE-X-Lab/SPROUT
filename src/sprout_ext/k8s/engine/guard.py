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

from .freezer import Freezer, write_note

INTERVAL = 0.25
#: Seconds past deadline before an already-thawed note is discarded as abandoned.
STALE_GRACE = 60.0
log = logging.getLogger("sprout_ext.k8s.guard")

__all__ = ["INTERVAL", "STALE_GRACE", "main", "sweep", "write_note"]


def sweep(notes: Path, *, stale_grace: float = STALE_GRACE) -> list[str]:
    """Thaw every disk whose note passed its deadline and discard abandoned notes."""
    thawed: list[str] = []
    for note in notes.glob("*.json"):
        try:
            content = json.loads(note.read_text())
            if not isinstance(content, dict):
                raise ValueError("note payload must be a JSON object")
            until = float(content["until"])
            mount_path = content["mount"]
            if not isinstance(mount_path, str) or not mount_path:
                raise ValueError(f"invalid mount field: {mount_path!r}")
        except FileNotFoundError:
            continue
        except (OSError, ValueError, KeyError, TypeError) as error:
            log.warning("guard: discarding corrupt note %s: %s", note, error)
            note.unlink(missing_ok=True)
            continue
        now = time.monotonic()
        if now < until:
            continue
        try:
            if Freezer.recover(Path(mount_path)):
                thawed.append(mount_path)
                note.unlink(missing_ok=True)
            elif now >= until + stale_grace:
                log.info("guard: removing stale already-thawed note for %s", mount_path)
                note.unlink(missing_ok=True)
        except FileNotFoundError:
            log.info("guard: %s is gone", mount_path)
            note.unlink(missing_ok=True)
        except OSError as error:
            log.warning("guard: %s: %s", mount_path, error)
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
