"""Local PostgreSQL C1 and C11 submission and recovery tests."""

import hashlib
import json
import secrets
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from threading import Barrier

import httpx
import pytest

from sprout_ext.client import (
    Client,
    RootOptions,
    SubmissionApp,
    SubmissionConflict,
    initialize_submissions,
    read_input,
    reopen,
    submit,
)
from sprout_ext.inputs import Bundle, pack_task, stage_task
from sprout_ext.service import Forbidden, Principal, Service, Unauthorized
from sprout_ext.store import Store

SOURCE = Path(__file__).parents[1] / "fixtures/harbor/shell-task"
WRITER = Principal("author", "submitter", "study")
READER = Principal("observer", "reader", "study")
OTHER = Principal("other", "submitter", "study")
SECOND = Principal("author", "submitter", "another")


def pack(source=SOURCE, message=b"first"):
    return pack_task(
        source,
        model="openai/scripted",
        platform="linux/amd64",
        message=message,
        resolve=lambda *_: "docker.io/library/python@sha256:" + "a" * 64,
    )


@pytest.fixture
def accounts(store):
    initialize_submissions(store)
    credentials = {p: secrets.token_urlsafe(32) for p in (WRITER, READER, OTHER, SECOND)}
    service = Service(store, credentials)
    return service, {p: service.login(secret)[1] for p, secret in credentials.items()}


def test_concurrent_retries_commit_one_task(store, cluster):
    barrier = Barrier(4)
    connections = set()

    class RacingService(Service):
        @contextmanager
        def authorized(self, token, *, role, experiment):
            with super().authorized(token, role=role, experiment=experiment) as auth:
                if role == "submitter":
                    connections.add(auth[0].info.backend_pid)
                    barrier.wait(timeout=5)
                yield auth

    initialize_submissions(store)
    credentials = {p: secrets.token_urlsafe(32) for p in (WRITER, READER)}
    service = RacingService(store, credentials)
    writer = service.login(credentials[WRITER])[1]
    reader = service.login(credentials[READER])[1]
    bundle = pack()
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [pool.submit(submit, service, writer, "study", "k", bundle) for _ in range(4)]
        tasks = [job.result(timeout=15) for job in jobs]
    assert len(connections) == 4
    assert len(set(tasks)) == 1
    assert tasks[0].state == "queued"
    assert tasks[0].digest == bundle.digest
    assert reopen(service, reader, "study") == tasks[:1]
    second = submit(Service(store, credentials), writer, "study", "second", bundle)
    cluster.stop()
    store.close()
    cluster.start()
    restarted = Store(cluster.directory)
    try:
        recovered = Service(restarted, credentials)
        assert submit(recovered, writer, "study", "k", bundle) == tasks[0]
        assert reopen(recovered, reader, "study") == [tasks[0], second]
        print("connections=4 ids=", [t.task_id for t in tasks], tasks[0].request_digest)
        print("after_restart=", tasks[0].task_id, second.task_id)
    finally:
        restarted.close()


def test_complete_request_replay(accounts, store):
    service, tokens = accounts
    transport = httpx.WSGITransport(app=SubmissionApp(service))
    bundle = pack()
    options = RootOptions(search="s1", generated_logprobs=True)
    with httpx.Client(transport=transport, base_url="https://store.test") as http:
        client = Client(http, tokens[WRITER])
        task = client.submit("study", "k", bundle, options=options)
        assert client.submit("study", "k", bundle, options=options) == task
        for changed in (RootOptions("s2", True), RootOptions("s1"), RootOptions("s1", True, True)):
            with pytest.raises(SubmissionConflict):
                client.submit("study", "k", bundle, options=changed)
        with pytest.raises(SubmissionConflict):
            client.submit("study", "k", pack(message=b"changed"), options=options)
    with store.transaction() as db:
        assert db.execute("SELECT count(*) FROM input_bundles").fetchone() == (1,)
        [(body, digest, payload)] = db.execute(
            """SELECT request_body, request_digest, payload
               FROM submitted_tasks JOIN input_bundles USING(digest)"""
        ).fetchall()
    assert payload == bundle.payload
    assert json.loads(body) == {
        "experiment": "study",
        "subject": "author",
        "key": "k",
        "digest": bundle.digest,
        "parent": None,
        "search": "s1",
        "generated_logprobs": True,
        "prefill": False,
    }
    assert digest == task.request_digest == "sha256:" + hashlib.sha256(body).hexdigest()
    print("conflicts=4", task)


def test_key_scope_and_input_binding(accounts):
    service, tokens = accounts
    bundle = pack()
    first, other, second = [
        submit(service, tokens[p], p.experiment, "k", bundle) for p in (WRITER, OTHER, SECOND)
    ]
    assert len({first.task_id, other.task_id, second.task_id}) == 3
    assert len({first.request_digest, other.request_digest, second.request_digest}) == 3
    assert reopen(service, tokens[READER], "study") == [first, other]
    with service.authorized(tokens[READER], role="reader", experiment="study") as (db, _):
        assert db.execute("SELECT count(*) FROM input_bundles").fetchone() == (1,)
        assert read_input(db, "study", first.task_id) == bundle
        with pytest.raises(KeyError):
            read_input(db, "study", second.task_id)


def test_rejected_requests_publish_nothing(accounts):
    service, tokens = accounts
    bundle = pack()
    with pytest.raises(Unauthorized):
        submit(service, "unknown", "study", "k", bundle)
    with pytest.raises(Forbidden):
        submit(service, tokens[READER], "study", "k", bundle)
    with pytest.raises(Forbidden):
        submit(service, tokens[SECOND], "study", "k", bundle)
    with pytest.raises(Forbidden):
        reopen(service, tokens[WRITER], "study")
    with pytest.raises(Forbidden):
        reopen(service, tokens[READER], "another")
    with pytest.raises(ValueError):
        submit(service, tokens[WRITER], "study", "k", Bundle(bundle.payload + b" "))
    with pytest.raises(ValueError):
        submit(service, tokens[WRITER], "study", " ", bundle)
    assert reopen(service, tokens[READER], "study") == []
    with service.authorized(tokens[READER], role="reader", experiment="study") as (db, _):
        assert db.execute("SELECT count(*) FROM input_bundles").fetchone() == (0,)


def test_http_permissions_integrity_and_conflict(accounts):
    service, tokens = accounts
    bundle = pack()
    transport = httpx.WSGITransport(app=SubmissionApp(service))
    with httpx.Client(transport=transport, base_url="https://store.test") as http:
        writer = Client(http, tokens[WRITER])
        reader = Client(http, tokens[READER])
        with pytest.raises(httpx.HTTPStatusError) as error:
            reader.submit("study", "k", bundle)
        assert error.value.response.status_code == 403
        with pytest.raises(httpx.HTTPStatusError) as error:
            Client(http, "expired").reopen("study")
        assert error.value.response.status_code == 401
        headers = {"Authorization": f"Bearer {tokens[WRITER]}"}
        body = dict(
            experiment="study", key="k", digest=bundle.digest, payload=pack(message=b"new").payload.decode()
        )
        bad = http.post("/v1/submit", headers=headers, json=body)
        assert bad.status_code == 400
        assert bad.headers["Cache-Control"] == "no-store"
        body.update(payload=bundle.payload.decode())
        for invalid in ({"prefill": "false"}, {"unknown": True}, {"search": ""}):
            response = http.post("/v1/submit", headers=headers, json={**body, "options": invalid})
            assert response.status_code == 400
        assert reader.reopen("study") == []
        task = writer.submit("study", "k", bundle)
        with pytest.raises(SubmissionConflict):
            writer.submit("study", "k", pack(message=b"new"))
        assert reader.reopen("study") == [task]
        http.base_url = "http://store.test"
        with pytest.raises(ValueError, match="HTTPS"):
            writer.submit("study", "k", bundle)
        assert http.post("/v1/submit", headers=headers, json=body).status_code == 400


def test_size_limits_before_publication(accounts, monkeypatch):
    service, tokens = accounts
    bundle = pack()
    monkeypatch.setattr("sprout_ext.client._MAX_BODY", 128)
    with pytest.raises(ValueError, match="expanded input"):
        submit(service, tokens[WRITER], "study", "k", bundle)
    transport = httpx.WSGITransport(app=SubmissionApp(service))
    with httpx.Client(transport=transport, base_url="https://store.test") as http:
        with pytest.raises(httpx.HTTPStatusError) as error:
            Client(http, tokens[WRITER]).submit("study", "k", bundle)
        assert error.value.response.status_code == 413
    assert reopen(service, tokens[READER], "study") == []


def test_read_detects_storage_damage(accounts, store):
    service, tokens = accounts
    task = submit(service, tokens[WRITER], "study", "k", pack())
    with store.transaction() as db:
        db.execute("UPDATE input_bundles SET payload=%s WHERE digest=%s", (b"damaged", task.digest))
    with service.authorized(tokens[READER], role="reader", experiment="study") as (db, _):
        with pytest.raises(ValueError, match="stored bundle digest mismatch"):
            read_input(db, task.experiment, task.task_id)


def test_session_expires_before_commit(store):
    initialize_submissions(store)
    credential = secrets.token_urlsafe(32)
    now = 100

    class ExpiringService(Service):
        @contextmanager
        def authorized(self, token, *, role, experiment):
            nonlocal now
            with super().authorized(token, role=role, experiment=experiment) as auth:
                yield auth
                if auth[0].execute("SELECT 1 FROM submitted_tasks").fetchone():
                    now = 111

    service = ExpiringService(store, {WRITER: credential}, ttl_seconds=10, clock=lambda: now)
    token = service.login(credential)[1]
    with pytest.raises(Unauthorized):
        submit(service, token, "study", "k", pack())
    with store.transaction() as db:
        assert db.execute("SELECT count(*) FROM submitted_tasks").fetchone() == (0,)
        assert db.execute("SELECT count(*) FROM input_bundles").fetchone() == (0,)


def test_precommit_disconnect_rolls_back_bundle(accounts, store):
    service, tokens = accounts
    with store.transaction() as db:
        db.execute("""
            CREATE FUNCTION disconnect_writer() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                PERFORM pg_terminate_backend(pg_backend_pid());
                RETURN NEW;
            END $$
        """)
        db.execute("""
            CREATE TRIGGER interrupt AFTER INSERT ON submitted_tasks
            FOR EACH ROW EXECUTE FUNCTION disconnect_writer()
        """)
    transport = httpx.WSGITransport(app=SubmissionApp(service))
    with httpx.Client(transport=transport, base_url="https://store.test") as http:
        writer = Client(http, tokens[WRITER])
        bundle = pack()
        with pytest.raises(httpx.HTTPStatusError) as error:
            writer.submit("study", "k", bundle)
        assert error.value.response.status_code == 503
        assert reopen(service, tokens[READER], "study") == []
        with store.transaction() as db:
            assert db.execute("SELECT count(*) FROM input_bundles").fetchone() == (0,)
            db.execute("DROP TRIGGER interrupt ON submitted_tasks")
        task = writer.submit("study", "k", bundle)
        assert writer.submit("study", "k", bundle) == task
        assert reopen(service, tokens[READER], "study") == [task]
        print("before_commit=503 tasks=0 bundles=0 replay=", task)


def test_lost_response_and_changed_file(accounts, tmp_path):
    service, tokens = accounts
    source = shutil.copytree(SOURCE, tmp_path / "source")
    frozen = pack(source)

    def lose_response(response):
        raise httpx.ReadTimeout("reply lost", request=response.request)

    transport = httpx.WSGITransport(app=SubmissionApp(service))
    with httpx.Client(transport=transport, base_url="https://store.test") as http:
        client = Client(http, tokens[WRITER])
        http.event_hooks["response"].append(lose_response)
        with pytest.raises(httpx.ReadTimeout):
            client.submit("study", "k", frozen)
        http.event_hooks["response"].clear()
        (committed,) = Client(http, tokens[READER]).reopen("study")
        (source / "instruction.md").write_text("different")
        with pytest.raises(SubmissionConflict):
            client.submit("study", "k", pack(source))
        assert client.submit("study", "k", frozen) == committed
        assert reopen(service, tokens[READER], "study") == [committed]
        print("lost_reply recovered=", committed)


def _process(root: Path, mode: str, socket_dir: Path):
    """Each interpreter also starts a fresh local WSGI service against the same durable database."""
    principal = READER if mode == "read" else WRITER
    owner = Store(socket_dir)
    try:
        initialize_submissions(owner)
        credential = sys.stdin.read()
        service = Service(owner, {principal: credential})
        transport = httpx.WSGITransport(app=SubmissionApp(service))
        with httpx.Client(transport=transport, base_url="https://store.test") as http:
            auth = http.post("/v1/session", headers={"Authorization": f"Bearer {credential}"})
            client = Client(http, auth.raise_for_status().json()["token"])
            if mode == "read":
                assert not (root / "source").exists()
                (task,) = client.reopen("study")
                with service.authorized(auth.json()["token"], role="reader", experiment="study") as (db, _):
                    bundle = read_input(db, "study", task.task_id)
                manifest = stage_task(bundle.payload, task.digest, root / "execution")
            else:
                bundle = pack(root / "source")
                task = client.submit("study", "k", bundle)
                assert task.digest == bundle.digest
                manifest = bundle.manifest
            print(
                json.dumps(
                    {
                        **asdict(task),
                        "source": manifest["source"]["harbor_digest"],
                        "execution": manifest["execution"]["harbor_digest"],
                    }
                )
            )
    finally:
        owner.close()


def test_exit_retry_and_reopen_by_experiment(tmp_path, cluster):
    def run(mode, credential):
        process = subprocess.run(
            [sys.executable, __file__, str(tmp_path), mode, str(cluster.directory)],
            input=credential,
            text=True,
            capture_output=True,
            timeout=60,
            check=True,
        )
        return json.loads(process.stdout)

    source = shutil.copytree(SOURCE, tmp_path / "source")
    writer = secrets.token_urlsafe(32)
    submitted = run("submit", writer)
    assert submitted["experiment"] == "study"
    assert submitted["state"] == "queued"
    assert submitted["source"] != submitted["execution"]
    cluster.stop()
    cluster.start()
    assert run("retry", writer) == submitted
    shutil.rmtree(source)
    assert run("read", secrets.token_urlsafe(32)) == submitted
    assert (tmp_path / "execution/instruction.md").read_bytes() == (SOURCE / "instruction.md").read_bytes()
    print("submit=0 retry=0 reopen=0", json.dumps(submitted, sort_keys=True))


if __name__ == "__main__":
    _process(Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3]))


# M1g uses the same committed requests as M1c. Each case has a fresh private store.
def test_m1g_stage_and_recheck(tmp_path):
    from sprout_ext.worker import NotReady, stage

    bundle = pack()
    target = stage(tmp_path, bundle, bundle.digest)
    assert target.name == bundle.digest.removeprefix("sha256:")
    assert stage(tmp_path, bundle, bundle.digest) == target
    assert (target / "instruction.md").read_bytes() == (SOURCE / "instruction.md").read_bytes()
    with pytest.raises(NotReady, match="digest"):
        stage(tmp_path, Bundle(bundle.payload + b" "), bundle.digest)
    (target / "instruction.md").write_text("changed")
    with pytest.raises(NotReady, match="mismatch"):
        stage(tmp_path, bundle, bundle.digest)
    print("stable_path=yes transport_mismatch=denied changed_local_bytes=denied")


def test_m1g_harbor_hash_before_publish(tmp_path, monkeypatch):
    from sprout_ext import worker
    from sprout_ext.worker import NotReady, stage

    bundle = pack()
    monkeypatch.setattr(
        worker, "Packager", type("WrongHash", (), {"compute_content_hash": lambda _: ("0" * 64, [])})
    )
    with pytest.raises(NotReady, match="Harbor content hash mismatch"):
        stage(tmp_path, bundle, bundle.digest)
    assert not list(tmp_path.iterdir())
    print("transport=valid independent_harbor_hash=mismatch published=0")
