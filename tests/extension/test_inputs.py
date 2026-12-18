"""Local M1b tests. No registry, model or worker required."""

import shutil
from pathlib import Path

import pytest

from sprout.harbor.overlay import overlay_for
from sprout_ext.inputs import Base, _pin_tree

IMAGE = "python:3.11-slim"
PIN = "docker.io/library/python@sha256:" + "a" * 64
PLATFORM = "linux/amd64"


@pytest.fixture
def task(tmp_path):
    fixture = Path(__file__).parents[1] / "fixtures/harbor/shell-task"
    return shutil.copytree(fixture, tmp_path / "source")


@pytest.mark.parametrize("kind", ["declared", "matching", "different", "dockerfile"])
def test_selection(task, kind):
    config = task / "task.toml"
    folder = task / "environment"
    dockerfile = folder / "Dockerfile"
    if kind == "declared":
        dockerfile.unlink()
    elif kind == "different":
        dockerfile.write_text("FROM builder\nWORKDIR /build\n")
    else:
        if kind == "dockerfile":
            config.write_text(config.read_text().replace(f'docker_image = "{IMAGE}"', ""))
        (folder / "data").write_bytes(b"\x00")
        dockerfile.write_text(f"# FROM unused\nFROM {IMAGE}\nCOPY data /data\nRUN cat /data\n")
    pins, bases = _pin_tree(task, PLATFORM, lambda image, platform: PIN)
    assert pins == {IMAGE: PIN}
    assert bases == [Base("environment", PIN, kind != "dockerfile", kind in ("matching", "dockerfile"))]
    if bases[0].replay:
        overlay = overlay_for(folder, PIN if bases[0].declared else None)
        assert overlay.base == PIN
        assert overlay.copies == ((folder / "data", "/data"),)
        assert overlay.runs == ("cat /data",)
    if kind == "different":
        assert dockerfile.read_text() == "FROM builder\nWORKDIR /build\n"


def test_verifier_reuses_resolution(task):
    with (task / "task.toml").open("a") as config:
        config.write(f'\n[verifier.environment]\ndocker_image = "{IMAGE}"\n')
    (task / "tests/Dockerfile").write_text(f"FROM {IMAGE}\nRUN true\n")
    calls = []

    def resolve(image, platform):
        calls.append((image, platform))
        return PIN

    _, bases = _pin_tree(task, PLATFORM, resolve)
    assert calls == [(IMAGE, PLATFORM)]
    assert bases == [Base("environment", PIN, True, True), Base("tests", PIN, True, True)]
    assert _pin_tree(task, PLATFORM, None)[1] == bases


@pytest.mark.parametrize("result", ["python:latest", PIN[:-1], PIN.replace("python", "other")])
def test_refuse_unpinned_or_wrong_repo(task, result):
    with pytest.raises(ValueError, match="digest"):
        _pin_tree(task, PLATFORM, lambda *_: result)


@pytest.mark.parametrize(
    "step", ["WORKDIR /app", "FROM another", "COPY missing /tmp", "COPY ../task.toml /x"]
)
def test_refuse_invalid_overlay(task, step):
    (task / "environment/Dockerfile").write_text(f"FROM {IMAGE}\n{step}\n")
    with pytest.raises(ValueError):
        _pin_tree(task, PLATFORM, lambda *_: PIN)


def test_detect_new_overlay_after_pin(task):
    (task / "environment/Dockerfile").write_text(f"FROM {PIN}\nRUN true\n")
    with pytest.raises(ValueError, match="overlay selection"):
        _pin_tree(task, PLATFORM, lambda *_: PIN)
