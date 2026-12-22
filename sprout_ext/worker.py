"""Local scripted root worker. Only trusted Run Store code handles database transactions."""

from __future__ import annotations

import asyncio
import errno
import hashlib
import json
import math
import re
import stat
import time
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import uuid4

from harbor.publisher.packager import Packager

import sprout
from sprout_ext.cache import Cache, required_images
from sprout_ext.capacity import Reservation
from sprout_ext.client import Task, initialize_submissions, read_input
from sprout_ext.inputs import Bundle, stage_task
from sprout_ext.leases import HEARTBEAT_SECONDS, Admission, Grant, Lease, LeaseLost, Leases, Watchdog, install
from sprout_ext.service import Forbidden, Principal, Service, Session
from sprout_ext.store import Store


class NotReady(Exception):
    """Preflight refused this root. No work may start."""


def _digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _verify(root: Path, execution: dict[str, Any]) -> None:
    if root.is_symlink() or not root.is_dir():
        raise NotReady("unsafe execution path")
    entries = execution["entries"]
    seen = set()
    for path in root.rglob("*"):
        name = path.relative_to(root).as_posix()
        expected = entries.get(name)
        info = path.lstat()
        if not expected or stat.S_IMODE(info.st_mode) != expected["mode"]:
            raise NotReady("execution tree mismatch")
        if "digest" in expected:
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise NotReady("unsafe execution file")
            if _digest(path.read_bytes()) != expected["digest"]:
                raise NotReady("execution file digest mismatch")
        elif not stat.S_ISDIR(info.st_mode):
            raise NotReady("unsafe execution directory")
        seen.add(name)
    if seen != entries.keys():
        raise NotReady("execution layout mismatch")
    digest, _ = Packager.compute_content_hash(root)
    if "sha256:" + digest != execution["harbor_digest"]:
        raise NotReady("Harbor content hash mismatch")


def stage(directory: Path, bundle: Bundle, digest: str) -> Path:
    """Publish verified execution bytes by trusted digest under a private worker-owned directory."""
    if bundle.digest != digest:
        raise NotReady("transport digest mismatch")
    if directory.is_symlink():
        raise NotReady("unsafe staging directory")
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / digest.removeprefix("sha256:")
    try:
        if not target.exists() and not target.is_symlink():
            with TemporaryDirectory(dir=directory) as tmp:
                candidate = Path(tmp) / "task"
                manifest = stage_task(bundle.payload, digest, candidate)
                _verify(candidate, manifest["execution"])
                try:
                    candidate.rename(target)
                except OSError as exc:
                    if exc.errno not in (errno.EEXIST, errno.ENOTEMPTY):
                        raise
        _verify(target, bundle.manifest["execution"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise NotReady("cannot verify staged task") from exc
    return target


@dataclass(frozen=True)
class Result:
    task_id: str
    attempt: str
    trial_name: str
    rewards: dict[str, float | int] | None
    error: str | None


def initialize_worker(store: Store) -> None:
    initialize_submissions(store)
    with store.transaction() as db:
        install(db)
        db.execute("""
            CREATE TABLE IF NOT EXISTS scripted_results (
                attempt TEXT PRIMARY KEY REFERENCES task_leases(attempt),
                digest TEXT NOT NULL, payload BYTEA NOT NULL
            )
        """)


def read_results(service: Service, bearer: str, experiment: str) -> list[Result]:
    """Return only sealed results in M1c display order, including failed trials and zero rewards."""
    with service.authorized(bearer, role="reader", experiment=experiment) as (db, _):
        rows = db.execute(
            """
            SELECT t.task_id, l.attempt, l.result_digest, r.payload FROM submitted_tasks t
            JOIN task_leases l USING (task_id)
            LEFT JOIN scripted_results r ON r.attempt=l.attempt AND r.digest=l.result_digest
            WHERE t.experiment=%s AND t.state='finished' AND l.result_digest IS NOT NULL
            ORDER BY t.submission_order
        """,
            (experiment,),
        )
        results = []
        for task, attempt, digest, payload in rows:
            if payload is None or _digest(payload) != digest:
                raise ValueError("missing or damaged scripted result")
            result = Result(**json.loads(payload))
            if result.task_id != task or result.attempt != attempt:
                raise ValueError("scripted result identity mismatch")
            results.append(result)
        return results


def _timeout(run: dict[str, Any]) -> float:
    if run["model"] != "openai/scripted" or run["agent"] != "openhands":
        raise NotReady("only scripted OpenHands roots are enabled")
    options = run["options"]
    value = options.get("timeout_multiplier", 1)
    if options.keys() - {"timeout_multiplier"} or type(value) not in (int, float) or not 0 < value < math.inf:
        raise NotReady("unsupported scripted options")
    return float(value)


class WorkerLeases(Leases):
    """Keep the result write inside the trusted lease boundary."""

    def record(self, bearer: str, lease: Lease, payload: bytes) -> None:
        with self.writing(bearer, lease) as db:
            db.execute(
                "INSERT INTO scripted_results VALUES (%s,%s,%s)", (lease.attempt, _digest(payload), payload)
            )


class Worker:
    """One local slot for a trusted Run Store adapter and an operator-owned loopback script."""

    def __init__(
        self,
        service: Service,
        identity: Principal,
        credential: str,
        *,
        root: Path,
        cache: Cache,
        platform: str,
        scripted_url: str,
        reserve: Callable[[Task], AbstractAsyncContextManager[Reservation]],
        can_stage: Callable[[Session, Task], bool],
        guard: Admission,
    ) -> None:
        match = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})/v1", scripted_url)
        if not match or int(match[1]) > 65535:
            raise ValueError("expected a local scripted endpoint")
        self.session, self._token = service.login(credential)
        if identity.role != "worker" or self.session.principal != identity:
            raise Forbidden
        self._service = service
        self._root = root.resolve()
        self._cache = cache
        self._platform = platform
        self._url = scripted_url
        self._reserve = reserve
        self._can_stage = can_stage
        self._guard = guard
        self._slot = asyncio.Lock()

    def _poll(self, task_id: str | None) -> tuple[Task, Bundle] | None:
        experiment = self.session.principal.experiment
        with self._service.authorized(self._token, role="worker", experiment=experiment) as (db, worker):
            rows = db.execute(
                """
                SELECT task_id,digest,state,request_digest FROM submitted_tasks
                WHERE experiment=%s AND state='queued' AND (%s::text IS NULL OR task_id=%s)
                ORDER BY submission_order
            """,
                (experiment, task_id, task_id),
            )
            for row in rows:
                task = Task(experiment, *row)
                if self._can_stage(worker, task) is True:
                    try:
                        return task, read_input(db, experiment, task.task_id)
                    except ValueError as exc:
                        raise NotReady("stored bundle digest mismatch") from exc
        return None

    @asynccontextmanager
    async def _authority(self, task: Task, bundle: Bundle, hold: Reservation) -> AsyncIterator[WorkerLeases]:
        async with hold.admission(self.session, task, bundle, self._guard, ttl=HEARTBEAT_SECONDS) as admit:
            yield WorkerLeases(self._service, admit)

    async def run_once(self, task_id: str | None = None) -> Result | None:
        """Poll once. A busy slot, absent candidate or lost race returns None."""
        if self._slot.locked():
            return None
        async with self._slot:
            hint = self._poll(task_id)
            if hint is None:
                return None
            task, bundle = hint
            manifest = bundle.manifest
            if manifest["run"]["platform"] != self._platform:
                raise NotReady("worker platform mismatch")
            timeout = _timeout(manifest["run"])
            async with self._reserve(task) as hold:
                if hold.manager.cache is not self._cache:
                    raise NotReady("reservation belongs to a different cache")
                await hold.check()
                path = stage(self._root / "inputs", bundle, task.digest)
                for image in required_images(manifest):
                    await self._cache.prepare(image, policy=hold)
                async with self._authority(task, bundle, hold) as leases:
                    _verify(path, bundle.manifest["execution"])
                    sent = time.monotonic()
                    grant = leases.claim(self._token, task.experiment, task.task_id, uuid4().hex)
                if grant is None:
                    return None
                return await self._execute(task, bundle, path, hold, timeout, grant, sent)

    async def _trial(self, path: Path, name: str, timeout: float, bundle: Bundle, grant: Grant) -> Result:
        pool = self._cache.pool
        try:
            trial = await sprout.run(
                path,
                model="openai/scripted",
                agent="openhands",
                snapshots=bundle.manifest["run"]["snapshots"],
                trials_dir=self._root / "trials",
                trial_name=name,
                store=pool.store.path,
                podman_bin=pool.podman_bin,
                agent_env={"LLM_API_KEY": "scripted", "LLM_BASE_URL": self._url},
                timeout_multiplier=timeout,
            )
        except Exception as exc:
            return Result(grant.lease.task, grant.lease.attempt, name, None, type(exc).__name__)
        return Result(grant.lease.task, grant.lease.attempt, name, trial.rewards, trial.exception_type)

    async def _execute(
        self,
        task: Task,
        bundle: Bundle,
        path: Path,
        hold: Reservation,
        timeout: float,
        grant: Grant,
        sent: float,
    ) -> Result:
        loop = asyncio.get_running_loop()
        trial: asyncio.Task[Result] | None = None

        def stop() -> None:
            if trial is not None:
                loop.call_soon_threadsafe(trial.cancel)

        lease = grant.lease
        watch = Watchdog(grant, sent, stop)

        async def start() -> Result:
            name = "root-" + lease.attempt
            async with self._authority(task, bundle, hold) as leases:
                _verify(path, bundle.manifest["execution"])
                with leases.writing(self._token, lease):
                    pass
            if not watch.running():
                raise LeaseLost
            return await self._trial(path, name, timeout, bundle, grant)

        try:
            trial = asyncio.create_task(start())
            while not trial.done():
                done, _ = await asyncio.wait({trial}, timeout=HEARTBEAT_SECONDS)
                if done:
                    break
                async with self._authority(task, bundle, hold) as leases:
                    sent = time.monotonic()
                    grant = leases.renew(self._token, lease, grant.sequence + 1)
                if not watch.acknowledge(grant, sent):
                    raise LeaseLost
            if not watch.running():
                raise LeaseLost
            result = trial.result()
            payload = json.dumps(asdict(result), allow_nan=False, sort_keys=True).encode()
            digest = _digest(payload)
            async with self._authority(task, bundle, hold) as leases:
                leases.record(self._token, lease, payload)
            async with self._authority(task, bundle, hold) as leases:
                if not watch.running():
                    raise LeaseLost
                leases.finish(self._token, lease, digest)
            return result
        finally:
            watch.close()
            if trial is not None and not trial.done():
                trial.cancel()
                await asyncio.gather(trial, return_exceptions=True)
