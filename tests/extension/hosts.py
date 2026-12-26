"""One explicitly enabled worker with a disposable cache and a local OCI registry."""

import asyncio
import hashlib
import json
import multiprocessing
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import asynccontextmanager, contextmanager
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from uuid import uuid4

import pytest

from sprout_ext.coord.client import reopen, submit
from sprout_ext.coord.service import Principal, Service, Unauthorized
from sprout_ext.coord.store import Store
from sprout_ext.host.cache import Cache, CacheError, Image
from sprout_ext.host.capacity import Capacity, Growth, Paused, Space, measure_linux
from sprout_ext.host.inputs import pack_task
from sprout_ext.host.reclaim import reclaim
from sprout_ext.host.worker import Worker, initialize_worker, read_results
from sprout_sandbox.btrfs_store import config_path
from sprout_sandbox.podman_pool import PodmanPool
from tests.harbor.model import last_reply, terminal_reply
from tests.support.http import chat_server
from tests.support.paths import HARBOR_SHELL_TASK, REPO

PLATFORM = "linux/amd64"
MIB = 1024**2
PLAN = Growth(*(Space(n * MIB, 16 * MIB) for n in (256, 256, 1024, 128)))
FLOOR = Space(512 * MIB, 64 * MIB)


def scan(private, body, evidence):
    if private.resolve().is_relative_to(REPO.resolve()) or private.resolve().is_relative_to(
        evidence.resolve()
    ):
        raise ValueError("private list must stay outside the repository and evidence")
    words = [s.strip().casefold() for s in private.read_text().splitlines() if s.strip()]
    if not words or not evidence.is_dir() or not body.stat().st_size:
        raise ValueError("missing scan inputs")
    count = 0
    for path in [body, *sorted(evidence.rglob("*"))]:
        if path.is_symlink():
            raise ValueError("unexpected symlink")
        if path.is_dir():
            continue
        data = (path.name + "\n" + path.read_text()).casefold()
        if any(word in data for word in words) or re.search(r"\b(?:[0-9]{1,3}\.){3}[0-9]{1,3}\b", data):
            raise ValueError("private identifier detected")
        count += 1
    if count < 2:
        raise ValueError("empty evidence")
    print(f"evidence_files={count - 1} body=1 matches=0")


def configuration():
    name = os.getenv("SPROUT_M1H_CONFIG")
    if not name:
        pytest.skip("single worker disabled (SPROUT_M1H_CONFIG unset)")
    cfg = json.loads(Path(name).read_text())
    if (
        not isinstance(cfg, dict)
        or set(cfg) != {"worker", "socket", "oci", "auxiliary", "owner_approved_disposable"}
        or cfg["owner_approved_disposable"] is not True
    ):
        raise ValueError("require one disposable worker")
    w = cfg["worker"]
    if not isinstance(w, dict) or set(w) != {"graph", "store", "locks", "root", "podman"}:
        raise ValueError("invalid worker")
    values = [*w.values(), cfg["socket"], cfg["oci"], cfg["auxiliary"]]
    if not all(isinstance(v, str) and Path(v).is_absolute() and ".." not in Path(v).parts for v in values):
        raise ValueError("expected absolute paths")
    if any("{case}" not in v for v in w.values()):
        raise ValueError("need separate paths per scenario")
    paths = [Path(v) for v in values]
    if len(set(paths)) != len(paths) or any(a in b.parents for a in paths for b in paths):
        raise ValueError("overlapping paths")
    return cfg


class Registry(ThreadingHTTPServer):
    """Read-only, loopback-only distribution endpoint for two owner-supplied OCI layouts."""

    denied = False
    refusals = 0

    def __init__(self, cfg):
        self.layouts = {key: Path(cfg[key]) for key in ("oci", "auxiliary")}
        self.digests = {
            k: json.loads((v / "index.json").read_bytes())["manifests"][0]["digest"]
            for k, v in self.layouts.items()
        }
        assert len(set(self.digests.values())) == 2
        super().__init__(("127.0.0.1", 0), Handler)

    def image(self, key):
        return Image(f"127.0.0.1:{self.server_port}/{key}@{self.digests[key]}", PLATFORM)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        if self.path.rstrip("/") == "/v2":
            self.send_response(200)
            self.send_header("Docker-Distribution-API-Version", "registry/2.0")
            self.end_headers()
            return
        match = re.fullmatch(r"/v2/(oci|auxiliary)/(manifests|blobs)/sha256:([a-f0-9]{64})", self.path)
        if not match:
            self.send_error(404)
            return
        if self.server.denied:
            self.server.refusals += 1
            self.send_error(403, "Denied")
            return
        key, kind, digest = match.groups()
        file = self.server.layouts[key] / "blobs" / "sha256" / digest
        if not file.is_file():
            self.send_error(404)
            return
        self.send_response(200)
        mime = (
            "application/vnd.oci.image.manifest.v1+json"
            if kind == "manifests"
            else "application/octet-stream"
        )
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(file.stat().st_size))
        self.send_header("Docker-Content-Digest", "sha256:" + digest)
        self.end_headers()
        if self.command == "GET":
            with file.open("rb") as stream:
                shutil.copyfileobj(stream, self.wfile)


def _submit(socket_dir, experiment, key, image, dockerfile, snapshots):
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
            bundle = pack_task(source, model="openai/scripted", platform=PLATFORM, snapshots=snapshots)
            submit(service, service.login(key)[1], experiment, "root", bundle)
    finally:
        db.close()


def _instrument(root, binary, label, local_images):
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
    if sys.argv[-1] not in {local_images!r}:
        sys.exit(125)
    # Only our two pinned loopback HTTP fixture references are reachable here.
    cmd.insert(2,'--tls-verify=false')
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


async def _warm(manager, image, barrier=None):
    # Warm-up creates neither a trial sandbox nor an upload.
    plan = replace(PLAN, sandbox=Space(0, 0), upload=Space(0, 0))
    async with manager.reserve(plan) as hold:
        if barrier:
            barrier.wait()
        return await manager.cache.prepare(image, policy=hold)


def _parallel(manager, image, barrier):
    ready = asyncio.run(_warm(manager, image, barrier))
    assert ready.state == "ready" and ready.image_id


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
        sentinel = root / "sentinel"
        sentinel.write_bytes(secrets.token_bytes(32))
        await pool.upload_file(sandbox, sentinel, "/protected")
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
            assert (
                (active / "protected").read_bytes()
                == (retained / "protected").read_bytes()
                == sentinel.read_bytes()
            )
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


class Host:
    def __init__(self, cfg, case, registry, store):
        self.registry = registry
        self.image = registry.image("oci")
        self.auxiliary = registry.image("auxiliary")
        self.digest = registry.digests["oci"]
        self.experiment = uuid4().hex
        self.directory = Path(cfg["socket"])
        self.store = store
        self.worker = Principal("worker", "worker", self.experiment)
        self.reader = Principal("reader", "reader", self.experiment)
        self.keys = {p: secrets.token_hex(32) for p in (self.worker, self.reader)}
        self.service = Service(store, self.keys)
        self.paths = {k: Path(v.replace("{case}", case)) for k, v in cfg["worker"].items()}
        paths = [*self.paths.values(), self.directory, Path(cfg["oci"]), Path(cfg["auxiliary"])]
        if len(set(paths)) != len(paths) or any(a in b.parents for a in paths for b in paths):
            raise ValueError("paths overlap after expansion")
        for k, path in self.paths.items():
            if path.resolve() != path or path.stat().st_uid != os.geteuid():
                raise ValueError("expected dedicated worker paths")
            if k != "podman" and (path.stat().st_mode & 0o077 or any(path.iterdir())):
                raise ValueError("need empty private directories")
        self.root = self.paths["root"]
        self.manager = self.capacity("run")
        self.cache = self.manager.cache
        initialize_worker(store)
        proc = multiprocessing.get_context("spawn").Process(
            target=_submit,
            args=(
                self.directory,
                self.experiment,
                secrets.token_hex(32),
                self.image.reference,
                case == "dockerfile",
                case in {"return", "loss", "offline", "fence", "external"},
            ),
        )
        proc.start()
        proc.join(90)
        assert proc.exitcode == 0
        [self.task], results = self.read()
        assert self.task.state == "queued" and not results
        print("publisher_exit=0 source=gone digest=" + self.task.digest[7:19])
        with pytest.raises(Unauthorized):
            self.service.login(secrets.token_hex(32))
        self.service.login(self.keys[self.worker])
        volume = measure_linux(self.paths["store"])
        assert volume and volume.metadata is not None
        identity = f"{volume.key}/{self.paths['store'].stat().st_ino}"
        print(
            "store_id=" + hashlib.sha256(identity.encode()).hexdigest()[:16],
            "bytes",
            volume.data,
            "metadata",
            volume.metadata,
        )
        assert not asyncio.run(self.cache._command("images", "-aq")).strip()
        assert not asyncio.run(self.cache._command("ps", "-aq")).strip()
        assert self.inspect().state == "absent"
        assert asyncio.run(self.cache.inspect(self.auxiliary)).state == "absent"
        print("credential=checked rootless=true cold=absent")

    def capacity(self, label):
        observed = _instrument(
            self.root, str(self.paths["podman"]), label, (self.image.reference, self.auxiliary.reference)
        )
        cache = Cache(
            PodmanPool(self.paths["store"], podman_bin=observed),
            os.geteuid(),
            self.paths["graph"],
            self.paths["locks"],
        )
        return Capacity(cache, self.root, FLOOR, pulls=1)

    def inspect(self):
        return asyncio.run(self.cache.inspect(self.image))

    def warm(self):
        ready = asyncio.run(_warm(self.manager, self.image))
        assert self.inspect().image_id == ready.image_id
        base = self.cache.pool.store.bases / ready.image_id
        assert (
            subprocess.check_output(["btrfs", "property", "get", "-ts", base, "ro"], text=True).strip()
            == "ro=true"
        )
        print("ready", ready.image_id[:12], "ro=true platform=" + PLATFORM)
        return ready

    def evict(self, idle):
        report = {}
        asyncio.run(_evict(self.manager, idle, report))
        print("owner_veto=kept removed", [item.split(":")[0] for item in report["removed"]])

    def protect(self):
        report = {}
        asyncio.run(_protected(self.manager, self.image, self.auxiliary, report))
        fingerprint = hashlib.sha256(json.dumps(report["before"], sort_keys=True).encode()).hexdigest()[:16]
        print(
            "owner_veto=kept idle=removed protected=sandbox,snapshot,input,trial,upload unchanged=true",
            fingerprint,
        )

    def run(self, reason=None, barrier=None):
        manager = self.manager
        plan = PLAN
        if reason == "low":
            plan = replace(plan, sandbox=Space(2**62, 0))
        if reason == "unknown":
            manager = replace(manager, uploads=self.root / "unavailable")
        if reason == "bad_graph":
            manager = replace(manager, cache=replace(self.cache, graph_root=self.root))

        @asynccontextmanager
        async def reserve(task):
            async with manager.reserve(plan) as hold:
                if barrier:
                    barrier.wait()
                yield hold

        with chat_server(
            [terminal_reply("mkdir -p /app && printf 'ready\\n' > /app/answer.txt"), last_reply()]
        ) as script:
            worker = Worker(
                self.service,
                self.worker,
                self.keys[self.worker],
                root=self.root,
                cache=manager.cache,
                platform=PLATFORM,
                scripted_url=script.url + "/v1",
                reserve=reserve,
                can_stage=lambda session, task: task == self.task,
                guard=lambda db, session, task: task.task_id == self.task.task_id,
            )
            if reason:
                message = {"bad_graph": "graph root mismatch", "low": " < ", "unknown": "unknown"}[reason]
                with pytest.raises(CacheError if reason == "bad_graph" else Paused, match=message):
                    asyncio.run(worker.run_once())
                assert not script.requests
                print(reason, "refused queued=1 requests=0")
                return
            result = asyncio.run(worker.run_once())
            assert result and result.error is None and result.rewards == {"reward": 1}
            assert len(script.requests) == 2
            assert (self.root / "trials" / result.trial_name / "result.json").is_file()
            assert (
                self.root / "inputs" / self.task.digest[7:] / "environment/proof"
            ).read_text() == self.experiment
            print("verified=true overlay=replayed scripted_requests=2")

    def overlap(self):
        ctx = multiprocessing.get_context("spawn")
        barrier = ctx.Barrier(3, timeout=120)
        children = [
            ctx.Process(target=_parallel, args=(self.capacity(label), image, barrier))
            for label, image in (("warm", self.image), ("auxiliary", self.auxiliary))
        ]
        for child in children:
            child.start()
        try:
            self.run(barrier=barrier)
        finally:
            for child in children:
                child.join(180)
        assert all(child.exitcode == 0 for child in children)
        events = sorted(json.loads(x) for x in (self.root / "timeline").read_text().splitlines())
        print(
            "timeline_ms", [(int((stamp - events[0][0]) / 1e6), op, actor) for stamp, op, actor, _ in events]
        )
        return events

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
        assert task == self.task and not rows
        with self.store.transaction() as db:
            assert db.execute(
                "SELECT count(*) FROM task_leases WHERE task_id=%s", (task.task_id,)
            ).fetchone() == (0,)

    def finished(self):
        with self.store.transaction() as db:
            [(owner, attempt, start, end, digest)] = db.execute(
                "SELECT subject,attempt,claimed_at,expires_at,result_digest "
                "FROM task_leases WHERE task_id=%s",
                (self.task.task_id,),
            ).fetchall()
        [task], [result] = self.read()
        print("reopen", task.state, result.rewards, "leases=1 receipts=1")
        assert (
            digest
            and start < end
            and result.attempt == attempt
            and task.task_id == result.task_id == self.task.task_id
        )
        assert task.state == "finished" and result.error is None and result.rewards == {"reward": 1}
        assert owner == self.worker.subject
        assert not list(self.cache.locks.glob("*.hold"))


@contextmanager
def live(case):
    cfg = configuration()
    if not os.geteuid() or sys.flags.optimize:
        raise RuntimeError("unprivileged execution with assertions required")
    with Registry(cfg) as registry:
        thread = Thread(target=registry.serve_forever, daemon=True)
        thread.start()
        store = Store(Path(cfg["socket"]))
        try:
            yield Host(cfg, case, registry, store)
        finally:
            store.close()
            registry.shutdown()
            thread.join()


@contextmanager
def recovery(case):
    with live(case) as host:
        print("case", case, "experiment", host.experiment, flush=True)
        gate = Gate(host, case)
        try:
            yield gate
        finally:
            gate.worker_db.close()


class Gate:
    def __init__(self, host, case):
        from decimal import Decimal

        from sprout_ext.coord.client import read_input
        from sprout_ext.coord.ledger import Ledger
        from sprout_ext.host import parents
        from sprout_ext.rl.history import History, initialize_history

        self.case = case
        self.h = host
        self.exp = host.experiment
        self.db = host.store
        self.task = host.task.task_id
        self.writer = Principal("publisher", "submitter", self.exp)
        self.keys = host.keys | {self.writer: secrets.token_hex(32)}
        control = Service(self.db, self.keys)
        self.write = control.login(self.keys[self.writer])[1]
        self.read = control.login(self.keys[host.reader])[1]
        with self.db.transaction() as db:
            self.bundle = read_input(db, self.exp, self.task)
        self.book = Ledger(self.db, self.exp)
        self.book.open(self.exp, Decimal("1"), {"input": Decimal(".01"), "output": Decimal(".02")})
        self.bound = {"input": 4, "output": 8}
        self.edges = {}
        initialize_history(self.db)
        self.central = History(control, self.exp)
        parents.install(self.db)
        self.local = parents.Local(host.root, host.paths["store"])
        marker = str(uuid4())
        (self.local.store / ".sprout-store-id").write_text(marker)
        self.control = parents.Parents(control, host.worker, marker, self.local.filesystem(self.local.store))
        self.calls = []
        self.link = self.h.directory / ("worker-" + self.exp[:10]) / ".s.PGSQL.5432"
        self.link.parent.mkdir(mode=0o700)
        self.connect()

    def pull(self, task=None, retry=False):
        method = self.api.reclaim if retry else self.api.claim
        sent = time.monotonic()
        grant = method(self.token, self.exp, task or self.task, uuid4().hex)
        if grant:
            self.sent = sent
            print(
                "claim",
                grant.lease.attempt,
                "generation",
                grant.lease.generation,
                "sent",
                sent,
                "server",
                grant.server_time,
                "expiry",
                grant.expires_at,
                flush=True,
            )
        return grant

    def clock(self):
        with self.db.transaction() as db:
            left = time.monotonic()
            stamp = float(db.execute("SELECT extract(epoch FROM clock_timestamp())").fetchone()[0])
            right = time.monotonic()
        return stamp - right, stamp - left

    def drop_acknowledgments(self):
        from sprout_ext.coord.leases import HEARTBEAT_SECONDS, ISOLATION_SECONDS, LEASE_SECONDS, LeaseLost
        from sprout_ext.host.worker import Evidence, Isolation, stage

        self.input = stage(self.h.root / "inputs", self.bundle, self.bundle.digest)
        ready = self.h.warm()
        binary = str(self.h.paths["podman"])
        name = "recovery-" + self.exp
        command = [
            sys.executable,
            "-c",
            """import time,subprocess,sys,pathlib
subprocess.run([sys.argv[1],"run","--pull=never","--network=none","--name",sys.argv[2],
                "-d",sys.argv[3],"sleep","1200"],check=True)
pathlib.Path("running").touch()
time.sleep(1200)
""",
            binary,
            name,
            ready.image_id,
        ]
        cleanup = [
            sys.executable,
            "-c",
            """import subprocess,sys
binary,name=sys.argv[1:]
subprocess.run([binary,"stop","--time","3",name],check=True)
state=subprocess.check_output([binary,"inspect","--format","{{.State.Running}}",name],text=True)
sys.exit(int(state.strip()!="false"))
""",
            binary,
            name,
        ]
        low, high = self.clock()
        grant = self.pull()
        sent = self.sent
        old = grant.lease
        assert grant.expires_at - grant.server_time == LEASE_SECONDS
        run = Isolation(grant, sent, self.h.root, command, cleanup)
        try:
            while not (run.path / "running").exists():
                assert run.allowed() and time.monotonic() - sent < 45
                time.sleep(0.2)

            def running():
                return (
                    subprocess.check_output(
                        [binary, "inspect", "--format", "{{.State.Running}}", name], text=True
                    ).strip()
                    == "true"
                )

            assert running()
            replies = []

            class DropReply:
                def renew(_, token, lease, sequence):
                    assert sequence == 1
                    replies.append(self.api.renew(token, lease, sequence).expires_at)
                    raise TimeoutError("committed renewal, no acknowledgment")

            for offset in range(HEARTBEAT_SECONDS, ISOLATION_SECONDS, HEARTBEAT_SECONDS):
                time.sleep(max(0, sent + offset - time.monotonic()))
                assert run.allowed() and running()
                # No ACK reaches the worker. Repeat the same outstanding sequence on the wire.
                assert not run.heartbeat(DropReply(), self.token)
                print("dropped", offset, "expiry", replies[-1], flush=True)
            assert len(set(replies)) == 1 and replies[0] > grant.expires_at
            time.sleep(max(0, run.deadline - time.monotonic()))
            stop = run.monitor(self.api, self.token)
            assert stop["timed_out"] and stop["confirmed"] and not running()
            assert not run.allowed() and not self.pull(retry=True)
            print("stop", stop, flush=True)
        finally:
            run.stop()
        subprocess.run([binary, "rm", name], check=True, capture_output=True)
        left, right = self.clock()
        low, high = min(low, left), max(high, right)
        earliest = grant.expires_at - high
        latest = replies[0] - low
        assert sent + ISOLATION_SECONDS <= stop["group_at"] < earliest
        assert stop["containers_at"] < earliest
        time.sleep(max(0, grant.expires_at - low + 1 - time.monotonic()))
        assert not self.pull(retry=True)
        time.sleep(max(0, latest + 0.2 - time.monotonic()))
        replacement = self.pull(retry=True)
        assert self.sent > latest
        new = replacement.lease
        assert replacement.server_time > replies[0] and new.token != old.token
        assert (old.generation, new.generation) == (1, 2)
        with pytest.raises(LeaseLost):
            self.api.renew(self.token, old, 2)
        evidence = Evidence("completed", {"reward": 1})
        completed = asyncio.run(self.trial(grant=replacement))
        sample = self.check_export(completed)
        assert self.api.report(self.token, old, evidence) == "late"
        assert self.check_export(completed) == sample
        assert {row.stream.attempt for row in sample.ids} == {new.attempt}
        print("winner sample", [(row.stream.run[:12], row.seq) for row in sample.ids])
        first, last = self.api.attempts(self.read, self.exp, self.task)
        assert first["cause"] == "expired" and last["cause"] == "success"
        winners = read_results(self.service, self.read, self.exp)
        assert [r.attempt for r in winners] == [new.attempt]
        print("generation=1,2", old.attempt[:12], new.attempt[:12], "lost", len(replies))
        return dict(
            last_send=0,
            process=stop["group_at"] - sent,
            container=stop["containers_at"] - sent,
            earliest=earliest - sent,
            latest=latest - sent,
            replacement=replacement.server_time - high - sent,
            uncertainty=high - low,
            winners=len(winners),
            archived=len(first["late"]),
        )

    @contextmanager
    def chat(self, lease, replies, *, retry=False):
        """Use loopback for both the trial gateway and the scripted provider. No external fallback."""
        import httpx

        from sprout_ext.rl.meter import Meter

        with chat_server(replies) as upstream:

            def forward(request):
                call = request.headers["X-Client-Request-Id"]
                with httpx.Client(trust_env=False) as client:
                    response = client.post(upstream.url + "/v1/chat/completions", content=request.content)
                usage = response.json().get("usage", {})
                if self.case == "external":
                    self.identities[response.json()["id"]] = call
                    if self.disconnect_consumer:
                        self.disconnect_consumer()
                        self.disconnect_consumer = None
                self.calls.append((lease.attempt, call, usage.get("cost_usd")))
                return httpx.Response(response.status_code, content=response.content)

            meter = Meter(
                self.api,
                base_url="https://meter.invalid/v1",
                upstream="https://provider.invalid/v1",
                provider_key=secrets.token_hex(32),
                bounds=lambda _: self.bound,
                transport=httpx.MockTransport(forward),
            )
            with (
                meter.gateway(self.token, lease) as route,
                httpx.Client(transport=httpx.WSGITransport(app=self.service)) as client,
            ):

                class Gateway(BaseHTTPRequestHandler):
                    def log_message(self, *args):
                        pass

                    def do_POST(self):
                        assert self.path == "/v1/chat/completions"
                        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                        data.pop("max_completion_tokens", None)
                        data["max_tokens"] = 8
                        reply = client.post(
                            route.base_url + "/v1/chat/completions",
                            json=data,
                            headers={"Authorization": "Bearer " + route.resolve_key()},
                        )
                        if retry and len(upstream.requests) == 1:
                            # The script charged a real forward. Fail its return leg before the agent sees it.
                            assert reply.status_code == 200
                            reply = httpx.Response(503, json={"error": {"message": "temporary failure"}})
                        self.send_response(reply.status_code)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(reply.content)))
                        self.end_headers()
                        self.wfile.write(reply.content)

                with ThreadingHTTPServer(("127.0.0.1", 0), Gateway) as server:
                    thread = Thread(target=server.serve_forever, daemon=True)
                    thread.start()
                    before = len(self.calls)
                    try:
                        yield f"http://127.0.0.1:{server.server_port}/v1"
                    finally:
                        server.shutdown()
                        thread.join()
                assert len(upstream.requests) == len(self.calls) - before == len(replies)
                assert {row.call_id for row in self.book.entries(lease.attempt)} == {
                    call for _, call, _ in self.calls[before:]
                }

    def balance(self):
        from decimal import Decimal

        amount = sum((Decimal(cost) for _, _, cost in self.calls if cost), Decimal(0))
        view = self.book.balance()
        assert view.confirmed == amount and view.pending == 0 and sum(view.calls.values()) == len(self.calls)
        return amount

    def submit(self):
        return submit(self.service, self.write, self.exp, uuid4().hex, self.bundle).task_id

    def charges(self):
        from decimal import Decimal

        import httpx

        from sprout_ext.coord.ledger import Receipt
        from sprout_ext.host.worker import Evidence

        def send(grant, *costs):
            replies = []
            for cost in costs:
                reply = last_reply()
                reply["usage"] = {"cost_usd": cost} if cost else {}
                replies.append(reply)
            with self.chat(grant.lease, replies) as url, httpx.Client(trust_env=False) as client:
                for _ in replies:
                    response = client.post(
                        url + "/chat/completions",
                        json={"model": "scripted", "messages": [{"role": "user", "content": "abcd"}]},
                    )
                    response.raise_for_status()

        failure = Evidence("infrastructure", None, "ConnectionError")
        for i in range(3):
            grant = self.pull(retry=i > 0)
            assert grant.lease.generation == i + 1
            send(grant, None if i != 1 else "0.07")
            if i == 0:
                late = self.calls[-1][:2]
            assert self.api.report(self.token, grant.lease, failure, handback=True) == "infrastructure"
        assert self.pull(retry=True) is None
        receipt = Receipt("provider", Decimal(".07"))
        assert self.book.settle(*late, receipt) == "settled"
        assert self.book.settle(*late, receipt) == "duplicate"
        unsuccessful = self.submit()
        grant = self.pull(unsuccessful)
        send(grant, "0.07")
        assert (
            self.api.report(self.token, grant.lease, Evidence("completed", {"reward": 0})) == "unsuccessful"
        )
        assert self.pull(unsuccessful, True) is None
        poor = self.submit()
        grant = self.pull(poor)
        send(grant, None, None)
        self.api.report(self.token, grant.lease, failure, handback=True)
        assert self.pull(poor, True) is None
        with self.db.transaction() as db:
            states = dict(
                db.execute("SELECT task_id,state FROM submitted_tasks WHERE experiment=%s", (self.exp,))
            )
        assert states == {self.task: "exhausted", unsuccessful: "finished", poor: "budget_exhausted"}
        b = self.book.balance()
        total = sum((Decimal(cost) for _, _, cost in self.calls if cost), receipt.amount)
        assert b.pending == Decimal(".60") and b.available == Decimal(".19")
        assert len({call for _, call, _ in self.calls}) == 6
        print(
            "states",
            list(states[t] for t in (self.task, unsuccessful, poor)),
            "late=settled replay=duplicate available",
            b.available,
        )
        print("calls", self.calls)
        assert [row["cause"] for row in self.api.attempts(self.read, self.exp, self.task)] == [
            "infrastructure"
        ] * 3
        assert self.api.attempts(self.read, self.exp, unsuccessful)[0]["cause"] == "unsuccessful"
        return dict(
            attempts=[
                len(self.api.attempts(self.read, self.exp, t)) for t in (self.task, unsuccessful, poor)
            ],
            forwards=len(self.calls),
            ledger_calls=sum(b.calls.values()),
            sum=total,
            confirmed=b.confirmed,
            pending=b.pending,
        )

    def baseline(self):
        from sprout_ext.host.worker import stage

        self.h.warm()
        self.input = stage(self.h.root / "inputs", self.bundle, self.bundle.digest)
        baseline = asyncio.run(self.trial())
        self.parent = asyncio.run(self.parents.record(self.token, self.task, 1, self.local))
        self.check_export(baseline)
        return baseline

    async def trial(self, target=None, baseline=None, *, grant=None, handback=False):
        import sprout
        from sprout._run.export import export_records
        from sprout_ext.host.worker import Evidence
        from sprout_ext.rl.history import Parent, Uploader

        task = self.task
        if target and not grant:
            task = self.submit()
            self.edges[task] = self.parent
        grant = grant or self.pull(task)
        lease = grant.lease
        replies = [terminal_reply("mkdir -p /app && echo ready > /app/answer.txt"), last_reply()]
        if not target:
            replies.insert(0, terminal_reply("mkdir -p /app && echo retained > /app/seed"))
        else:
            replies[0] = terminal_reply("test -f /app/seed && echo ready > /app/answer.txt")
        for reply in replies:
            reply["usage"]["cost_usd"] = "0.01"
            if self.case == "external":
                reply["id"] = "chatcmpl-" + uuid4().hex
                reply["usage"]["billable_units"] = {"input": 11, "output": 7}
        retry = self.case == "offline" and not target
        if retry:
            replies.insert(0, replies[0])
        with self.chat(lease, replies, retry=retry) as url:
            opts = dict(
                trials_dir=self.h.root / "trials",
                store=self.local.store,
                podman_bin=self.h.cache.pool.podman_bin,
                trial_name="root-" + lease.attempt,
                snapshots=True,
                agent_env={"LLM_API_KEY": "scripted", "LLM_BASE_URL": url},
            )
            if target:
                trial = await sprout.resume(target.trial, step=target.step, **opts)
            else:
                trial = await sprout.run(self.input, model="openai/scripted", **opts)
            print(
                "trial returned",
                time.monotonic(),
                "reward",
                trial.reward,
                "exception",
                trial.exception_type,
                flush=True,
            )
            assert trial.ok and trial.reward == 1, trial.exception_type
        path = trial.trial_dir / "agent" / "trajectory.jsonl"
        run = json.loads(path.read_bytes().splitlines()[0])["run_id"]
        stream = self.history.register(self.api, self.token, lease, run)
        parent = Parent(target.trial, baseline[0], target.step) if target else None
        sender = Uploader(self.history, stream, path, self.h.root / "pins", parent)
        ack = sender.sync(self.token, closed=True)
        records = export_records(trial.trial_dir, output=self.h.root / (lease.attempt + ".jsonl"))
        if retry:
            assert [(row["step"], row["http_status"]) for row in records[:2]] == [(1, 503), (1, 200)]
        if self.case == "external":
            from sprout._run.events import GATEWAY_RAW
            from sprout_ext.rl.history import RecordID
            from sprout_ext.rl.sampling import bind_call

            events = self.central.read(self.read, stream).events
            with self.db.transaction() as db:
                for event in events:
                    if event["type"] == GATEWAY_RAW:
                        bind_call(
                            db, RecordID(stream, event["seq"]), self.identities[event["response"]["id"]]
                        )
            self.verified[stream] = trial.rewards
        if handback:
            fault = Evidence("infrastructure", None, "ConnectionError")
            assert self.api.report(self.token, lease, fault, handback=True) == "infrastructure"
        else:
            assert self.api.report(self.token, lease, Evidence("completed", trial.rewards)) == "success"
        print("manifest", self.central.read(self.read, stream).manifest)
        print(
            "uploaded",
            lease.attempt[:12],
            run[:12],
            "generation",
            lease.generation,
            "final",
            ack,
            "cost",
            self.balance(),
            flush=True,
        )
        return stream, trial.trial_dir, records

    def external(self, sink, tmp_path):
        from tests.extension.test_sampling import external_run

        self.identities = {}
        self.disconnect_consumer = None
        self.verified = {}
        self.bound = {"input": 11, "output": 8}
        external_run(self, sink, tmp_path)

    def check_export(self, baseline):
        stream, path, rows = baseline
        sample = self.central.export(self.read, stream)
        assert sample.lineage == (stream,) and len(sample.records) == len(rows) > 0
        return sample

    def queue(self):
        branch = self.control.queue(self.write, self.parent)
        parent = self.control.describe(self.read, branch).parent
        print("dependency", branch, "run", parent.run, "step", parent.step, "snapshot", parent.snapshot)
        return branch

    def status(self, branch):
        return self.control.status(self.read, branch)

    def proof(self, branch):
        return asyncio.run(self.parents.prove(self.token, branch, self.status(branch).version, self.local))

    def resume(self, branch, baseline):
        async def execute():
            async with self.parents.pinned(
                self.token, branch, self.status(branch).version, self.local
            ) as target:
                assert target.trial == baseline[1] and target.step == 1
                return await self.trial(target, baseline)

        return asyncio.run(execute())

    def compare(self, baseline, child):
        from sprout._run.export import EXPORT_KEYS
        from sprout._run.journal import encode_json

        sample = self.central.export(self.read, child[0])
        assert sample.lineage == (baseline[0], child[0])
        labels = {str(path): s.attempt for s, path, _ in (baseline, child)}
        for row in child[2]:
            for key in ("trial", "parent"):
                if row[key]:
                    row[key] = labels[row[key]]
        assert all(tuple(row) == EXPORT_KEYS for row in sample.records)
        assert len(set(sample.ids)) == len(child[2]) == len(sample.records)
        assert encode_json(sample.records) == encode_json(child[2])
        assert any(r["from_parent"] for r in sample.records) and any(
            not r["from_parent"] for r in sample.records
        )
        print(
            "ordered",
            [
                (
                    k.stream.run[:10],
                    r["step"],
                    k.seq,
                    r["http_status"],
                    hashlib.sha256(encode_json(r).encode()).hexdigest()[:12],
                )
                for k, r in zip(sample.ids, sample.records, strict=True)
            ],
        )

    def replay(self, child):
        from sprout_ext.rl.history import Chunk

        s, path, _ = child
        data = (path / "agent" / "trajectory.jsonl").read_bytes().splitlines(keepends=True)[1]
        before = self.central.read(self.read, s)
        self.history.put(self.token, s, Chunk(2, data, hashlib.sha256(data).hexdigest()))
        assert self.central.read(self.read, s) == before
        print("replayed seq=2", before.manifest)

    @contextmanager
    def offline(self):
        source = self.h.root / "trials"
        hidden = self.h.root / "detached"
        self.cut()
        source.rename(hidden)
        try:
            yield
        finally:
            hidden.rename(source)

    def withhold(self, child, part):
        from sprout_ext.rl.history import Withheld

        stream = child[0]
        view = self.central.read(self.read, stream)
        seq = view.ack // 2 if part == "middle" else view.ack
        assert seq > 1
        with self.db.transaction() as db:
            saved = db.execute(
                "DELETE FROM history_chunks WHERE attempt=%s AND seq=%s RETURNING *", (stream.attempt, seq)
            ).fetchone()
        broken = self.central.read(self.read, stream)
        assert broken.gaps == ((seq, seq),)
        with pytest.raises(Withheld):
            self.central.export(self.read, stream)
        print("C8", part, broken.gaps, "sample=withheld")
        with self.db.transaction() as db:
            db.execute("INSERT INTO history_chunks VALUES (%s,%s,%s,%s,%s)", saved)
        assert view == self.central.read(self.read, stream)

    def remove_snapshot(self, branch):
        from sprout_ext.coord.service import Forbidden
        from sprout_ext.host.parents import Rejected

        self.alternate = asyncio.run(self.parents.record(self.token, self.task, 2, self.local))

        other = Principal(uuid4().hex, "worker", self.exp)
        key = secrets.token_hex(32)
        registry = Service(self.db, self.keys | {other: key})
        foreign = registry.login(key)[1]
        enrolled = replace(self.control, service=registry)
        with pytest.raises(Forbidden, match="installation mismatch"):
            asyncio.run(enrolled.prove(foreign, branch, self.status(branch).version, self.local))
        print("other enrollment refused")
        report = self.parents.describe(self.read, branch)
        target = self.local.store / "snapshots" / report.parent.snapshot
        with self.local.pin(exclusive=True):
            assert self.local.subvolume(target) == (report.parent.subvolume, True)
            asyncio.run(self.h.cache.pool.store.delete_snapshot(report.parent.snapshot))
            assert not target.exists()
        with pytest.raises(Rejected, match="missing snapshot"):
            self.proof(branch)
        assert self.status(branch).state == "waiting_for_parent"
        assert self.parents.confirm_loss(self.write, branch, self.status(branch).version)
        print("C5 snapshot removed, permanent loss confirmed", report.parent.snapshot[:12])

    def choose(self, branch, action):
        from decimal import Decimal

        report = self.parents.describe(self.read, branch)
        assert report.reason == "permanent loss confirmed"
        args = {
            "cancel": {},
            "root": {"budget": Decimal("1.00")},
            "replace": dict(parent_id=self.alternate, step=2, worker_token=self.token, local=self.local),
        }[action]
        before = len(self.calls)

        def decide():
            return asyncio.run(
                self.parents.resolve(self.write, branch, report.status.version, action, **args)
            )

        result = decide()
        assert result == decide() and result.action == action
        assert result.actor == self.writer.subject and result.budget == args.get("budget")
        assert result.parent_id == args.get("parent_id") and (result.task is None) == (action == "cancel")
        assert before == len(self.calls)
        assert self.parents.describe(self.read, branch).parent == report.parent
        self.waiting_counts(branch)
        print("C5", branch[:12], action, "calls", before, len(self.calls), "budget", result.budget)

    def waiting_counts(self, branch):
        with self.db.transaction() as db:
            assert db.execute(
                "SELECT count(*) FROM task_leases WHERE task_id=%s OR parent=%s", (branch, self.parent)
            ).fetchone() == (0,)
        assert self.book.balance().pending == 0

    def reject_mismatches(self, branch):
        from sprout_ext.host.parents import Rejected

        p = self.parents.describe(self.read, branch).parent
        trial = self.local.root / p.trial
        journal = trial / "agent" / "trajectory.jsonl"
        saved = journal.read_bytes()
        task = self.input / "instruction.md"
        for category in ("store", "task", "directory", "run", "step", "snapshot"):
            if category == "directory":
                moved = trial.rename(trial.with_name("aside"))
            else:
                path = {"store": self.local.store / ".sprout-store-id", "task": task}.get(category, journal)
                original = path.read_bytes()
                if path == journal:
                    records = [json.loads(line) for line in saved.splitlines()]
                    record = next(x for x in records if x["type"] == "checkpoint.captured" and x["step"] == 1)
                    record.update(
                        {
                            "run": {"run_id": "other"},
                            "step": {"step": 100},
                            "snapshot": {"snapshot_id": "absent"},
                        }[category]
                    )
                    path.write_text("".join(json.dumps(x) + "\n" for x in records))
                else:
                    path.write_bytes(original + b"changed")
            try:
                with pytest.raises(
                    Rejected,
                    match={"store": "marker", "directory": "trial path", "snapshot": "snapshot id"}.get(
                        category, category
                    ),
                ):
                    self.proof(branch)
                assert self.status(branch).state == "waiting_for_parent"
                self.waiting_counts(branch)
            finally:
                if category == "directory":
                    moved.rename(trial)
                else:
                    path.write_bytes(original)
        print("C4 rejected=store,task,directory,run,step,snapshot")

    def connect(self):
        """The worker-facing service adapter has its own disposable PostgreSQL socket path and pool."""
        from sprout_ext.coord.ledger import Ledger
        from sprout_ext.host.worker import Recovery
        from sprout_ext.rl.history import History

        self.link.symlink_to(self.h.directory / self.link.name)
        self.worker_db = Store(self.link.parent)
        self.service = Service(self.worker_db, self.keys, ttl_seconds=3600)
        self.token = self.service.login(self.keys[self.h.worker])[1]
        self.parents = replace(self.control, service=self.service)
        self.history = History(self.service, self.exp)
        self.api = Recovery(
            self.service,
            lambda db, s, t: t.digest == self.h.task.digest,
            Ledger(self.worker_db, self.exp),
            lambda _: self.bound,
            parent=lambda db, s, t: self.edges.get(t.task_id),
        )

    def cut(self):
        self.worker_db.close()
        self.link.unlink()
        self.assert_cut()

    def assert_cut(self):
        import psycopg

        with pytest.raises(psycopg.OperationalError):
            psycopg.connect(host=str(self.link.parent), dbname="sprout", user="sprout", connect_timeout=2)

    def disconnect(self, branch, baseline):
        from sprout_ext.coord.leases import LEASE_SECONDS

        before = self.balance()
        saved = self.token
        self.cut()
        start = time.monotonic()
        checks = 0
        while True:
            self.assert_cut()
            assert self.status(branch).state == "waiting_for_parent"
            self.waiting_counts(branch)
            assert self.balance() == before
            self.check_export(baseline)
            checks += 1
            elapsed = time.monotonic() - start
            print("offline", round(elapsed, 3), "waiting_for_parent leases=0 calls=0 delta=0", flush=True)
            if elapsed > LEASE_SECONDS + 1:
                break
            time.sleep(min(30, LEASE_SECONDS + 1.1 - elapsed))
        self.connect()
        assert self.token != saved
        with pytest.raises(Unauthorized):
            asyncio.run(self.parents.prove(saved, branch, self.status(branch).version, self.local))
        print("C4 control reads", checks, "branch", branch[:12], "checkpoint", self.parent[:12])
        return elapsed


if __name__ == "__main__":
    scan(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]))
