"""ADR-0012 C1: ``runtime/`` is absent and ``sprout-runtime`` is unreferenced in ``src/`` and pyproject."""

from __future__ import annotations

import subprocess
from pathlib import Path

from tests.support.paths import REPO

RUNTIME_BINARY = "sprout-" + "runtime"


def _checked_files() -> list[Path]:
    """Every tracked or present source file under ``src/`` plus ``pyproject.toml``."""
    tracked = subprocess.run(
        ["git", "ls-files", "-z", "src", "pyproject.toml"],
        cwd=REPO,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.split("\0")
    paths = {REPO / name for name in tracked if name}
    paths.update(
        path for path in (REPO / "src").rglob("*") if path.is_file() and "__pycache__" not in path.parts
    )
    paths.add(REPO / "pyproject.toml")
    return sorted(paths)


def test_runtime_directory_is_absent():
    assert not (REPO / "runtime").exists()


def test_no_source_or_pyproject_mentions_sprout_runtime():
    offenders = [
        str(path.relative_to(REPO))
        for path in _checked_files()
        if path.is_file() and RUNTIME_BINARY in path.read_text(encoding="utf-8", errors="replace")
    ]

    assert offenders == []
