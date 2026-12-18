"""Disposable, isolated Extension store per test."""

from collections.abc import Iterator
from pathlib import Path

import pytest

from sprout_ext.store import Store


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "run-store.sqlite3"


@pytest.fixture
def store(db_path: Path) -> Iterator[Store]:
    owner = Store(db_path)
    try:
        yield owner
    finally:
        owner.close()
