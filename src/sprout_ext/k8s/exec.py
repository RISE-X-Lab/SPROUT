"""Pod command execution abstraction for ``KubernetesEnvironment``.

Executes commands inside a running Kubernetes Pod via ``kubectl exec`` (supporting kubeconfig,
context, binary stdin/stdout streaming for file transfers, and bounded command timeouts),
behind a minimal ``PodExecutor`` protocol that unit tests can replace cleanly.
"""

from __future__ import annotations

import asyncio
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

#: Default maximum bytes captured per stream from a single exec call.
MAX_OUTPUT_BYTES = 16 * 1024 * 1024


@dataclass(frozen=True)
class RawExecOutcome:
    """Binary result of one Pod exec invocation."""

    stdout: bytes
    stderr: bytes
    return_code: int


class PodExecutor(Protocol):
    """Protocol for running one command inside a named Kubernetes Pod."""

    async def exec_raw(
        self,
        *,
        namespace: str,
        pod_name: str,
        container: str,
        argv: list[str],
        stdin_bytes: bytes | None = None,
        timeout_sec: float | None = None,
    ) -> RawExecOutcome: ...


class KubectlPodExecutor:
    """Executes commands inside a Pod via ``kubectl exec`` with optional binary stdin."""

    def __init__(
        self,
        *,
        kubectl_bin: str = "kubectl",
        kubeconfig: str | Path | None = None,
        context: str | None = None,
    ) -> None:
        self._kubectl = shlex.split(kubectl_bin)
        self._kubeconfig = str(Path(kubeconfig).expanduser()) if kubeconfig is not None else None
        self._context = context

    def _build_argv(
        self,
        *,
        namespace: str,
        pod_name: str,
        container: str,
        argv: list[str],
        has_stdin: bool,
    ) -> list[str]:
        cmd = [*self._kubectl]
        if self._kubeconfig:
            cmd += ["--kubeconfig", self._kubeconfig]
        if self._context:
            cmd += ["--context", self._context]
        cmd += ["-n", namespace, "exec"]
        if has_stdin:
            cmd.append("-i")
        cmd += ["-c", container, pod_name, "--", *argv]
        return cmd

    async def exec_raw(
        self,
        *,
        namespace: str,
        pod_name: str,
        container: str,
        argv: list[str],
        stdin_bytes: bytes | None = None,
        timeout_sec: float | None = None,
    ) -> RawExecOutcome:
        """Run ``argv`` inside ``pod_name`` and return raw stdout, stderr, and exit code."""
        cmd = self._build_argv(
            namespace=namespace,
            pod_name=pod_name,
            container=container,
            argv=argv,
            has_stdin=stdin_bytes is not None,
        )
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE if stdin_bytes is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(input=stdin_bytes),
                timeout=timeout_sec,
            )
        except TimeoutError:
            proc.kill()
            try:
                await asyncio.wait_for(proc.wait(), timeout=5.0)
            except TimeoutError:
                pass
            raise TimeoutError(f"command inside pod {pod_name} timed out after {timeout_sec} s") from None
        code = proc.returncode if proc.returncode is not None else 1
        return RawExecOutcome(
            stdout=stdout[:MAX_OUTPUT_BYTES],
            stderr=stderr[:MAX_OUTPUT_BYTES],
            return_code=code,
        )
