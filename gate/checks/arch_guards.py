#!/usr/bin/env python3
"""Static AST architecture and security guards (strict + ratchet baselines).

Strict rules fail on any violation:
- core_no_ext_imports: src/sprout* never imports sprout_ext.
- core_no_psycopg: src/sprout* never imports psycopg / psycopg_pool.
- sandbox_no_sprout_imports: src/sprout_sandbox never imports sprout.
- ext_no_cli_imports: src/sprout_ext never imports sprout.cli.
- ext_network_boundary: HTTP clients in src/sprout_ext stay in client.py / meter.py.
- ext_host_helpers_no_sql: host helpers in src/sprout_ext never execute SQL.
- no_bare_except: no bare ``except:`` in src/.
- no_literal_credentials: no provider keys or long assigned secrets in tracked files.
- no_public_ip_literals: no hardcoded public IPv4 addresses in tracked code/docs.

Ratchet rules (gate/baselines/arch_guards.json) forbid count increases:
- no_silent_broad_except: ``except (Exception|BaseException): pass`` in src/.

Exit codes: 0 ok, 1 finding.
"""

from __future__ import annotations

import ast
import ipaddress
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path, PurePosixPath

REPO = Path(__file__).resolve().parents[2]
BASELINE_PATH = REPO / "gate" / "baselines" / "arch_guards.json"
HTTP_CLIENT_MODULES = {"httpx", "requests", "aiohttp", "http.client", "urllib.request"}
EXT_HTTP_ALLOWLIST = {"src/sprout_ext/client.py", "src/sprout_ext/meter.py"}
EXT_HOST_HELPERS = {
    "src/sprout_ext/__main__.py",
    "src/sprout_ext/cache.py",
    "src/sprout_ext/capacity.py",
    "src/sprout_ext/inputs.py",
    "src/sprout_ext/reclaim.py",
}
PROVIDER_KEY = re.compile(
    r"(?<![\w-])(?:sk-[A-Za-z0-9_-]{20,}|ghp_[A-Za-z0-9]{36}|github_pat_\w{22,}|AKIA[0-9A-Z]{16}"
    r"|xox[abpr]-[A-Za-z0-9-]{10,}|hf_[A-Za-z0-9]{30,})"
)
ASSIGNED_SECRET = re.compile(r"""(?i)(?:api_?key|token|secret|password)["']?\s*[:=]\s*["']?[\w+/=.-]{32,}""")
IPV4_RE = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?![\d.])")
IP_SCAN_ROOTS = ("src", "ops", "gate", "docs")
SAFE_IPS = {"1.1.1.1"}
SAFE_NETS = (
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.0.2.0/24"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("198.51.100.0/24"),
    ipaddress.ip_network("203.0.113.0/24"),
)


def tracked_files() -> list[PurePosixPath]:
    """List git-tracked regular files in the repository."""
    out = subprocess.run(
        ["git", "ls-files", "-z"], cwd=REPO, check=True, capture_output=True, text=True
    ).stdout
    return [PurePosixPath(p) for p in out.split("\0") if p and (REPO / p).is_file()]


def load_baseline() -> dict[str, dict[str, int]]:
    """Load ratchet baseline counts if present."""
    if not BASELINE_PATH.is_file():
        return {}
    return json.loads(BASELINE_PATH.read_text(encoding="utf-8"))


def imported_targets(tree: ast.AST) -> list[tuple[int, str]]:
    """Extract (lineno, module_name) pairs from all import statements."""
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.append((node.lineno, alias.name))
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.append((node.lineno, node.module))
            for alias in node.names:
                found.append((node.lineno, f"{node.module}.{alias.name}"))
    return found


def is_public_ipv4(text: str) -> bool:
    """Return True when text is a valid non-reserved public IPv4 address."""
    if text in SAFE_IPS:
        return False
    try:
        addr = ipaddress.IPv4Address(text)
    except ValueError:
        return False
    return not any(addr in net for net in SAFE_NETS)


def check_python_file(rel: str, text: str, findings: list[str], silent_excepts: Counter[str]) -> None:
    """Run AST architecture checks on one Python source file under src/."""
    tree = ast.parse(text, filename=rel)
    is_core = rel.startswith(("src/sprout/", "src/sprout_sandbox/"))
    is_sandbox = rel.startswith("src/sprout_sandbox/")
    is_ext = rel.startswith("src/sprout_ext/")

    for lineno, mod in imported_targets(tree):
        top = mod.partition(".")[0]
        if is_core and top == "sprout_ext":
            findings.append(f"{rel}:{lineno}: [core_no_ext_imports] Core must not import {mod}")
        if is_core and top in {"psycopg", "psycopg_pool"}:
            findings.append(f"{rel}:{lineno}: [core_no_psycopg] Core must not import {mod}")
        if is_sandbox and top == "sprout":
            findings.append(f"{rel}:{lineno}: [sandbox_no_sprout_imports] Sandbox must not import {mod}")
        if is_ext and (mod == "sprout.cli" or mod.startswith("sprout.cli.")):
            findings.append(f"{rel}:{lineno}: [ext_no_cli_imports] Extension must not import {mod}")
        if is_ext and rel not in EXT_HTTP_ALLOWLIST:
            if top in HTTP_CLIENT_MODULES or mod in HTTP_CLIENT_MODULES:
                findings.append(
                    f"{rel}:{lineno}: [ext_network_boundary] "
                    f"HTTP client {mod} allowed only in client.py/meter.py"
                )

    for node in ast.walk(tree):
        if is_ext and rel in EXT_HOST_HELPERS:
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in {"execute", "executemany"}
            ):
                findings.append(
                    f"{rel}:{node.lineno}: [ext_host_helpers_no_sql] Host helper must not execute SQL"
                )
        if isinstance(node, ast.ExceptHandler):
            if node.type is None:
                findings.append(f"{rel}:{node.lineno}: [no_bare_except] Avoid bare except:")
            elif len(node.body) == 1 and isinstance(node.body[0], ast.Pass):
                if ast.unparse(node.type) in {"Exception", "BaseException"}:
                    silent_excepts[rel] += 1


def check_text_guards(rel: str, text: str, findings: list[str]) -> None:
    """Scan tracked UTF-8 text files for literal credentials and hardcoded public IPs."""
    scan_ip = (
        rel.startswith(tuple(f"{root}/" for root in IP_SCAN_ROOTS)) and rel != "gate/checks/arch_guards.py"
    )
    for lineno, line in enumerate(text.splitlines(), 1):
        if PROVIDER_KEY.search(line) or ASSIGNED_SECRET.search(line):
            findings.append(f"{rel}:{lineno}: [no_literal_credentials] Possible credential literal")
        if scan_ip:
            for match in IPV4_RE.finditer(line):
                ip_str = match.group(1)
                if is_public_ipv4(ip_str):
                    findings.append(f"{rel}:{lineno}: [no_public_ip_literals] Hardcoded public IP {ip_str}")


def main() -> int:
    """Run all architecture and security guards and report violations on stderr."""
    findings: list[str] = []
    silent_excepts: Counter[str] = Counter()
    baseline = load_baseline()
    silent_baseline = baseline.get("no_silent_broad_except", {})

    for path in tracked_files():
        rel = str(path)
        raw = (REPO / path).read_bytes()
        if b"\0" in raw:
            continue
        text = raw.decode("utf-8", "replace")
        check_text_guards(rel, text, findings)
        if rel.startswith("src/") and path.suffix == ".py":
            check_python_file(rel, text, findings, silent_excepts)

    for rel, count in sorted(silent_excepts.items()):
        allowed = int(silent_baseline.get(rel, 0))
        if count > allowed:
            findings.append(
                f"{rel}: [no_silent_broad_except] {count} silent broad excepts (baseline max {allowed})"
            )

    for finding in sorted(findings):
        print(finding, file=sys.stderr)
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
