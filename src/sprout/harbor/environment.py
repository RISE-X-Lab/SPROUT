"""``PodmanEnvironment``: Harbor's environment on one sandbox of a ``PodmanPool``.

Harbor makes one environment for the agent, and one more for a separate verifier. Each starts a
container from the task's prebuilt image, or from the FROM image of a Dockerfile that a sandbox can
replay. The agent's can also start from a snapshot of an earlier trial. The environment never builds
an image. The constructor refuses a task that it cannot run, before a container exists.
``take_snapshot`` captures the disk of the sandbox while a command runs in it.

Commands run via ``podman exec`` as the user that Harbor names, else as the image's ``User``.
``<trial>/<session id>.podman.json`` records the sandbox, its store and its origin.
"""

from __future__ import annotations

import json
import shlex
import socket
import tarfile
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import uuid4

from harbor.environments.base import BaseEnvironment, ExecResult
from harbor.environments.capabilities import EnvironmentCapabilities, EnvironmentResourceCapabilities
from harbor.environments.definition import COMPOSE_FILE_NAME
from harbor.models.task.config import NetworkMode, NetworkPolicy
from harbor.models.trial.paths import EnvironmentPaths

from sprout.harbor.contracts import ForkOrigin, SandboxDescriptor
from sprout.harbor.overlay import ImageOverlay, overlay_for
from sprout_sandbox import PodmanPool, Sandbox
from sprout_sandbox.btrfs_store import default_podman_store
from sprout_sandbox.podman_cli import PodmanError

#: How a container reaches this host. Podman maps the name to the host's outbound address.
_HOST_NAME = "host.containers.internal"
#: Where OpenHands keeps its conversation, inside the rootfs, so that each snapshot holds it.
PERSISTENCE_DIR = "/var/lib/sprout-openhands"
_PATHS = EnvironmentPaths()
#: The mounts that Harbor makes itself. Harbor copies these directories, so they need no host mount.
_LOG_DIRS = frozenset(
    str(path) for path in (_PATHS.agent_dir, _PATHS.user_agent_dir, _PATHS.verifier_dir, _PATHS.artifacts_dir)
)
#: The bytes of each output stream that a command may return.
_MAX_OUTPUT_BYTES = 16 * 1024 * 1024
#: Seconds for a command that Harbor gives no limit. Harbor bounds the phase that the command runs in.
_NO_LIMIT_S = 24 * 3600


class PodmanEnvironment(BaseEnvironment):  # type: ignore[misc]
    """A Harbor environment on a rootless podman container whose rootfs is a btrfs subvolume."""

    def __init__(
        self,
        *args: Any,
        store: str | Path | None = None,
        podman_bin: str | None = None,
        snapshot: str | None = None,
        source_run_id: str | None = None,
        source_step: int | None = None,
        source_trial: str | Path | None = None,
        **kwargs: Any,
    ) -> None:
        """Check the task and the options. Raises ``ValueError`` for what the environment cannot run.

        ``store`` defaults to ``default_podman_store()``. ``snapshot``, ``source_run_id`` and
        ``source_step`` go together, with optional ``source_trial``. A separate verifier ignores them."""
        super().__init__(*args, **kwargs)
        self._ignored_snapshot = snapshot if self.is_separate_verifier else None
        if self.is_separate_verifier:
            snapshot = source_run_id = source_step = source_trial = None
        _check_source(snapshot, source_run_id, source_step, source_trial)
        self.snapshot, self.source_run_id, self.source_step = snapshot, source_run_id, source_step
        self.source_trial: str | None = (
            str(Path(source_trial).expanduser().resolve()) if source_trial is not None else None
        )
        self._sandbox: Sandbox | None = None
        self._pool = PodmanPool(
            Path(store or default_podman_store()).expanduser(),
            podman_bin=podman_bin,
            allow_internet=not self._network_disabled,
        )

    # --- What Harbor asks before the start ---

    @staticmethod
    def type() -> str:
        return "podman"

    @property
    def capabilities(self) -> EnvironmentCapabilities:
        return EnvironmentCapabilities(disable_internet=True, dynamic_network_policy=True)

    @classmethod
    def resource_capabilities(cls) -> EnvironmentResourceCapabilities:
        return EnvironmentResourceCapabilities(cpu_limit=True, memory_limit=True)

    @property
    def is_separate_verifier(self) -> bool:
        """Whether Harbor made this environment for a separate verifier: it has no agent log mount.

        The session id does not tell, because Harbor shortens a long one."""
        return str(_PATHS.agent_dir) not in self._mount_targets()

    def _validate_definition(self) -> None:
        if (self.environment_dir / COMPOSE_FILE_NAME).exists():
            raise ValueError(f"{self.environment_dir} has a {COMPOSE_FILE_NAME}; Sprout runs one container")
        if self.task_env_config.mcp_servers:
            raise ValueError("the task declares MCP servers; Sprout does not start them")
        extra = sorted(set(self._mount_targets()) - _LOG_DIRS)
        if extra:
            raise ValueError(f"a Sprout sandbox has no host mounts; the trial asks for {', '.join(extra)}")
        self._overlay: ImageOverlay | None = overlay_for(
            self.environment_dir, self.task_env_config.docker_image
        )
        if not self.task_env_config.docker_image and self._overlay is None:
            raise ValueError(
                f"{self.environment_dir} needs an image build: the task has no docker_image, and no "
                f"Dockerfile of only FROM, COPY and RUN. Sprout never builds an image"
            )

    # --- Lifecycle ---

    @property
    def sandbox(self) -> Sandbox:
        """The running sandbox. Raises ``RuntimeError`` before the start and after the stop."""
        if self._sandbox is None:
            raise RuntimeError(f"the sandbox of {self.session_id} is not running")
        return self._sandbox

    @property
    def store(self) -> Path:
        """The btrfs store that holds the sandbox and its snapshots."""
        return self._pool.store.path

    @property
    def image(self) -> str:
        """The snapshot or the image that a new sandbox starts from."""
        if self.snapshot:
            return self.snapshot
        return self._overlay.base if self._overlay else str(self.task_env_config.docker_image)

    @property
    def run_user(self) -> str:
        """The user of a command whose caller names none: Harbor's default, else the image's ``User``."""
        image_user = self._pool.image_config(self.sandbox).get("User")
        return str(self._resolve_user(None) or image_user or "root")

    @property
    def fork_origin(self) -> ForkOrigin | None:
        """Origin of a resumed sandbox, or None for a fresh run (readable before ``start``)."""
        if self.snapshot is None or self.source_run_id is None or self.source_step is None:
            return None
        return ForkOrigin(
            snapshot_id=self.snapshot,
            source_run_id=self.source_run_id,
            source_step=self.source_step,
            source_trial=self.source_trial,
        )

    def describe_sandbox(self) -> SandboxDescriptor:
        """Identity and runtime metadata of this running Podman sandbox."""
        return SandboxDescriptor(
            backend="podman",
            sandbox_id=self.sandbox.require_id(),
            image=self.image,
            store=str(self.store),
            run_user=self.run_user,
        )

    def gateway_bind_host(self) -> str:
        """Host address where Sprout's local gateway binds for this Podman container."""
        return _host_address()

    @asynccontextmanager
    async def expose_gateway(self, port: int) -> AsyncIterator[str]:
        """Yield the gateway base URL reachable from inside the Podman container."""
        yield f"http://{_HOST_NAME}:{port}/v1"

    async def start(self, force_build: bool) -> None:
        """Start the sandbox. One from a snapshot has the task's files already, so it gets none.

        Raises ``ValueError`` for a forced build, and for a snapshot that the store does not hold."""
        if force_build:
            raise ValueError("Sprout never builds an image; run the trial without force_build")
        snapshots = self._pool.store.snapshots
        if self.snapshot and self.snapshot not in {
            path.name for path in snapshots.iterdir() if path.is_dir()
        }:
            raise ValueError(f"{snapshots} holds no snapshot {self.snapshot!r}")
        resources = {"cpu": self._effective_cpus, "memory_mb": self._effective_memory_mb}
        self._sandbox = await self._pool.spawn(
            self.image, resources={key: value for key, value in resources.items() if value is not None}
        )
        self._write_receipt()
        directories = [*self._mount_targets(), PERSISTENCE_DIR]
        await self._as_root(self._ensure_dirs_command(directories))
        if self.snapshot:
            return
        if self._overlay:
            await self._replay(self._overlay)
        await self._upload_environment_dir_after_start()

    async def stop(self, delete: bool) -> None:
        """Destroy the sandbox. With ``delete`` false, leave its container running for a person."""
        if self._sandbox is not None:
            sandbox, self._sandbox = self._sandbox, None
            await (self._pool.destroy(sandbox) if delete else self._pool.forget(sandbox))

    def _write_receipt(self) -> None:
        """Record what started: the sandbox, its store, its image or snapshot, and its origin."""
        overlay = None if self.snapshot else self._overlay
        receipt = {
            "backend": "podman",
            "sandbox_id": self.sandbox.require_id(),
            "store": str(self.store),
            "image": self.image,
            "overlay": overlay and {"base": overlay.base, "runs": list(overlay.runs)},
            "snapshot": self.snapshot,
            "source_run_id": self.source_run_id,
            "source_step": self.source_step,
            "source_trial": self.source_trial,
            "is_separate_verifier": self.is_separate_verifier,
            "ignored_snapshot": self._ignored_snapshot,
        }
        path = self.trial_paths.trial_dir / f"{self.session_id}.podman.json"
        path.write_text(json.dumps(receipt, indent=2) + "\n")

    async def _replay(self, overlay: ImageOverlay) -> None:
        """Do the COPY and then the RUN steps of a Dockerfile, as root in the image's ``WorkingDir``."""
        workdir = PurePosixPath(self._image_workdir())
        for source, destination in overlay.copies:
            target = str(workdir / destination)
            if source.is_dir():
                await self.upload_dir(source, target)
            else:
                # As in Docker, a trailing slash names the directory that the file goes into.
                await self.upload_file(
                    source, f"{target}/{source.name}" if destination[-1] == "/" else target
                )
        for command in overlay.runs:
            await self._as_root(command, cwd=str(workdir), timeout_sec=self.task_env_config.build_timeout_sec)

    # --- Commands ---

    async def exec(
        self,
        command: str,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        timeout_sec: int | None = None,
        user: str | int | None = None,
    ) -> ExecResult:
        """Run ``command`` with bash via ``podman exec``, and return its output and exit code.

        Raises ``TimeoutError`` after ``timeout_sec``, and ``PodmanError`` if the container is not
        running. ``cwd`` defaults to the task's ``workdir``, else the image's ``WorkingDir``."""
        account = user if user is not None else self.run_user
        variables = self._merge_env(env) or {}
        if account not in ("root", "0", 0) and "HOME" not in variables:
            # podman exec -u keeps an explicit image HOME=/root; derive HOME from passwd instead.
            command = f'export HOME="$(getent passwd "$(id -u)" | cut -d: -f6)"\n{command}'
        directory = cwd or self.task_env_config.workdir or self._image_workdir()
        limit = timeout_sec or _NO_LIMIT_S
        outcome = await self._pool.exec(
            self.sandbox,
            command,
            cwd=directory,
            env=variables,
            user=account,
            shell="/bin/bash",
            timeout=limit,
            max_output_bytes=_MAX_OUTPUT_BYTES,
        )
        if outcome.timed_out:
            raise TimeoutError(f"the command did not finish within {limit} s")
        return ExecResult(stdout=outcome.stdout, stderr=outcome.stderr, return_code=outcome.exit_code)

    def _image_workdir(self) -> str:
        return self._pool.image_config(self.sandbox).get("WorkingDir") or "/"

    async def _as_root(self, command: str, *, cwd: str = "/", timeout_sec: float | None = None) -> None:
        """Run ``command`` as root. Raises ``RuntimeError`` with its output unless it exits 0."""
        limit = None if timeout_sec is None else int(timeout_sec)
        result = await self.exec(command, cwd=cwd, timeout_sec=limit, user="root")
        if result.return_code != 0:
            output = result.stderr or result.stdout
            raise RuntimeError(f"exit {result.return_code} from {command!r}: {output}")

    # --- Files ---

    async def upload_file(self, source_path: Path | str, target_path: str) -> None:
        await self._as_root(f"mkdir -p {shlex.quote(str(PurePosixPath(target_path).parent))}")
        # Absolute, because the pool runs podman in the directory of its store.
        await self._pool.upload_file(self.sandbox, Path(source_path).absolute(), str(target_path))

    async def upload_dir(self, source_dir: Path | str, target_dir: str) -> None:
        """Copy the contents of ``source_dir`` into ``target_dir``, as one archive, owned by root."""
        archive = f"/tmp/sprout-{uuid4().hex}.tar.gz"
        with tempfile.TemporaryDirectory() as staging:
            packed = Path(staging) / "files.tar.gz"
            with tarfile.open(packed, "w:gz") as tar:
                tar.add(source_dir, arcname=".")
            await self._pool.upload_file(self.sandbox, packed, archive)
        target = shlex.quote(str(target_dir))
        await self._as_root(
            f"mkdir -p {target} && tar -xzf {archive} --no-same-owner -C {target}; "
            f"code=$?; rm -f {archive}; exit $code"
        )

    async def download_file(self, source_path: str, target_path: Path | str) -> None:
        target = Path(target_path).absolute()
        target.parent.mkdir(parents=True, exist_ok=True)
        await self._pool.download_file(self.sandbox, source_path, target)

    async def download_dir(self, source_dir: str, target_dir: Path | str) -> None:
        await self.download_dir_with_exclusions(source_dir=source_dir, target_dir=target_dir, exclude=[])

    # --- Network and snapshots ---

    async def _apply_network_policy(self, network_policy: NetworkPolicy) -> None:
        await self._pool.set_network(self.sandbox, network_policy.network_mode != NetworkMode.NO_NETWORK)

    async def take_snapshot(self, name: str) -> str | None:
        """The id of a new read-only snapshot of the disk, or None if the capture failed.

        Commands keep running meanwhile. The trial goes on after a failure, which the log explains."""
        try:
            return (await self._pool.snapshot(self.sandbox, name=name)).id
        except (PodmanError, OSError) as error:
            self.logger.warning(f"snapshot {name} of {self.session_id} failed: {error}")
            return None

    async def flush_snapshots(self) -> frozenset[str]:
        """Btrfs snapshots are local and synchronous; nothing remains to flush."""
        return frozenset()


def _host_address() -> str:
    """The address of this host on its default route, which ``host.containers.internal`` names.

    A connect of a UDP socket sends nothing. It only selects the local address."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect(("1.1.1.1", 53))
        return str(probe.getsockname()[0])


def _check_source(snapshot: object, run_id: object, step: object, source_trial: object = None) -> None:
    """Raise ``ValueError`` unless resume options are all absent, or all valid."""
    if snapshot is None and run_id is None and step is None:
        if source_trial is not None:
            raise ValueError(f"source_trial needs a resume, got source_trial={source_trial!r}")
        return
    if not isinstance(snapshot, str) or not snapshot:
        raise ValueError(f"a resume needs the id of a snapshot, got snapshot={snapshot!r}")
    if not isinstance(run_id, str) or not run_id:
        raise ValueError(f"a resume needs the run that made the snapshot, got source_run_id={run_id!r}")
    if type(step) is not int or step < 1:
        raise ValueError(f"a resume needs the step of the snapshot, 1 or more, got source_step={step!r}")
    if source_trial is not None and (
        not isinstance(source_trial, (str, Path)) or not str(source_trial).strip()
    ):
        raise ValueError(
            f"source_trial must be a non-empty path when given, got source_trial={source_trial!r}"
        )
