"""Local UC-1 / C1 submission and recovery tests."""

import secrets
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from sprout_ext.client import SubmissionConflict, initialize_submissions, read_input, reopen, submit
from sprout_ext.inputs import Bundle, pack_task
from sprout_ext.service import Forbidden, Principal, Service, Unauthorized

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
