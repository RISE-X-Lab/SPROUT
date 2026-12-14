"""A handle on one running sandbox, through which a caller runs commands in its container."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .podman_exec import DEFAULT_MAX_OUTPUT_BYTES, ExecOutcome

if TYPE_CHECKING:
    from .podman_containers import PodmanContainers


@dataclass
class Sandbox:
    """A handle on one sandbox: its identity, and the container runner for its commands."""

    _containers: PodmanContainers = field(repr=False)
    _container_id: str | None = field(default=None, repr=False)

    @property
    def sandbox_id(self) -> str | None:
        """The pool's id for this sandbox, or ``None`` if it has none, for example after a destroy."""
        return self._container_id

    def require_id(self) -> str:
        """The pool's id for this sandbox. Raises ``RuntimeError`` if the handle has none."""
        sid = self._container_id
        if not sid:
            raise RuntimeError("sandbox has no id (already destroyed?)")
        return sid

    async def exec(
        self,
        command: str,
        *,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        user: str | int | None = None,
        shell: str = "/bin/sh",
        timeout: float = 120.0,
        max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES,
    ) -> ExecOutcome:
        """Run ``command`` in this sandbox via ``podman exec`` and return its output and exit code."""
        return await self._containers.exec(
            self.require_id(),
            command,
            cwd=cwd,
            env=env,
            user=user,
            shell=shell,
            timeout=timeout,
            max_output_bytes=max_output_bytes,
        )
