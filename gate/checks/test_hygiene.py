#!/usr/bin/env python3
"""Static AST hygiene guards for tests/ with ratchet baselines.

Ratchet rules (gate/baselines/test_hygiene.json):
- real_waits: calls to ``*.sleep(...)`` in tests/ must have a ``# real-wait:`` comment
  on the same or preceding line (existing sites are locked by baseline).
- source_reads: tests outside tests/repo/ and tests/conftest.py should not read
  repository source files directly (existing sites are locked by baseline).

Exit codes: 0 ok, 1 finding.
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path, PurePosixPath

REPO = Path(__file__).resolve().parents[2]
BASELINE_PATH = REPO / "gate" / "baselines" / "test_hygiene.json"
SOURCE_READ_ALLOWLIST = {"tests/conftest.py"}
SOURCE_READ_RE = re.compile(r"""(?:SRC|REPO)\s*/\s*["'](?:src|sprout_ext)""")


def tracked_test_files() -> list[PurePosixPath]:
    """List git-tracked Python files under tests/."""
    out = subprocess.run(
        ["git", "ls-files", "-z", "--", "tests"], cwd=REPO, check=True, capture_output=True, text=True
    ).stdout
    return [PurePosixPath(p) for p in out.split("\0") if p and p.endswith(".py") and (REPO / p).is_file()]


def load_baseline() -> dict[str, dict[str, int]]:
    """Load ratchet baseline counts if present."""
    if not BASELINE_PATH.is_file():
        return {}
    return json.loads(BASELINE_PATH.read_text(encoding="utf-8"))


def has_real_wait_marker(lines: list[str], lineno: int) -> bool:
    """Return True if lineno or its preceding line carries a '# real-wait:' marker."""
    idx = lineno - 1
    candidates = [lines[idx]] if 0 <= idx < len(lines) else []
    if idx - 1 >= 0:
        candidates.append(lines[idx - 1])
    return any("# real-wait:" in line for line in candidates)


def main() -> int:
    """Run test hygiene guards and fail if any file exceeds its ratchet baseline."""
    baseline = load_baseline()
    wait_baseline = baseline.get("real_waits", {})
    read_baseline = baseline.get("source_reads", {})
    waits: Counter[str] = Counter()
    source_reads: Counter[str] = Counter()
    findings: list[str] = []

    for path in tracked_test_files():
        rel = str(path)
        text = (REPO / path).read_text(encoding="utf-8")
        lines = text.splitlines()
        tree = ast.parse(text, filename=rel)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "sleep"
                and not has_real_wait_marker(lines, node.lineno)
            ):
                waits[rel] += 1
        if not rel.startswith("tests/repo/") and rel not in SOURCE_READ_ALLOWLIST:
            hits = len(SOURCE_READ_RE.findall(text))
            if hits:
                source_reads[rel] = hits

    for rel, count in sorted(waits.items()):
        allowed = int(wait_baseline.get(rel, 0))
        if count > allowed:
            findings.append(
                f"{rel}: [real_waits] {count} undocumented sleep() calls "
                f"(baseline max {allowed}; add '# real-wait: <reason>' or fake timers)"
            )
    for rel, count in sorted(source_reads.items()):
        allowed = int(read_baseline.get(rel, 0))
        if count > allowed:
            findings.append(f"{rel}: [source_reads] {count} direct src/ reads (baseline max {allowed})")

    for finding in sorted(findings):
        print(finding, file=sys.stderr)
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
