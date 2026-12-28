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

from sprout_ext.coord.client import (
    Client,
    RootOptions,
    SubmissionApp,
    SubmissionConflict,
    initialize_submissions,
    read_input,
    reopen,
    submit,
)
from sprout_ext.coord.service import Forbidden, Principal, Service, Unauthorized
from sprout_ext.coord.store import Store
from sprout_ext.host.inputs import Bundle, pack_task, stage_task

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
    monkeypatch.setattr("sprout_ext.coord.client._MAX_BODY", 128)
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
    from sprout_ext.host.worker import NotReady, stage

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
    from sprout_ext.core import contracts
    from sprout_ext.host.worker import NotReady, stage

    bundle = pack()
    monkeypatch.setattr(
        contracts, "Packager", type("WrongHash", (), {"compute_content_hash": lambda _: ("0" * 64, [])})
    )
    with pytest.raises(NotReady, match="Harbor content hash mismatch"):
        stage(tmp_path, bundle, bundle.digest)
    assert not list(tmp_path.iterdir())
    print("transport=valid independent_harbor_hash=mismatch published=0")


@pytest.fixture
def worker_host(tmp_path, fake_podman, fake_btrfs_store, monkeypatch):
    """Supply the account, pinned inspect record and read-only flag absent from the core fakes."""
    import os

    from sprout_ext.host.cache import Cache
    from sprout_sandbox.podman_pool import PodmanPool
    from tests.extension.test_cache import ID, PIN

    tools = tmp_path / "tools"
    tools.mkdir()
    record = {"Id": ID, "Os": "linux", "Architecture": "amd64", "RepoDigests": [PIN], "Config": {}}
    (tmp_path / "registry").write_text(json.dumps([record]))
    wrapper = tools / "mirror"
    wrapper.write_text("""#!/bin/sh
set -eu
root="$FAKE_TOOLS_DIR"
case "$1" in
    info) echo "true $root" ;;
    image)
        if ! test -e "$root/local"; then echo 'image not known' >&2; exit 125; fi
        cat "$root/local" ;;
    pull)
        if test -e "$root/deny"; then echo 'denied: private-value' >&2; exit 125; fi
        cp "$root/registry" "$root/local" ;;
    *) exec podman "$@" ;;
esac
""")
    btrfs = tools / "btrfs"
    btrfs.write_text(f"""#!/bin/sh
if test "$1 $2" = "property get"; then echo ro=true; exit 0; fi
exec "{shutil.which("btrfs")}" "$@"
""")
    for path in (wrapper, btrfs):
        path.chmod(0o700)
    monkeypatch.setenv("PATH", f"{tools}:{os.environ['PATH']}")
    return Cache(
        PodmanPool(fake_btrfs_store, podman_bin=str(wrapper)), os.geteuid(), tmp_path, tmp_path / "locks"
    )


class WorkerStudy:
    def __init__(self, store, host, root, keys=None):
        from sprout_ext.host.worker import initialize_worker

        initialize_worker(store)
        self.keys = keys or {
            p: secrets.token_urlsafe(32)
            for p in (WRITER, READER, Principal("B", "worker", "study"), Principal("C", "worker", "study"))
        }
        self.service = Service(store, self.keys)
        self.host = host
        self.root = root
        self.events = []
        self.reader = self.service.login(self.keys[READER])[1] if READER in self.keys else None

    def submit(self, key="root", bundle=None):
        token = self.service.login(self.keys[WRITER])[1]
        return submit(self.service, token, "study", key, bundle or pack(message=None))

    def connect(self, name="B", *, barrier=None, **kwargs):
        import asyncio
        from contextlib import asynccontextmanager

        from sprout_ext.host.worker import Worker
        from tests.extension.test_capacity import PLAN, Meter, Volume, capacity

        identity = Principal(name, "worker", "study")

        @asynccontextmanager
        async def reserve(task):
            async with manager.reserve(PLAN) as holds:
                self.events.append("reserve")
                try:
                    if barrier is not None:
                        await asyncio.wait_for(barrier.wait(), timeout=10)
                    yield holds
                finally:
                    self.events.append(f"release:{len(holds.pins)}")

        meter = Meter(self.host.graph_root)
        # Two simultaneous reservations need 100 data bytes plus the 10-byte floor.
        meter.store = Volume("store", 110, 20)
        manager = capacity(self.host, kwargs.pop("meter", meter))
        return Worker(
            self.service,
            identity,
            self.keys[identity],
            root=self.root / name,
            cache=self.host,
            platform="linux/amd64",
            reserve=reserve,
            guard=kwargs.pop("guard", lambda *_: True),
            can_stage=kwargs.pop("can_stage", lambda *_: True),
            scripted_url=kwargs.pop("scripted_url", "http://127.0.0.1:1/v1"),
            **kwargs,
        )

    def states(self):
        return [t.state for t in reopen(self.service, self.reader, "study")]

    def results(self):
        from sprout_ext.host.worker import read_results

        return read_results(self.service, self.reader, "study")


@pytest.fixture
def worker_study(store, worker_host, tmp_path):
    return WorkerStudy(store, worker_host, tmp_path)


def test_m1g_preparation_denied(worker_study):
    import asyncio

    from sprout_ext.host.cache import CacheError

    s = worker_study
    s.submit()
    (s.root / "deny").touch()
    with pytest.raises(CacheError, match="registry access denied") as error:
        asyncio.run(s.connect().run_once())
    assert "private-value" not in str(error.value)
    assert "Restore pull access" in str(error.value)
    assert s.states() == ["queued"] and s.events == ["reserve", "release:0"] and not s.results()
    print("registry=denied remedy=restore_access queued=1 slots_released=1 results=0")


def _scripted_trial(monkeypatch):
    from harbor.agents.installed.openhands_sdk import OpenHandsSDK

    from sprout.harbor import PodmanEnvironment

    real_exec = PodmanEnvironment.exec

    async def skip_install(self, environment):
        pass

    async def ask_script(self, instruction, environment, context):
        env = environment._merge_env(None)
        url = env["LLM_BASE_URL"].replace("host.containers.internal", "127.0.0.1")
        async with httpx.AsyncClient(trust_env=False) as http:
            response = await http.post(
                url + "/chat/completions",
                headers={"Authorization": "Bearer " + env["LLM_API_KEY"]},
                json={"model": "openai/scripted", "messages": [{"role": "user", "content": instruction}]},
            )
            assert response.json()["choices"][0]["message"]["content"] == "Done."

    async def verifier(self, command, *args, **kwargs):
        if "/tests/test.sh" in command:
            self.trial_paths.reward_text_path.write_text("1\n")
        return await real_exec(self, command, *args, **kwargs)

    async def no_download(self, source_dir, target_dir):
        pass

    monkeypatch.setattr("sprout.harbor.environment._host_address", lambda: "127.0.0.1")
    monkeypatch.setattr(OpenHandsSDK, "install", skip_install)
    monkeypatch.setattr(OpenHandsSDK, "run", ask_script)
    monkeypatch.setattr(PodmanEnvironment, "exec", verifier)
    monkeypatch.setattr(PodmanEnvironment, "download_dir", no_download)


def _submit_child(socket_dir, source, credential):
    store = Store(socket_dir)
    try:
        service = Service(store, {WRITER: credential})
        task = submit(service, service.login(credential)[1], "study", "root", pack(source, message=None))
        assert task.state == "queued"
    finally:
        store.close()


def _run_child(socket_dir, root, keys):
    import asyncio
    import os

    from sprout_ext.host.cache import Cache
    from sprout_sandbox.podman_pool import PodmanPool
    from tests.harbor.model import last_reply
    from tests.support.http import chat_server

    store = Store(socket_dir)
    try:
        pool = PodmanPool(root / "store", podman_bin=str(root / "tools/mirror"))
        host = Cache(pool, os.geteuid(), root, root / "locks")
        study = WorkerStudy(store, host, root, keys)
        with pytest.MonkeyPatch.context() as patch, chat_server([last_reply()]) as script:
            _scripted_trial(patch)
            worker = study.connect(scripted_url=script.url + "/v1")
            result = asyncio.run(worker.run_once())
            assert result and result.error is None, result
            assert result.rewards == {"reward": 1}
            assert len(script.requests) == 1
            assert "answer.txt" in script.requests[0]["messages"][0]["content"]
        assert study.events == ["reserve", "release:1"]
        assert (root / "B/trials" / result.trial_name / "result.json").is_file()
    finally:
        store.close()


def test_m1g_scripted_root(worker_study, store, cluster):
    import multiprocessing

    s = worker_study
    source = shutil.copytree(SOURCE, s.root / "published")
    spawn = multiprocessing.get_context("spawn")
    publisher = spawn.Process(target=_submit_child, args=(cluster.directory, source, s.keys[WRITER]))
    publisher.start()
    publisher.join(timeout=30)
    assert publisher.exitcode == 0
    [task] = reopen(s.service, s.reader, "study")
    assert task.state == "queued"
    shutil.rmtree(source)
    store.close()
    worker = Principal("B", "worker", "study")
    child = spawn.Process(target=_run_child, args=(cluster.directory, s.root, {worker: s.keys[worker]}))
    child.start()
    child.join(timeout=90)
    assert child.exitcode == 0
    cluster.stop()
    cluster.start()
    fresh = Store(cluster.directory)
    try:
        service = Service(fresh, {READER: s.keys[READER]})
        reader = service.login(s.keys[READER])[1]
        from sprout_ext.host.worker import read_results

        [state] = reopen(service, reader, "study")
        [result] = read_results(service, reader, "study")
        assert state.task_id == result.task_id == task.task_id
        assert state.state == "finished" and result.rewards == {"reward": 1} and result.error is None
        assert result.trial_name == "root-" + result.attempt
        print(f"study/root task={task.task_id[:8]} bundle={task.digest[:15]} submit_exit=0 source=removed")
        print("worker=B pins=1 sprout.run=1 scripted_requests=1 worker_exit=0")
        print(f"postgres=restarted reopen={state.state} attempt={result.attempt[:8]} reward=1 receipts=1")
    finally:
        fresh.close()


def test_m1g_corrupt_transport(worker_study, store):
    import asyncio

    from sprout_ext.host.worker import NotReady

    s = worker_study
    task = s.submit()
    with store.transaction() as db:
        db.execute("UPDATE input_bundles SET payload=%s WHERE digest=%s", (b"changed", task.digest))
    with pytest.raises(NotReady, match="stored bundle digest mismatch"):
        asyncio.run(s.connect().run_once())
    assert s.events == [] and s.states() == ["queued"] and not (s.root / "B").exists()
    print("stored_digest=mismatch queued=1 reservations=0 trials=0")


def test_m1g_no_grant(worker_study):
    import asyncio

    s = worker_study
    s.submit()
    assert asyncio.run(s.connect(can_stage=lambda *_: False).run_once()) is None
    assert s.events == [] and not (s.root / "B").exists()
    assert asyncio.run(s.connect(guard=lambda *_: False).run_once()) is None
    assert s.events == ["reserve", "release:1"] and s.states() == ["queued"]
    assert not (s.root / "B/trials").exists()
    print("read_denied=unstaged admission_denied=queued released_pins=1 trials=0")


def test_m1g_revoked_before_start(worker_study, monkeypatch):
    import asyncio

    from sprout_ext.coord.leases import Leases

    s = worker_study
    s.submit()
    claim = Leases.claim

    def revoke(self, bearer, *args):
        grant = claim(self, bearer, *args)
        assert grant is not None
        with httpx.Client(
            transport=httpx.WSGITransport(app=s.service), base_url="https://store.test"
        ) as http:
            assert (
                http.delete("/v1/session", headers={"Authorization": "Bearer " + bearer}).status_code == 200
            )
        return grant

    monkeypatch.setattr(Leases, "claim", revoke)
    monkeypatch.setattr("sprout.run", lambda *a, **kw: pytest.fail("unauthorized start"))
    with pytest.raises(Unauthorized):
        asyncio.run(s.connect().run_once())
    assert s.events == ["reserve", "release:1"] and s.states() == ["leased"] and s.results() == []
    print("revoked=after_claim start=denied trials=0 released_pins=1 results=0")


def test_m1g_disabled_dispatch(worker_study):
    import asyncio

    from sprout_ext.host.worker import NotReady

    s = worker_study
    for key, fields in (
        ("provider", {"model": "unavailable"}),
        ("platform", {"platform": "linux/arm64"}),
        ("agent", {"agent": "foreign:Agent"}),
        ("kwargs", {"options": {"agent_kwargs": {}}}),
    ):
        bundle = pack_task(
            SOURCE,
            resolve=lambda *_: "docker.io/library/python@sha256:" + "a" * 64,
            **{"model": "openai/scripted", "platform": "linux/amd64", **fields},
        )
        task = s.submit(key, bundle)
        with pytest.raises(NotReady):
            asyncio.run(s.connect().run_once(task.task_id))
    with pytest.raises(ValueError, match="local scripted"):
        s.connect(scripted_url="https://provider.invalid/v1")
    assert s.events == [] and s.states() == ["queued"] * 4
    print("provider=denied platform=denied agent_import=denied options=denied url=denied holds=0")


def test_m1g_competition(worker_study, monkeypatch):
    import asyncio

    import sprout

    s = worker_study
    task = s.submit()
    started = []

    async def simulate():
        both = asyncio.Barrier(2)

        async def run(path, **kwargs):
            started.append(kwargs["trial_name"])
            return sprout.TrialRun(started[0], path, "root", {"reward": 0})

        monkeypatch.setattr(sprout, "run", run)
        workers = [s.connect(name, barrier=both) for name in ("B", "C")]
        outcomes = await asyncio.gather(*(w.run_once(task.task_id) for w in workers))
        assert outcomes.count(None) == 1
        assert all(not w._slot.locked() for w in workers)

    asyncio.run(simulate())
    assert s.events.count("release:1") == 2
    [result] = s.results()
    assert started == [result.trial_name] and result.rewards == {"reward": 0}
    print("polls=2 reservations=2 released=2 starts=1 receipts=1 reward=0")


def test_m1g_execution_failure(worker_study, monkeypatch):
    import asyncio

    s = worker_study
    s.submit()

    async def fail(*args, **kwargs):
        raise RuntimeError("private diagnostic")

    monkeypatch.setattr("sprout.run", fail)
    worker = s.connect()
    failed = asyncio.run(worker.run_once())
    assert failed.error == "RuntimeError" and failed.rewards is None
    assert "private diagnostic" not in repr(failed)
    assert s.results() == [failed] and s.states() == ["finished"]
    assert asyncio.run(worker.run_once()) is None
    with pytest.raises(Forbidden):
        from sprout_ext.host.worker import read_results

        read_results(s.service, worker._token, "study")
    print("sealed=finished outcome=RuntimeError rewards=absent retries=0 worker_read=denied")


def test_m1g_unsealed_result(worker_study, monkeypatch):
    import asyncio

    import sprout
    from sprout_ext.coord.leases import LeaseLost, Leases

    s = worker_study
    s.submit()

    async def run(path, **kwargs):
        return sprout.TrialRun(kwargs["trial_name"], path, "root", {"reward": 1})

    def reject(*args):
        raise LeaseLost

    monkeypatch.setattr(sprout, "run", run)
    monkeypatch.setattr(Leases, "finish", reject)
    with pytest.raises(LeaseLost):
        asyncio.run(s.connect().run_once())
    assert s.results() == [] and s.states() == ["leased"] and s.events[-1] == "release:1"
    print("finish=denied state=leased visible_results=0 released_pins=1")


def test_m1g_lost_heartbeat(worker_study, store, monkeypatch):
    import asyncio

    s = worker_study
    s.submit()

    async def run(*args, **kwargs):
        try:
            with store.transaction() as db:
                db.execute("UPDATE sessions SET expires_at=0 WHERE subject='B'")
            await asyncio.Event().wait()
        finally:
            s.events.append("stopped")

    monkeypatch.setattr("sprout.run", run)
    monkeypatch.setattr("sprout_ext.host.worker.HEARTBEAT_SECONDS", 0.5)

    async def drive():
        with pytest.raises(Unauthorized):
            await asyncio.wait_for(s.connect().run_once(), timeout=10)

    asyncio.run(drive())
    assert s.events == ["reserve", "stopped", "release:1"]
    assert s.results() == [] and s.states() == ["leased"]
    print("session=expired renewal=denied order=stop,release results=0")


def test_m1g_trial_error_result(worker_study, store, monkeypatch):
    import asyncio

    import sprout

    s = worker_study
    s.submit()

    async def run(path, **kwargs):
        return sprout.TrialRun(kwargs["trial_name"], path, "root", None, "AgentTimeout", "private")

    monkeypatch.setattr(sprout, "run", run)
    result = asyncio.run(s.connect().run_once())
    assert result.error == "AgentTimeout" and result.rewards is None
    assert s.results() == [result] and s.states() == ["finished"]
    with store.transaction() as db:
        assert b"private" not in db.execute("SELECT payload FROM scripted_results").fetchone()[0]
        db.execute("UPDATE scripted_results SET payload=%s", (b"changed",))
    with pytest.raises(ValueError, match="damaged"):
        s.results()
    print("trial_error=AgentTimeout private_detail=omitted damaged_result=rejected")


@pytest.mark.parametrize("fault", ["low", "unknown", "after_pin"])
def test_m1h_reservation(worker_study, monkeypatch, fault):
    import asyncio
    from types import SimpleNamespace

    from sprout_ext.host.cache import Cache
    from sprout_ext.host.capacity import Paused, Volume
    from tests.extension.test_capacity import Meter

    s = worker_study
    task = s.submit()
    meter = Meter(s.host.graph_root)
    healthy = meter.store
    if fault == "low":
        meter.store = Volume("store", 59, 20)
    if fault == "unknown":
        meter.store = None
    worker = s.connect(meter=meter)
    prepare = Cache.prepare
    starts = []

    async def drop_space(*args, **kwargs):
        ready = await prepare(*args, **kwargs)
        if fault == "after_pin" and s.events == ["reserve"]:
            meter.store = None
        return ready

    async def trial(path, **kwargs):
        starts.append(path)
        assert len(list(s.host.locks.glob("*.hold"))) == 1
        return SimpleNamespace(rewards={"reward": 1}, exception_type=None)

    monkeypatch.setattr(Cache, "prepare", drop_space)
    monkeypatch.setattr("sprout.run", trial)
    with pytest.raises(Paused) as error:
        asyncio.run(worker.run_once())
    assert not starts and s.states() == ["queued"] and s.results() == []
    assert not list(s.host.locks.glob("*.hold"))
    assert s.events == (["reserve", "release:1"] if fault == "after_pin" else [])
    meter.store = healthy
    result = asyncio.run(worker.run_once())
    assert result.task_id == task.task_id and result.error is None
    assert s.states() == ["finished"] and s.results() == [result] and len(starts) == 1
    assert s.events[-2:] == ["reserve", "release:1"] and not list(s.host.locks.glob("*.hold"))
    print(f"{fault} pause={error.value} queued=1 starts=0 fresh_hold=1 finished=1 released=1")


def test_m1h_configuration(tmp_path, monkeypatch):
    from tests.extension.hosts import configuration

    monkeypatch.delenv("SPROUT_M1H_CONFIG", raising=False)
    with pytest.raises(pytest.skip.Exception):
        configuration()
    path = tmp_path / "live.json"
    monkeypatch.setenv("SPROUT_M1H_CONFIG", str(path))
    worker = {k: f"/private/{{case}}/{k}" for k in ("podman", "graph", "locks", "root", "store")}
    cfg = dict(
        socket="/private/db",
        worker=worker,
        oci="/private/main",
        auxiliary="/private/aux",
        owner_approved_disposable=True,
    )
    path.write_text(json.dumps(cfg))
    assert configuration() == cfg
    for bad in [
        dict(second=worker),
        dict(worker=worker | {"store": "relative"}),
        dict(worker=worker | {"locks": worker["store"]}),
        dict(socket="/private"),
        dict(socket="host:5432"),
        dict(owner_approved_disposable=False),
        dict(auxiliary=cfg["oci"]),
    ]:
        path.write_text(json.dumps(cfg | bad))
        with pytest.raises(ValueError):
            configuration()
    print("workers=1 invalid_configs=7 rejected default=skip")


def test_m1h_redaction(tmp_path):
    from tests.extension.hosts import scan

    evidence = tmp_path / "evidence"
    evidence.mkdir()
    ids = tmp_path / "private"
    ids.write_text("private-example\n")
    body = tmp_path / "pr"
    body.write_text("one machine")
    image = evidence / "test.svg"
    for target in [body, image]:
        target.write_text("Private-EXAMPLE")
        with pytest.raises(ValueError, match="identifier"):
            scan(ids, body, evidence)
        target.write_text("safe")
    scan(ids, body, evidence)
    print("body_hit=rejected svg_hit=rejected clean=accepted")


def test_m1h_live_pickup():
    from tests.extension.hosts import live

    with live("pickup") as host:
        host.run("bad_graph")
        host.queued()
        host.run()
        host.finished()


@pytest.mark.parametrize("when", ["before", "after"])
def test_submission_commit_window(store, when):
    import psycopg

    initialize_submissions(store)
    keys = {p: secrets.token_urlsafe(32) for p in (WRITER, READER)}
    service = Service(store, keys)
    writer, reader = (service.login(k)[1] for k in keys.values())
    bundle, other = pack(), pack(message=b"changed")
    interrupted = []

    class Interrupted(Service):
        @contextmanager
        def authorized(self, *args, **kwargs):
            with super().authorized(*args, **kwargs) as auth:
                yield auth
                db, _ = auth
                row = db.execute("SELECT task_id FROM submitted_tasks").fetchone()
                if not row:  # The initial authorization precedes verification.
                    return
                interrupted.append(row[0])
                if when == "before":
                    db.execute("SELECT pg_terminate_backend(pg_backend_pid())")
            raise ConnectionError

    with pytest.raises(psycopg.OperationalError if when == "before" else ConnectionError):
        submit(Interrupted(store, keys), writer, "study", "key", bundle)
    durable = reopen(service, reader, "study")
    assert len(interrupted) == 1
    assert [t.task_id for t in durable] == (interrupted if when == "after" else [])

    barrier = Barrier(4)
    connections = set()

    class Racing(Service):
        @contextmanager
        def authorized(self, *args, **kwargs):
            with super().authorized(*args, **kwargs) as auth:
                connections.add(auth[0].info.backend_pid)
                barrier.wait(timeout=10)
                yield auth

    def replay(index):
        client = Racing(store, keys)
        # The interrupted key is still free after rollback. Race conflicts
        # against a committed key so scheduling cannot decide the expected winner.
        return submit(client, writer, "study", "key", other if index == 3 else bundle)

    if when == "before":
        submit(service, writer, "study", "key", bundle)
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [pool.submit(replay, i) for i in range(4)]
        tasks = [job.result() for job in jobs[:3]]
        with pytest.raises(SubmissionConflict):
            jobs[-1].result()
    assert len(connections) == 4
    assert tasks == reopen(service, reader, "study") * 3
    if durable:
        assert tasks[0] == durable[0]
    print(when, "connections=4 identical=3 conflicts=1 durable=1")
