"""A fresh private PostgreSQL cluster for each Run Store test."""

import os
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from sprout_ext.coord.store import Store


class Cluster:
    def __init__(self, directory: Path):
        self.directory = directory
        self.data = directory / "data"
        self.running = False

    def control(self, *args: str) -> None:
        subprocess.run(["pg_ctl", "-D", self.data, "-w", *args], check=True, timeout=30, capture_output=True)

    def start(self) -> None:
        self.control("start", "-l", str(self.directory / "server.log"), "-o", f"-h '' -k {self.directory}")
        self.running = True

    def stop(self) -> None:
        self.control("stop", "-m", "immediate")
        self.running = False


@pytest.fixture
def cluster(monkeypatch) -> Iterator[Cluster]:
    if not shutil.which("initdb") or not shutil.which("pg_ctl"):
        pytest.skip("add PostgreSQL server binaries to PATH for Extension tests")
    for key in list(os.environ):
        if key.startswith("PG"):
            monkeypatch.delenv(key)
    with TemporaryDirectory(dir="/tmp") as root:
        pg = Cluster(Path(root))
        subprocess.run(
            [
                "initdb",
                "-D",
                pg.data,
                "-U",
                "admin",
                "--no-locale",
                "-E",
                "UTF8",
                "--auth-local=trust",
                "--auth-host=reject",
            ],
            check=True,
            timeout=30,
            capture_output=True,
        )
        pg.start()
        try:
            import psycopg

            with psycopg.connect(host=root, user="admin", dbname="postgres", autocommit=True) as db:
                assert db.execute("SHOW listen_addresses").fetchone() == ("",)
                db.execute("CREATE ROLE sprout LOGIN")
                db.execute("CREATE DATABASE sprout OWNER sprout")
            yield pg
        finally:
            if pg.running:
                pg.stop()


@pytest.fixture
def socket_dir(cluster: Cluster) -> Path:
    return cluster.directory


@pytest.fixture
def store(socket_dir: Path) -> Iterator[Store]:
    owner = Store(socket_dir)
    try:
        yield owner
    finally:
        owner.close()
