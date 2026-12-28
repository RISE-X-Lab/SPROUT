"""Imports point down the layers of ADR-0012, so each package loads only the layers below it.

A layer is a package directly under ``src/sprout``. ``sprout_sandbox`` (the sandbox clients) and the
package root ``sprout`` are below every layer. ``ops`` is above every layer, and no row checks it.
An import counts wherever a file writes it: in a function, under ``TYPE_CHECKING``, or as a relative
import.
"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

import pytest

from tests.support.paths import REPO

SRC = REPO / "src"
#: The top-level packages of this repository other than ``sprout``.
OTHER_PACKAGES = ("sprout_sandbox", "sprout_ext", "ops", "tests")
#: Packages moved out of ``refactor`` (ADR-0012 C2): preserved on ``main``, absent and unimported here.
REMOVED_PACKAGES = ("worker", "runstore", "services", "search", "eval", "rl_driver")
#: Each package, and the packages of this repository that it may import besides itself.
LAYERS = {
    "sprout_sandbox": set(),
    "_run": {"sprout_sandbox"},
    "gateway": {"sprout_sandbox", "_run"},
    "harbor": {"sprout_sandbox", "_run", "gateway"},
    "api": {"sprout_sandbox", "_run", "gateway", "harbor"},
    "sprout": {"api"},
    "cli": {"sprout", "_run"},
    "sprout_ext": {"sprout_sandbox", "_run", "gateway", "harbor", "api", "sprout"},
}


def package_files(package: str) -> list[Path]:
    """The Python files of ``package``. ``sprout`` holds ``__init__.py``; ``__main__.py`` joins ``cli``."""
    if package == "sprout":
        return [path for path in sorted((SRC / "sprout").glob("*.py")) if path.name != "__main__.py"]
    if package == "cli":
        files = sorted((SRC / "sprout" / "cli").rglob("*.py"))
        entry = SRC / "sprout" / "__main__.py"
        return [*files, entry] if entry.is_file() else files
    if package in OTHER_PACKAGES:
        root = SRC / package if (SRC / package).is_dir() else REPO / package
        return sorted(root.rglob("*.py"))
    return sorted((SRC / "sprout" / package).rglob("*.py"))


def packages_under(directory: Path) -> set[str]:
    return {init.parent.name for init in directory.glob("*/__init__.py")}


def module_parts(path: Path) -> list[str]:
    """The dotted name of the module at ``path``, as parts. A package's ``__init__.py`` is the package."""
    base = SRC if path.is_relative_to(SRC) else REPO
    parts = list(path.relative_to(base).with_suffix("").parts)
    return parts[:-1] if parts[-1] == "__init__" else parts


def imported_modules(path: Path) -> set[str]:
    """Each module that ``path`` imports, made absolute, with each name of a ``from`` import joined on."""
    package = module_parts(path) if path.name == "__init__.py" else module_parts(path)[:-1]
    found = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = package[: len(package) - node.level + 1] if node.level else []
            module = ".".join([*base, *([node.module] if node.module else [])])
            found.add(module)
            found.update(f"{module}.{alias.name}" for alias in node.names)
    return found


def package_of(module: str) -> str | None:
    """The package of this repository that ``module`` is in. None for the standard library and others."""
    top, _, rest = module.partition(".")
    if top == "sprout":
        layer = rest.partition(".")[0]
        return layer if layer and (SRC / "sprout" / layer / "__init__.py").is_file() else "sprout"
    return top if top in OTHER_PACKAGES else None


def imports_outside(*, files: list[Path], package: str, allowed: set[str]) -> list[str]:
    """Each import in ``files`` of a package outside ``allowed``, as ``<file> imports <package>``."""
    found = {
        f"{path.relative_to(REPO)} imports {package_of(module)}"
        for path in files
        for module in imported_modules(path)
        if package_of(module) not in allowed | {package, None}
    }
    return sorted(found)


def modules_loaded_by(statement: str) -> list[str]:
    """The modules that a new interpreter loads to run ``statement``, beyond the ones it loads at startup."""
    probe = (
        "import json, sys; before = set(sys.modules); exec(sys.argv[1]); "
        "print(json.dumps(sorted(set(sys.modules) - before)))"
    )
    argv = [sys.executable, "-c", probe, statement]
    run = subprocess.run(argv, capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


@pytest.mark.parametrize("package,allowed", LAYERS.items(), ids=list(LAYERS))
def test_each_package_imports_only_the_packages_below_it(package, allowed):
    files = package_files(package)

    offenders = imports_outside(files=files, package=package, allowed=allowed)

    assert files != [], f"{package} has no Python files, so its row checks nothing"
    assert offenders == []


def test_each_package_under_src_sprout_has_a_row_in_the_layering_table():
    """A package without a row could import any layer, and no other test would see it."""
    packages = packages_under(SRC / "sprout")

    assert packages - LAYERS.keys() == set()


def test_importing_the_run_package_loads_no_other_module():
    """Importing ``sprout._run`` loads no submodule of ``_run``, ``harbor``, or ``httpx``."""
    loaded = modules_loaded_by("import sprout._run")

    assert {"sprout", "sprout._run"} <= set(loaded)
    assert [m for m in loaded if m.startswith("sprout._run.")] == []
    assert not ({"httpx", "harbor", "sprout.harbor", "sprout.gateway", "sprout_sandbox"} & set(loaded))


def test_removed_packages_are_absent_and_unimported():
    """ADR-0012 C2: moved-out packages are absent from ``src/sprout/`` and unimported in ``src/``."""
    present = [name for name in REMOVED_PACKAGES if (SRC / "sprout" / name).exists()]
    prefixes = tuple(f"sprout.{name}" for name in REMOVED_PACKAGES)
    imports = sorted(
        f"{path.relative_to(REPO)} imports {module}"
        for path in sorted(SRC.rglob("*.py"))
        for module in imported_modules(path)
        if any(module == prefix or module.startswith(prefix + ".") for prefix in prefixes)
    )

    assert (present, imports) == ([], [])


def test_cli_imports_only_the_public_api():
    """ADR-0016 C2: trial CLI modules import only ``sprout``; ``host.py`` imports only doctor/reap."""
    import sprout

    public_names = set(sprout.__all__)
    host_file = SRC / "sprout" / "cli" / "host.py"
    host_allowed = ("sprout._run.doctor", "sprout._run.reap", "sprout.cli")
    forbidden_roots = ("harbor", "sprout_sandbox")

    offenders: list[str] = []
    cli_files = package_files("cli")
    assert cli_files != []
    for path in cli_files:
        for module in sorted(imported_modules(path)):
            if any(module == root or module.startswith(root + ".") for root in forbidden_roots):
                offenders.append(f"{path.relative_to(REPO)} imports {module}")
                continue
            if module != "sprout" and not module.startswith("sprout."):
                continue
            if path == host_file:
                if not any(module == allow or module.startswith(allow + ".") for allow in host_allowed):
                    offenders.append(f"{path.relative_to(REPO)} imports {module}")
            else:
                if module == "sprout" or module == "sprout.cli" or module.startswith("sprout.cli."):
                    continue
                head = module.removeprefix("sprout.")
                if "." not in head and head in public_names:
                    continue
                offenders.append(f"{path.relative_to(REPO)} imports {module}")

    assert offenders == []

    loaded = modules_loaded_by("import sprout.cli")
    heavy = (
        "harbor",
        "httpx",
        "pydantic",
        "sprout.harbor",
        "sprout.gateway",
        "sprout._run",
        "sprout_sandbox",
    )
    loaded_heavy = [
        module
        for module in loaded
        if any(module == prefix or module.startswith(prefix + ".") for prefix in heavy)
    ]
    assert loaded_heavy == []


def test_shared_harbor_run_code_exists_in_one_file():
    """ADR-0014 C1: ``GatewayServer(`` and ``StepCheckpointPolicy(`` each appear only in ``agent.py``."""
    harbor_files = sorted((SRC / "sprout" / "harbor").glob("*.py"))
    expected = [str(Path("src") / "sprout" / "harbor" / "agent.py")]

    for needle in ("GatewayServer(", "StepCheckpointPolicy("):
        matches = [
            str(path.relative_to(REPO)) for path in harbor_files if needle in path.read_text(encoding="utf-8")
        ]
        assert matches == expected, f"{needle} found in {matches}"


def test_k8s_backend_stays_isolated_from_pg_extension_and_psycopg():
    """``src/sprout_ext/k8s`` stays free of ``psycopg``, PG subpackages, and non-transport HTTP."""
    k8s_files = sorted((SRC / "sprout_ext" / "k8s").rglob("*.py"))
    assert k8s_files != []
    forbidden_prefixes = (
        "psycopg",
        "psycopg_pool",
        "sprout_ext.core",
        "sprout_ext.coord",
        "sprout_ext.host",
        "sprout_ext.rl",
        "sprout.cli",
    )
    http_modules = {"httpx", "requests", "aiohttp", "http.client", "urllib.request"}
    transport = SRC / "sprout_ext" / "k8s" / "transport.py"

    offenders: list[str] = []
    for path in k8s_files:
        for module in sorted(imported_modules(path)):
            if any(module == prefix or module.startswith(prefix + ".") for prefix in forbidden_prefixes):
                offenders.append(f"{path.relative_to(REPO)} imports {module}")
            if path != transport and (module in http_modules or module.partition(".")[0] in http_modules):
                offenders.append(f"{path.relative_to(REPO)} imports HTTP client {module}")
    assert offenders == []

    loaded = modules_loaded_by("import sprout_ext.k8s")
    assert not any(
        mod == prefix or mod.startswith(prefix + ".")
        for mod in loaded
        for prefix in (
            "psycopg",
            "psycopg_pool",
            "sprout_ext.core",
            "sprout_ext.coord",
            "sprout_ext.host",
            "sprout_ext.rl",
        )
    )
