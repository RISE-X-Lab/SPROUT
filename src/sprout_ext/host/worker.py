"""Local scripted and metered worker. Only trusted Run Store code handles database transactions."""

from __future__ import annotations

import asyncio
import errno
import json
import math
import os
import re
import select
import signal
import socket
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager, contextmanager
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from psycopg import Connection, OperationalError

import sprout
from sprout_ext.coord.leases import (
    HEARTBEAT_SECONDS,
    Admission,
    Grant,
    Lease,
    LeaseLost,
    Leases,
    Watchdog,
    install,
)
from sprout_ext.coord.ledger import FundedLeases
from sprout_ext.coord.service import Forbidden, Principal, Service, Session
from sprout_ext.coord.store import Store
from sprout_ext.core.contracts import Evidence as Evidence
from sprout_ext.core.contracts import (
    LiveRunner,
    Task,
    initialize_submissions,
    read_input,
)
from sprout_ext.core.contracts import NotReady as NotReady
from sprout_ext.core.contracts import Result as Result
from sprout_ext.core.contracts import sha256_digest as _digest
from sprout_ext.core.contracts import verify_execution_tree as _verify
from sprout_ext.core.recovery import Recovery as Recovery
from sprout_ext.core.schema import ensure_results
from sprout_ext.host.cache import Cache, required_images
from sprout_ext.host.capacity import Reservation
from sprout_ext.host.inputs import Bundle, stage_task

if TYPE_CHECKING:
    from sprout.gateway.routing import ModelRoute
    from sprout_ext.rl.history import Parent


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


def initialize_worker(store: Store) -> None:
    initialize_submissions(store)
    with store.transaction() as db:
        install(db)
        ensure_results(db)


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
    if run["agent"] not in {"openhands", "mini-swe-agent"}:
        raise NotReady("unsupported agent")
    options = run["options"]
    value = options.get("timeout_multiplier", 1)
    if options.keys() - {"timeout_multiplier"} or type(value) not in (int, float) or not 0 < value < math.inf:
        raise NotReady("unsupported options")
    return float(value)


def agent_env(bundle: Bundle, url: str, key: str) -> dict[str, str]:
    if bundle.manifest["run"]["agent"] == "mini-swe-agent":
        return {"OPENAI_API_KEY": key, "OPENAI_BASE_URL": url}
    return {"LLM_API_KEY": key, "LLM_BASE_URL": url}


class WorkerLeases(Leases):
    """Keep the result write inside the trusted lease boundary."""

    def record(self, bearer: str, lease: Lease, payload: bytes) -> None:
        with self.writing(bearer, lease) as db:
            db.execute(
                "INSERT INTO scripted_results VALUES (%s,%s,%s)", (lease.attempt, _digest(payload), payload)
            )


class Worker:
    """Bounded local slots sharing one authenticated worker session."""

    def __init__(
        self,
        service: Service,
        identity: Principal,
        credential: str,
        *,
        root: Path,
        cache: Cache,
        platform: str,
        slots: int = 1,
        scripted_url: str = "",
        live: LiveRunner | None = None,
        reserve: Callable[[Task], AbstractAsyncContextManager[Reservation]],
        can_stage: Callable[[Session, Task], bool],
        guard: Admission,
    ) -> None:
        match = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})/v1", scripted_url)
        if type(slots) is not int or slots < 1:
            raise ValueError("expected positive slot count")
        self._live = live
        if live is None and (not match or int(match[1]) > 65535):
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
        self._slot = asyncio.Semaphore(slots)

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
                if self._live and not self._live.requested(db, task):
                    continue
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
            if self._live:
                self._live.publish(self._service)
            hint = self._poll(task_id)
            if hint is None:
                return None
            task, bundle = hint
            manifest = bundle.manifest
            if manifest["run"]["platform"] != self._platform:
                raise NotReady("worker platform mismatch")
            timeout = _timeout(manifest["run"])
            if not self._live and manifest["run"]["model"] != "openai/scripted":
                raise NotReady("model requires a metered worker")
            async with self._reserve(task) as hold:
                if hold.manager.cache is not self._cache:
                    raise NotReady("reservation belongs to a different cache")
                await hold.check()
                path = stage(self._root / "inputs", bundle, task.digest)
                for image in required_images(manifest):
                    await self._cache.prepare(image, policy=hold)
                if self._live:
                    return await self._live.execute(self, task, bundle, path, hold, timeout)
                async with self._authority(task, bundle, hold) as leases:
                    _verify(path, bundle.manifest["execution"])
                    sent = time.monotonic()
                    grant = leases.claim(self._token, task.experiment, task.task_id, uuid4().hex)
                if grant is None:
                    return None
                return await self._execute(task, bundle, path, hold, timeout, grant, sent)

    async def _trial(
        self,
        path: Path,
        name: str,
        timeout: float,
        bundle: Bundle,
        grant: Grant,
        *,
        route: ModelRoute | None = None,
        parent: Parent | None = None,
    ) -> Result:
        pool = self._cache.pool
        run = bundle.manifest["run"]
        url, key = (route.base_url + "/v1", route.resolve_key()) if route else (self._url, "scripted")
        if not key:
            raise NotReady("missing gateway credential")
        options: dict[str, Any] = dict(
            model=run["model"],
            snapshots=run["snapshots"],
            trials_dir=self._root / "trials",
            trial_name=name,
            store=pool.store.path,
            podman_bin=pool.podman_bin,
            agent_env=agent_env(bundle, url, key),
        )
        try:
            if parent:
                trial = await sprout.resume(parent.trial, step=parent.step, **options)
            else:
                trial = await sprout.run(path, agent=run["agent"], timeout_multiplier=timeout, **options)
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


def _signal_group(pid: int, sig: int) -> bool:
    try:
        os.killpg(pid, sig)
        return True
    except ProcessLookupError:
        return False


def _shutdown(child: subprocess.Popen[bytes], path: Path, cleanup: list[str]) -> dict[str, Any]:
    """Bound both group shutdown and the trusted stop-and-verify command inside the 60 s margin."""
    record: dict[str, Any] = {"started_at": time.monotonic(), "forced": False, "confirmed": False}
    try:
        _signal_group(child.pid, signal.SIGTERM)
        for sig, grace in [(signal.SIGTERM, 1), (signal.SIGKILL, 4)]:
            if sig == signal.SIGKILL:
                record["forced"] = _signal_group(child.pid, sig)
            end = time.monotonic() + grace
            while time.monotonic() < end:
                child.poll()
                if not _signal_group(child.pid, 0):
                    record["group_at"] = time.monotonic()
                    break
                time.sleep(0.02)
            if "group_at" in record:
                break
    except OSError:
        pass
    try:
        with (path / "cleanup.log").open("wb") as log:
            command = subprocess.Popen(cleanup, cwd=path, start_new_session=True, stdout=log, stderr=log)
            try:
                if command.wait(timeout=30) == 0:
                    record["containers_at"] = time.monotonic()
            except subprocess.TimeoutExpired:
                _signal_group(command.pid, signal.SIGKILL)
                command.wait(timeout=2)
    except (OSError, subprocess.TimeoutExpired):
        pass
    record["confirmed"] = "group_at" in record and "containers_at" in record
    return record


def _supervise(fd: int) -> None:
    """Independent process. EOF includes worker death. Never inherit the control socket into a trial."""
    with socket.socket(fileno=fd) as control:
        message = control.recv(65536)
        if not message:
            return
        directory, argv, cleanup, deadline = json.loads(message)
        path = Path(directory)
        if time.monotonic() >= deadline or (
            select.select([control], [], [], 0)[0] and not control.recv(1, socket.MSG_PEEK)
        ):
            return
        with (path / "trial.log").open("wb") as log:
            child = subprocess.Popen(argv, cwd=path, start_new_session=True, stdout=log, stderr=log)
            try:
                while child.poll() is None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    if select.select([control], [], [], min(0.1, remaining))[0]:
                        packet = control.recv(128)
                        if not packet or time.monotonic() >= deadline:
                            break
                        deadline = float(packet)
            finally:
                timed_out = time.monotonic() >= deadline
                record = _shutdown(child, path, cleanup)
                record["timed_out"] = timed_out
                tmp = path / "stop.tmp"
                tmp.write_text(json.dumps(record))
                tmp.replace(path / "stop.json")


class Isolation:
    """Run one operator-supplied command with a separate supervisor and a bounded cleanup command."""

    def __init__(self, grant: Grant, sent: float, root: Path, command: list[str], cleanup: list[str]):
        if not command or not cleanup or not re.fullmatch("[a-zA-Z0-9_-]+", grant.lease.attempt):
            raise ValueError("missing command or unsafe attempt")
        self.lease = grant.lease
        self.path = root.resolve() / ("root-" + self.lease.attempt)
        self.path.mkdir(parents=True, exist_ok=False)
        self._control, remote = socket.socketpair(type=socket.SOCK_SEQPACKET)
        self._lock = Lock()
        self._sequence = grant.sequence
        with remote:
            fd = remote.fileno()
            self._process = subprocess.Popen(
                [sys.executable, "-c", f"from sprout_ext.host.worker import _supervise; _supervise({fd})"],
                pass_fds=(fd,),
                start_new_session=True,
                stdin=subprocess.DEVNULL,
            )
        try:
            self._watch = Watchdog(grant, sent, self._control.close)
            self._control.sendall(json.dumps([str(self.path), command, cleanup, self.deadline]).encode())
        except BaseException:
            self._control.close()
            self._process.wait(timeout=40)
            raise

    @property
    def deadline(self) -> float:
        return self._watch.deadline

    def allowed(self) -> bool:
        return (
            self._watch.running() and self._process.poll() is None and not (self.path / "stop.json").exists()
        )

    def dispatch(self, api: Recovery) -> FundedLeases:
        """Supply this per-attempt authority to Meter so isolation also fences its final handoff."""

        def admitted(db: Connection, session: Session, task: Task) -> bool:
            return (
                task.task_id == self.lease.task
                and api._admit(db, session, task)
                and self.allowed()
                and db.execute(
                    """SELECT 1 FROM task_leases WHERE attempt=%s
                AND cause IS NULL AND result_digest IS NULL""",
                    (self.lease.attempt,),
                ).fetchone()
                is not None
            )

        @contextmanager
        def handoff() -> Iterator[None]:
            if not self.allowed():
                raise LeaseLost
            with self._watch._handoff():
                yield

        scoped = FundedLeases(api._service, admitted, api.book, api.ceiling)
        scoped._handoff = handoff
        return scoped

    def acknowledge(self, grant: Grant, sent: float) -> bool:
        with self._lock:
            if not self._watch.acknowledge(grant, sent):
                return False
            self._sequence = grant.sequence
            try:
                self._control.sendall(str(self.deadline).encode())
            except OSError:
                # A normal exit can finish during the renewal round trip.
                if not (self.path / "stop.json").exists():
                    self._watch.lost()
                return False
            return True

    def heartbeat(self, api: Recovery, bearer: str) -> bool:
        """Call every HEARTBEAT_SECONDS. Repeat an unanswered sequence without inventing extra time."""
        if not self.allowed():
            return False
        sent = time.monotonic()
        try:
            grant = api.renew(bearer, self.lease, self._sequence + 1)
        except (TimeoutError, ConnectionError, OperationalError):
            return False
        except Exception:
            self.stop()
            raise
        return self.acknowledge(grant, sent)

    def monitor(self, api: Recovery, bearer: str) -> dict[str, Any]:
        """Wait for a supervised command while the independent deadline covers stalled renewals."""
        while self.allowed():
            try:
                self._process.wait(timeout=HEARTBEAT_SECONDS)
            except subprocess.TimeoutExpired:
                self.heartbeat(api, bearer)
        return self._receipt()

    def stop(self) -> dict[str, Any]:
        self._watch.lost()
        return self._receipt()

    def _receipt(self) -> dict[str, Any]:
        try:
            self._process.wait(timeout=40)
            record: dict[str, Any] = json.loads((self.path / "stop.json").read_text())
            return record
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return {"confirmed": False}

    def complete(self, api: Recovery, bearer: str, evidence: Evidence) -> str:
        live = self._watch.running()
        stop = self.stop()
        return api.report(
            bearer,
            self.lease,
            evidence,
            handback=stop["confirmed"],
            stop=stop,
            archive_only=not live or stop.get("timed_out", False) or time.monotonic() >= self.deadline,
        )
