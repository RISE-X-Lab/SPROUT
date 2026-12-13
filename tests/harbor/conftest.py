"""Fixtures for the tests of ``sprout.harbor``: environments on the fake podman, btrfs and runtimes."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("harbor", reason="install the harbor extra: pip install -e '.[harbor]'")

from harbor.models.task.config import EnvironmentConfig  # noqa: E402
from harbor.models.trial.paths import TrialPaths  # noqa: E402

from sprout.harbor import PodmanEnvironment  # noqa: E402

# The fixtures of a pool's fakes also serve an environment, which owns a pool.
from tests.sprout_sandbox.conftest import podman_store, runtimes  # noqa: E402, F401
from tests.support.tools import FakePodman  # noqa: E402

IMAGE = "docker.io/library/python:3.11-slim"


def log_mounts(*names: str) -> list[dict[str, str]]:
    """Harbor's bind mounts of the directories ``/logs/<name>``."""
    return [{"type": "bind", "source": "/path/to/trial/" + name, "target": "/logs/" + name} for name in names]


#: The mounts that Harbor gives the agent's environment, and a separate verifier's.
AGENT_MOUNTS = log_mounts("verifier", "agent", "artifacts")
VERIFIER_MOUNTS = log_mounts("verifier")


def commands(runtimes: Any, environment: PodmanEnvironment) -> list[str]:  # noqa: F811
    """The shell line of each command that the runtime of ``environment`` got, in order."""
    bodies = runtimes.of(environment.sandbox.sandbox_id).bodies()
    return [body["params"]["arguments"]["command"] for body in bodies if body["method"] == "tools/call"]


@pytest.fixture
def make_environment(
    tmp_path: Path,
    fake_podman: FakePodman,
    podman_store: Path,  # noqa: F811
    fake_runtime_bin: Path,
    runtimes: Any,  # noqa: F811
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
            **{"store": podman_store, "runtime_bin": fake_runtime_bin, "mounts": AGENT_MOUNTS, **options},
        )

    return make
