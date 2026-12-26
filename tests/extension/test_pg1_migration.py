"""D3 offline rehearsal with a synthetic, frozen M1a session file."""

import hashlib
import hmac
import secrets
import sqlite3
from contextlib import closing

import pytest

from sprout_ext.coord.service import Principal, Service, Unauthorized


def test_frozen_session_copy_and_prewrite_rollback(store, tmp_path):
    source = tmp_path / "frozen.sqlite3"
    principal = Principal("worker-b", "worker", "study")
    old_key, old_token = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    fingerprint = hashlib.sha256(old_token.encode()).digest()
    verifier = hmac.digest(hashlib.sha256(old_key.encode()).digest(), fingerprint, "sha256")
    with closing(sqlite3.connect(source)) as legacy, legacy:
        legacy.execute("""
            CREATE TABLE sessions (
                subject TEXT NOT NULL, role TEXT NOT NULL, experiment TEXT NOT NULL,
                epoch INTEGER NOT NULL, expires_at INTEGER NOT NULL,
                token_hash BLOB UNIQUE, verifier BLOB,
                PRIMARY KEY (subject, role, experiment)
            )
        """)
        legacy.execute(
            "INSERT INTO sessions VALUES ('worker-b','worker','study',7,4102444800,?,?)",
            (fingerprint, verifier),
        )
        legacy.execute("INSERT INTO sessions VALUES ('reader','reader','study',2,100,NULL,NULL)")
    frozen = hashlib.sha256(source.read_bytes()).digest()

    def snapshot():
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as db:
            assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            return db.execute("SELECT * FROM sessions ORDER BY subject").fetchall()

    rows = snapshot()

    def transfer(db):
        with db.cursor() as cursor:
            cursor.executemany("INSERT INTO sessions VALUES (%s,%s,%s,%s,%s,%s,%s)", rows)
        assert db.execute("SELECT * FROM sessions ORDER BY subject").fetchall() == rows
        db.execute("UPDATE sessions SET token_hash=NULL, verifier=NULL")

    with pytest.raises(RuntimeError, match="pause"), store.transaction() as db:
        transfer(db)
        raise RuntimeError("pause before cutover")
    with store.transaction() as db:
        assert db.execute("SELECT count(*) FROM sessions").fetchone() == (0,)
    assert snapshot() == rows
    assert hashlib.sha256(source.read_bytes()).digest() == frozen

    with store.transaction() as db:
        transfer(db)
    previous = Service(store, {principal: old_key})
    with pytest.raises(Unauthorized), previous.authorized(old_token, role="worker", experiment="study"):
        pytest.fail("source authority survived transfer")
    new_key = secrets.token_urlsafe(32)
    target = Service(store, {principal: new_key})
    with pytest.raises(Unauthorized):
        target.login(old_key)
    assert target.login(new_key)[0].epoch == 8
    print("D3 study rows=2 rollback=empty source=unchanged worker-b epoch=7->8 stale=denied")
