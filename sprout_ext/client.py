"""Durable root submissions. Only the Run Store process handles PostgreSQL connections."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, astuple, dataclass
from http import HTTPStatus
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any
from uuid import uuid4
from wsgiref.types import StartResponse, WSGIEnvironment

import httpx
from psycopg import Connection, OperationalError

from sprout_ext.inputs import Bundle, stage_task
from sprout_ext.service import Forbidden, Service, Strategy, StrategyAccess, Unauthorized
from sprout_ext.store import Store

if TYPE_CHECKING:
    from sprout_ext.sampling import Request


@dataclass(frozen=True)
class Task:
    experiment: str
    task_id: str
    digest: str
    state: str
    request_digest: str


@dataclass(frozen=True)
class RootOptions:
    """Frozen search label and requested outputs. These fields grant no authority to run or spend."""

    search: str | None = None
    generated_logprobs: bool = False
    prefill: bool = False

    def __post_init__(self) -> None:
        if self.search is not None and (not isinstance(self.search, str) or not self.search.strip()):
            raise ValueError("invalid search")
        if type(self.generated_logprobs) is not bool or type(self.prefill) is not bool:
            raise ValueError("invalid output requirements")


class SubmissionConflict(Exception):
    """The same caller already used this key for another input in this experiment."""


def initialize_submissions(store: Store) -> None:
    """Install once at Run Store startup, alongside Service."""
    with store.transaction() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS input_bundles (
                digest TEXT PRIMARY KEY NOT NULL, payload BYTEA NOT NULL
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS submitted_tasks (
                submission_order BIGINT GENERATED ALWAYS AS IDENTITY UNIQUE,
                request_body BYTEA NOT NULL, request_digest TEXT NOT NULL,
                task_id TEXT PRIMARY KEY NOT NULL, experiment TEXT NOT NULL,
                subject TEXT NOT NULL, submission_key TEXT NOT NULL,
                digest TEXT NOT NULL REFERENCES input_bundles(digest),
                state TEXT NOT NULL DEFAULT 'queued',
                UNIQUE (experiment, subject, submission_key)
            )
        """)


_MAX_BODY = 32 * 1024 * 1024


def _verify(bundle: Bundle, digest: str) -> None:
    try:
        document = json.loads(bundle.payload)
        entries = document["manifest"]["source"]["entries"]
        blobs = document["blobs"]
        size = sum(len(blobs[e["digest"]]) for e in entries.values() if "digest" in e)
    except (KeyError, TypeError, AttributeError, IndexError) as exc:
        raise ValueError("invalid task bundle") from exc
    if size > _MAX_BODY:
        raise ValueError("expanded input too large")
    with TemporaryDirectory() as tmp:
        stage_task(bundle.payload, digest, Path(tmp) / "verified")


def submit(
    service: Service,
    token: str,
    experiment: str,
    key: str,
    bundle: Bundle,
    *,
    options: RootOptions = RootOptions(),
) -> Task:
    """Verify outside the write transaction. Publish or recover one task under the authenticated key."""
    if not key.strip():
        raise ValueError("missing submission key")
    digest = bundle.digest
    with service.authorized(token, role="submitter", experiment=experiment) as (_, session):
        subject = session.principal.subject
    _verify(bundle, digest)
    with service.authorized(token, role="submitter", experiment=experiment) as (db, current):
        if current != session:
            raise Unauthorized
        return _insert(db, experiment, subject, key, bundle, options)


def _insert(
    db: Connection, experiment: str, subject: str, key: str, bundle: Bundle, options: RootOptions
) -> Task:
    digest = bundle.digest
    request = json.dumps(
        dict(experiment=experiment, subject=subject, key=key, digest=digest, parent=None, **asdict(options)),
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    request_digest = "sha256:" + hashlib.sha256(request).hexdigest()
    identity = experiment, subject, key
    db.execute(
        "INSERT INTO input_bundles (digest, payload) VALUES (%s, %s) ON CONFLICT (digest) DO NOTHING",
        (digest, bundle.payload),
    )
    db.execute(
        """INSERT INTO submitted_tasks
           (task_id, experiment, subject, submission_key, digest, request_body, request_digest)
           VALUES (%s, %s, %s, %s, %s, %s, %s)
           ON CONFLICT (experiment, subject, submission_key) DO NOTHING""",
        (uuid4().hex, *identity, digest, request, request_digest),
    )
    row = db.execute(
        """SELECT task_id, digest, state, request_digest FROM submitted_tasks
           WHERE experiment=%s AND subject=%s AND submission_key=%s FOR SHARE""",
        identity,
    ).fetchone()
    assert row is not None
    task = Task(experiment, *row)
    if task.request_digest != request_digest or task.digest != digest:
        raise SubmissionConflict
    return task


def reopen(service: Service, token: str, experiment: str) -> list[Task]:
    """Return the experiment's tasks in submission order, with their current states."""
    with service.authorized(token, role="reader", experiment=experiment) as (db, _):
        rows = db.execute(
            """SELECT task_id, digest, state, request_digest FROM submitted_tasks
               WHERE experiment=%s ORDER BY submission_order""",
            (experiment,),
        )
        return [Task(experiment, *row) for row in rows]


def read_input(db: Connection, experiment: str, task_id: str) -> Bundle:
    """Server only. Call inside an authorized transaction after checking the caller's task access."""
    row = db.execute(
        """SELECT digest, payload FROM submitted_tasks JOIN input_bundles USING (digest)
           WHERE experiment=%s AND task_id=%s""",
        (experiment, task_id),
    ).fetchone()
    if row is None:
        raise KeyError("unknown task")
    bundle = Bundle(row[1])
    if bundle.digest != row[0]:
        raise ValueError("stored bundle digest mismatch")
    return bundle


def _field(body: dict[str, object], name: str) -> str:
    value = body.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ValueError("missing field")
    return value


class SubmissionApp:
    """Wrap the session app at the same trusted HTTPS endpoint. Cap the buffered JSON request."""

    def __init__(self, service: Service) -> None:
        self.service = service

    def _dispatch(self, environ: WSGIEnvironment) -> tuple[HTTPStatus, object]:
        if environ.get("wsgi.url_scheme") != "https" or environ.get("QUERY_STRING"):
            return HTTPStatus.BAD_REQUEST, None
        if environ["REQUEST_METHOD"] != "POST":
            return HTTPStatus.METHOD_NOT_ALLOWED, None
        scheme, _, token = environ.get("HTTP_AUTHORIZATION", "").partition(" ")
        if scheme.lower() != "bearer" or not token or not token.isascii() or " " in token:
            raise Unauthorized
        length = int(environ.get("CONTENT_LENGTH") or "0")
        if length <= 0:
            return HTTPStatus.BAD_REQUEST, None
        if length > _MAX_BODY:
            return HTTPStatus.REQUEST_ENTITY_TOO_LARGE, None
        raw = environ["wsgi.input"].read(length)
        if len(raw) != length:
            return HTTPStatus.BAD_REQUEST, None
        body = json.loads(raw)
        if not isinstance(body, dict):
            raise ValueError("expected object")
        return self._action(environ["PATH_INFO"], token, body)

    def _action(self, path: str, token: str, body: dict[str, Any]) -> tuple[HTTPStatus, object]:
        experiment = _field(body, "experiment")
        if path == "/v1/reopen":
            if set(body) != {"experiment"}:
                raise ValueError("unexpected fields")
            return HTTPStatus.OK, [asdict(t) for t in reopen(self.service, token, experiment)]
        raw_options = body.pop("options", {})
        if not isinstance(raw_options, dict) or raw_options.keys() - {
            "search",
            "generated_logprobs",
            "prefill",
        }:
            raise ValueError("unexpected options")
        options = RootOptions(**raw_options)
        if set(body) != {"experiment", "key", "digest", "payload"}:
            raise ValueError("unexpected fields")
        bundle = Bundle(_field(body, "payload").encode())
        if bundle.digest != _field(body, "digest"):
            raise ValueError("bundle digest mismatch")
        task = submit(self.service, token, experiment, _field(body, "key"), bundle, options=options)
        return HTTPStatus.OK, asdict(task)

    def __call__(self, environ: WSGIEnvironment, start_response: StartResponse) -> list[bytes]:
        if environ.get("PATH_INFO") not in {"/v1/submit", "/v1/reopen"}:
            return self.service(environ, start_response)
        return self._respond(environ, start_response)

    def _respond(self, environ: WSGIEnvironment, start_response: StartResponse) -> list[bytes]:
        headers = [("Content-Type", "application/json"), ("Cache-Control", "no-store")]
        try:
            status, data = self._dispatch(environ)
        except OperationalError:
            status, data = HTTPStatus.SERVICE_UNAVAILABLE, None
        except Unauthorized:
            headers.append(("WWW-Authenticate", "Bearer"))
            status, data = HTTPStatus.UNAUTHORIZED, None
        except Forbidden:
            status, data = HTTPStatus.FORBIDDEN, None
        except SubmissionConflict:
            status, data = HTTPStatus.CONFLICT, None
        except (ValueError, RecursionError):
            status, data = HTTPStatus.BAD_REQUEST, None
        if status == HTTPStatus.METHOD_NOT_ALLOWED:
            headers.append(("Allow", "POST"))
        payload = json.dumps(data if data is not None else {"error": status.phrase}).encode()
        headers.append(("Content-Length", str(len(payload))))
        start_response(f"{status.value} {status.phrase}", headers)
        return [payload]


class Client:
    """Use an existing M1a session bearer and a caller-owned HTTPS client."""

    def __init__(self, http: httpx.Client, token: str) -> None:
        self._http = http
        self._token = token

    def _post(self, path: str, **fields: object) -> httpx.Response:
        if self._http.base_url.scheme != "https":
            raise ValueError("HTTPS required")
        response = self._http.post(
            path, headers={"Authorization": f"Bearer {self._token}"}, json=fields, follow_redirects=False
        )
        if response.status_code == HTTPStatus.CONFLICT:
            raise SubmissionConflict
        return response.raise_for_status()

    def submit(
        self, experiment: str, key: str, bundle: Bundle, *, options: RootOptions = RootOptions()
    ) -> Task:
        """After a lost reply, retry with the same frozen bundle and key."""
        response = self._post(
            "/v1/submit",
            experiment=experiment,
            key=key,
            digest=bundle.digest,
            payload=bundle.payload.decode(),
            options=asdict(options),
        )
        task = Task(**response.json())
        if task.experiment != experiment or task.digest != bundle.digest:
            raise ValueError("unexpected submission receipt")
        return task

    def reopen(self, experiment: str) -> list[Task]:
        """Use the reader session to list tasks by experiment ID without resubmitting."""
        return [Task(**item) for item in self._post("/v1/reopen", experiment=experiment).json()]

    def strategy(self, action: str, **fields: object) -> Any:
        """Use a dedicated strategy capability with the isolated strategy endpoint."""
        return self._post("/v1/strategy/" + action, **fields).json()


class StrategyApp(SubmissionApp):
    """Mount separately. Never delegate unknown routes to the coordinator."""

    def __init__(self, service: Service, experiment: str, writer: str, grants: dict[str, Strategy]):
        from sprout_ext.search import Searches

        super().__init__(service)
        self.searches = Searches(service, experiment)
        self.access = StrategyAccess(grants, writer)
        self.writer = writer
        with service._store.transaction() as db:
            db.execute("SELECT pg_advisory_xact_lock(1397772884)")
            db.execute("""CREATE TABLE IF NOT EXISTS strategy_requests(
                experiment TEXT,search TEXT REFERENCES searches,consumer TEXT,request TEXT,
                specification TEXT NOT NULL,handles TEXT[] NOT NULL,
                PRIMARY KEY(experiment,search,consumer,request))""")

    def __call__(self, environ: WSGIEnvironment, start_response: StartResponse) -> list[bytes]:
        if environ.get("PATH_INFO") not in {
            "/v1/strategy/submit",
            "/v1/strategy/read",
            "/v1/strategy/poll",
            "/v1/strategy/issues",
            "/v1/strategy/ack",
        }:
            start_response("404 Not Found", [])
            return []
        return self._respond(environ, start_response)

    def _action(self, path: str, token: str, body: dict[str, Any]) -> tuple[HTTPStatus, object]:
        from sprout_ext.sampling import Request, Sampling

        search = _field(body, "search")
        grant = self.access.resolve(token, search)
        exp = self.searches.experiment
        reader = grant.reader
        action = path.rsplit("/", 1)[1]
        if action == "read":
            if set(body) == {"search", "result"}:
                return HTTPStatus.OK, asdict(self.searches.lookup(reader, search, _field(body, "result")))
            if set(body) != {"search"}:
                raise ValueError
            state = self.searches.reopen(reader, search)
            return HTTPStatus.OK, asdict(state) | {"available": str(state.available)}
        key = _field(body, "key")
        with self.service.authorized(reader, role="reader", experiment=exp) as (_, session):
            consumer = session.principal.subject
        scope = Request(exp, search, consumer, key)
        if action == "submit":
            return HTTPStatus.OK, {"handles": self._batch(scope, body, reader)}
        inbox = Sampling(self.service, scope, scoped=True)
        if action == "issues":
            if set(body) != {"key", "search"}:
                raise ValueError
            return HTTPStatus.OK, inbox.issues(reader)
        if action == "ack":
            if set(body) == {"key", "search", "delivery", "decision"}:
                from sprout_ext.history import Conflict

                try:
                    return HTTPStatus.OK, inbox.receipt(reader, _field(body, "delivery"), body["decision"])
                except Conflict as exc:
                    raise SubmissionConflict from exc
            if set(body) != {"key", "search", "delivery"}:
                raise ValueError
            if not inbox.ack(reader, _field(body, "delivery")):
                raise Forbidden
            return HTTPStatus.OK, {"ack": True}
        cursor = body.get("cursor", 0)
        if (
            body.keys() - {"key", "search", "cursor", "result"}
            or type(cursor) is not int
            or not 0 <= cursor < 2**63
        ):
            raise ValueError
        if "result" in body:
            self.searches.lookup(reader, search, _field(body, "result"))
        inbox.publish(reader)
        return HTTPStatus.OK, inbox.poll(reader, cursor=cursor, result_id=body.get("result"))

    def _batch(self, scope: Request, body: dict[str, Any], reader: str) -> list[str]:
        from sprout_ext.sampling import request_result
        from sprout_ext.search import Fork

        spec = json.dumps(body, sort_keys=True, allow_nan=False)
        with self.service.authorized(self.writer, role="submitter", experiment=scope.experiment) as (
            db,
            session,
        ):
            self.service._authenticate(db, reader)
            identity = astuple(scope)
            db.execute(
                """INSERT INTO strategy_requests VALUES (%s,%s,%s,%s,%s,'{}')
                        ON CONFLICT DO NOTHING""",
                (*identity, spec),
            )
            row = db.execute(
                """SELECT specification,handles FROM strategy_requests
                WHERE (experiment,search,consumer,request)=(%s,%s,%s,%s) FOR UPDATE""",
                identity,
            ).fetchone()
            assert row
            if row[0] != spec:
                raise SubmissionConflict
            if row[1]:
                return list(row[1])
            tasks = body.get("tasks")
            from sprout_ext.policy import Policy

            policy = None
            if body.get("outputs") == ["trajectory", "policy"]:
                flags = body.get("policy", {})
                if not isinstance(flags, dict) or flags.keys() - {
                    "require_generated",
                    "require_prefill",
                    "inserted_loss",
                }:
                    raise ValueError
                policy = Policy(**flags)
            elif body.get("outputs") != ["trajectory"] or "policy" in body:
                raise ValueError
            if (
                set(body) - {"policy"} != {"search", "key", "tasks", "parameters", "outputs"}
                or not isinstance(tasks, list)
                or not tasks
            ):
                raise ValueError
            handles = []
            for selected in tasks:
                if not isinstance(selected, dict) or set(selected) not in (
                    {"input"},
                    {"input", "parent", "step"},
                ):
                    raise ValueError
                digest = _field(selected, "input")
                data = db.execute(
                    """SELECT payload FROM input_bundles JOIN searches ON digest=ANY(inputs)
                    JOIN ledger_accounts USING(id) WHERE id=%s AND experiment=%s AND digest=%s""",
                    (scope.search, scope.experiment, digest),
                ).fetchone()
                if not data:
                    raise Forbidden
                bundle = Bundle(data[0])
                run = bundle.manifest["run"]
                if bundle.digest != digest or body["parameters"] != {k: run[k] for k in ("model", "options")}:
                    raise ValueError
                fork = Fork(_field(selected, "parent"), selected["step"]) if "parent" in selected else None
                task = _insert(
                    db,
                    scope.experiment,
                    session.principal.subject,
                    uuid4().hex,
                    bundle,
                    RootOptions(search=scope.search),
                )
                self.searches._bind(db, session, scope.search, task.task_id, fork)
                request_result(db, scope, task.task_id, policy=policy)
                handles.append(task.task_id)
            db.execute(
                """UPDATE strategy_requests SET handles=%s
                WHERE (experiment,search,consumer,request)=(%s,%s,%s,%s)""",
                (handles, *identity),
            )
            return handles
