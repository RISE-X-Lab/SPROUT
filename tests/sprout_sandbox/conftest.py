"""Fixtures for the pool tests: a store on the fake tools, or the real tools of this host.

The fixtures of the large tests skip with a reason when the real store or podman cannot be used.
``live_pools`` closes each pool it made, and removes only what this test left behind.
"""

from __future__ import annotations

import shutil
import tempfile
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from sprout_sandbox import PodmanPool
from tests.sprout_sandbox.live import Leftovers, remove_leftovers
from tests.support.tools import FakeBtrfs, FakeFindmnt, FakePodman


@pytest.fixture
def podman_store(fake_btrfs: FakeBtrfs, fake_findmnt: FakeFindmnt) -> Iterator[Path]:
    """An empty store that ``BtrfsStore`` accepts with the fakes on PATH, removed after the test."""
    path = Path(tempfile.mkdtemp(prefix="store-")).resolve()
    yield path
    shutil.rmtree(path, ignore_errors=True)


@pytest.fixture
def pool(fake_podman: FakePodman, podman_store: Path) -> PodmanPool:
    """An online pool on ``podman_store`` backed by the fake podman."""
    return PodmanPool(podman_store)


@pytest.fixture
async def live_pools(live_podman_store: Path) -> AsyncIterator[Callable[..., PodmanPool]]:
    """A maker of pools on the real store. After the test, it closes them and removes what is left."""
    before = Leftovers.now(live_podman_store)
    made: list[PodmanPool] = []

    def make(**options: Any) -> PodmanPool:
        made.append(PodmanPool(live_podman_store, **options))
        return made[-1]

    yield make
    try:
        for pool in made:
            await pool.close()
    finally:
        await remove_leftovers(live_podman_store, before)
