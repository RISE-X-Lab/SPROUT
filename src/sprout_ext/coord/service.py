"""Run Store session operations and a WSGI adapter for a trusted HTTPS endpoint.

Provision one high-entropy enrollment secret per scoped identity outside the service.
Only a new session for that same identity, role and experiment supersedes its current one.
The TLS terminator must set wsgi.url_scheme itself and redact Authorization headers.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from http import HTTPStatus
from typing import Literal
from wsgiref.types import StartResponse, WSGIEnvironment

from psycopg import Connection, OperationalError

from sprout_ext.coord.store import Store

Role = Literal["reader", "submitter", "worker"]


@dataclass(frozen=True)
class Principal:
    subject: str
    role: Role
    experiment: str

    def __post_init__(self) -> None:
        if (
            not self.subject.strip()
            or not self.experiment.strip()
            or self.role not in ("reader", "submitter", "worker")
        ):
            raise ValueError("invalid enrollment")


@dataclass(frozen=True)
class Session:
    principal: Principal
    epoch: int
    expires_at: int


class Unauthorized(Exception):
    """Missing, stale or invalid authentication."""


class Forbidden(Exception):
    """Authenticated outside the required role or experiment."""


def _digest(secret: str) -> bytes:
    return hashlib.sha256(secret.encode()).digest()


class Service:
    """Keep enrollment in memory. Persist a verifier bound to the enrollment and random session token."""

    def __init__(
        self,
        store: Store,
        enrollments: Mapping[Principal, str],
        *,
        ttl_seconds: int = 3600,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._store = store
        self._clock = clock
        self.chat: Callable[[WSGIEnvironment, StartResponse], list[bytes]] | None = None
        if ttl_seconds <= 0:
            raise ValueError("session lifetime must be positive")
        self._ttl = ttl_seconds
        self._keys: dict[Principal, bytes] = {}
        for identity, secret in enrollments.items():
            if len(secret) < 32 or not secret.isascii() or not secret.isprintable() or " " in secret:
                raise ValueError("expected a high-entropy enrollment token")
            key = _digest(secret)
            if key in self._keys.values():
                raise ValueError("each enrollment requires a distinct token")
            self._keys[identity] = key

    def _now(self, db: Connection) -> float:
        if self._clock is not None:
            return self._clock()
        row = db.execute("SELECT EXTRACT(EPOCH FROM clock_timestamp())").fetchone()
        assert row is not None
        return float(row[0])

    def login(self, credential: str) -> tuple[Session, str]:
        """Authenticate an enrollment and rotate its session in one transaction."""
        key = _digest(credential)
        identity = next((p for p, k in self._keys.items() if hmac.compare_digest(k, key)), None)
        if identity is None:
            raise Unauthorized
        token = secrets.token_urlsafe(32)
        fingerprint = _digest(token)
        verifier = hmac.digest(key, fingerprint, "sha256")
        with self._store.transaction() as db:
            expiry = int(self._now(db)) + self._ttl
            row = db.execute(
                """
                INSERT INTO sessions VALUES (%s, %s, %s, 1, %s, %s, %s)
                ON CONFLICT(subject, role, experiment) DO UPDATE SET
                    epoch = sessions.epoch + 1, expires_at = excluded.expires_at,
                    token_hash = excluded.token_hash, verifier = excluded.verifier
                RETURNING epoch
            """,
                (identity.subject, identity.role, identity.experiment, expiry, fingerprint, verifier),
            ).fetchone()
            assert row is not None
            if self._now(db) >= expiry:
                raise Unauthorized
        return Session(identity, row[0], expiry), token

    def _authenticate(self, db: Connection, token: str, *, revoke: bool = False) -> Session:
        fingerprint = _digest(token)
        if revoke:
            db.execute("SELECT 1 FROM sessions WHERE token_hash = %s FOR UPDATE", (fingerprint,))
        return self._authenticate_hash(db, fingerprint)

    def _session_current(self, db: Connection, principal: Principal, epoch: int) -> bool:
        """Verify a persisted proof against the same enrollment as bearer authentication."""
        row = db.execute(
            """SELECT token_hash FROM sessions WHERE subject=%s AND role=%s
               AND experiment=%s AND epoch=%s FOR SHARE""",
            (principal.subject, principal.role, principal.experiment, epoch),
        ).fetchone()
        if not row or row[0] is None:
            return False
        try:
            session = self._authenticate_hash(db, row[0])
        except Unauthorized:
            return False
        return session.principal == principal and session.epoch == epoch

    def _authenticate_hash(self, db: Connection, fingerprint: bytes) -> Session:
        row = db.execute(
            """
            SELECT subject, role, experiment, epoch, expires_at, verifier
            FROM sessions WHERE token_hash = %s FOR SHARE
        """,
            (fingerprint,),
        ).fetchone()
        if row is None or row[4] <= self._now(db):
            raise Unauthorized
        subject, role, experiment, epoch, expiry, verifier = row
        identity = Principal(subject, role, experiment)
        key = self._keys.get(identity)
        if (
            key is None
            or verifier is None
            or not hmac.compare_digest(verifier, hmac.digest(key, fingerprint, "sha256"))
        ):
            raise Unauthorized
        return Session(identity, epoch, expiry)

    @contextmanager
    def authorized(self, token: str, *, role: Role, experiment: str) -> Iterator[tuple[Connection, Session]]:
        """Bind authorization and the protected database operation to the same transaction."""
        with self._store.transaction() as db:
            session = self._authenticate(db, token)
            if session.principal.role != role or session.principal.experiment != experiment:
                raise Forbidden
            yield db, session
            if self._authenticate(db, token) != session:
                raise Unauthorized

    def _request(self, method: str, header: str) -> tuple[HTTPStatus, dict[str, object]]:
        scheme, _, token = header.partition(" ")
        if scheme.lower() != "bearer" or not token or not token.isascii() or " " in token:
            raise Unauthorized
        if method == "POST":
            session, issued = self.login(token)
            return HTTPStatus.CREATED, {**asdict(session), "token": issued}
        with self._store.transaction() as db:
            session = self._authenticate(db, token, revoke=method == "DELETE")
            if method == "DELETE":
                db.execute(
                    "UPDATE sessions SET token_hash=NULL, verifier=NULL WHERE token_hash=%s",
                    (_digest(token),),
                )
                return HTTPStatus.OK, {"revoked": True}
            return HTTPStatus.OK, asdict(session)

    def __call__(self, environ: WSGIEnvironment, start_response: StartResponse) -> list[bytes]:
        """POST, inspect or revoke the caller's session. Never trust forwarded scheme headers."""
        method = environ["REQUEST_METHOD"]
        headers = [("Content-Type", "application/json"), ("Cache-Control", "no-store")]
        data: dict[str, object] = {}
        if environ.get("wsgi.url_scheme") != "https" or environ.get("QUERY_STRING"):
            status = HTTPStatus.BAD_REQUEST
        elif environ.get("PATH_INFO") == "/v1/chat/completions" and self.chat is not None:
            return self.chat(environ, start_response)
        elif environ.get("PATH_INFO") != "/v1/session":
            status = HTTPStatus.NOT_FOUND
        elif method not in {"POST", "GET", "DELETE"}:
            headers.append(("Allow", "POST, GET, DELETE"))
            status = HTTPStatus.METHOD_NOT_ALLOWED
        else:
            try:
                status, data = self._request(method, environ.get("HTTP_AUTHORIZATION", ""))
            except OperationalError:
                status = HTTPStatus.SERVICE_UNAVAILABLE
            except Unauthorized:
                headers.append(("WWW-Authenticate", "Bearer"))
                status = HTTPStatus.UNAUTHORIZED
        body = json.dumps(data or {"error": status.phrase}).encode()
        headers.append(("Content-Length", str(len(body))))
        start_response(f"{status.value} {status.phrase}", headers)
        return [body]


@dataclass(frozen=True)
class Strategy:
    """Server-side binding. The reader session never crosses the external boundary."""

    search: str
    reader: str


class StrategyAccess:
    """Use separate high-entropy capabilities, never session or enrollment tokens."""

    def __init__(self, grants: Mapping[str, Strategy], writer: str):
        self._grants = {}
        internal = {writer, *(grant.reader for grant in grants.values())}
        for secret, grant in grants.items():
            if len(secret) < 32 or not secret.isascii() or secret in internal:
                raise ValueError("expected a dedicated strategy capability")
            self._grants[_digest(secret)] = grant

    def resolve(self, token: str, search: str) -> Strategy:
        grant = self._grants.get(_digest(token))
        if not grant:
            raise Unauthorized
        if grant.search != search:
            raise Forbidden
        return grant
