"""ADR-0012 D6 / C6: pure-Python wheel installs into an empty venv without Go and runs ``sprout doctor``."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import venv
import zipfile
from pathlib import Path

import pytest

from tests.support.paths import REPO

PODMAN_VERSION = "#!/bin/sh\necho 'podman version 9.9.9'\n"


def _build_wheel(dist: Path, *, isolated: bool) -> Path:
    if not isolated:
        pytest.importorskip("hatchling", reason="install the dev extra: pip install -e '.[dev]'")
    argv = [sys.executable, "-m", "pip", "wheel", "--no-deps", "--wheel-dir", str(dist)]
    if not isolated:
        argv.append("--no-build-isolation")
    argv.append(str(REPO))
    done = subprocess.run(argv, capture_output=True, text=True, timeout=600)
    assert done.returncode == 0, done.stdout + done.stderr
    (wheel,) = dist.glob("*.whl")
    return wheel


def _go_free_path(tmp_path: Path, *, extra_dirs: list[Path] | None = None) -> str:
    """A PATH directory holding needed host utilities without any ``go`` binary."""
    safe_bin = tmp_path / "no-go-bin"
    safe_bin.mkdir(parents=True, exist_ok=True)
    for name in ("btrfs", "findmnt", "podman", "sh"):
        found = shutil.which(name)
        if found and not (safe_bin / name).exists():
            (safe_bin / name).symlink_to(found)
    parts: list[str] = []
    for directory in extra_dirs or []:
        if directory.is_dir() and not (directory / "go").exists():
            parts.append(str(directory))
    parts.append(str(safe_bin))
    path = os.pathsep.join(parts)
    assert shutil.which("go", path=path) is None
    return path


def _clean_env(path: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env["PATH"] = path
    return env


def test_wheel_metadata_declares_sprout_script_and_harbor_dependency(tmp_path):
    """ADR-0012 D6: pure-Python wheel declares ``harbor==0.22.0``, ``sprout`` script, and no runtime."""
    wheel = _build_wheel(tmp_path / "dist", isolated=False)
    assert wheel.name.endswith("-py3-none-any.whl")

    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        (metadata_name,) = [n for n in names if n.endswith(".dist-info/METADATA")]
        (entry_points_name,) = [n for n in names if n.endswith(".dist-info/entry_points.txt")]
        metadata = archive.read(metadata_name).decode("utf-8")
        entry_points = archive.read(entry_points_name).decode("utf-8")

    assert any(line.strip() == "Requires-Dist: harbor==0.22.0" for line in metadata.splitlines())
    assert any(line.startswith("Requires-Dist: httpx") for line in metadata.splitlines())
    assert "sprout = sprout.cli:main" in entry_points
    assert not any("sprout-runtime" in name or name.startswith("runtime/") for name in names)


def test_wheel_installs_into_empty_venv_and_runs_sprout_doctor_without_go(tmp_path, fake_btrfs_store):
    """ADR-0012 C6 (fast): wheel installs into a fresh venv and runs ``sprout doctor`` with no Go on PATH."""
    wheel = _build_wheel(tmp_path / "dist", isolated=False)
    venv_dir = tmp_path / "venv"
    venv.create(venv_dir, with_pip=True)

    pip_bin = venv_dir / "bin" / "pip"
    install = subprocess.run(
        [str(pip_bin), "install", "--no-deps", str(wheel)],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert install.returncode == 0, install.stdout + install.stderr

    sprout_bin = venv_dir / "bin" / "sprout"
    venv_python = venv_dir / "bin" / "python"
    assert sprout_bin.is_file()

    fake_podman = tmp_path / "podman-bin" / "podman"
    fake_podman.parent.mkdir(parents=True)
    fake_podman.write_text(PODMAN_VERSION, encoding="utf-8")
    fake_podman.chmod(0o755)

    # Put fake btrfs/findmnt first, exclude any directory containing `go`, and drop PYTHONPATH.
    fake_tools_bin = Path(os.environ["PATH"].split(os.pathsep)[0])
    env = _clean_env(_go_free_path(tmp_path, extra_dirs=[fake_tools_bin]))
    outside = tmp_path / "outside-checkout"
    outside.mkdir()

    help_run = subprocess.run(
        [str(sprout_bin), "--help"], cwd=outside, env=env, capture_output=True, text=True, timeout=30
    )
    assert help_run.returncode == 0, help_run.stderr
    assert "{snapshots,resume,sweep,doctor,reap,export}" in help_run.stdout

    doctor_run = subprocess.run(
        [
            str(sprout_bin),
            "doctor",
            "--json",
            "--podman-bin",
            str(fake_podman),
            "--store",
            str(fake_btrfs_store),
        ],
        cwd=outside,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert doctor_run.returncode == 0, doctor_run.stdout + doctor_run.stderr
    report = json.loads(doctor_run.stdout)
    assert set(report["checks"]) == {"podman", "store", "keyring"}
    assert report["checks"]["podman"]["status"] == "ok"
    assert report["checks"]["store"]["status"] == "ok"

    origin_run = subprocess.run(
        [
            str(venv_python),
            "-c",
            "import sprout, sys; print(sprout.__file__); assert 'harbor' not in sys.modules",
        ],
        cwd=outside,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert origin_run.returncode == 0, origin_run.stderr
    assert Path(origin_run.stdout.strip()).resolve().is_relative_to(venv_dir.resolve())


@pytest.mark.slow
def test_wheel_full_pip_install_with_dependencies_runs_sprout_doctor_without_go(tmp_path):
    """ADR-0012 C6 (slow): full ``pip install <wheel>`` resolves ``harbor==0.22.0`` and runs without Go."""
    try:
        socket.create_connection(("pypi.org", 443), timeout=10).close()
    except OSError as error:
        pytest.skip(f"needs PyPI to install wheel dependencies: {error}")

    wheel = _build_wheel(tmp_path / "dist", isolated=True)
    venv_dir = tmp_path / "venv"
    venv.create(venv_dir, with_pip=True)

    pip_bin = venv_dir / "bin" / "pip"
    install = subprocess.run(
        [str(pip_bin), "install", str(wheel)],
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert install.returncode == 0, install.stdout + install.stderr

    sprout_bin = venv_dir / "bin" / "sprout"
    venv_python = venv_dir / "bin" / "python"
    installed_podman_dir = Path.home() / ".local" / "opt" / "podman" / "bin"
    env = _clean_env(_go_free_path(tmp_path, extra_dirs=[installed_podman_dir]))
    outside = tmp_path / "outside-checkout"
    outside.mkdir()

    help_run = subprocess.run(
        [str(sprout_bin), "--help"], cwd=outside, env=env, capture_output=True, text=True, timeout=30
    )
    assert help_run.returncode == 0, help_run.stderr
    assert "{snapshots,resume,sweep,doctor,reap,export}" in help_run.stdout

    doctor_run = subprocess.run(
        [str(sprout_bin), "doctor", "--json"],
        cwd=outside,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    report = json.loads(doctor_run.stdout)
    assert set(report["checks"]) == {"podman", "store", "keyring"}
    if report["checks"]["podman"]["status"] == "ok" and report["checks"]["store"]["status"] == "ok":
        assert doctor_run.returncode == 0, doctor_run.stdout + doctor_run.stderr

    import_run = subprocess.run(
        [
            str(venv_python),
            "-c",
            "import harbor, sprout, sprout.harbor; "
            "print(harbor.__version__, sprout.harbor.PodmanEnvironment.__name__, "
            "sprout.harbor.SproutOpenHandsSDK.__name__, sprout.__file__)",
        ],
        cwd=outside,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert import_run.returncode == 0, import_run.stderr
    version, env_cls, agent_cls, sprout_file = import_run.stdout.strip().split()
    assert (version, env_cls, agent_cls) == ("0.22.0", "PodmanEnvironment", "SproutOpenHandsSDK")
    assert Path(sprout_file).resolve().is_relative_to(venv_dir.resolve())
