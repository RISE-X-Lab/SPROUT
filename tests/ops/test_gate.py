"""The gates under ``gate/``: each check, run on a git repository of its own in ``tmp_path``.

A check finds the repository from its own path (``parents[2]``), so each test copies the check
into ``<repo>/gate/checks/`` and runs it there as a child process.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys

import pytest

from tests.support.paths import REPO


def environment(**overrides):
    """This process's environment with ``overrides`` and without the ``GIT_`` variables."""
    # A git hook sets GIT_DIR and GIT_INDEX_FILE, which would point the test's git at the outer repository.
    return {**{key: value for key, value in os.environ.items() if not key.startswith("GIT_")}, **overrides}


def repository(tmp_path, files, *, untracked=None):
    """A git repository with ``files`` (path -> text or bytes) in its index, and ``untracked`` beside them."""
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True, env=environment())
    for name, content in {**files, **(untracked or {})}.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else content.encode())
    subprocess.run(["git", "add", "--", *files], cwd=repo, check=True, env=environment())
    return repo


def run_check(repo, check, *, env=None):
    """Run ``gate/<check>`` of this checkout as the check of ``repo``: (exit code, stderr)."""
    script = repo / "gate" / check
    script.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(REPO / "gate" / check, script)
    result = subprocess.run(
        [sys.executable, str(script)],
        cwd=repo,
        capture_output=True,
        text=True,
        timeout=120,
        env=env or environment(),
    )
    return result.returncode, result.stderr


#: A home directory, joined from parts so that this file passes the check that it tests.
ALICE = "/".join(["", "home", "alice"])


def test_no_host_paths_fails_on_a_home_directory_in_a_tracked_file(tmp_path):
    repo = repository(tmp_path, {"docs/notes.md": "Run it:\n    cd %s/sprout && make\n" % ALICE})

    assert run_check(repo, "checks/no_host_paths.py") == (
        1,
        "docs/notes.md:2: %s -- use a placeholder under /path/to/\n" % ALICE,
    )


def test_no_host_paths_passes_a_nested_home_a_binary_file_and_an_untracked_file(tmp_path):
    repo = repository(
        tmp_path,
        {
            "a.md": "the store is /opt/aenv/home/snapshot-store and ~/sprout-btrfs\n",
            "b.bin": b"\0" + ALICE.encode(),
        },
        untracked={"c.md": ALICE},
    )

    assert run_check(repo, "checks/no_host_paths.py") == (0, "")


#: A docs/ tree that every rule of docs_layout.py accepts.
DOCS = {
    "README.md": "See [runs](docs/RUNS.md), [decisions](docs/decisions/README.md) and "
    "![logo](docs/figures/logo.svg).\n",
    "docs/RUNS.md": "Runs. ![plot](figures/plot.png)\n",
    "docs/figures/logo.svg": "<svg/>",
    "docs/figures/plot.png": b"\x89PNG",
    "docs/decisions/README.md": "- [0001](0001-store.md)\n",
    "docs/decisions/0001-store.md": "# 1. Store\n",
}


def test_docs_layout_passes_a_tree_that_keeps_every_rule(tmp_path):
    repo = repository(tmp_path, DOCS)

    assert run_check(repo, "checks/docs_layout.py") == (0, "")


@pytest.mark.parametrize(
    "extra,problem",
    [
        ({"src/diagram.png": b"\x89PNG"}, "src/diagram.png: an image outside docs/figures/"),
        ({"docs/figures/notes.md": "x\n"}, "docs/figures/notes.md: docs/figures/ holds images only"),
        (
            {"docs/figures/old.svg": "<svg/>"},
            "docs/figures/old.svg: referenced by neither README.md nor docs/*.md",
        ),
        ({"docs/data.json": "{}"}, "docs/data.json: docs/ outside docs/figures/ holds markdown only"),
        (
            {"docs/decisions/0002-gate.md": "# 2\n"},
            "docs/decisions/0002-gate.md: docs/decisions/README.md does not list it",
        ),
        ({"docs/ORPHAN.md": "x\n"}, "docs/ORPHAN.md: README.md does not link to it"),
    ],
    ids=[
        "image-outside-figures",
        "figures-not-an-image",
        "unreferenced-figure",
        "docs-not-markdown",
        "unlisted-adr",
        "unlinked-doc",
    ],
)
def test_docs_layout_fails_on_each_broken_rule(tmp_path, extra, problem):
    repo = repository(tmp_path, {**DOCS, **extra})

    assert run_check(repo, "checks/docs_layout.py") == (1, problem + "\n")


def test_doc_length_passes_a_document_at_the_limit_and_fails_one_a_line_past_it(tmp_path):
    repo = repository(tmp_path, {"docs/AT.md": "x\n" * 800, "docs/OVER.md": "x\n" * 801})

    assert run_check(repo, "checks/doc_length.py") == (1, "docs/OVER.md: 801 lines (max 800)\n")


def python_lines(count):
    return "".join("x%d = %d\n" % (n, n) for n in range(count))


def files_in(package, count):
    """``count`` Python files in ``package``, __init__.py first."""
    return {"%s/%s.py" % (package, "__init__" if n == 0 else "m%d" % n): "" for n in range(count)}


def test_src_layout_passes_a_package_at_each_limit(tmp_path):
    repo = repository(
        tmp_path,
        {**files_in("src/sprout/a/b/c/d", 10), "src/sprout/long.py": python_lines(1000)},
    )

    assert run_check(repo, "checks/src_layout.py") == (0, "")


@pytest.mark.parametrize(
    "files,problem",
    [
        ({"src/sprout/a/b/c/d/e/x.py": ""}, "src/sprout/a/b/c/d/e/: 6 levels deep (max 5)"),
        (files_in("src/sprout/pkg", 11), "src/sprout/pkg/: 11 files (max 10)"),
        (
            {"src/sprout/schema.sql": "select 1;\n"},
            "src/sprout/schema.sql: not Python source (only .py files belong in src/)",
        ),
        ({"src/sprout/long.py": python_lines(1001)}, "src/sprout/long.py: 1001 lines (max 1000)"),
    ],
    ids=["too-deep", "too-many-files", "not-python", "too-long"],
)
def test_src_layout_fails_one_past_each_limit(tmp_path, files, problem):
    repo = repository(tmp_path, files)

    assert run_check(repo, "checks/src_layout.py") == (1, problem + "\n")


def docstring(lines):
    return '"""' + "\n".join("line %d" % n for n in range(1, lines + 1)) + '\n"""\n'


@pytest.mark.parametrize(
    "name,text,code,problems",
    [
        (
            "ok.py",
            docstring(19)
            + "def f():\n    "
            + docstring(4).replace("\n", "\n    ")
            + "\n# one\n# two\nx = 1\n",
            0,
            "",
        ),
        ("module.py", docstring(20), 1, "module.py:1: file docstring is 21 lines (max 20)\n"),
        (
            "function.py",
            '"""M."""\n\n\ndef f():\n    ' + docstring(5).replace("\n", "\n    ") + "\n",
            1,
            "function.py:5: docstring is 6 lines (max 5)\n",
        ),
        (
            "comments.py",
            '"""M."""\n# one\n# two\n# three\nx = 1\n',
            1,
            "comments.py:2: 3 consecutive comment lines (max 2)\n",
        ),
        ("run.sh", "#!/bin/sh\n" + "# doc\n" * 20 + "set -eu\n" + "# a\n" * 5 + "f() {\n  :\n}\n", 0, ""),
        (
            "main.go",
            "// Package main.\npackage main\n\n" + "// f\n" * 6 + "func f() {}\n",
            1,
            "main.go:4: docstring is 6 lines (max 5)\n",
        ),
    ],
    ids=[
        "at-each-limit",
        "file-docstring-over",
        "function-docstring-over",
        "comment-run-over",
        "shell-blocks-at-limit",
        "go-block-over",
    ],
)
def test_comment_length_reports_each_comment_over_its_limit(tmp_path, name, text, code, problems):
    repo = repository(tmp_path, {name: text})

    assert run_check(repo, "checks/comment_length.py") == (code, problems)


def gate_repository(tmp_path, checks):
    """A repository whose gate/checks/ holds ``checks`` (name -> (shell body, executable)) and gate/run.sh."""
    repo = repository(tmp_path, {"gate/run.sh": (REPO / "gate" / "run.sh").read_text()})
    (repo / "gate" / "checks" / "__pycache__").mkdir(parents=True)
    for name, (body, executable) in checks.items():
        path = repo / "gate" / "checks" / name
        path.write_text("#!/bin/sh\n" + body + "\n")
        path.chmod(0o755 if executable else 0o644)
    return repo


def run_gates(repo):
    result = subprocess.run(
        ["bash", "gate/run.sh"], cwd=repo, capture_output=True, text=True, timeout=60, env=environment()
    )
    return result.returncode, result.stdout, result.stderr


def test_run_sh_passes_when_every_check_passes(tmp_path):
    repo = gate_repository(tmp_path, {"a": ("exit 0", True), "b": ("exit 0", True)})

    assert run_gates(repo) == (0, "gate: pass  gate/checks/a\ngate: pass  gate/checks/b\n", "")


def test_run_sh_fails_on_a_failed_check_and_on_a_check_that_is_not_executable(tmp_path):
    """A check that cannot run must not read as one that passed."""
    repo = gate_repository(tmp_path, {"a": ("exit 0", True), "b": ("exit 3", True), "c": ("exit 0", False)})

    assert run_gates(repo) == (
        1,
        "gate: pass  gate/checks/a\n",
        "gate: FAIL  gate/checks/b\ngate: gate/checks/c is not executable\n",
    )


def test_src_layout_respects_ratchet_baseline_and_blocks_growth(tmp_path):
    files = {
        **files_in("src/sprout_ext", 12),
        "gate/baselines/src_layout.json": '{"max_files": {"src/sprout_ext": 12}}\n',
    }
    repo = repository(tmp_path, files)
    assert run_check(repo, "checks/src_layout.py") == (0, "")

    over = repository(
        tmp_path / "over",
        {
            **files_in("src/sprout_ext", 13),
            "gate/baselines/src_layout.json": '{"max_files": {"src/sprout_ext": 12}}\n',
        },
    )
    assert run_check(over, "checks/src_layout.py") == (1, "src/sprout_ext/: 13 files (max 12)\n")


def test_arch_guards_blocks_layering_network_sql_except_and_ip_violations(tmp_path):
    bad_files = {
        "src/sprout/bad.py": "import sprout_ext\nimport psycopg\ntry:\n    x = 1\nexcept:\n    pass\n",
        "src/sprout_sandbox/bad.py": "import sprout\n",
        "src/sprout_ext/host/worker.py": (
            "import httpx\nimport sprout.cli\nfrom sprout._run.export import _parse_json_number\n"
            "import sprout_ext.host.runtime\nSQL = 'CREATE TABLE bad (id INT)'\n"
        ),
        "src/sprout_ext/host/runtime.py": "import sprout_ext.host.worker\n",
        "src/sprout_ext/host/cache.py": "def f(cur):\n    cur.execute('SELECT 1')\n",
        "src/sprout_ext/k8s/bad.py": "import psycopg\nimport sprout_ext.coord.store\nimport httpx\n",
        "src/sprout/silent.py": "try:\n    x = 1\nexcept Exception:\n    pass\n",
        "docs/leak.md": "host is 8.8.8.8\n",
    }
    repo = repository(tmp_path, bad_files)
    code, err = run_check(repo, "checks/arch_guards.py")
    assert code == 1
    for rule in (
        "[core_no_ext_imports]",
        "[core_no_psycopg]",
        "[k8s_no_psycopg]",
        "[k8s_no_pg_ext_imports]",
        "[no_bare_except]",
        "[sandbox_no_sprout_imports]",
        "[ext_no_cli_imports]",
        "[ext_no_core_private_imports]",
        "[ext_network_boundary]",
        "[single_schema_owner]",
        "[no_ext_import_cycles]",
        "[ext_host_helpers_no_sql]",
        "[no_silent_broad_except]",
        "[no_public_ip_literals]",
    ):
        assert rule in err


def test_arch_guards_blocks_relative_import_bypass_and_parent_init_cycles(tmp_path):
    """Relative imports (``from .. import coord``) and parent ``__init__`` cycles must be caught."""
    bypass = {
        "src/sprout_ext/k8s/rel_bypass.py": "from .. import coord\nfrom ..coord import store\n",
        "src/sprout_ext/k8s/cycle_a.py": "from . import cycle_b\n",
        "src/sprout_ext/k8s/cycle_b.py": "from . import cycle_a\n",
        "src/sprout_ext/k8s/pkg/__init__.py": "from .other import X\n",
        "src/sprout_ext/k8s/pkg/sub.py": "Y = 1\n",
        "src/sprout_ext/k8s/pkg/other.py": "from sprout_ext.k8s.parent_user import Z\nX = 1\n",
        "src/sprout_ext/k8s/parent_user.py": "from sprout_ext.k8s.pkg.sub import Y\nZ = Y\n",
    }
    code, err = run_check(repository(tmp_path, bypass), "checks/arch_guards.py")
    assert code == 1
    assert "[k8s_no_pg_ext_imports]" in err
    assert "sprout_ext.coord" in err
    assert "[no_ext_import_cycles]" in err
    assert "sprout_ext.k8s.cycle_a -> sprout_ext.k8s.cycle_b -> sprout_ext.k8s.cycle_a" in err
    assert "sprout_ext.k8s.parent_user -> sprout_ext.k8s.pkg -> sprout_ext.k8s.pkg.other" in err


def test_arch_guards_passes_clean_code_and_ratchet_baseline(tmp_path):
    clean = {
        "src/sprout/ok.py": "try:\n    x = 1\nexcept Exception:\n    pass\n",
        "src/sprout_ext/coord/client.py": "import httpx\n",
        "src/sprout_ext/coord/store.py": "def f(cur):\n    cur.execute('SELECT 1')\n",
        "docs/net.md": "loopback 127.0.0.1 and RFC5737 192.0.2.10\n",
        "gate/baselines/arch_guards.json": '{"no_silent_broad_except": {"src/sprout/ok.py": 1}}\n',
    }
    repo = repository(tmp_path, clean)
    assert run_check(repo, "checks/arch_guards.py") == (0, "")


def test_test_hygiene_blocks_undocumented_sleep_and_allows_marked_or_baselined(tmp_path):
    marked = {
        "tests/t_ok.py": "import time\n# real-wait: wait for child exit\ntime.sleep(0.01)\n",
        "tests/t_base.py": "import time\ntime.sleep(0.01)\n",
        "gate/baselines/test_hygiene.json": '{"real_waits": {"tests/t_base.py": 1}}\n',
    }
    assert run_check(repository(tmp_path / "ok", marked), "checks/test_hygiene.py") == (0, "")

    bad = {
        "tests/t_bad.py": "import time\ntime.sleep(0.01)\n",
        "tests/t_read.py": 'from pathlib import Path\nREPO = Path(".")\nx = REPO / '
        + '"src"'
        + ' / "a.py"\n',
    }
    code, err = run_check(repository(tmp_path / "bad", bad), "checks/test_hygiene.py")
    assert code == 1
    assert "[real_waits]" in err
    assert "[source_reads]" in err


def test_dev_docs_contract_and_rules_lookup(tmp_path):
    valid = {
        "AGENTS.md": "Read [arch](docs/ARCHITECTURE.md).\n",
        "REVIEW.md": "Read [rules](docs/RULE_INDEX.md).\n",
        "docs/ARCHITECTURE.md": "# Arch\n",
        "docs/RULE_INDEX.md": (
            "| Path Pattern | Risk Tier | Read Before Editing | Required Checks |\n"
            "| --- | --- | --- | --- |\n"
            "| `src/sprout/**` | `touches:core` | [ARCHITECTURE.md](ARCHITECTURE.md) | `./gate/run.sh` |\n"
        ),
        "src/sprout/a.py": "x = 1\n",
        ".github/pull_request_template.md": "## What Changed\n## Verification\n## Risk\n",
    }
    repo = repository(tmp_path / "ok", valid)
    assert run_check(repo, "checks/dev_docs_contract.py") == (0, "")

    broken = {
        **valid,
        "docs/RULE_INDEX.md": (
            "| Path Pattern | Risk Tier | Read Before Editing | Required Checks |\n"
            "| --- | --- | --- | --- |\n"
            "| `src/missing/**` | `touches:core` | [GONE.md](GONE.md) | `./gate/run.sh` |\n"
        ),
        ".github/pull_request_template.md": "## What Changed\n",
    }
    code, err = run_check(repository(tmp_path / "bad", broken), "checks/dev_docs_contract.py")
    assert code == 1
    assert "matches no tracked file" in err
    assert "broken link target GONE.md" in err
    assert "missing heading '## Risk'" in err

    import json

    parsed = json.loads(
        subprocess.run(
            [
                sys.executable,
                str(REPO / "gate/rules.py"),
                "for",
                "src/sprout/gateway/server.py",
                ".github/workflows/ci.yml",
                "docs/ARCHITECTURE.md",
                "--json",
            ],
            cwd=REPO,
            check=True,
            capture_output=True,
            text=True,
        ).stdout
    )
    assert "touches:security-billing" in parsed["risk_tiers"]
    assert "touches:gate" in parsed["risk_tiers"]
    assert "touches:docs-only" not in parsed["risk_tiers"]
