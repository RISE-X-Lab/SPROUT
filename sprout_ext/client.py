"""Durable root submissions. Only the Run Store process handles PostgreSQL connections."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from http import HTTPStatus
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from wsgiref.types import StartResponse, WSGIEnvironment

import httpx
from psycopg import Connection, OperationalError

from sprout_ext.inputs import Bundle, stage_task
from sprout_ext.service import Forbidden, Service, Unauthorized
from sprout_ext.store import Store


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
    request = json.dumps(
        dict(experiment=experiment, subject=subject, key=key, digest=digest, parent=None, **asdict(options)),
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    request_digest = "sha256:" + hashlib.sha256(request).hexdigest()
    _verify(bundle, digest)
    with service.authorized(token, role="submitter", experiment=experiment) as (db, current):
        if current != session:
            raise Unauthorized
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
        experiment = _field(body, "experiment")
        if environ["PATH_INFO"] == "/v1/reopen":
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
