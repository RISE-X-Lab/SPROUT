#!/usr/bin/env python3
"""Static AST architecture and security guards (strict + optional ratchet baselines).

Strict rules fail on any violation:
- core_no_ext_imports, core_no_psycopg, sandbox_no_sprout_imports, ext_no_cli_imports
- k8s_no_psycopg, k8s_no_pg_ext_imports: src/sprout_ext/k8s stays decoupled from PG extension.
- ext_no_core_private_imports: src/sprout_ext never imports _private symbols from Core.
- ext_network_boundary: HTTP clients in src/sprout_ext stay in allowlisted transport modules.
- ext_host_helpers_no_sql: host helpers in src/sprout_ext never execute SQL.
- single_schema_owner: SQL DDL in src/sprout_ext lives only in src/sprout_ext/core/schema.py.
- no_ext_import_cycles: src/sprout_ext internal import graph must be a DAG.
- no_bare_except, no_silent_broad_except (ratcheted if baseline exists; 0 by default).
- no_literal_credentials, no_public_ip_literals.

Exit codes: 0 ok, 1 finding.
"""

from __future__ import annotations

import ast
import ipaddress
import json
import re
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path, PurePosixPath

REPO = Path(__file__).resolve().parents[2]
BASELINE_PATH = REPO / "gate" / "baselines" / "arch_guards.json"
HTTP_CLIENT_MODULES = {"httpx", "requests", "aiohttp", "http.client", "urllib.request"}
EXT_HTTP_ALLOWLIST = {
    "src/sprout_ext/coord/client.py",
    "src/sprout_ext/rl/meter.py",
    "src/sprout_ext/k8s/transport.py",
}
K8S_FORBIDDEN_EXT_SUBPACKAGES = ("core", "coord", "host", "rl")
EXT_SCHEMA_OWNER = "src/sprout_ext/core/schema.py"
EXT_HOST_HELPERS = {
    "src/sprout_ext/__main__.py",
    "src/sprout_ext/host/cache.py",
    "src/sprout_ext/host/capacity.py",
    "src/sprout_ext/host/inputs.py",
    "src/sprout_ext/host/parent_inspect.py",
    "src/sprout_ext/host/reclaim.py",
}
DDL_RE = re.compile(
    r"\b(?:CREATE\s+TABLE|ALTER\s+TABLE|DROP\s+TABLE|CREATE\s+(?:UNIQUE\s+)?INDEX"
    r"|CREATE\s+(?:OR\s+REPLACE\s+)?VIEW)\b",
    re.I,
)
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


def module_name_of(rel: str) -> str:
    """Convert src/<pkg>/.../mod.py to its dotted module name."""
    parts = list(PurePosixPath(rel).relative_to("src").with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def package_parts_of(rel: str) -> list[str]:
    """Return the package path parts for resolving relative imports in ``rel``."""
    parts = list(PurePosixPath(rel).relative_to("src").with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        return parts[:-1]
    return parts[:-1]


def _is_type_checking_guard(test: ast.expr) -> bool:
    """Return True for ``if TYPE_CHECKING:`` or ``if typing.TYPE_CHECKING:`` guards."""
    if isinstance(test, ast.Name) and test.id == "TYPE_CHECKING":
        return True
    return isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"


def _resolve_import_from(node: ast.ImportFrom, pkg_parts: list[str]) -> tuple[str, list[str]]:
    """Resolve an absolute or relative ``ImportFrom`` into ``(base_module, full_targets)``."""
    if node.level > 0:
        keep = len(pkg_parts) - node.level + 1
        prefix = pkg_parts[:keep] if keep > 0 else []
        base = ".".join([*prefix, *([node.module] if node.module else [])])
    else:
        base = node.module or ""
    targets: list[str] = []
    if base:
        targets.append(base)
    for alias in node.names:
        if alias.name == "*":
            continue
        targets.append(f"{base}.{alias.name}" if base else alias.name)
    return base, targets


def imported_targets(
    tree: ast.AST, *, rel: str = "", include_type_checking: bool = True
) -> list[tuple[int, str]]:
    """Extract ``(lineno, resolved_module)`` pairs from all absolute and relative imports."""
    pkg_parts = package_parts_of(rel) if rel.startswith("src/") else []
    found: list[tuple[int, str]] = []

    def visit(node: ast.AST) -> None:
        if isinstance(node, ast.If) and not include_type_checking and _is_type_checking_guard(node.test):
            for child in node.orelse:
                visit(child)
            return
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.append((node.lineno, alias.name))
            return
        if isinstance(node, ast.ImportFrom):
            _, targets = _resolve_import_from(node, pkg_parts)
            for target in targets:
                found.append((node.lineno, target))
            return
        for child in ast.iter_child_nodes(node):
            visit(child)

    visit(tree)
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


def check_python_file(
    rel: str,
    text: str,
    findings: list[str],
    silent_excepts: Counter[str],
    ext_imports: dict[str, set[str]],
) -> None:
    """Run AST architecture checks on one Python source file under src/."""
    tree = ast.parse(text, filename=rel)
    is_core = rel.startswith(("src/sprout/", "src/sprout_sandbox/"))
    is_sandbox = rel.startswith("src/sprout_sandbox/")
    is_ext = rel.startswith("src/sprout_ext/")
    is_k8s = rel.startswith("src/sprout_ext/k8s/")
    mod_name = module_name_of(rel) if is_ext else ""

    for lineno, mod in imported_targets(tree, rel=rel, include_type_checking=True):
        top = mod.partition(".")[0]
        if is_core and top == "sprout_ext":
            findings.append(f"{rel}:{lineno}: [core_no_ext_imports] Core must not import {mod}")
        if is_core and top in {"psycopg", "psycopg_pool"}:
            findings.append(f"{rel}:{lineno}: [core_no_psycopg] Core must not import {mod}")
        if is_k8s and top in {"psycopg", "psycopg_pool"}:
            findings.append(f"{rel}:{lineno}: [k8s_no_psycopg] K8s backend must not import {mod}")
        if is_k8s and any(
            mod == f"sprout_ext.{sub}" or mod.startswith(f"sprout_ext.{sub}.")
            for sub in K8S_FORBIDDEN_EXT_SUBPACKAGES
        ):
            findings.append(
                f"{rel}:{lineno}: [k8s_no_pg_ext_imports] K8s backend must not import PG extension {mod}"
            )
        if is_sandbox and top == "sprout":
            findings.append(f"{rel}:{lineno}: [sandbox_no_sprout_imports] Sandbox must not import {mod}")
        if is_ext and (mod == "sprout.cli" or mod.startswith("sprout.cli.")):
            findings.append(f"{rel}:{lineno}: [ext_no_cli_imports] Extension must not import {mod}")
        if is_ext and rel not in EXT_HTTP_ALLOWLIST:
            if top in HTTP_CLIENT_MODULES or mod in HTTP_CLIENT_MODULES:
                findings.append(
                    f"{rel}:{lineno}: [ext_network_boundary] "
                    f"HTTP client {mod} allowed only in coord/client.py, rl/meter.py, or k8s/transport.py"
                )

    if is_ext:
        for _, mod in imported_targets(tree, rel=rel, include_type_checking=False):
            if mod == "sprout_ext" or mod.startswith("sprout_ext."):
                ext_imports[mod_name].add(mod)

    pkg_parts = package_parts_of(rel) if rel.startswith("src/") else []
    for node in ast.walk(tree):
        if is_ext and isinstance(node, ast.ImportFrom):
            base, _ = _resolve_import_from(node, pkg_parts)
            if base.startswith(("sprout.", "sprout_sandbox.")) or base in {
                "sprout",
                "sprout_sandbox",
            }:
                for alias in node.names:
                    if alias.name.startswith("_"):
                        findings.append(
                            f"{rel}:{node.lineno}: [ext_no_core_private_imports] "
                            f"Extension must not import private Core symbol {base}.{alias.name}"
                        )
        if (
            is_ext
            and rel != EXT_SCHEMA_OWNER
            and isinstance(node, ast.Constant)
            and isinstance(node.value, str)
        ):
            if DDL_RE.search(node.value):
                findings.append(
                    f"{rel}:{node.lineno}: [single_schema_owner] "
                    f"PostgreSQL DDL belongs only in {EXT_SCHEMA_OWNER}"
                )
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


def find_import_cycles(ext_modules: set[str], raw_imports: dict[str, set[str]]) -> list[str]:
    """Detect circular runtime dependencies across src/sprout_ext (including parent __init__ edges)."""
    graph: dict[str, set[str]] = defaultdict(set)
    for src_mod in sorted(ext_modules):
        for target in raw_imports.get(src_mod, set()):
            if target in ext_modules and target != src_mod:
                graph[src_mod].add(target)
            # Importing ``a.b.c`` also executes ancestor package ``__init__.py`` modules.
            parts = target.split(".")
            for i in range(1, len(parts)):
                ancestor = ".".join(parts[:i])
                if ancestor in ext_modules and ancestor != src_mod:
                    # Importing a sibling does not re-enter an already-initializing ancestor package.
                    if not src_mod.startswith(ancestor + "."):
                        graph[src_mod].add(ancestor)
    state: dict[str, int] = {}
    stack: list[str] = []
    cycles: list[str] = []

    def dfs(node: str) -> None:
        state[node] = 1
        stack.append(node)
        for nxt in sorted(graph.get(node, set())):
            nxt_state = state.get(nxt, 0)
            if nxt_state == 1:
                cycle = " -> ".join([*stack[stack.index(nxt) :], nxt])
                cycles.append(f"src/sprout_ext: [no_ext_import_cycles] Circular import: {cycle}")
            elif nxt_state == 0:
                dfs(nxt)
        stack.pop()
        state[node] = 2

    for mod in sorted(ext_modules):
        if state.get(mod, 0) == 0:
            dfs(mod)
    return cycles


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
    ext_modules: set[str] = set()
    ext_imports: dict[str, set[str]] = defaultdict(set)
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
            if rel.startswith("src/sprout_ext/"):
                ext_modules.add(module_name_of(rel))
            check_python_file(rel, text, findings, silent_excepts, ext_imports)

    findings.extend(find_import_cycles(ext_modules, ext_imports))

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
