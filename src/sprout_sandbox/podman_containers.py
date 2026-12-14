"""``PodmanContainers``: the container, network and run directory of each sandbox of a pool.

A container runs on a rootfs subvolume with a ``/bin/sh`` keepalive entrypoint that exits cleanly on
``SIGTERM``. Commands run inside it through ``podman exec``, so no host binary or Unix socket is
mounted, and an offline container still runs commands. The container starts without ``--user`` so
root steps work, and each ``exec`` selects its user with ``-u``.

Each sandbox has a bridge network of its own, without podman's DNS server and with no route to the
network of another sandbox. An offline sandbox is created, disconnected and only then started, so its
first command already runs offline. :meth:`PodmanPool.set_network` connects or disconnects a running
sandbox in about a tenth of a second.

Each container and each network carries ``sprout.managed=1``, ``sprout.store=<store>`` and
``sprout.pid=<pid>``. ``sprout._run.reap.PodmanClient`` finds a leaked one by these labels and removes
it in the order that :meth:`PodmanContainers.discard` uses. Measurements: ``docs/HARBOR_PLUGIN.md``.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

from .btrfs_store import BtrfsStore
from .podman_cli import PodmanError, remove_container, run_command
from .podman_exec import DEFAULT_MAX_OUTPUT_BYTES, ExecOutcome, exec_in_container

#: Keepalive PID 1 script: handles SIGTERM/SIGINT so `podman rm -f` finishes in well under a second.
KEEPALIVE_SCRIPT = "trap 'exit 0' TERM INT; while :; do sleep 3600 & wait $!; done"
#: The labels of every container that this module starts and of every sandbox's network.
#: ``STORE_LABEL`` names the store and ``PID_LABEL`` names the process that created the sandbox.
MANAGED_LABEL = "sprout.managed=1"
STORE_LABEL = "sprout.store"
PID_LABEL = "sprout.pid"
#: No aardvark-dns, which serves every network and reloads on each change of membership, so
#: ``resolv.conf`` names the host's resolvers. No route to the network of any other sandbox.
NETWORK_OPTIONS = ("--disable-dns", "--opt", "isolate=true")
#: The empty file that conmon creates in its working directory when the kernel OOM-kills a process
#: in the container. The pool starts each container from its run directory, so the file lands there.
OOM_MARKER = "oom"


class PodmanContainers:
    """The containers, networks and run directories of one pool's sandboxes, by sandbox id."""

    def __init__(self, store: BtrfsStore, podman_bin: str, run_dir: Path, timeout: float) -> None:
        self.store = store
        self.podman_bin = podman_bin
        self.run_dir = run_dir
        self.timeout = timeout

    async def podman(self, *args: str, timeout: float | None = None, cwd: Path | None = None) -> str:
        """The stdout of podman with ``args``, run from ``cwd`` or else the store.

        It never runs from the caller's directory, where conmon could leave its ``oom`` marker (see
        :func:`run_command`). Raises ``PodmanError`` if the command fails."""
        return await run_command(
            [self.podman_bin, *args], timeout=timeout or self.timeout, cwd=cwd or self.store.path
        )

    async def _create_network(self, sandbox_id: str) -> None:
        """The sandbox's own bridge network, named after the sandbox."""
        # One bridge per sandbox: on a shared one, a container that joins or leaves can move the gateway
        # MAC, and the others lose traffic until their neighbour entries refresh.
        await self.podman(
            "network",
            "create",
            *NETWORK_OPTIONS,
            "--label",
            MANAGED_LABEL,
            "--label",
            "%s=%s" % (STORE_LABEL, self.store.path),
            "--label",
            "%s=%d" % (PID_LABEL, os.getpid()),
            sandbox_id,
        )

    async def _remove_network(self, sandbox_id: str) -> None:
        """``podman network rm`` without ``-f``, which would also remove the containers on the network.

        A network that is already gone is not an error."""
        try:
            await self.podman("network", "rm", sandbox_id)
        except PodmanError as error:
            if "network not found" not in str(error):
                raise

    async def start(
        self,
        sandbox_id: str,
        rootfs: Path,
        config: dict[str, Any],
        env: dict[str, str] | None,
        resources: dict[str, Any] | None,
        *,
        online: bool,
    ) -> None:
        """Start the sandbox's container on ``rootfs`` with its own network, connected when ``online``."""
        run_dir = self.run_dir / sandbox_id
        run_dir.mkdir()
        await self._create_network(sandbox_id)
        argv = self._run_argv(sandbox_id, rootfs, config, env, resources)
        # Run podman from the sandbox's run directory so conmon writes any `oom` marker there.
        if online:
            await self.podman("run", "-d", *argv, cwd=run_dir)
        else:
            # Disconnect before the start, so that the first command already runs offline. `run`
            # would give the container the network for an instant.
            await self.podman("create", *argv, cwd=run_dir)
            await self.podman("network", "disconnect", sandbox_id, sandbox_id)
            await self.podman("start", sandbox_id, cwd=run_dir)

    def _run_argv(
        self,
        sandbox_id: str,
        rootfs: Path,
        config: dict[str, Any],
        env: dict[str, str] | None,
        resources: dict[str, Any] | None,
    ) -> list[str]:
        """The arguments after ``podman run -d`` or ``podman create``.

        The options come first: ``--rootfs`` is a flag, its path takes the image's positional slot, and
        the rest is the keepalive command. ``User`` is left out so root steps work."""
        argv = [
            "--name",
            sandbox_id,
            "--network",
            sandbox_id,
            "--label",
            MANAGED_LABEL,
            "--label",
            "%s=%s" % (STORE_LABEL, self.store.path),
            "--label",
            "%s=%d" % (PID_LABEL, os.getpid()),
            "--entrypoint",
            "/bin/sh",
        ]
        # podman reads none of the image's config for --rootfs, so the saved Env and WorkingDir go here.
        for entry in config.get("Env") or []:
            argv += ["-e", entry]
        for key, value in (env or {}).items():
            argv += ["-e", "%s=%s" % (key, value)]
        if config.get("WorkingDir"):
            argv += ["--workdir", config["WorkingDir"]]
        argv += _resource_flags(resources)
        argv += ["--rootfs", str(rootfs), "-c", KEEPALIVE_SCRIPT]
        return argv

    async def connect(self, sandbox_id: str, allow: bool) -> None:
        """Connect the container to its own network, or disconnect it.

        Podman's refusals "already connected" and "is not connected" count as done."""
        try:
            await self.podman("network", "connect" if allow else "disconnect", sandbox_id, sandbox_id)
        except PodmanError as error:
            settled = "already connected" if allow else "is not connected"
            if settled not in str(error):
                raise

    async def ensure_running(self, sandbox_id: str) -> None:
        """Confirm ``sandbox_id`` is running, raising ``PodmanError`` with diagnosis if not."""
        state = await self.state(sandbox_id)
        if not state.startswith("running "):
            raise PodmanError(
                "container %s is not running; %s" % (sandbox_id, await self.diagnosis(sandbox_id))
            )

    async def exec(
        self,
        sandbox_id: str,
        command: str,
        *,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        user: str | int | None = None,
        shell: str = "/bin/sh",
        timeout: float = 120.0,
        max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES,
    ) -> ExecOutcome:
        """Run ``command`` in ``sandbox_id`` via ``podman exec`` with bounded output and PGID timeout."""
        return await exec_in_container(
            self.podman_bin,
            sandbox_id,
            command,
            cwd=cwd,
            env=env,
            user=user,
            shell=shell,
            timeout=timeout,
            max_output_bytes=max_output_bytes,
            cwd_host=self.store.path,
            diagnose=lambda: self.diagnosis(sandbox_id),
        )

    async def state(self, container: str) -> str:
        """The container's state as ``"<status> (exit <code>)"``, or ``"state unknown (<error>)"``."""
        try:
            raw = await self.podman(
                "inspect",
                "--type",
                "container",
                "--format",
                "{{.State.Status}} {{.State.ExitCode}}",
                container,
            )
        except PodmanError as error:
            return "state unknown (%s)" % error
        status, _, code = raw.strip().partition(" ")
        return "%s (exit %s)" % (status or "unknown", code or "?")

    async def diagnosis(self, container: str) -> str:
        """The container's state, whether it was OOM-killed, and its last log lines, for an error message."""
        logs = ""
        try:
            logs = await self.podman("logs", "--tail", "20", container)
        except PodmanError:
            pass
        oom = (
            "; a process in it was OOM-killed (conmon's %s marker)" % OOM_MARKER
            if self.oom_killed(container)
            else ""
        )
        return "container %s%s; logs: %s" % (
            await self.state(container),
            oom,
            logs.strip() or "(none)",
        )

    def oom_killed(self, sandbox_id: str) -> bool:
        """Whether the memory cgroup killed a process in the container, by conmon's ``oom`` marker."""
        return (self.run_dir / sandbox_id / OOM_MARKER).exists()

    async def discard(self, sandbox_id: str) -> None:
        """Remove a sandbox's container, network, rootfs subvolume and run directory, in that order.

        A part that is already gone is not an error. If the network or the rootfs does not go, the other
        still goes, and the ``PodmanError`` names what is left."""
        # The container goes first. Its rootfs is mounted while it exists, a mounted subvolume cannot be
        # deleted, and podman does not remove a network that has a container on it.
        await remove_container(self.podman_bin, sandbox_id, timeout=self.timeout, cwd=self.store.path)
        rootfs = self.store.sandboxes / sandbox_id
        left = []
        try:
            await self._remove_network(sandbox_id)
        except PodmanError as error:
            left.append("its network %s is not (%s)" % (sandbox_id, error))
        try:
            await self.store.discard_rootfs(rootfs, podman_bin=self.podman_bin)
        except PodmanError as error:
            left.append("its rootfs %s is not (%s)" % (rootfs, error))
        shutil.rmtree(self.run_dir / sandbox_id, ignore_errors=True)
        if left:
            raise PodmanError(
                "container %s is removed but %s; `harness reap --store %s` reclaims %s"
                % (sandbox_id, " and ".join(left), self.store.path, "it" if len(left) == 1 else "them")
            )


def _resource_flags(resources: dict[str, Any] | None) -> list[str]:
    """``podman run`` flags for a sandbox shape. ``disk_size_mb`` has no counterpart."""
    flags: list[str] = []
    if not resources:
        return flags
    if "cpu" in resources:
        flags += ["--cpus", str(resources["cpu"])]
    if "memory_mb" in resources:
        flags += ["--memory", "%dm" % int(resources["memory_mb"])]
    return flags
