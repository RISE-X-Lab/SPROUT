"""Explicit two-account tests. Only the controller owns the PostgreSQL socket and service."""

import asyncio
import base64
import hashlib
import json
import multiprocessing
import os
import pwd
import re
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, contextmanager
from dataclasses import asdict, replace
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import pytest

from sprout_ext.cache import Cache, CacheError, Image, Observation
from sprout_ext.capacity import Capacity, Growth, Paused, Space, measure_linux
from sprout_ext.client import Task, read_input, reopen, submit
from sprout_ext.inputs import Bundle, pack_task
from sprout_ext.leases import Grant, Lease
from sprout_ext.reclaim import reclaim
from sprout_ext.service import Principal, Service, Session, Unauthorized
from sprout_ext.store import Store
from sprout_ext.worker import Worker, WorkerLeases, initialize_worker, read_results
from sprout_sandbox.btrfs_store import config_path
from sprout_sandbox.podman_pool import PodmanPool
from tests.harbor.model import last_reply, terminal_reply
from tests.support.http import chat_server
from tests.support.paths import HARBOR_SHELL_TASK

PLATFORM = "linux/amd64"
PATHS = ("podman", "denied", "store", "locks", "graph", "root")
GIB = 1024**3
PLAN = Growth(*(Space(n * GIB, GIB // 64) for n in (1, 2, 2, 1)))
FLOOR = Space(GIB, GIB // 16)


def _path(value):
    return (
        isinstance(value, str)
        and re.fullmatch(r"/[\w./-]+", value)
        and ".." not in Path(value).parts
        and Path(value) != Path("/")
    )


def configuration():
    if sys.flags.optimize:
        raise ValueError("assertions required")
    name = os.environ.get("SPROUT_M1H_CONFIG")
    if not name:
        pytest.skip("M1h live A/B disabled (SPROUT_M1H_CONFIG unset)")
    cfg = json.loads(Path(name).read_text())
    if not isinstance(cfg, dict) or set(cfg) != {
        "socket",
        "A",
        "B",
        "image",
        "auxiliary",
        "owner_approved_disposable",
    }:
        raise ValueError("expected controller and two workers")
    if not _path(cfg["socket"]) or cfg["owner_approved_disposable"] is not True:
        raise ValueError("need a private socket and owner-approved disposable stores")
    for key in ("image", "auxiliary"):
        if not isinstance(cfg[key], str):
            raise ValueError("expected pinned image")
        Image(cfg[key], PLATFORM)
    if cfg["image"].split("@")[1] == cfg["auxiliary"].split("@")[1]:
        raise ValueError("need two independent images")
    for station in (cfg["A"], cfg["B"]):
        if not isinstance(station, dict) or set(station) != {"target", "repo", "python", *PATHS}:
            raise ValueError("missing station settings")
        if not all(isinstance(x, str) for x in station.values()) or not re.fullmatch(
            r"[a-z_][a-z0-9_-]*@[a-zA-Z0-9][a-zA-Z0-9_.-]*", station["target"]
        ):
            raise ValueError("expected user@host")
        if not _path(station["repo"]) or not _path(station["python"]):
            raise ValueError("expected absolute repo and python")
        if any("{case}" not in station[k] or not _path(station[k].replace("{case}", "case")) for k in PATHS):
            raise ValueError("expected separate absolute paths per case")
        paths = [Path(station[k]) for k in PATHS]
        if len(set(paths)) != len(paths) or any(a in b.parents for a in paths for b in paths):
            raise ValueError("overlapping paths")
    if cfg["A"]["target"] == cfg["B"]["target"]:
        raise ValueError("need two distinct addresses")
    return cfg


def _submit(socket_dir, experiment, key, image, dockerfile):
    """The submitting process and its only source tree are gone before pickup."""
    db = Store(socket_dir)
    try:
        service = Service(db, {Principal("author", "submitter", experiment): key})
        with tempfile.TemporaryDirectory() as tmp:
            source = shutil.copytree(HARBOR_SHELL_TASK, Path(tmp) / "only-on-controller")
            config = source / "task.toml"
            text = config.read_text().replace(
                'docker_image = "python:3.11-slim"', "" if dockerfile else f'docker_image = "{image}"'
            )
            config.write_text(text)
            env = source / "environment"
            (env / "proof").write_text(experiment)
            (env / "Dockerfile").write_text(f"FROM {image}\nCOPY proof /proof\nRUN cp /proof /replayed\n")
            verifier = source / "tests/test.sh"
            verifier.write_text(
                verifier.read_text().replace("set -eu", f'set -eu\ntest "$(cat /replayed)" = "{experiment}"')
            )
            bundle = pack_task(source, model="openai/scripted", platform=PLATFORM, snapshots=False)
            submit(service, service.login(key)[1], experiment, "root", bundle)
    finally:
        db.close()


class Pair:
    """One disposable experiment. Dispatch only named operations on its own task."""

    def __init__(self, case, dockerfile=False):
        self.cfg = configuration()
        self.case = case
        self.experiment = uuid4().hex
        self.directory = Path(self.cfg["socket"])
        self.store = Store(self.directory)
        initialize_worker(self.store)
        self.keys = {
            Principal(k, "reader" if k == "reader" else "worker", self.experiment): secrets.token_hex(32)
            for k in ("reader", "A", "B")
        }
        self.service = Service(self.store, self.keys)
        self.claims = []
        self.barrier = None
        self.dockerfile = dockerfile

    def submit(self):
        proc = multiprocessing.get_context("spawn").Process(
            target=_submit,
            args=(self.directory, self.experiment, secrets.token_hex(32), self.cfg["image"], self.dockerfile),
        )
        proc.start()
        proc.join(90)
        assert proc.exitcode == 0
        [self.task], results = self.read()
        assert self.task.state == "queued" and results == []
        print("publisher_exit=0 source=gone", self.task.digest)

    def read(self):
        store = Store(self.directory)
        try:
            reader = Principal("reader", "reader", self.experiment)
            service = Service(store, {reader: self.keys[reader]})
            token = service.login(self.keys[reader])[1]
            return reopen(service, token, self.experiment), read_results(service, token, self.experiment)
        finally:
            store.close()

    def queued(self):
        [task], rows = self.read()
        assert task == self.task and not rows and not self.claims
        with self.store.transaction() as db:
            assert db.execute(
                "SELECT count(*) FROM task_leases WHERE task_id=%s", (task.task_id,)
            ).fetchone() == (0,)

    def finished(self, *reports):
        with self.store.transaction() as db:
            [(owner, attempt, start, end, digest)] = db.execute(
                "SELECT subject,attempt,claimed_at,expires_at,result_digest "
                "FROM task_leases WHERE task_id=%s",
                (self.task.task_id,),
            ).fetchall()
        [task], [result] = self.read()
        print("reopen", owner, start, end, attempt[:8], task.state, result.rewards)
        assert (
            digest
            and start < end
            and result.attempt == attempt
            and task.task_id == result.task_id == self.task.task_id
        )
        assert task.state == "finished" and result.error is None and result.rewards == {"reward": 1}
        assert [who for who, won in self.claims if won] == [owner]
        assert all(r["dispatches"] == (2 if r["won"] else 0) for r in reports)
        assert [r["name"] for r in reports if r["won"]] == [owner]

    def parallel(self, actions, barrier):
        self.barrier = Barrier(len(actions), timeout=240)
        self.sync = barrier
        with ThreadPoolExecutor(len(actions)) as executor:
            return list(executor.map(lambda args: self.call(*args), actions))

    def call(self, name, action):
        station = {k: v.replace("{case}", self.case) for k, v in self.cfg[name].items()}
        principal = Principal(name, "worker", self.experiment)
        request = dict(
            station=station,
            action=action,
            image=self.cfg["image"],
            auxiliary=self.cfg["auxiliary"],
            identity=asdict(principal),
            credential=self.keys[principal],
        )
        cmd = [
            "ssh",
            "-T",
            "-oBatchMode=yes",
            "-oStrictHostKeyChecking=yes",
            "-oConnectTimeout=15",
            "-oServerAliveInterval=30",
            "-oServerAliveCountMax=3",
            station["target"],
            f"cd {shlex.quote(station['repo'])} && exec {shlex.quote(station['python'])} "
            "-m tests.extension.hosts --disposable-worker",
        ]
        with subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True
        ) as proc:

            def send(data):
                print(json.dumps(data), file=proc.stdin, flush=True)

            send(request)
            token = grant = report = None
            for line in proc.stdout:
                if not line.startswith("M1H "):
                    continue
                event = json.loads(line[4:])
                op = event["op"]
                if op == "done":
                    report = event["report"]
                    break
                if op == "barrier":
                    if self.barrier and self.sync == "prepare":
                        self.barrier.wait()
                    send(True)
                    continue
                if op == "login":
                    try:
                        session, token = self.service.login(event["credential"])
                    except Unauthorized:
                        send(None)
                        continue
                    assert session.principal == principal
                    send(asdict(session))
                    continue
                assert token
                task = self.task
                if op == "prepared":
                    if self.barrier and self.sync == "claim":
                        self.barrier.wait()
                    send(True)
                    continue
                if op == "poll":
                    with self.service.authorized(token, role="worker", experiment=self.experiment) as (db, _):
                        row = db.execute(
                            "SELECT state FROM submitted_tasks WHERE task_id=%s AND experiment=%s",
                            (task.task_id, self.experiment),
                        ).fetchone()
                        assert row == ("queued",)
                        data = read_input(db, self.experiment, task.task_id)
                    send([asdict(task), base64.b64encode(data.payload).decode()])
                    continue
                leases = WorkerLeases(
                    self.service,
                    lambda db, s, t, task=task: (
                        s.principal == principal and t.task_id == task.task_id and t.digest == task.digest
                    ),
                )
                if op == "claim":
                    grant = leases.claim(token, self.experiment, task.task_id, event["request"])
                    self.claims.append((name, grant is not None))
                    print("claim", name, (grant.server_time, grant.expires_at) if grant else "lost")
                    send(asdict(replace(grant, lease=replace(grant.lease, token=""))) if grant else None)
                    continue
                assert grant
                if op == "start":
                    with leases.writing(token, grant.lease):
                        pass
                elif op == "renew":
                    grant = leases.renew(token, grant.lease, event["sequence"])
                    send(asdict(replace(grant, lease=replace(grant.lease, token=""))))
                    continue
                elif op == "record":
                    leases.record(token, grant.lease, event["payload"].encode())
                elif op == "finish":
                    leases.finish(token, grant.lease, event["digest"])
                else:
                    raise ValueError("unsupported test operation")
                send(True)
            assert proc.wait(timeout=30) == 0 and report is not None, (name, action)
        if action != "check":
            for field in ("uid", "hostname", "machine", "store_id", "graph", "revision"):
                assert report[field] == self.identities[name][field]
        print(name, action, json.dumps(report, sort_keys=True))
        return report

    def inspect(self, name):
        record = self.call(name, "inspect")["inventory"]
        return Observation(**(record | {"image": Image(**record["image"]), "observed_at": time.time()}))

    def preflight(self):
        reports = [self.call(w, "check") for w in "AB"]
        a, b = reports
        assert (a["hostname"], a["uid"], a["machine"]) != (b["hostname"], b["uid"], b["machine"])
        assert a["store_id"] != b["store_id"]
        assert (
            a["revision"]
            == b["revision"]
            == subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
        )
        self.identities = dict(zip("AB", reports, strict=True))
        assert all(r["inventory"]["state"] == "absent" for r in reports)


@contextmanager
def pair(case, dockerfile=False):
    hosts = Pair(case, dockerfile)
    try:
        hosts.submit()
        hosts.preflight()
        yield hosts
    finally:
        hosts.store.close()


def _rpc(op, **fields):
    print("M1H " + json.dumps(dict(op=op, **fields)), flush=True)
    return json.loads(sys.stdin.readline())


def _grant(row):
    return Grant(**(row | {"lease": Lease(**row["lease"])}))


class Channel:
    """One authenticated SSH stream per process. Lease tokens stay on the controller."""

    def login(self, credential):
        row = _rpc("login", credential=credential)
        if row is None:
            raise Unauthorized
        return Session(**(row | {"principal": Principal(**row["principal"])})), None

    def claim(self, token, experiment, task, request):
        row = _rpc("claim", request=request)
        return _grant(row) if row else None

    @contextmanager
    def writing(self, token, lease):
        _rpc("start")
        yield

    def renew(self, token, lease, sequence):
        return _grant(_rpc("renew", sequence=sequence))

    def record(self, token, lease, payload):
        _rpc("record", payload=payload.decode())

    def finish(self, token, lease, digest):
        _rpc("finish", digest=digest)


class Agent(Worker):
    """Adapt the two local transaction boundaries to the controller's test service."""

    def _poll(self, task_id):
        row, encoded = _rpc("poll")
        task = Task(**row)
        bundle = Bundle(base64.b64decode(encoded, validate=True))
        if bundle.digest != task.digest:
            raise ValueError("transport digest mismatch")
        self.digest = task.digest
        self.harbor = bundle.manifest["execution"]["harbor_digest"]
        return task, bundle

    @asynccontextmanager
    async def _authority(self, task, bundle, hold):
        if not getattr(self, "prepared", False):
            _rpc("prepared")
            self.prepared = True
        async with hold.admission(self.session, task, bundle, self._guard, ttl=30) as admit:
            if not admit(None, self.session, task):
                raise Paused("reservation lost")
            yield self._service


def _instrument(root, binary, label):
    """Record only command types, timestamps and pinned pull references."""
    path = root / ("observe-" + uuid4().hex)
    script = f"""#!/usr/bin/env python3
import json,os,subprocess,sys,time
def emit(op):
    with open({str(root / "timeline")!r},'a') as stream:
        print(json.dumps([time.monotonic_ns(),op,{label!r},sys.argv[-1] if op=='pull' else '']),file=stream)
binary={binary!r}
cmd=[binary,*sys.argv[1:]]
if sys.argv[1]=='pull':
    emit('pull')
    try:
        sys.exit(subprocess.call(cmd))
    finally:
        emit('end')
if sys.argv[1]=='export':
    emit('export')
os.execv(binary,cmd)
"""
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o700), "w") as file:
        file.write(script)
    return str(path)


async def _run(request, manager, report):
    identity = Principal(**request["identity"])
    action = request["action"]
    root = manager.uploads
    plan = PLAN
    if action == "unknown":
        manager = replace(manager, uploads=root / ("unavailable-" + uuid4().hex))
    if action == "low":
        plan = replace(plan, sandbox=Space(2**62, 0))
    elif action == "bad_graph":
        manager = replace(manager, cache=replace(manager.cache, graph_root=root))

    @asynccontextmanager
    async def reserve(task):
        async with manager.reserve(plan) as hold:
            _rpc("barrier")
            yield hold

    with chat_server(
        [terminal_reply("mkdir -p /app && printf 'ready\\n' > /app/answer.txt"), last_reply()]
    ) as script:
        agent = Agent(
            Channel(),
            identity,
            request["credential"],
            root=root,
            cache=manager.cache,
            platform=PLATFORM,
            scripted_url=script.url + "/v1",
            reserve=reserve,
            can_stage=lambda *_: True,
            guard=lambda *_: True,
        )
        try:
            result = await agent.run_once()
        except (Paused, CacheError) as exc:
            if action == "unknown":
                assert isinstance(exc, Paused) and "unknown" in str(exc)
            elif action == "low":
                assert isinstance(exc, Paused) and " < " in str(exc)
            elif action == "bad_graph":
                assert isinstance(exc, CacheError) and "graph root mismatch" in str(exc)
            else:
                raise
            report["refusal"] = str(exc)
            result = None
        assert result is None or (result.error is None and result.rewards == {"reward": 1})
        report.update(
            won=result is not None,
            name=identity.subject,
            dispatches=len(script.requests),
            digest=agent.digest,
            harbor=agent.harbor,
        )
        if result:
            assert (root / "trials" / result.trial_name / "result.json").is_file()
            report["overlay"] = (root / "inputs" / agent.digest[7:] / "environment" / "proof").read_text()
            assert report["overlay"] == identity.experiment


async def _warm(manager, image):
    async with manager.reserve(PLAN) as hold:
        _rpc("barrier")
        return await manager.cache.prepare(image, policy=hold)


async def _evict(manager, idle, report):
    """Only the base just prepared in this disposable case is owner-approved."""
    assert idle.state == "ready" and idle.image_id
    pressure = replace(PLAN, extract=Space(2**62, 0))
    assert await reclaim(manager, pressure, unused=lambda _: False) == []
    assert (await manager.cache.inspect(idle.image)).state == "ready"
    removed = await reclaim(
        manager, pressure, unused=lambda item: item.image == idle.image and item.image_id == idle.image_id
    )
    assert "base:" + idle.image_id in removed
    assert set(removed) <= {"base:" + idle.image_id, "image:" + idle.image_id}
    report["removed"] = removed
    assert (await manager.cache.inspect(idle.image)).state in ("absent", "image-only")


async def _protected(manager, image, auxiliary, report):
    pool = manager.cache.pool
    root = manager.uploads
    kept = await _warm(manager, auxiliary)
    sandbox = await pool.spawn_from_image(auxiliary.reference)
    try:
        snapshot = await pool.snapshot(sandbox)
        active = pool.store.sandboxes / sandbox.require_id()
        retained = pool.store.snapshots / snapshot.id
        files = [config_path(active), config_path(retained)]
        for category in ("inputs", "trials", "pending"):
            path = root / category / "protected"
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(secrets.token_bytes(32))
            files.append(path)

        def inventory():
            return {
                str(path.relative_to(root)) if path.is_relative_to(root) else path.name: hashlib.sha256(
                    path.read_bytes()
                ).hexdigest()
                for path in files
            } | {"sandbox": active.stat().st_ino, "snapshot": retained.stat().st_ino}

        report["before"] = inventory()
        idle = await _warm(manager, image)
        assert kept.image_id != idle.image_id
        await _evict(manager, idle, report)
        report["after"] = inventory()
        assert (
            report["before"] == report["after"] and (await manager.cache.inspect(auxiliary)).state == "ready"
        )
    finally:
        await pool.destroy(sandbox)


async def _remote(request):
    station = request["station"]
    action = request["action"]
    image = Image(request["image"], PLATFORM)
    auxiliary = Image(request["auxiliary"], PLATFORM)
    root, graph, store, locks = (Path(station[k]) for k in ("root", "graph", "store", "locks"))
    uid = os.geteuid()
    if (
        not uid
        or sys.flags.optimize
        or any(p.resolve() != p or p.stat().st_uid != uid for p in (root, graph, store, locks))
    ):
        raise ValueError("need unprivileged private canonical paths and enabled assertions")
    marker = root / ".m1h-experiment"
    if action != "check" and marker.read_text() != request["identity"]["experiment"]:
        raise ValueError("wrong disposable experiment")
    if action == "check":
        if any(path.stat().st_mode & 0o077 for path in (root, locks, store, graph)):
            raise ValueError("expected private disposable directories")
        if any(any(path.iterdir()) for path in (root, locks, store)):
            raise ValueError("expected empty exclusive directories")
        try:
            Channel().login(secrets.token_hex(32))
        except Unauthorized:
            pass
        else:
            raise AssertionError("bad credential accepted")
        Channel().login(request["credential"])
        with marker.open("x") as exclusive:
            exclusive.write(request["identity"]["experiment"])
    binary = station["denied" if action == "deny" else "podman"]
    wrapper = _instrument(root, binary, action)
    pool = PodmanPool(store, podman_bin=wrapper)
    cache = Cache(pool, uid, graph, locks)
    manager = Capacity(cache, root, FLOOR, pulls=1)
    volume = measure_linux(store)
    assert volume and volume.metadata is not None
    report = dict(
        hostname=socket.gethostname(),
        machine=hashlib.sha256(
            (request["identity"]["experiment"] + Path("/etc/machine-id").read_text()).encode()
        ).hexdigest()[:16],
        uid=uid,
        account=pwd.getpwuid(uid).pw_name,
        wrapper=binary,
        wrapper_sha256=hashlib.sha256(Path(binary).read_bytes()).hexdigest(),
        revision=subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        graph=str(graph),
        store_id=[
            volume.key,
            subprocess.check_output(["btrfs", "inspect-internal", "rootid", str(store)], text=True).strip(),
            store.stat().st_ino,
        ],
        volume=asdict(volume),
    )
    assert report["account"] == station["target"].split("@")[0]
    if action == "inspect":
        async with manager.reserve(PLAN) as hold:
            assert hold.eligible
    if action == "check":
        assert (await cache.inspect(auxiliary)).state == "absent"
        assert not (await cache._command("images", "-aq")).strip()
        assert not (await cache._command("ps", "-aq")).strip()
        probe = root.name + "-" + uuid4().hex
        await pool.store.create(store / probe)
        await pool.store.delete(store / probe)
        async with manager.reserve(PLAN) as hold:
            assert hold.eligible
            report.update(
                preflight="credentials,rootless,btrfs,capacity",
                reserved={k: asdict(v) for k, v in hold.reserved.items()},
            )
    elif action in ("run", "bad_graph", "low", "unknown"):
        await _run(request, manager, report)
    elif action in ("warm", "auxiliary"):
        await _warm(manager, image if action == "warm" else auxiliary)
    elif action == "deny":
        try:
            await _warm(manager, image)
        except CacheError as error:
            assert error.image == image and error.reason == "registry access denied"
            assert "Restore pull access" in error.recovery and "retry prepare" in error.recovery
            report["diagnostic"] = str(error)
        else:
            raise AssertionError("registry access unexpectedly succeeded")
    elif action == "evict":
        await _evict(manager, await cache.inspect(image), report)
    elif action == "protected":
        await _protected(manager, image, auxiliary, report)
    elif action == "timeline":
        report["events"] = sorted(json.loads(x) for x in (root / "timeline").read_text().splitlines())
    elif action != "inspect":
        raise ValueError("unknown action")
    item = await cache.inspect(image)
    report["inventory"] = asdict(item)
    if item.state == "ready":
        raw = json.loads(await cache._command("image", "inspect", "--format", "json", image.reference))
        record = raw[0] if isinstance(raw, list) else raw
        assert record["Id"].removeprefix("sha256:") == item.image_id
        report["repo_digests"] = record["RepoDigests"]
        assert image.reference in report["repo_digests"]
        report["base_ro"] = subprocess.check_output(
            ["btrfs", "property", "get", "-ts", str(pool.store.bases / item.image_id), "ro"], text=True
        ).strip()
        assert report["base_ro"] == "ro=true"
    return report


if __name__ == "__main__":
    if sys.flags.optimize or sys.argv[1:] != ["--disposable-worker"]:
        raise RuntimeError("explicit test controller with assertions required")
    result = asyncio.run(_remote(json.loads(sys.stdin.readline())))
    print("M1H " + json.dumps(dict(op="done", report=result)), flush=True)
