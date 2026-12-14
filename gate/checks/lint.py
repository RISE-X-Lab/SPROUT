#!/usr/bin/env python3
"""Fail when a linter or a formatter reports anything in the repository.

- Python: `ruff check` and `ruff format --check`, configured in pyproject.toml.
- Shell: `shellcheck` over every tracked `.sh` file and gate/hooks/pre-commit.

Exit codes: 0 ok, 1 a finding, 2 a tool is missing.
"""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def shell_scripts() -> list[str]:
    tracked = subprocess.run(
        ["git", "ls-files", "-z"], cwd=REPO, check=True, capture_output=True, text=True
    ).stdout.split("\0")
    return [name for name in tracked if name.endswith(".sh") or name == "gate/hooks/pre-commit"]


def main() -> int:
    missing = [
        tool
        for tool, found in (
            ("ruff", importlib.util.find_spec("ruff")),
            ("shellcheck", shutil.which("shellcheck")),
        )
        if not found
    ]
    if missing:
        print(f"lint: not installed: {', '.join(missing)} (pip install -e '.[dev]')", file=sys.stderr)
        return 2
    failed = False
    for argv in (
        [sys.executable, "-m", "ruff", "check", "--quiet", "."],
        [sys.executable, "-m", "ruff", "format", "--check", "--quiet", "."],
        ["shellcheck", *shell_scripts()],
    ):
        failed |= subprocess.run(argv, cwd=REPO).returncode != 0
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
