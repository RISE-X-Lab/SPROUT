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
from contextlib import asynccontextmanager, contextmanager
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from uuid import uuid4

import pytest

from sprout_ext.cache import Cache, CacheError, Image
from sprout_ext.capacity import Capacity, Growth, Paused, Space, measure_linux
from sprout_ext.client import reopen, submit
from sprout_ext.inputs import pack_task
from sprout_ext.reclaim import reclaim
from sprout_ext.service import Principal, Service, Unauthorized
from sprout_ext.store import Store
from sprout_ext.worker import Worker, initialize_worker, read_results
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


if __name__ == "__main__":
    scan(
        Path(sys.argv[1]), Path(sys.argv[2]), REPO / "docs/evidence/0019-extension-multi-host-experiments/M1h"
    )
