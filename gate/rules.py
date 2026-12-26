#!/usr/bin/env python3
"""Path-to-rule lookup backed by docs/RULE_INDEX.md.

Usage:
  python3 gate/rules.py for <path1> [path2 ...] [--json]
  python3 gate/rules.py changed [--base <ref>] [--json]
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import re
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
RULE_INDEX = REPO / "docs" / "RULE_INDEX.md"
LINK_RE = re.compile(r"\[[^\]]+\]\(([^)]+)\)")


@dataclass(frozen=True)
class RuleEntry:
    pattern: str
    risk_tier: str
    docs: list[str]
    checks: str


def parse_rule_index(index_path: Path = RULE_INDEX) -> list[RuleEntry]:
    """Parse path-to-rule table rows from docs/RULE_INDEX.md."""
    entries: list[RuleEntry] = []
    for raw_line in index_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line.startswith("|") or line.startswith("| ---"):
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if len(cells) != 4 or cells[0] == "Path Pattern":
            continue
        pattern = cells[0].strip("`")
        risk_tier = cells[1].strip("`")
        docs = [m.group(1) for m in LINK_RE.finditer(cells[2])]
        entries.append(RuleEntry(pattern=pattern, risk_tier=risk_tier, docs=docs, checks=cells[3]))
    return entries


def path_matches(path: str, pattern: str) -> bool:
    """Match a repository-relative POSIX path against a glob pattern with optional **."""
    norm = path.replace("\\", "/").removeprefix("./")
    if pattern.endswith("/**"):
        prefix = pattern[:-3]
        return norm == prefix or norm.startswith(prefix + "/")
    return fnmatch.fnmatchcase(norm, pattern)


def match_paths(paths: list[str], entries: list[RuleEntry]) -> dict[str, object]:
    """Return matched risk tiers, docs, checks, and per-path rule hits."""
    risk_tiers: list[str] = []
    docs: list[str] = []
    checks: list[str] = []
    matched_rules: list[dict[str, object]] = []
    for entry in entries:
        hits = [p for p in paths if path_matches(p, entry.pattern)]
        if not hits:
            continue
        if entry.risk_tier not in risk_tiers:
            risk_tiers.append(entry.risk_tier)
        for doc in entry.docs:
            resolved = (RULE_INDEX.parent / doc).resolve()
            rel = str(resolved.relative_to(REPO)) if resolved.is_relative_to(REPO) else doc
            if rel not in docs:
                docs.append(rel)
        if entry.checks not in checks:
            checks.append(entry.checks)
        matched_rules.append({**asdict(entry), "matched_paths": hits})
    if "touches:docs-only" in risk_tiers and len(risk_tiers) > 1:
        risk_tiers = [t for t in risk_tiers if t != "touches:docs-only"]
    return {
        "paths": paths,
        "risk_tiers": risk_tiers,
        "docs": docs,
        "checks": checks,
        "rules": matched_rules,
    }


def changed_paths(base: str | None) -> list[str]:
    """Collect changed files against base ref, or working-tree changes if base is omitted."""
    if base:
        cmd = ["git", "diff", "--name-only", f"{base}...HEAD"]
        out = subprocess.run(cmd, cwd=REPO, check=True, capture_output=True, text=True).stdout
        return sorted({line.strip() for line in out.splitlines() if line.strip()})
    staged = subprocess.run(
        ["git", "diff", "--cached", "--name-only"], cwd=REPO, check=True, capture_output=True, text=True
    ).stdout
    unstaged = subprocess.run(
        ["git", "diff", "--name-only"], cwd=REPO, check=True, capture_output=True, text=True
    ).stdout
    return sorted({line.strip() for line in (staged + "\n" + unstaged).splitlines() if line.strip()})


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for querying applicable rules and PR risk tiers."""
    parser = argparse.ArgumentParser(description="Look up SPROUT rules and risk tiers by path.")
    sub = parser.add_subparsers(dest="command", required=True)
    p_for = sub.add_parser("for", help="Look up rules for explicit repository-relative paths.")
    p_for.add_argument("paths", nargs="+")
    p_for.add_argument("--json", action="store_true", dest="as_json")
    p_changed = sub.add_parser("changed", help="Look up rules for git-changed paths.")
    p_changed.add_argument("--base", default=None, help="Git base ref for diff (e.g. origin/main).")
    p_changed.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)
    paths = args.paths if args.command == "for" else changed_paths(args.base)
    result = match_paths(paths, parse_rule_index())
    if args.as_json:
        print(json.dumps(result, indent=2))
        return 0
    print("Risk tiers:", ", ".join(result["risk_tiers"]) or "(none)")
    print("Read before editing:")
    for doc in result["docs"]:
        print(f"  - {doc}")
    print("Required checks:")
    for check in result["checks"]:
        print(f"  - {check}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
