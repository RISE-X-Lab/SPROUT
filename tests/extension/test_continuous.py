"""UC-8 C11 storage prototype. Only Store and Service are production interfaces."""

import secrets
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import psycopg
import pytest

from sprout_ext.coord.service import Principal, Service
from sprout_ext.coord.store import Store

EXPERIMENT = "pg1"
SUBMITTER = Principal("sampler", "submitter", EXPERIMENT)
WORKERS = [Principal(name, "worker", EXPERIMENT) for name in ("a", "b")]


def install(store):
    with store.transaction() as db:
        db.execute("""
            CREATE TABLE requests (
                task bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                experiment text NOT NULL, subject text NOT NULL, request_key text NOT NULL,
                digest text NOT NULL, holder text, epoch bigint, generation bigint NOT NULL DEFAULT 0,
                expires timestamptz,
                UNIQUE (experiment, subject, request_key)
            )
        """)


def submit(service, token, key, digest, *, barrier=None, disconnect=False):
    with service.authorized(token, role="submitter", experiment=EXPERIMENT) as (db, session):
        if barrier:
            barrier.wait(timeout=5)
        identity = (EXPERIMENT, session.principal.subject, key)
        db.execute(
            """
            INSERT INTO requests (experiment, subject, request_key, digest)
            VALUES (%s, %s, %s, %s) ON CONFLICT (experiment, subject, request_key) DO NOTHING
        """,
            (*identity, digest),
        )
        task, stored = db.execute(
            """
            SELECT task, digest FROM requests
            WHERE experiment=%s AND subject=%s AND request_key=%s FOR SHARE
        """,
            identity,
        ).fetchone()
        if stored != digest:
            raise ValueError("conflicting request")
        if disconnect:
            db.execute("SELECT pg_terminate_backend(pg_backend_pid())")
        return task


def test_concurrent_replay_after_database_crash(store, cluster):
    install(store)
    enrollments = {SUBMITTER: secrets.token_urlsafe(32)}
    service = Service(store, enrollments)
    _, token = service.login(enrollments[SUBMITTER])
    with pytest.raises(psycopg.OperationalError):
        submit(service, token, "interrupted", "d1", disconnect=True)
    with store.transaction() as db:
        assert db.execute("SELECT count(*) FROM requests").fetchone() == (0,)
    first = submit(service, token, "interrupted", "d1")
    barrier = Barrier(4)
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [pool.submit(submit, service, token, "race", "d2", barrier=barrier) for _ in range(4)]
        handles = [job.result(timeout=10) for job in jobs]
    assert len(set(handles)) == 1
    with pytest.raises(ValueError, match="conflicting"):
        submit(service, token, "race", "changed")
    with pytest.raises(ConnectionError):
        submit(service, token, "lost-reply", "d3")
        raise ConnectionError("drop response before the caller sees it")
    with store.transaction() as db:
        before = db.execute("SELECT request_key, task, digest FROM requests ORDER BY task").fetchall()
    assert [(key, digest) for key, _, digest in before] == [
        ("interrupted", "d1"),
        ("race", "d2"),
        ("lost-reply", "d3"),
    ]
    assert [first, handles[0]] == [row[1] for row in before[:2]]
    cluster.stop()
    store.close()
    cluster.start()
    reopened = Store(cluster.directory)
    try:
        restarted = Service(reopened, enrollments)
        for key, task, digest in before:
            assert submit(restarted, token, key, digest) == task
        with reopened.transaction() as db:
            after = db.execute("SELECT request_key, task, digest FROM requests ORDER BY task").fetchall()
        assert after == before
        print(f"UC-8 pg1/sampler precommit=0 race={handles} conflicts=1 before={before} after={after}")
    finally:
        reopened.close()


def test_claim_and_renewal_race(store):
    install(store)
    enrollments = {p: secrets.token_urlsafe(32) for p in [SUBMITTER, *WORKERS]}
    service = Service(store, enrollments)
    tokens = {p: service.login(secret)[1] for p, secret in enrollments.items()}
    task = submit(service, tokens[SUBMITTER], "lease", "d4")
    barrier = Barrier(2)

    def compete(worker, generation=None):
        with service.authorized(tokens[worker], role="worker", experiment=EXPERIMENT) as (db, session):
            barrier.wait(timeout=5)
            db.execute(
                "SELECT task FROM requests WHERE experiment=%s AND task=%s FOR UPDATE", (EXPERIMENT, task)
            )
            owner = (session.principal.subject, session.epoch)
            if generation is None:
                return db.execute(
                    """
                    UPDATE requests SET holder=%s, epoch=%s, generation=generation+1,
                        expires=clock_timestamp()+interval '60 seconds'
                    WHERE experiment=%s AND task=%s AND (expires IS NULL OR expires <= clock_timestamp())
                    RETURNING holder, generation, expires
                """,
                    (*owner, EXPERIMENT, task),
                ).fetchone()
            return db.execute(
                """
                UPDATE requests SET expires=clock_timestamp()+interval '60 seconds'
                WHERE experiment=%s AND task=%s AND holder=%s AND epoch=%s
                    AND generation=%s AND expires > clock_timestamp()
                RETURNING holder, generation, expires
            """,
                (EXPERIMENT, task, *owner, generation),
            ).fetchone()

    def race(generations):
        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(compete, WORKERS, generations))

    claims = race([None, None])
    assert claims.count(None) == 1
    index = claims.index(None)
    winner = 1 - index
    renewed = race([1, 1])
    assert renewed[index] is None
    assert renewed[winner][:2] == claims[winner][:2] == (WORKERS[winner].subject, 1)
    assert renewed[winner][2] > claims[winner][2]
    with store.transaction() as db:
        db.execute("UPDATE requests SET expires=clock_timestamp() WHERE task=%s", (task,))
    grants = [1, 1]
    grants[index] = None
    replaced = race(grants)
    assert replaced[winner] is None
    assert replaced[index][:2] == (WORKERS[index].subject, 2)
    assert race([1, 1]) == [None, None]
    with store.transaction() as db:
        active = db.execute(
            """
            SELECT holder, generation FROM requests WHERE task=%s AND expires > clock_timestamp()
        """,
            (task,),
        ).fetchall()
    assert active == [(WORKERS[index].subject, 2)]
    print(f"UC-5/8 pg1 task={task} renewed={renewed[winner][:2]} active={active} stale_renewals=0")
