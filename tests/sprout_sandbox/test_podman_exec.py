"""Unit tests for ``podman_exec`` (bounded streams, PGID timeout kill, dead containers) and live cleanup."""

from __future__ import annotations

import os

import pytest

from sprout_sandbox.podman_cli import PodmanError
from sprout_sandbox.podman_exec import (
    DEFAULT_MAX_OUTPUT_BYTES,
    MAX_MAX_OUTPUT_BYTES,
    MIN_MAX_OUTPUT_BYTES,
    BoundedStream,
    exec_in_container,
    normalize_max_output_bytes,
)
from tests.sprout_sandbox.live import Leftovers, remove_leftovers
from tests.support.tools import ManagedContainer

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize(
    "requested, expected",
    [
        (0, DEFAULT_MAX_OUTPUT_BYTES),
        (-10, DEFAULT_MAX_OUTPUT_BYTES),
        (512, MIN_MAX_OUTPUT_BYTES),
        (4096, 4096),
        (MAX_MAX_OUTPUT_BYTES + 1, MAX_MAX_OUTPUT_BYTES),
    ],
)
def test_normalize_max_output_bytes_clamps_to_bounds(requested, expected):
    assert normalize_max_output_bytes(requested) == expected


@pytest.mark.parametrize("size", [0, 200, 500, 750, 1024])
def test_bounded_stream_preserves_all_bytes_up_to_limit(size):
    stream = BoundedStream(1024)
    payload = bytes(ord("a") + (i % 26) for i in range(size))
    for i in range(0, len(payload), 137):
        stream.write(payload[i : i + 137])

    text, truncated = stream.render()

    assert (text, truncated, stream.total_bytes) == (payload.decode("ascii"), False, size)


def test_bounded_stream_keeps_40_percent_head_and_60_percent_tail_on_overflow():
    stream = BoundedStream(1024)
    head_bytes = b"H" * 600
    middle_bytes = b"M" * 5000
    tail_bytes = b"T" * 700
    stream.write(head_bytes)
    stream.write(middle_bytes)
    stream.write(tail_bytes)

    text, truncated = stream.render()

    head_limit = 1024 * 2 // 5
    tail_limit = 1024 - head_limit
    assert truncated is True
    assert stream.total_bytes == 6300
    assert text.startswith("H" * head_limit + "\n... [output truncated: 6300 bytes total")
    assert text.endswith(" ...\n" + "T" * tail_limit)


async def test_exec_passes_user_cwd_env_and_preserves_streams_and_exit_code(fake_podman, podman_store):
    fake_podman.exec_result(stdout="out\n", stderr="err\n", exit_code=7)

    outcome = await exec_in_container(
        "podman",
        "sprout-0123456789ab",
        "echo hi",
        cwd="/work",
        env={"A": "1", "B": "x y"},
        user="appuser",
        shell="/bin/bash",
        cwd_host=podman_store,
    )

    assert (outcome.stdout, outcome.stderr, outcome.exit_code, outcome.timed_out) == (
        "out\n",
        "err\n",
        7,
        False,
    )
    assert fake_podman.calls() == [
        [
            "exec",
            "-u",
            "appuser",
            "-w",
            "/work",
            "-e",
            "A=1",
            "-e",
            "B=x y",
            "--preserve-fds",
            "1",
            "sprout-0123456789ab",
            "/bin/sh",
            "-c",
            'printf "%s\\n" "$$" >&3; exec 3>&-; exec /bin/bash -c \'echo hi\'',
        ]
    ]


async def test_exec_timeout_kills_reported_process_group_with_sh_builtin(fake_podman, podman_store):
    fake_podman.exec_sleep(5.0, pgid=42)

    outcome = await exec_in_container(
        "podman",
        "sprout-0123456789ab",
        "sleep 5",
        timeout=0.2,
        cwd_host=podman_store,
    )

    assert outcome.timed_out is True
    assert fake_podman.calls()[-1] == [
        "exec",
        "-u",
        "root",
        "sprout-0123456789ab",
        "/bin/sh",
        "-c",
        "kill -KILL -42",
    ]


async def test_exec_timeout_never_signals_pgid_1(fake_podman, podman_store):
    fake_podman.exec_sleep(5.0, pgid=1)

    outcome = await exec_in_container(
        "podman",
        "sprout-0123456789ab",
        "sleep 5",
        timeout=0.2,
        cwd_host=podman_store,
    )

    assert outcome.timed_out is True
    assert len(fake_podman.calls()) == 1


@pytest.mark.parametrize("code", [125, 255])
async def test_exec_returns_125_and_255_when_container_is_running(fake_podman, podman_store, code):
    fake_podman.exec_result(stdout="", stderr="boom", exit_code=code)
    fake_podman.container_state("running 0")

    outcome = await exec_in_container("podman", "sprout-0123456789ab", f"exit {code}", cwd_host=podman_store)

    assert (outcome.exit_code, outcome.stderr) == (code, "boom")


@pytest.mark.parametrize("code", [125, 255])
async def test_exec_raises_podman_error_when_125_or_255_hits_a_dead_container(
    fake_podman, podman_store, code
):
    fake_podman.exec_result(stdout="", stderr="container not running", exit_code=code)
    fake_podman.container_state("exited 137")

    with pytest.raises(PodmanError, match=f"exit {code}.*exited \\(exit 137\\)"):
        await exec_in_container("podman", "sprout-0123456789ab", "true", cwd_host=podman_store)


async def test_remove_leftovers_only_removes_containers_owned_by_this_test(fake_podman, fake_btrfs_store):
    """Unrelated containers and another process's sprout containers are untouched on a shared host."""
    before = Leftovers.now(fake_btrfs_store)
    own = "sprout-000000000001"
    foreign_sprout = "sprout-000000000002"
    unrelated = "other-experiment-ctr"
    other_pid = os.getpid() + 99999
    fake_podman.containers_exist(
        ManagedContainer(name=own, store=fake_btrfs_store, created=1700000000, pid=os.getpid()),
        ManagedContainer(name=foreign_sprout, store=fake_btrfs_store, created=1700000000, pid=other_pid),
        ManagedContainer(name=unrelated, store=fake_btrfs_store, created=1700000000, labels={}),
    )
    (fake_btrfs_store / "sandboxes" / own).mkdir(parents=True)
    (fake_btrfs_store / "sandboxes" / foreign_sprout).mkdir(parents=True)

    await remove_leftovers(fake_btrfs_store, before)

    removed = [call[-1] for call in fake_podman.calls() if call[0] == "rm"]
    assert removed == [own]
    assert not (fake_btrfs_store / "sandboxes" / own).exists()
    assert (fake_btrfs_store / "sandboxes" / foreign_sprout).exists()
