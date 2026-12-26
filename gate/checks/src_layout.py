#!/usr/bin/env python3
"""The shape of src/: shallow packages of a few short source files.

- A package is at most MAX_DEPTH directories deep, with src/sprout as the first.
- A package holds at most MAX_FILES files, __init__.py included (or its ratchet baseline).
- Each file is Python source (.py). Keep data and non-Python files outside src/.
- A Python file has at most MAX_LINES lines.

Exit codes: 0 ok, 1 a rule broken.
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections import Counter
from pathlib import Path, PurePosixPath

REPO = Path(__file__).resolve().parents[2]
BASELINE_PATH = REPO / "gate" / "baselines" / "src_layout.json"
SRC = "src"
MAX_DEPTH = 5
MAX_FILES = 10
MAX_LINES = 1000


def load_max_files_baseline() -> dict[str, int]:
    """Load per-directory ratchet ceilings from gate/baselines/src_layout.json if present."""
    if not BASELINE_PATH.is_file():
        return {}
    data = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    return {str(k): int(v) for k, v in data.get("max_files", {}).items()}


def main() -> int:
    """Print each broken rule. Return 1 if there is one, and 0 if not."""
    tracked = subprocess.run(
        ["git", "ls-files", "-z", "--", SRC], cwd=REPO, check=True, capture_output=True, text=True
    ).stdout.split("\0")
    problems = []
    files: Counter[PurePosixPath] = Counter()
    max_files_baseline = load_max_files_baseline()
    for name in filter(None, tracked):
        path = PurePosixPath(name).relative_to(SRC)
        files[path.parent] += 1
        if path.suffix != ".py":
            problems.append(f"{name}: not Python source (only .py files belong in {SRC}/)")
        elif (lines := len((REPO / name).read_text(encoding="utf-8").splitlines())) > MAX_LINES:
            problems.append(f"{name}: {lines} lines (max {MAX_LINES})")
    for folder, count in sorted(files.items()):
        if len(folder.parts) > MAX_DEPTH:
            problems.append(f"{SRC}/{folder}/: {len(folder.parts)} levels deep (max {MAX_DEPTH})")
        rel_dir = f"{SRC}/{folder}"
        limit = max(MAX_FILES, max_files_baseline.get(rel_dir, MAX_FILES))
        if count > limit:
            problems.append(f"{rel_dir}/: {count} files (max {limit})")
    for problem in sorted(problems):
        print(problem, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
