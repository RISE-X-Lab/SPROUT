"""Run one requested search through the trusted single-worker adapter."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import astuple, dataclass, field
from pathlib import Path
from socketserver import ThreadingMixIn
from threading import Lock, Thread
from typing import Any
from uuid import uuid4
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer

from psycopg import Connection

from sprout._run.events import GATEWAY_RAW
from sprout.gateway.routing import ModelRoute
from sprout_ext.capacity import Reservation
from sprout_ext.client import Task
from sprout_ext.history import History, Parent, RecordID, Stream, Uploader, Withheld
from sprout_ext.inputs import Bundle
from sprout_ext.leases import HEARTBEAT_SECONDS, Grant, LeaseLost, Watchdog, _lock
from sprout_ext.ledger import Units
from sprout_ext.meter import Meter, upstream_url
from sprout_ext.parents import Local, Parents
from sprout_ext.policy import Locate
from sprout_ext.sampling import Request, Sampling, bind_call
from sprout_ext.search import Searches
from sprout_ext.service import Forbidden, Service
from sprout_ext.worker import Evidence, NotReady, Recovery, Result, Worker, _verify


def cancel(service: Service, bearer: str, experiment: str, task: str) -> bool:
    """Cancel only the submitter’s own work. Serialize with claim, finish and transport handoff."""
    with service.authorized(bearer, role="submitter", experiment=experiment) as (db, session):
        current = _lock(db, experiment, task)
        if (
            not current
            or not db.execute(
                "SELECT 1 FROM submitted_tasks WHERE task_id=%s AND subject=%s",
                (task, session.principal.subject),
            ).fetchone()
        ):
            raise Forbidden
        if current.state in ("cancelling", "cancelled"):
            return True
        if current.state not in ("queued", "leased", "held"):
            return False
        state = "cancelling" if current.state == "leased" else "cancelled"
        db.execute("UPDATE submitted_tasks SET state=%s WHERE task_id=%s", (state, task))
        return True


class _Server(ThreadingMixIn, WSGIServer):
    # Closing admission must not wait for an in-flight response. Its reservation survives.
    daemon_threads = True


class _Quiet(WSGIRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        pass


@dataclass(frozen=True)
class Live:
    """Trusted operator configuration for one request. Bounds are per call, not a budget grant."""

    scope: Request
    reader: str = field(repr=False)
    upstream: str
    ceiling: Units
    provider_key: str | None = field(default=None, repr=False)
    token_evidence: bool = False
    parents: Parents | None = None
    local: Local | None = None
    branches: dict[str, str] = field(default_factory=dict)
    insertion: Locate | None = None

    def __post_init__(self) -> None:
        upstream_url(self.upstream, self.provider_key)

    def publish(self, service: Service) -> int:
        """Also revisit pending deliveries after a restart, even on an idle poll."""
        return Sampling(service, self.scope, scoped=True).publish(self.reader)

    def requested(self, db: Connection, task: Task) -> bool:
        return bool(
            db.execute(
                """SELECT 1 FROM sample_requests q
            JOIN search_tasks s ON s.task_id=q.task AND s.owner=q.search
            WHERE (q.experiment,q.search,q.consumer,q.request,q.task)=(%s,%s,%s,%s,%s)""",
                (*astuple(self.scope), task.task_id),
            ).fetchone()
        )

    @asynccontextmanager
    async def _pin(self, worker: Worker, task: Task) -> AsyncIterator[Parent | None]:
        with worker._service.authorized(worker._token, role="worker", experiment=self.scope.experiment) as (
            db,
            _,
        ):
            edge = db.execute(
                "SELECT parent,step FROM search_tasks WHERE task_id=%s AND owner=%s",
                (task.task_id, self.scope.search),
            ).fetchone()
        if not edge:
            raise Forbidden
        if not edge[0]:
            yield None
            return
        branch = self.branches.get(task.task_id)
        parents, local = self.parents, self.local
        if (
            not branch
            or not parents
            or not local
            or local.store != worker._cache.pool.store.path
            or local.root != worker._root
            or parents.service is not worker._service
            or parents.worker != worker.session.principal
        ):
            raise NotReady("missing local parent binding")
        report = parents.describe(self.reader, branch)
        parent = report.parent
        if (parent.attempt, parent.step, parent.bundle) != (*edge, task.digest):
            raise NotReady("wrong parent")
        version = report.status.version
        if report.status.state == "waiting_for_parent":
            if not await parents.prove(worker._token, branch, version, local):
                raise NotReady("waiting for parent proof")
        async with parents.pinned(worker._token, branch, version, local) as target:
            yield Parent(target.trial, Stream(parent.attempt, parent.run), target.step)

    @contextmanager
    def _gateway(
        self, api: Recovery, token: str, grant: Grant, calls: dict[str, str]
    ) -> Iterator[ModelRoute]:
        lock = Lock()

        def remember(identifier: str, call: str) -> None:
            # Never guess the occurrence by arrival order, even on a same-step retry.
            with lock:
                calls[identifier] = call if identifier not in calls else ""

        with _Server(("127.0.0.1", 0), _Quiet) as server:
            meter = Meter(
                api,
                base_url=f"http://127.0.0.1:{server.server_port}",
                upstream=self.upstream,
                provider_key=self.provider_key,
                bounds=lambda _: self.ceiling,
                token_evidence=self.token_evidence,
                default_max_tokens=self.ceiling["output"],
                on_completion=remember,
                insertion=self.insertion,
                mount=False,
                read_timeout=900,
            )
            server.set_app(meter)
            with meter.gateway(token, grant.lease) as route:
                thread = Thread(target=server.serve_forever, args=(0.05,), daemon=True)
                thread.start()
                try:
                    yield route
                finally:
                    server.shutdown()
                    thread.join()

    async def execute(
        self, worker: Worker, task: Task, bundle: Bundle, path: Path, hold: Reservation, timeout: float
    ) -> Result | None:
        service, token = worker._service, worker._token
        search = Searches(service, task.experiment)
        async with self._pin(worker, task) as parent:
            async with hold.admission(
                worker.session, task, bundle, worker._guard, ttl=HEARTBEAT_SECONDS
            ) as admit:
                _verify(path, bundle.manifest["execution"])
                sent = time.monotonic()
                grant = search.recovery(self.scope.search, admit, lambda _: self.ceiling).claim(
                    token, task.experiment, task.task_id, uuid4().hex
                )
            if grant is None:
                return None
            api = search.recovery(
                self.scope.search,
                lambda db, session, current: hold.eligible and worker._guard(db, session, current),
                lambda _: self.ceiling,
            )
            try:
                answer = await self._monitor(
                    worker, task, bundle, path, timeout, hold, api, grant, sent, parent
                )
            except LeaseLost:
                with service.authorized(token, role="worker", experiment=task.experiment) as (db, _):
                    current = _lock(db, task.experiment, task.task_id)
                    if (
                        not current
                        or current.state != "cancelling"
                        or not db.execute(
                            """SELECT 1 FROM task_leases WHERE task_id=%s AND attempt=%s AND cause IS NULL
                        AND result_digest IS NULL AND epoch=%s""",
                            (task.task_id, grant.lease.attempt, worker.session.epoch),
                        ).fetchone()
                    ):
                        raise
                    api._close_hold(db, grant.lease.attempt)
                    db.execute(
                        "UPDATE task_leases SET cause='cancelled' WHERE attempt=%s", (grant.lease.attempt,)
                    )
                    db.execute(
                        "UPDATE submitted_tasks SET state='cancelled' WHERE task_id=%s", (task.task_id,)
                    )
                return None
            self.publish(service)
            return answer

    async def _monitor(
        self,
        worker: Worker,
        task: Task,
        bundle: Bundle,
        path: Path,
        timeout: float,
        hold: Reservation,
        api: Recovery,
        grant: Grant,
        sent: float,
        parent: Parent | None,
    ) -> Result:
        lease = grant.lease
        token = worker._token
        loop = asyncio.get_running_loop()
        name = "root-" + lease.attempt
        trials = worker._root / "trials"
        journal = trials / name / "agent" / "trajectory.jsonl"
        history = History(worker._service, task.experiment)
        calls: dict[str, str] = {}
        upload: Uploader | None = None
        trial: asyncio.Task[Result] | None = None

        def stop() -> None:
            if trial and not trial.done():
                loop.call_soon_threadsafe(trial.cancel)

        def sync(closed: bool) -> None:
            nonlocal upload
            if upload is None:
                if not journal.exists() and not closed:
                    return
                with journal.open("rb") as source:
                    line = source.readline()
                if not closed and not line.endswith(b"\n"):
                    return
                stream = history.register(api, token, lease, json.loads(line)["run_id"])
                upload = Uploader(history, stream, journal, worker._root / "pins", parent)
            upload.sync(token, closed=closed)
            if closed:
                view = history.read(self.reader, upload.stream)
                if view.issues:
                    raise Withheld("incomplete journal")
                for event in view.events:
                    if event["type"] == GATEWAY_RAW and event["status"] == "inserted":
                        identifier = event["response"]["id"]
                        if identifier in calls:
                            raise Withheld("ambiguous insertion")
                        local_call = uuid4().hex
                        api.inserted(token, lease, local_call)
                        calls[identifier] = local_call
                with api.writing(token, lease) as db:
                    for event in view.events:
                        if event["type"] == GATEWAY_RAW:
                            response = event["response"]
                            call = calls.get(response.get("id", "")) if isinstance(response, dict) else None
                            if not call:
                                raise Withheld("unmatched completion")
                            bind_call(db, RecordID(upload.stream, event["seq"]), call)

        watch = Watchdog(grant, sent, stop)
        api._handoff = watch._handoff
        try:
            with self._gateway(api, token, grant, calls) as route:
                _verify(path, bundle.manifest["execution"])
                with api.writing(token, lease):
                    if not watch.running():
                        raise LeaseLost
                trial = asyncio.create_task(
                    worker._trial(path, name, timeout, bundle, grant, route=route, parent=parent)
                )
                try:
                    while not trial.done():
                        await asyncio.wait({trial}, timeout=0.25)
                        with api.writing(token, lease):
                            pass
                        if time.monotonic() - sent >= HEARTBEAT_SECONDS:
                            async with hold.admission(
                                worker.session, task, bundle, worker._guard, ttl=HEARTBEAT_SECONDS
                            ) as admit:
                                fresh = Searches(worker._service, task.experiment).recovery(
                                    self.scope.search, admit, lambda _: self.ceiling
                                )
                                sent = time.monotonic()
                                grant = fresh.renew(token, lease, grant.sequence + 1)
                            if not watch.acknowledge(grant, sent):
                                raise LeaseLost
                        if (
                            not trial.done()
                            and journal.exists()
                            and (not upload or journal.stat().st_size > upload.offset)
                        ):
                            sync(False)
                    if not watch.running():
                        raise LeaseLost
                    answer = trial.result()
                    if not answer.error:
                        try:
                            sync(True)
                        except (Withheld, ValueError, OSError) as exc:
                            answer = Result(lease.task, lease.attempt, name, None, type(exc).__name__)
                    elif journal.exists():
                        sync(False)
                finally:
                    watch.close()
                    if not trial.done():
                        trial.cancel()
                        await asyncio.gather(trial, return_exceptions=True)
                    if (
                        upload
                        and upload.pin.exists()
                        and journal.exists()
                        and journal.stat().st_size > upload.offset
                    ):
                        upload.sync(token)
            async with hold.admission(
                worker.session, task, bundle, worker._guard, ttl=HEARTBEAT_SECONDS
            ) as admit:
                final = Searches(worker._service, task.experiment).recovery(
                    self.scope.search, admit, lambda _: self.ceiling
                )
                outcome = final.report(token, lease, Evidence("completed", answer.rewards, answer.error))
            if outcome == "late":
                raise LeaseLost
            return answer
        finally:
            watch.close()
