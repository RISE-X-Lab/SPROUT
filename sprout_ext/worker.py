"""Local scripted and metered worker. Only trusted Run Store code handles database transactions."""

from __future__ import annotations

import asyncio
import errno
import hashlib
import hmac
import json
import math
import os
import re
import select
import signal
import socket
import stat
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager, contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from harbor.publisher.packager import Packager
from psycopg import Connection, OperationalError
from psycopg.types.json import Jsonb

import sprout
import sprout_ext.leases as authority
from sprout_ext.cache import Cache, required_images
from sprout_ext.capacity import Reservation
from sprout_ext.client import Task, initialize_submissions, read_input
from sprout_ext.inputs import Bundle, stage_task
from sprout_ext.leases import HEARTBEAT_SECONDS, Admission, Grant, Lease, LeaseLost, Leases, Watchdog, install
from sprout_ext.ledger import Denied, FundedLeases, Ledger, Units
from sprout_ext.service import Forbidden, Principal, Service, Session
from sprout_ext.store import Store

if TYPE_CHECKING:
    from sprout.gateway.routing import ModelRoute
    from sprout_ext.history import Parent
    from sprout_ext.runtime import Live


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
        live: Live | None = None,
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


@dataclass(frozen=True)
class Evidence:
    """Worker observation plus the verifier and TrialRun exception fields."""

    worker: str
    rewards: dict[str, float | int] | None
    exception_type: str | None = None
    exception_message: str | None = None
    log: str = ""

    def classify(self) -> str:
        if self.worker == "budget":
            return "budget"
        if self.worker == "configuration" or self.exception_type in {"ValueError", "ValidationError"}:
            return "configuration"
        if (
            self.worker == "infrastructure"
            and self.rewards is None
            and self.exception_type
            in {"ConnectionError", "OSError", "BrokenPipeError", "ConnectionResetError"}
        ):
            return "infrastructure"
        if (
            self.worker == "completed"
            and not self.exception_type
            and not self.exception_message
            and self.rewards
            and self.rewards.keys() == {"reward"}
            and type(self.rewards["reward"]) in (int, float)
            and self.rewards["reward"] in (0, 1)
        ):
            return "success" if self.rewards["reward"] else "unsuccessful"
        return "ambiguous"


def _state(db: Connection, task: str, state: str) -> None:
    db.execute("UPDATE submitted_tasks SET state=%s WHERE task_id=%s", (state, task))


def _frozen(db: Connection, task: Task) -> str | None:
    row = db.execute("SELECT request_body FROM submitted_tasks WHERE task_id=%s", (task.task_id,)).fetchone()
    if not row or _digest(row[0]) != task.request_digest:
        return None
    try:
        bundle = read_input(db, task.experiment, task.task_id)
    except (KeyError, ValueError):
        return None
    if json.loads(row[0])["digest"] != bundle.digest:
        return None
    return task.request_digest


class Recovery(FundedLeases):
    """Opt-in funded worker. The trusted admission predicate holds any required local input proof."""

    def __init__(
        self,
        service: Service,
        admit: Admission,
        ledger: Ledger,
        ceiling: Callable[[Lease], Units],
        *,
        parent: Callable[[Connection, Session, Task], str | None],
    ):
        super().__init__(service, admit, ledger, ceiling)
        self._parent = parent

    def _pull(
        self,
        db: Connection,
        session: Session,
        bearer: str,
        current: Task,
        request_id: str,
        generation: int,
        *,
        replay: bool,
    ) -> Grant | None:
        frozen = _frozen(db, current)
        if frozen is None:
            return None
        parent = self._parent(db, session, current)
        if generation > 1 or replay:
            previous = db.execute(
                """SELECT frozen,parent FROM task_leases WHERE task_id=%s
                                   ORDER BY generation DESC LIMIT 1""",
                (current.task_id,),
            ).fetchone()
            if previous != (frozen, parent):
                return None
        grant = super()._pull(db, session, bearer, current, request_id, generation, replay=replay)
        if grant and not replay:
            db.execute(
                "UPDATE task_leases SET frozen=%s,parent=%s WHERE attempt=%s",
                (frozen, parent, grant.lease.attempt),
            )
        return grant

    def _close_hold(self, db: Connection, attempt: str) -> None:
        self.book._lock(db)
        db.execute(
            """UPDATE ledger_attempts SET closed=TRUE,hold=NULL
                      WHERE attempt=%s AND account=%s""",
            (attempt, self.book.account),
        )

    def reclaim(self, bearer: str, experiment: str, task: str, request_id: str) -> Grant | None:
        """One pull after expiry or acknowledged shutdown. Never advance on a worker timestamp."""
        if not request_id.strip():
            raise ValueError("missing pull identity")
        with self._service.authorized(bearer, role="worker", experiment=experiment) as (db, session):
            current = authority._lock(db, experiment, task)
            if not current or current.state not in ("leased", "held", "cancelling"):
                return None
            row = db.execute(
                """
                SELECT l.generation,l.attempt,l.expires_at,l.cause,a.account
                FROM task_leases l LEFT JOIN ledger_attempts a USING(attempt)
                WHERE l.task_id=%s ORDER BY generation DESC LIMIT 1
                """,
                (task,),
            ).fetchone()
            if not row or row[4] != self.book.account:
                return None
            generation, attempt, expiry, cause, _ = row
            if cause not in (None, "infrastructure", "expired"):
                return None
            if authority._now(db) < expiry:
                if cause is None and current.state == "leased":
                    return self._pull(db, session, bearer, current, request_id, generation, replay=True)
                return None
            if current.state == "cancelling":
                authority._finish_cancel(db, task)
                return None
            db.execute("UPDATE task_leases SET cause=coalesce(cause,'expired') WHERE attempt=%s", (attempt,))
            self._close_hold(db, attempt)
            if generation >= 3:
                _state(db, task, "exhausted")
                return None
            _state(db, task, "held")
            if db.execute(
                """SELECT 1 FROM task_leases WHERE experiment=%s AND subject=%s
                AND epoch=%s AND request_id=%s""",
                (experiment, session.principal.subject, session.epoch, request_id),
            ).fetchone():
                return None
            try:
                with db.transaction():
                    return self._pull(db, session, bearer, current, request_id, generation + 1, replay=False)
            except Denied:
                _state(db, task, "budget_exhausted")
                return None

    def report(
        self,
        bearer: str,
        lease: Lease,
        evidence: Evidence,
        *,
        handback: bool = False,
        archive_only: bool = False,
        stop: dict[str, Any] | None = None,
    ) -> str:
        """Trusted stop reports and terminal output share the same serialization point as renewal."""
        data = asdict(evidence)
        digest = _digest(json.dumps(data, sort_keys=True, allow_nan=False).encode())
        with self._service.authorized(bearer, role="worker", experiment=lease.experiment) as (db, session):
            task = authority._lock(db, lease.experiment, lease.task)
            row = db.execute(
                """
                SELECT l.token_hash,l.epoch,l.expires_at,l.cause,l.evidence,l.result_digest
                FROM task_leases l JOIN ledger_attempts a USING(attempt)
                WHERE l.task_id=%s AND l.generation=%s AND l.attempt=%s AND l.subject=%s AND a.account=%s
                """,
                (lease.task, lease.generation, lease.attempt, session.principal.subject, self.book.account),
            ).fetchone()
            if not task or not row or not hmac.compare_digest(row[0], authority._hash(lease.token)):
                raise LeaseLost
            _, epoch, expiry, cause, original, result = row
            if cause and original == data:
                return str(cause)
            if (
                archive_only
                or cause
                or result
                or task.state != "leased"
                or epoch != session.epoch
                or self._admit(db, session, task) is not True
                or authority._now(db) >= expiry
            ):
                db.execute(
                    """INSERT INTO late_outputs VALUES (%s,%s,%s) ON CONFLICT DO NOTHING""",
                    (lease.attempt, digest, Jsonb(data)),
                )
                if archive_only and not cause and not result and epoch == session.epoch and stop is not None:
                    db.execute(
                        "UPDATE task_leases SET stop=%s WHERE attempt=%s", (Jsonb(stop), lease.attempt)
                    )
                    if task.state == "leased":
                        _state(db, lease.task, "held" if stop.get("confirmed") else "blocked")
                return "late"
            cause = evidence.classify()
            if stop is not None and stop.get("confirmed") is not True:
                cause = "cleanup_uncertain"
            if cause in ("success", "unsuccessful"):
                output = Result(lease.task, lease.attempt, "root-" + lease.attempt, evidence.rewards, None)
                payload = json.dumps(asdict(output), sort_keys=True, allow_nan=False).encode()
                result = _digest(payload)
                db.execute("INSERT INTO scripted_results VALUES (%s,%s,%s)", (lease.attempt, result, payload))
                state = "finished"
            elif cause == "infrastructure":
                state = "held" if lease.generation < 3 else "exhausted"
            elif cause == "budget":
                state = "budget_exhausted"
            else:
                state = "blocked"
            self._close_hold(db, lease.attempt)
            now = authority._now(db)
            if now >= expiry:
                raise LeaseLost
            db.execute(
                """UPDATE task_leases SET cause=%s,evidence=%s,stop=%s,result_digest=%s,
                       expires_at=%s WHERE attempt=%s""",
                (cause, Jsonb(data), Jsonb(stop), result, now if handback else expiry, lease.attempt),
            )
            _state(db, lease.task, state)
            return str(cause)

    def counts(self, bearer: str, experiment: str) -> dict[str, int]:
        """Count closed attempts by cause across the experiment, excluding archived duplicates."""
        with self._service.authorized(bearer, role="reader", experiment=experiment) as (db, _):
            return dict(
                db.execute(
                    """SELECT cause,count(*) FROM task_leases
                WHERE experiment=%s AND cause IS NOT NULL GROUP BY cause""",
                    (experiment,),
                ).fetchall()
            )

    def attempts(self, bearer: str, experiment: str, task: str) -> list[dict[str, Any]]:
        """Reader view, without lease credentials."""
        with self._service.authorized(bearer, role="reader", experiment=experiment) as (db, _):
            rows = db.execute(
                """SELECT generation,attempt,parent,cause,evidence,stop,
                ARRAY(SELECT payload FROM late_outputs o WHERE o.attempt=l.attempt ORDER BY digest)
                FROM task_leases l WHERE task_id=%s AND experiment=%s ORDER BY generation""",
                (task, experiment),
            )
            fields = ("generation", "attempt", "parent", "cause", "evidence", "stop", "late")
            return [dict(zip(fields, row, strict=True)) for row in rows]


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
                [sys.executable, "-c", f"from sprout_ext.worker import _supervise; _supervise({fd})"],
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
