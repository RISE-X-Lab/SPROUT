"""Local UC-1 / C1 submission and recovery tests."""

import json
import secrets
import shutil
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path

import httpx
import pytest

from sprout_ext.client import (
    Client,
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


def test_concurrent_retries_commit_one_task(accounts):
    service, tokens = accounts
    bundle = pack()
    with ThreadPoolExecutor(max_workers=4) as pool:
        tasks = list(pool.map(lambda _: submit(service, tokens[WRITER], "study", "k", bundle), range(8)))
    assert len(set(tasks)) == 1
    assert tasks[0].state == "queued"
    assert tasks[0].digest == bundle.digest
    with pytest.raises(SubmissionConflict):
        submit(service, tokens[WRITER], "study", "k", pack(message=b"changed"))
    assert reopen(service, tokens[READER], "study") == tasks[:1]


def test_key_scope_and_input_binding(accounts):
    service, tokens = accounts
    bundle = pack()
    first, other, second = [
        submit(service, tokens[p], p.experiment, "k", bundle) for p in (WRITER, OTHER, SECOND)
    ]
    assert len({first.task_id, other.task_id, second.task_id}) == 3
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
        db.execute("UPDATE input_bundles SET payload=? WHERE digest=?", (b"damaged", task.digest))
    with service.authorized(tokens[READER], role="reader", experiment="study") as (db, _):
        with pytest.raises(ValueError, match="stored bundle digest mismatch"):
            read_input(db, task.experiment, task.task_id)


def test_session_expires_during_verification(store):
    initialize_submissions(store)
    credential = secrets.token_urlsafe(32)
    times = iter([100, 101, 111])
    service = Service(store, {WRITER: credential}, ttl_seconds=10, clock=lambda: next(times))
    token = service.login(credential)[1]
    with pytest.raises(Unauthorized):
        submit(service, token, "study", "k", pack())
    with store.transaction() as db:
        assert db.execute("SELECT count(*) FROM submitted_tasks").fetchone() == (0,)
        assert db.execute("SELECT count(*) FROM input_bundles").fetchone() == (0,)


def test_failed_publication_rolls_back_bundle(accounts, store):
    service, tokens = accounts
    with store.transaction() as db:
        db.execute("""
            CREATE TEMP TRIGGER fail_task BEFORE INSERT ON submitted_tasks
            BEGIN SELECT RAISE(ABORT, 'injected failure'); END
        """)
    with pytest.raises(sqlite3.IntegrityError, match="injected failure"):
        submit(service, tokens[WRITER], "study", "k", pack())
    assert reopen(service, tokens[READER], "study") == []
    with store.transaction() as db:
        assert db.execute("SELECT count(*) FROM input_bundles").fetchone() == (0,)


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


def _process(root: Path, mode: str):
    """Each interpreter also starts a fresh local WSGI service against the same durable database."""
    principal = READER if mode == "read" else WRITER
    owner = Store(root / "store.sqlite")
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


def test_exit_retry_and_reopen_by_experiment(tmp_path):
    def run(mode, credential):
        process = subprocess.run(
            [sys.executable, __file__, str(tmp_path), mode],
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
    assert run("retry", writer) == submitted
    shutil.rmtree(source)
    assert run("read", secrets.token_urlsafe(32)) == submitted
    assert (tmp_path / "execution/instruction.md").read_bytes() == (SOURCE / "instruction.md").read_bytes()
    print("submit=0 retry=0 reopen=0", json.dumps(submitted, sort_keys=True))


if __name__ == "__main__":
    _process(Path(sys.argv[1]), sys.argv[2])
