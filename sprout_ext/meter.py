"""Authenticated, nonstreaming Chat Completions for managed gateways.

Mount on the Run Store process that issues gateway routes. The provider contract
must bound every accepted payload and report disjoint units or a direct charge.
"""

from __future__ import annotations

import json
import secrets
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager, contextmanager
from decimal import Decimal, InvalidOperation
from http import HTTPStatus
from threading import Event, Lock
from typing import Any
from uuid import uuid4
from wsgiref.types import StartResponse, WSGIEnvironment

import httpx
from psycopg import Connection, Error
from psycopg.types.json import Jsonb

from sprout.gateway.routing import ModelRoute, endpoint
from sprout_ext.client import Task
from sprout_ext.leases import Lease, LeaseLost
from sprout_ext.ledger import Denied, FundedLeases, Receipt, Units
from sprout_ext.service import Forbidden, Session, Unauthorized, _digest


def _receipt(usage: Any, request_id: str | None, dimensions: Units) -> Receipt:
    unknown = Receipt("unknown", request_id=request_id)
    if not isinstance(usage, dict) or usage.get("cumulative", False) is not False:
        return unknown
    units = usage.get("billable_units")
    if units is not None and (
        not isinstance(units, dict)
        or units.keys() != dimensions.keys()
        or any(type(value) is not int or value < 0 for value in units.values())
    ):
        units = None
    if "cost_usd" in usage:
        try:
            cost = Decimal(str(usage["cost_usd"]))
        except InvalidOperation:
            return unknown
        if not cost.is_finite() or cost < 0:
            return unknown
        if cost > 0:
            return Receipt("provider", cost, units, request_id)
    if units is not None:
        return Receipt("usage", units=units, request_id=request_id)
    return unknown


class _Handoff(httpx.BaseTransport):
    """Signal HTTPX transport entry separately from the provider response."""

    def __init__(self, downstream: httpx.BaseTransport, local: AbstractContextManager[None]) -> None:
        self.local = local
        self.downstream = downstream
        self.ready = Event()
        self.accepted = False
        self.deadline = 0.0

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        with self.local:
            if time.monotonic() >= self.deadline:
                raise LeaseLost
            self.accepted = True
            self.ready.set()
        return self.downstream.handle_request(request)

    def close(self) -> None:
        self.downstream.close()


class Meter:
    """Keep worker authority in memory. Persist only a rotating attempt verifier."""

    def __init__(
        self,
        leases: FundedLeases,
        *,
        base_url: str,
        upstream: str,
        provider_key: str,
        bounds: Callable[[dict[str, Any]], Units],
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._base = endpoint(base_url)
        self._url = endpoint(upstream) + "/v1/chat/completions"
        if not all(url.startswith("https://") for url in (self._base, self._url)) or not provider_key:
            raise ValueError("expected HTTPS endpoints and provider key")
        self._key = provider_key
        self._transport = transport
        self._bounds = bounds
        self._leases = leases
        self._lock = Lock()
        self._active: dict[bytes, tuple[str, Lease]] = {}
        with leases.book.store.transaction() as db:
            db.execute("SELECT pg_advisory_xact_lock(1397772884)")
            db.execute("""
                CREATE TABLE IF NOT EXISTS meter_routes (
                    attempt TEXT PRIMARY KEY REFERENCES ledger_attempts,
                    verifier BYTEA NOT NULL
                )
            """)
        leases._service.chat = self

    @contextmanager
    def gateway(self, bearer: str, lease: Lease) -> Iterator[ModelRoute]:
        """Enter for each start or resume. Give this route only to the host gateway."""
        token = secrets.token_urlsafe(32)
        verifier = _digest(token)
        with self._leases.writing(bearer, lease) as db:
            row = db.execute(
                """INSERT INTO meter_routes(attempt, verifier)
                   SELECT attempt,%s FROM ledger_attempts WHERE account=%s AND attempt=%s AND NOT closed
                   ON CONFLICT(attempt) DO UPDATE SET verifier=excluded.verifier""",
                (verifier, self._leases.book.account, lease.attempt),
            )
            if not row.rowcount:
                raise Denied("no funded attempt")
        with self._lock:
            self._active[verifier] = (bearer, lease)
        try:
            yield ModelRoute(base_url=self._base, api_key=token)
        finally:
            with self._lock:
                self._active.pop(verifier, None)

    def _dispatch(self, environ: WSGIEnvironment) -> bytes:
        scheme, _, token = environ.get("HTTP_AUTHORIZATION", "").partition(" ")
        verifier = _digest(token)
        with self._lock:
            grant = self._active.get(verifier)
        if scheme.lower() != "bearer" or not grant:
            raise Unauthorized
        bearer, lease = grant
        try:
            size = int(environ.get("CONTENT_LENGTH") or 0)
            if not 0 < size <= 16 * 1024 * 1024:
                raise Denied
            payload = json.loads(environ["wsgi.input"].read(size))
            if not isinstance(payload, dict) or payload.get("stream", False) is not False:
                raise Denied
            maximum = payload.get("max_completion_tokens", payload.get("max_tokens"))
            if (
                type(maximum) is not int
                or maximum <= 0
                or ("max_completion_tokens" in payload and "max_tokens" in payload)
            ):
                raise Denied
            messages = payload.get("messages")
            choices = payload.get("n", 1)
            if type(choices) is not int or choices != 1 or not isinstance(messages, list) or not messages:
                raise Denied
            body = json.dumps(payload, allow_nan=False).encode()
            bounds = self._bounds(payload)
            if not isinstance(bounds, dict) or bounds.get("output", 0) < maximum:
                raise Denied
        except (KeyError, ValueError, TypeError, RecursionError) as exc:
            raise Denied from exc

        def admitted(db: Connection, session: Session, task: Task) -> bool:
            with self._lock:
                if verifier not in self._active:
                    raise Unauthorized
            # The lease task lock orders resume against the reservation, including across processes.
            if not db.execute(
                "SELECT 1 FROM meter_routes WHERE attempt=%s AND verifier=%s", (lease.attempt, verifier)
            ).fetchone():
                raise Unauthorized
            return self._leases._admit(db, session, task)

        leases = self._leases
        scoped = FundedLeases(leases._service, admitted, leases.book, leases.ceiling)
        call = uuid4().hex
        if not scoped.reserve(bearer, lease, call, bounds):
            raise Denied

        def send(client: httpx.Client, request: httpx.Request, transport: _Handoff) -> httpx.Response:
            with ThreadPoolExecutor(max_workers=1) as network:
                try:
                    # Check the committed call before taking the final ownership locks.
                    with leases.book.store.transaction() as db:
                        if not db.execute(
                            """SELECT 1 FROM ledger_calls WHERE attempt=%s AND call_id=%s
                               AND actual IS NULL AND pending=reserved AND evidence='[]'""",
                            (lease.attempt, call),
                        ).fetchone():
                            raise Denied("reservation no longer open")

                    # The task lock orders finish and renew. Also lock the generation itself.
                    start = time.monotonic()
                    with scoped._owner(bearer, lease) as (db, current, session_end):
                        lifetime = min(current.expires_at, session_end) - current.server_time
                        transport.deadline = start + lifetime
                        if not db.execute(
                            """SELECT 1 FROM task_leases WHERE attempt=%s AND generation=%s
                               AND result_digest IS NULL AND expires_at=%s FOR SHARE""",
                            (lease.attempt, lease.generation, current.expires_at),
                        ).fetchone():
                            raise LeaseLost
                        with self._lock:
                            if verifier not in self._active:
                                raise Unauthorized
                            response = network.submit(client.send, request)
                            response.add_done_callback(lambda _: transport.ready.set())
                            transport.ready.wait()
                            if not transport.accepted:
                                response.result()
                except (LeaseLost, Forbidden, Unauthorized, Denied, Error, RuntimeError):
                    if not transport.accepted:
                        self._unsent(lease.attempt, call)
                    raise
                return response.result()

        return self._forward(lease.attempt, call, bounds, body, send)

    def _unsent(self, attempt: str, call: str) -> None:
        """Retain this ID as a non-forward. Never release a call with provider evidence."""
        book = self._leases.book
        with book.store.transaction() as db:
            book._lock(db)
            db.execute(
                """UPDATE ledger_calls SET bounds=NULL, pending=0, actual=0, receipt=%s
                   WHERE attempt=%s AND call_id=%s AND actual IS NULL AND evidence='[]'""",
                (Jsonb(Receipt("unsent", Decimal(0)).encode()), attempt, call),
            )

    def _forward(
        self,
        attempt: str,
        call: str,
        bounds: Units,
        body: bytes,
        send: Callable[[httpx.Client, httpx.Request, _Handoff], httpx.Response],
    ) -> bytes:
        headers = {
            "Authorization": "Bearer " + self._key,
            "Content-Type": "application/json",
            "X-Client-Request-Id": call,
        }
        request_id = None
        try:
            transport = _Handoff(
                self._transport or httpx.HTTPTransport(retries=0, trust_env=False), self._leases._handoff()
            )
            with httpx.Client(transport=transport, trust_env=False, follow_redirects=False) as client:
                request = client.build_request("POST", self._url, content=body, headers=headers)
                response = send(client, request, transport)
            request_id = response.headers.get("x-request-id", "").strip() or None
            if request_id and self._key in request_id:
                request_id = None
            response.raise_for_status()
            data = json.loads(response.content, parse_float=Decimal)
            choices = data.get("choices") if isinstance(data, dict) else None
            if not isinstance(choices, list) or not choices or "error" in data:
                raise ValueError("ambiguous provider response")
        except (httpx.HTTPError, ValueError, RecursionError, InvalidOperation) as exc:
            self._leases.book.settle(attempt, call, Receipt("unknown", request_id=request_id))
            raise UpstreamError from exc
        receipt = _receipt(data.get("usage"), request_id, bounds)
        self._leases.book.settle(attempt, call, receipt)
        # A successful provider may echo headers in a diagnostic field. Keep its charge.
        if self._key.encode() in response.content or self._key in json.dumps(
            data, ensure_ascii=False, default=str
        ):
            raise UpstreamError
        return response.content

    def __call__(self, environ: WSGIEnvironment, start_response: StartResponse) -> list[bytes]:
        status = HTTPStatus.OK
        try:
            if environ["REQUEST_METHOD"] != "POST":
                status = HTTPStatus.METHOD_NOT_ALLOWED
            else:
                body = self._dispatch(environ)
        except Unauthorized:
            status = HTTPStatus.UNAUTHORIZED
        except (LeaseLost, Forbidden):
            status = HTTPStatus.FORBIDDEN
        except Denied:
            status = HTTPStatus.BAD_REQUEST
        except UpstreamError:
            status = HTTPStatus.BAD_GATEWAY
        except (Error, RuntimeError):
            status = HTTPStatus.SERVICE_UNAVAILABLE
        if status != HTTPStatus.OK:
            body = json.dumps({"error": {"message": status.phrase, "retryable": False}}).encode()
        headers = [
            ("Content-Type", "application/json"),
            ("Cache-Control", "no-store"),
            ("Content-Length", str(len(body))),
        ]
        start_response(f"{status.value} {status.phrase}", headers)
        return [body]


class UpstreamError(Exception):
    """Dispatch may have occurred. Keep the call pending."""
