"""UC-1 / C1 session checks through the HTTPS WSGI boundary and server-only transactions."""

import secrets
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from psycopg.pq import TransactionStatus

from sprout_ext.coord.service import Forbidden, Principal, Service, Unauthorized
from sprout_ext.coord.store import Store

WORKER = Principal("worker-b", "worker", "study")
READER = Principal("researcher", "reader", "study")
SUBMITTER = Principal("researcher", "submitter", "study")
ENDPOINT = "/v1/session"


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def enrollments() -> dict[Principal, str]:
    return {identity: secrets.token_urlsafe(32) for identity in (WORKER, READER, SUBMITTER)}


def test_session_lifecycle(store, enrollments):
    now = 100
    service = Service(store, enrollments, ttl_seconds=10, clock=lambda: now)
    with httpx.Client(transport=httpx.WSGITransport(app=service), base_url="https://store.test") as client:
        credential = enrollments[WORKER]
        created = client.post(ENDPOINT, headers=bearer(credential), json={"role": "submitter"})
        assert created.status_code == 201
        assert created.headers["Cache-Control"] == "no-store"
        assert credential not in created.text
        info = created.json()
        token = info.pop("token")
        assert info == {
            "principal": {"subject": "worker-b", "role": "worker", "experiment": "study"},
            "epoch": 1,
            "expires_at": 110,
        }
        assert client.get(ENDPOINT, headers=bearer(token)).json() == info
        assert client.get(ENDPOINT, headers=bearer(credential)).status_code == 401
        assert client.post(ENDPOINT, headers=bearer(token)).status_code == 401
        with store.transaction() as db:
            persisted = db.execute("SELECT row_to_json(s)::text FROM sessions s").fetchone()[0]
            assert token not in persisted and credential not in persisted
        second = client.post(ENDPOINT, headers=bearer(credential)).json()
        assert second["epoch"] == 2
        assert client.delete(ENDPOINT, headers=bearer(token)).status_code == 401
        current = bearer(second["token"])
        assert client.get(ENDPOINT, headers=current).status_code == 200
        assert client.delete(ENDPOINT, headers=current).status_code == 200
        assert client.get(ENDPOINT, headers=current).status_code == 401
        third = client.post(ENDPOINT, headers=bearer(credential)).json()
        assert third["epoch"] == 3
        now = 110
        assert client.get(ENDPOINT, headers=bearer(third["token"])).status_code == 401


def test_reject_bad_transport_and_bad_credentials(store, enrollments):
    service = Service(store, enrollments)
    with httpx.Client(transport=httpx.WSGITransport(app=service), base_url="https://store.test") as client:
        headers = {**bearer(enrollments[WORKER]), "X-Forwarded-Proto": "https"}
        assert client.post("http://store.test/v1/session", headers=headers).status_code == 400
        assert client.post(ENDPOINT + "?identity=worker", headers=headers).status_code == 400
        assert client.get("/v1/store").status_code == 404
        assert client.put(ENDPOINT).status_code == 405
        for bad in ("", "Basic invalid", "Bearer invalid", "Bearer multiple tokens"):
            denied = client.post(ENDPOINT, headers={"Authorization": bad})
            assert denied.status_code == 401
            assert denied.json() == {"error": "Unauthorized"}
    with store.transaction() as db:
        assert db.execute("SELECT COUNT(*) FROM sessions").fetchone() == (0,)


def test_permissions_and_mutation_share_transaction(store, enrollments):
    service = Service(store, enrollments)
    tokens = {p: service.login(key)[1] for p, key in enrollments.items()}
    for identity, token in tokens.items():
        with service.authorized(token, role=identity.role, experiment="study") as (db, session):
            assert session.principal == identity and db.info.transaction_status == TransactionStatus.INTRANS
        with pytest.raises(Forbidden), service.authorized(token, role=identity.role, experiment="other"):
            pytest.fail("cross-experiment access")
        for other in tokens:
            if other.role != identity.role:
                with pytest.raises(Forbidden), service.authorized(token, role=other.role, experiment="study"):
                    pytest.fail("cross-role access")
    with (
        pytest.raises(ValueError, match="abort"),
        service.authorized(tokens[WORKER], role="worker", experiment="study") as (db, _),
    ):
        db.execute("CREATE TABLE protected_change (n INTEGER)")
        raise ValueError("abort")
    with store.transaction() as db:
        assert db.execute("SELECT to_regclass('protected_change')").fetchone() == (None,)


def test_restart_and_enrollment_rotation(store, enrollments, socket_dir):
    original = Service(store, enrollments)
    session, token = original.login(enrollments[WORKER])
    store.close()
    owner = Store(socket_dir)
    try:
        restarted = Service(owner, enrollments)
        with restarted.authorized(token, role="worker", experiment="study") as (_, current):
            assert current == session
        for mapping in ({}, {WORKER: secrets.token_urlsafe(32)}):
            changed = Service(owner, mapping)
            with pytest.raises(Unauthorized), changed.authorized(token, role="worker", experiment="study"):
                pytest.fail("removed or rotated credential still accepted")
            with pytest.raises(Unauthorized):
                changed.login(enrollments[WORKER])
    finally:
        owner.close()


def test_simultaneous_rotation_leaves_one_current_session(store, enrollments):
    service = Service(store, enrollments)
    with ThreadPoolExecutor(max_workers=2) as pool:
        logins = list(pool.map(service.login, [enrollments[WORKER]] * 2))
    (old, stale), (new, current) = sorted(logins, key=lambda item: item[0].epoch)
    assert (old.epoch, new.epoch) == (1, 2)
    with pytest.raises(Unauthorized), service.authorized(stale, role="worker", experiment="study"):
        pytest.fail("superseded session admitted")
    with service.authorized(current, role="worker", experiment="study") as (_, session):
        assert session == new


def test_conflicting_enrollment_rejected(store, enrollments):
    with pytest.raises(ValueError, match="distinct"):
        Service(store, {**enrollments, READER: enrollments[WORKER]})
    with pytest.raises(ValueError, match="token"):
        Service(store, {WORKER: ""})


def test_expiry_before_commit_rolls_back(store, enrollments):
    now = 100
    service = Service(store, enrollments, ttl_seconds=10, clock=lambda: now)
    _, token = service.login(enrollments[WORKER])
    with store.transaction() as db:
        db.execute("CREATE TABLE effects (id INTEGER)")
    with pytest.raises(Unauthorized), service.authorized(token, role="worker", experiment="study") as (db, _):
        db.execute("INSERT INTO effects VALUES (1)")
        now = 110
    with store.transaction() as db:
        assert db.execute("SELECT * FROM effects").fetchall() == []


def test_unavailable_store_blocks_admission(cluster, enrollments):
    import psycopg

    owner = Store(cluster.directory, max_size=1, timeout=1)
    service = Service(owner, enrollments)
    session, token = service.login(enrollments[WORKER])
    try:
        cluster.stop()
        with httpx.Client(
            transport=httpx.WSGITransport(app=service), base_url="https://store.test"
        ) as client:
            denied = client.post(ENDPOINT, headers=bearer(enrollments[WORKER]))
            assert denied.status_code == 503
            assert denied.json() == {"error": "Service Unavailable"}
        with (
            pytest.raises(psycopg.OperationalError),
            service.authorized(token, role="worker", experiment="study"),
        ):
            pytest.fail("offline admission")
        print(f"UC-1 worker-b epoch={session.epoch} offline POST={denied.status_code} authorized=denied")
    finally:
        owner.close()
    cluster.start()
    recovered = Store(cluster.directory)
    try:
        with Service(recovered, enrollments).authorized(token, role="worker", experiment="study") as (
            _,
            current,
        ):
            assert current == session
    finally:
        recovered.close()


def test_pool_limit_rejects_extra_login(socket_dir, enrollments):
    from psycopg_pool import PoolTimeout

    owner = Store(socket_dir, max_size=1, timeout=1)
    try:
        service = Service(owner, enrollments)
        with ThreadPoolExecutor(max_workers=1) as pool, owner.transaction():
            blocked = pool.submit(service.login, enrollments[WORKER])
            with pytest.raises(PoolTimeout):
                blocked.result(timeout=5)
        assert service.login(enrollments[WORKER])[0].epoch == 1
    finally:
        owner.close()


def test_rotation_waits_for_authorized_work(store, enrollments):
    from psycopg.errors import LockNotAvailable

    service = Service(store, enrollments)
    _, token = service.login(enrollments[WORKER])

    def rotate():
        with store.transaction() as db:
            db.execute("SET LOCAL lock_timeout = '100ms'")
            db.execute("UPDATE sessions SET token_hash=NULL WHERE subject='worker-b'")

    with ThreadPoolExecutor(max_workers=1) as pool:
        with service.authorized(token, role="worker", experiment="study"):
            with pytest.raises(LockNotAvailable):
                pool.submit(rotate).result(timeout=5)
    rotate()
    with pytest.raises(Unauthorized), service.authorized(token, role="worker", experiment="study"):
        pytest.fail("revoked session admitted")
