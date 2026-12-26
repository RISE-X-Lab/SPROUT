#!/usr/bin/env python3
"""Verify governance doc contracts: RULE_INDEX.md, AGENTS.md, REVIEW.md, PR template.

- Every row in docs/RULE_INDEX.md must match at least one tracked file and link existing docs.
- AGENTS.md and REVIEW.md must exist and contain no broken local links.
- .github/pull_request_template.md must keep the required top-level headings.

Exit codes: 0 ok, 1 finding.
"""

from __future__ import annotations

import fnmatch
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
LINK_RE = re.compile(r"\]\(([^)\s]+)\)")
SCHEME_RE = re.compile(r"^[a-z][a-z0-9+.-]*:")
REQUIRED_PR_HEADINGS = ("## What Changed", "## Verification", "## Risk")


def tracked_paths() -> list[str]:
    """List tracked repository-relative POSIX file paths."""
    out = subprocess.run(
        ["git", "ls-files", "-z"], cwd=REPO, check=True, capture_output=True, text=True
    ).stdout
    return [p for p in out.split("\0") if p and (REPO / p).is_file()]


def path_matches(path: str, pattern: str) -> bool:
    """Match a POSIX path against a glob pattern with optional trailing /**."""
    if pattern.endswith("/**"):
        prefix = pattern[:-3]
        return path == prefix or path.startswith(prefix + "/")
    return fnmatch.fnmatchcase(path, pattern)


def check_local_links(doc: Path, problems: list[str]) -> None:
    """Verify every relative markdown link in doc resolves to an existing path."""
    text = doc.read_text(encoding="utf-8")
    for raw in LINK_RE.findall(text):
        target = raw.partition("#")[0]
        if not target or SCHEME_RE.match(target):
            continue
        if not (doc.parent / target).exists():
            problems.append(f"{doc.relative_to(REPO)}: broken link target {target}")


def check_rule_index(tracked: list[str], problems: list[str]) -> None:
    """Verify docs/RULE_INDEX.md patterns match tracked files and doc links resolve."""
    index = REPO / "docs" / "RULE_INDEX.md"
    if not index.is_file():
        problems.append("docs/RULE_INDEX.md: missing rule index")
        return
    check_local_links(index, problems)
    row_count = 0
    for raw_line in index.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line.startswith("|") or line.startswith("| ---"):
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if len(cells) != 4 or cells[0] == "Path Pattern":
            continue
        row_count += 1
        pattern = cells[0].strip("`")
        if not any(path_matches(path, pattern) for path in tracked):
            problems.append(f"docs/RULE_INDEX.md: pattern '{pattern}' matches no tracked file")
    if row_count == 0:
        problems.append("docs/RULE_INDEX.md: table has no path-to-rule rows")


def check_pr_template(problems: list[str]) -> None:
    """Verify .github/pull_request_template.md preserves the required sections."""
    template = REPO / ".github" / "pull_request_template.md"
    if not template.is_file():
        problems.append(".github/pull_request_template.md: missing PR template")
        return
    headings = {line.strip() for line in template.read_text(encoding="utf-8").splitlines()}
    for required in REQUIRED_PR_HEADINGS:
        if required not in headings:
            problems.append(f".github/pull_request_template.md: missing heading '{required}'")


def main() -> int:
    """Run all governance doc contract checks."""
    problems: list[str] = []
    tracked = tracked_paths()
    for name in ("AGENTS.md", "REVIEW.md"):
        path = REPO / name
        if not path.is_file():
            problems.append(f"{name}: missing required governance guide")
        else:
            check_local_links(path, problems)
    check_rule_index(tracked, problems)
    check_pr_template(problems)
    for problem in sorted(problems):
        print(problem, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
