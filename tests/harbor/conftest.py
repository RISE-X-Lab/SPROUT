"""Fixtures for the tests of ``sprout.harbor``: environments on the fake podman and btrfs."""

from __future__ import annotations

import shlex
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("harbor", reason="install the harbor extra: pip install -e '.[harbor]'")

from harbor.models.task.config import EnvironmentConfig  # noqa: E402
from harbor.models.trial.paths import TrialPaths  # noqa: E402

from sprout.harbor import PodmanEnvironment  # noqa: E402

# The fixtures of a pool's fakes also serve an environment, which owns a pool.
from tests.sprout_sandbox.conftest import podman_store  # noqa: E402, F401
from tests.support.tools import FakePodman  # noqa: E402

IMAGE = "docker.io/library/python:3.11-slim"


def log_mounts(*names: str) -> list[dict[str, str]]:
    """Harbor's bind mounts of the directories ``/logs/<name>``."""
    return [{"type": "bind", "source": "/path/to/trial/" + name, "target": "/logs/" + name} for name in names]


#: The mounts that Harbor gives the agent's environment, and a separate verifier's.
AGENT_MOUNTS = log_mounts("verifier", "agent", "artifacts")
VERIFIER_MOUNTS = log_mounts("verifier")


def exec_calls(fake_podman: FakePodman, sandbox_id: str | None) -> list[dict[str, Any]]:
    """Parsed ``podman exec --preserve-fds`` calls targeting ``sandbox_id``, in call order."""
    parsed: list[dict[str, Any]] = []
    for call in fake_podman.calls():
        if call[:1] != ["exec"] or "--preserve-fds" not in call:
            continue
        marker = call.index("--preserve-fds")
        if call[marker + 2] != sandbox_id:
            continue
        flags = call[1:marker]
        user = flags[flags.index("-u") + 1] if "-u" in flags else None
        cwd = flags[flags.index("-w") + 1] if "-w" in flags else None
        env = dict(flags[i + 1].split("=", 1) for i, flag in enumerate(flags) if flag == "-e")
        inner = call[-1]
        shell_words = shlex.split(inner.split("exec 3>&-; exec ", 1)[1])
        parsed.append(
            {"user": user, "cwd": cwd, "env": env, "shell": shell_words[0], "command": shell_words[2]}
        )
    return parsed


def commands(fake_podman: FakePodman, environment: PodmanEnvironment) -> list[str]:
    """The shell command string of each ``podman exec`` that ``environment`` ran, in order."""
    return [call["command"] for call in exec_calls(fake_podman, environment.sandbox.sandbox_id)]


@pytest.fixture
def make_environment(
    tmp_path: Path,
    fake_podman: FakePodman,
    podman_store: Path,  # noqa: F811
) -> Callable[..., PodmanEnvironment]:
    """A maker of environments on the fakes. ``files`` go into the task's environment directory."""

    def make(
        *,
        files: dict[str, str] | None = None,
        config: dict[str, Any] | None = None,
        session_id: str = "trial__env",
        **options: Any,
    ) -> PodmanEnvironment:
        directory = tmp_path / "environment"
        directory.mkdir(exist_ok=True)
        for name, text in (files or {}).items():
            (directory / name).write_text(text)
        paths = TrialPaths(tmp_path / "trial")
        paths.mkdir()
        return PodmanEnvironment(
            directory,
            "task",
            session_id,
            paths,
            EnvironmentConfig.model_validate({"docker_image": IMAGE} if config is None else config),
            **{"store": podman_store, "mounts": AGENT_MOUNTS, **options},
        )

    return make
