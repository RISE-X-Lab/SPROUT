"""``GatewayServer`` relays an agent's Chat Completions request to its route, and meters the answer.

A local provider stands in for the model endpoint. It records each request and answers with a
scripted reply, so that a test sees both sides of the relay.
"""

from __future__ import annotations

import gzip
import json
import socket
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest

from sprout._run.control import RunControl
from sprout._run.events import Usage
from sprout._run.journal import JournalWriter, read_journal
from sprout.gateway import GatewayServer, LocalReply, ModelRoute, RoutingTable
from sprout.gateway.routing import SlotToken
from tests.support.waiting import wait_until

CHAT = "/v1/chat/completions"
#: The fields that the journal adds to each event. A gateway record sets its own ``agent_id``.
ENVELOPE = {"v", "ts", "seq", "run_id", "sandbox_id"}

#: A provider's answer, with a field that no OpenAI client knows.
COMPLETION = {
    "id": "chatcmpl-provider",
    "object": "chat.completion",
    "model": "provider-model",
    "choices": [
        {
            "index": 0,
            "message": {"role": "assistant", "content": "pong"},
            "finish_reason": "stop",
            "provider_extra": {"kept": True},
        }
    ],
    "usage": {
        "prompt_tokens": 11,
        "completion_tokens": 7,
        "prompt_tokens_details": {"cached_tokens": 3},
        "completion_tokens_details": {"reasoning_tokens": 2},
    },
}
#: One USD for each uncached input token. COMPLETION costs 8 USD: 11 input tokens, 3 of them cached.
ONE_DOLLAR_A_TOKEN = {"input": 1_000_000.0}


@dataclass(frozen=True)
class Reply:
    """One answer of the provider. ``gzip`` encodes the body. ``hang`` sends nothing until the client goes."""

    body: dict[str, Any] | bytes = field(default_factory=lambda: COMPLETION)
    status: int = 200
    headers: dict[str, str] = field(default_factory=dict)
    gzip: bool = False
    hang: bool = False


@dataclass(frozen=True)
class Received:
    """One request that reached the provider. Header names are lower case."""

    path: str
    headers: dict[str, str]
    body: dict[str, Any]


@dataclass
class Provider:
    url: str
    requests: list[Received] = field(default_factory=list)
    #: Set when a client closes a connection that a ``hang`` reply holds open.
    disconnected: threading.Event = field(default_factory=threading.Event)


@contextmanager
def provider(*replies: Reply) -> Iterator[Provider]:
    """A provider that answers its requests with ``replies`` in order, and then with ``Reply()``."""
    script = iter(replies)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            pass

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            headers = {key.lower(): value for key, value in self.headers.items()}
            server.requests.append(Received(path=self.path, headers=headers, body=body))
            reply = next(script, Reply())
            if reply.hang:
                self._hold()
                return
            data = reply.body if isinstance(reply.body, bytes) else json.dumps(reply.body).encode()
            data = gzip.compress(data) if reply.gzip else data
            self.send_response(reply.status)
            if not any(key.lower() == "content-type" for key in reply.headers):
                self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            if reply.gzip:
                self.send_header("Content-Encoding", "gzip")
            for key, value in reply.headers.items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(data)

        def _hold(self) -> None:
            # recv returns b"" once the client closes the connection, and times out otherwise.
            self.connection.settimeout(10)
            if self.connection.recv(1) == b"":
                server.disconnected.set()
            self.close_connection = True

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    httpd.daemon_threads = True
    server = Provider(url="http://127.0.0.1:%d" % httpd.server_port)
    # A short poll interval, because shutdown() waits for the next poll.
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(5)


@contextmanager
def gateway(table: RoutingTable, journal_path: Path, **options: Any) -> Iterator[GatewayServer]:
    """A started ``GatewayServer`` for ``table`` that journals to ``journal_path``."""
    with JournalWriter(journal_path, run_id="gateway-run") as journal:
        with GatewayServer(table, journal=journal, **options) as server:
            yield server


def ask(
    server: GatewayServer, token: SlotToken | None, body: dict[str, Any], **headers: str
) -> httpx.Response:
    """The gateway's answer to the chat request ``body`` that the slot of ``token`` sends."""
    if token is not None:
        headers["Authorization"] = "Bearer " + token.token
    return httpx.post(server.base_url + CHAT, json=body, headers=headers, timeout=10)


def gateway_records(journal_path: Path, status: str | None = None) -> list[dict[str, Any]]:
    """The ``gateway.request`` records of the journal, with ``status`` if given, without their envelope."""
    return [
        {key: value for key, value in record.items() if key not in ENVELOPE}
        for record in read_journal(journal_path)
        if record["type"] == "gateway.request" and status in (None, record["status"])
    ]


def closed_port_url() -> str:
    """The URL of a local port where nothing listens."""
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return "http://127.0.0.1:%d" % listener.getsockname()[1]


def error(kind: str, message: str) -> dict[str, Any]:
    return {"error": {"type": kind, "message": message}}


class Overrides:
    """A request policy that sets ``changes`` on each request."""

    control = None

    def __init__(self, changes: dict[str, Any]) -> None:
        self.changes = changes

    def prepare_model_request(self, payload: dict[str, Any]) -> dict[str, Any]:
        return {**payload, **self.changes}


class Refusal:
    """A request policy that refuses each request with ``reason``."""

    control = None

    def __init__(self, reason: str) -> None:
        self.reason = reason

    def prepare_model_request(self, payload: dict[str, Any]) -> dict[str, Any]:
        raise ValueError(self.reason)


class Stoppable:
    """A request policy that changes nothing, for a run whose stop is ``control``."""

    def __init__(self, control: RunControl) -> None:
        self.control = control

    def prepare_model_request(self, payload: dict[str, Any]) -> dict[str, Any]:
        return payload


class AnswerLocally:
    """A request policy that answers each request locally with ``message``."""

    control = None

    def __init__(self, message: dict[str, Any]) -> None:
        self.message = message

    def prepare_model_request(self, payload: dict[str, Any]) -> LocalReply:
        return LocalReply(message=self.message)


# --- refusals before the provider -----------------------------------------------------------


@pytest.mark.parametrize(
    "headers", [{}, {"Authorization": "Bearer sprout-slot-never-minted"}], ids=["missing", "unknown"]
)
def test_a_request_without_a_minted_slot_token_gets_a_401_and_is_not_forwarded(tmp_path, headers):
    with provider() as upstream:
        table = RoutingTable({"default": ModelRoute(base_url=upstream.url)})
        with gateway(table, tmp_path / "journal.jsonl") as server:
            response = ask(server, None, {"model": "m", "messages": []}, **headers)

    assert (response.status_code, response.json(), upstream.requests) == (
        401,
        error("authentication_error", "unknown or missing slot token"),
        [],
    )


@pytest.mark.parametrize("method, path", [("POST", "/v1/messages"), ("GET", "/v1/models")])
def test_a_path_other_than_chat_completions_gets_a_404(tmp_path, method, path):
    table = RoutingTable({"default": ModelRoute(base_url=closed_port_url())})
    token = table.mint("agent-1")
    with gateway(table, tmp_path / "journal.jsonl") as server:
        response = httpx.request(
            method, server.base_url + path, json={}, headers={"Authorization": "Bearer " + token.token}
        )

    assert (response.status_code, response.json()) == (
        404,
        error("invalid_request_error", "unknown path %s" % path),
    )


def test_the_health_path_answers_ok(tmp_path):
    with gateway(RoutingTable(), tmp_path / "journal.jsonl") as server:
        response = httpx.get(server.base_url + "/health")

    assert (response.status_code, response.json()) == (200, {"status": "ok"})


def test_a_body_that_is_not_json_gets_a_400_and_is_not_forwarded(tmp_path):
    with provider() as upstream:
        table = RoutingTable({"default": ModelRoute(base_url=upstream.url)})
        token = table.mint("agent-1")
        with gateway(table, tmp_path / "journal.jsonl") as server:
            response = httpx.post(
                server.base_url + CHAT,
                content=b"{not json",
                headers={"Authorization": "Bearer " + token.token},
            )

    assert (response.status_code, response.json(), upstream.requests) == (
        400,
        error("invalid_request_error", "body is not valid JSON"),
        [],
    )


def test_a_streamed_request_gets_a_terminal_400_and_is_not_forwarded(tmp_path):
    """The gateway cannot meter a stream before it relays it. A 429 would make the SDK retry."""
    with provider() as upstream:
        table = RoutingTable({"default": ModelRoute(base_url=upstream.url)})
        token = table.mint("agent-1")
        with gateway(table, tmp_path / "journal.jsonl") as server:
            response = ask(server, token, {"model": "m", "messages": [], "stream": True})

    assert (response.status_code, response.json(), upstream.requests) == (
        400,
        error("invalid_request_error", "this gateway does not relay streamed responses; send stream=false"),
        [],
    )


def test_without_a_default_route_an_unmapped_model_gets_a_404_and_is_not_forwarded(tmp_path):
    with provider() as upstream:
        table = RoutingTable({"known-model": ModelRoute(base_url=upstream.url)})
        token = table.mint("agent-1")
        with gateway(table, tmp_path / "journal.jsonl") as server:
            response = ask(server, token, {"model": "unmapped-model", "messages": []})

    assert (response.status_code, response.json(), upstream.requests) == (
        404,
        error("invalid_request_error", "no route for model 'unmapped-model' and no default route"),
        [],
    )


# --- what reaches the provider --------------------------------------------------------------


def test_a_routed_model_is_renamed_and_sent_with_the_route_key_instead_of_the_slot_token(tmp_path):
    with provider() as upstream:
        table = RoutingTable(
            {
                "default": ModelRoute(base_url=closed_port_url(), api_key="default-key"),
                "sprout-ckpt-42": ModelRoute(
                    base_url=upstream.url, api_key="rl-key", upstream_model="ckpt-42"
                ),
            }
        )
        token = table.mint("agent-1")
        with gateway(table, tmp_path / "journal.jsonl") as server:
            ask(server, token, {"model": "sprout-ckpt-42", "messages": []})

    sent = upstream.requests[0]
    assert (sent.path, sent.body, sent.headers["authorization"]) == (
        CHAT,
        {"model": "ckpt-42", "messages": []},
        "Bearer rl-key",
    )
    assert token.token not in json.dumps(sent.headers)


def test_an_unmapped_model_goes_to_the_default_route_under_its_own_name(tmp_path):
    with provider() as upstream:
        table = RoutingTable({"default": ModelRoute(base_url=upstream.url, api_key="default-key")})
        token = table.mint("agent-1")
        with gateway(table, tmp_path / "journal.jsonl") as server:
            ask(server, token, {"model": "unmapped-model", "messages": []})

    sent = upstream.requests[0]
    assert (sent.body, sent.headers["authorization"]) == (
        {"model": "unmapped-model", "messages": []},
        "Bearer default-key",
    )


def test_a_route_without_a_key_sends_no_authorization_to_the_provider(tmp_path):
    """The slot token never travels, and no other credential takes its place."""
    with provider() as upstream:
        table = RoutingTable({"default": ModelRoute(base_url=upstream.url)})
        token = table.mint("agent-1")
        with gateway(table, tmp_path / "journal.jsonl") as server:
            ask(server, token, {"model": "m", "messages": []})

    assert "authorization" not in upstream.requests[0].headers


def test_a_request_on_a_route_whose_key_variable_is_unset_gets_a_502_and_is_not_forwarded(
    tmp_path, monkeypatch
):
    """The provider would take a request without its key as an anonymous one."""
    monkeypatch.delenv("SPROUT_TEST_ROUTE_KEY", raising=False)
    with provider() as upstream:
        table = RoutingTable(
            {"default": ModelRoute(base_url=upstream.url, api_key_env="SPROUT_TEST_ROUTE_KEY")}
        )
        token = table.mint("agent-1")
        with gateway(table, tmp_path / "journal.jsonl") as server:
            answer = ask(server, token, {"model": "m", "messages": []})

    assert (answer.status_code, upstream.requests) == (502, [])


def test_the_agents_own_headers_reach_the_provider(tmp_path):
    with provider() as upstream:
        table = RoutingTable({"default": ModelRoute(base_url=upstream.url)})
        token = table.mint("agent-1")
        with gateway(table, tmp_path / "journal.jsonl") as server:
            ask(server, token, {"model": "m", "messages": []}, **{"x-session-id": "session-9"})

    assert upstream.requests[0].headers["x-session-id"] == "session-9"


def test_the_policy_changes_the_request_before_it_is_forwarded(tmp_path):
    with provider() as upstream:
        table = RoutingTable({"default": ModelRoute(base_url=upstream.url)})
        token = table.mint("agent-1")
        policy = Overrides({"model": "contract-model", "temperature": 0.4})
        with gateway(table, tmp_path / "journal.jsonl", request_policy=policy) as server:
            ask(server, token, {"model": "agent-model", "messages": [], "temperature": 1.0})

    assert upstream.requests[0].body == {"model": "contract-model", "messages": [], "temperature": 0.4}


def test_a_request_that_the_policy_refuses_gets_a_400_with_its_reason_and_is_not_forwarded(tmp_path):
    with provider() as upstream:
        table = RoutingTable({"default": ModelRoute(base_url=upstream.url)})
        token = table.mint("agent-1")
        policy = Refusal("rollout turn budget exhausted")
        with gateway(table, tmp_path / "journal.jsonl", request_policy=policy) as server:
            response = ask(server, token, {"model": "m", "messages": []})

    assert (response.status_code, response.json(), upstream.requests) == (
        400,
        error("invalid_request_error", "rollout turn budget exhausted"),
        [],
    )


@pytest.mark.parametrize(
    ("message", "expected_finish_reason"),
    [
        (
            {
                "role": "assistant",
                "content": "Check the log first.",
                "tool_calls": [
                    {
                        "id": "call_inserted_1",
                        "type": "function",
                        "function": {"name": "terminal", "arguments": '{"command": "echo hi"}'},
                    }
                ],
                "reasoning_content": "Inspect before editing.",
            },
            "tool_calls",
        ),
        ({"role": "assistant", "content": "Done."}, "stop"),
        ({"role": "assistant", "content": "Done.", "tool_calls": []}, "stop"),
    ],
    ids=["with-tool-calls-and-extra-field", "without-tool-calls", "with-empty-tool-calls"],
)
def test_a_policy_local_reply_wraps_the_message_unchanged_with_zero_usage(
    tmp_path, message, expected_finish_reason
):
    journal_path = tmp_path / "journal.jsonl"
    with provider() as upstream:
        table = RoutingTable({"default": ModelRoute(base_url=upstream.url, pricing=ONE_DOLLAR_A_TOKEN)})
        token = table.mint("agent-1")
        policy = AnswerLocally(message)
        with gateway(table, journal_path, request_policy=policy) as server:
            response = ask(server, token, {"model": "agent-model", "messages": []})

    body = response.json()
    [choice] = body["choices"]
    assert (response.status_code, upstream.requests) == (200, [])
    assert set(body) == {"id", "object", "created", "model", "choices", "usage"}
    assert isinstance(body["id"], str) and body["id"]
    assert body["object"] == "chat.completion"
    assert isinstance(body["created"], int)
    assert body["model"] == "agent-model"
    assert set(choice) == {"index", "message", "finish_reason"}
    assert choice["index"] == 0
    assert choice["message"] == message
    assert choice["finish_reason"] == expected_finish_reason
    assert body["usage"] == {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    assert token.spent_usd == 0.0
    assert gateway_records(journal_path) == [
        {
            "type": "gateway.request",
            "agent_id": "agent-1",
            "status": "inserted",
            "requested_model": "agent-model",
            "upstream_model": "agent-model",
            "base_url": upstream.url,
            "usage": Usage().as_dict(),
            "spent_usd": 0.0,
        }
    ]


# --- what comes back to the agent -----------------------------------------------------------


@pytest.mark.parametrize(
    "reply",
    [
        Reply(headers={"x-request-id": "req-abc"}),
        Reply(
            status=400, body=error("invalid_request_error", "bad input"), headers={"x-request-id": "req-abc"}
        ),
    ],
    ids=["success", "provider-error"],
)
def test_the_providers_status_body_and_headers_come_back_to_the_agent(tmp_path, reply):
    with provider(reply) as upstream:
        table = RoutingTable({"default": ModelRoute(base_url=upstream.url)})
        token = table.mint("agent-1")
        with gateway(table, tmp_path / "journal.jsonl") as server:
            response = ask(server, token, {"model": "m", "messages": []})

    assert (response.status_code, response.json(), response.headers["x-request-id"]) == (
        reply.status,
        reply.body,
        "req-abc",
    )


@pytest.mark.parametrize("status", [401, 200])
def test_a_key_that_the_provider_repeats_does_not_reach_the_agent(tmp_path, status):
    # Split so tests/repo/test_hygiene.py does not flag the ADR's fake key as a tracked credential.
    key = "sk-" + "FAKE-provider-key-0123456789"
    body = {"error": {"message": f"Incorrect API key provided: {key}"}}
    journal_path = tmp_path / "journal.jsonl"
    with provider(Reply(status=status, body=body)) as upstream:
        table = RoutingTable({"default": ModelRoute(base_url=upstream.url, api_key=key)})
        token = table.mint("agent-1")
        with gateway(table, journal_path) as server:
            response = ask(server, token, {"model": "m", "messages": []})
            wait_until(lambda: gateway_records(journal_path), what="the gateway record")

    assert (response.status_code, response.json()) == (
        status,
        {"error": {"message": "Incorrect API key provided: [redacted]"}},
    )
    assert key not in response.text
    assert key not in journal_path.read_text()


def test_a_key_with_a_line_break_fails_the_request_and_is_in_no_error(tmp_path):
    raw_key = "sk-" + "FAKE-provider-key-0123456789"
    journal_path = tmp_path / "journal.jsonl"
    with provider() as upstream:
        table = RoutingTable({"default": ModelRoute(base_url=upstream.url, api_key=raw_key + "\n")})
        token = table.mint("agent-1")
        with gateway(table, journal_path) as server:
            response = ask(server, token, {"model": "openai/scripted", "messages": []})
            wait_until(lambda: gateway_records(journal_path), what="the gateway record")

    assert (response.status_code, response.json()["error"]["type"], upstream.requests) == (
        502,
        "api_error",
        [],
    )
    message = response.json()["error"]["message"]
    [record] = gateway_records(journal_path, "upstream_error")
    assert "Illegal header value" in message and "[redacted]" in message
    assert "Illegal header value" in record["error"] and "[redacted]" in record["error"]
    assert raw_key not in response.text and raw_key not in journal_path.read_text()


def test_a_normal_reply_containing_a_placeholder_key_reaches_the_agent_unchanged(tmp_path):
    reply = {
        "id": "chatcmpl-local-1",
        "object": "chat.completion",
        "model": "local-vllm",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": "Return EMPTY when the queue has no items."},
                "finish_reason": "stop",
            }
        ],
    }
    with provider(Reply(status=200, body=reply)) as upstream:
        table = RoutingTable({"default": ModelRoute(base_url=upstream.url, api_key="EMPTY")})
        token = table.mint("agent-1")
        with gateway(table, tmp_path / "journal.jsonl") as server:
            response = ask(server, token, {"model": "local-vllm", "messages": []})

    assert (response.status_code, response.content) == (200, json.dumps(reply).encode())


def test_a_key_in_a_200_choice_error_does_not_reach_the_agent(tmp_path):
    key = "sk-" + "FAKE-provider-key-0123456789"
    body = {
        "id": "chatcmpl-openrouter-err-1",
        "object": "chat.completion",
        "model": "openrouter/model",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": ""},
                "finish_reason": "error",
                "error": {"code": 502, "message": f"Upstream error with key {key}"},
            }
        ],
    }
    expected = {
        **body,
        "choices": [
            {
                **body["choices"][0],
                "error": {"code": 502, "message": "Upstream error with key [redacted]"},
            }
        ],
    }
    journal_path = tmp_path / "journal.jsonl"
    with provider(Reply(status=200, body=body)) as upstream:
        table = RoutingTable({"default": ModelRoute(base_url=upstream.url, api_key=key)})
        token = table.mint("agent-1")
        with gateway(table, journal_path) as server:
            response = ask(server, token, {"model": "openrouter/model", "messages": []})
            wait_until(lambda: gateway_records(journal_path), what="the gateway record")

    assert (response.status_code, response.json()) == (200, expected)
    assert key not in response.text
    assert key not in journal_path.read_text()


def test_a_non_json_200_reply_is_relayed_unchanged_and_later_requests_still_succeed(tmp_path):
    key = "sk-" + "FAKE-provider-key-0123456789"
    html = b"<html><body>Service Unavailable</body></html>"
    with provider(Reply(status=200, body=html, headers={"content-type": "text/html"}), Reply()) as upstream:
        table = RoutingTable({"default": ModelRoute(base_url=upstream.url, api_key=key)})
        token = table.mint("agent-1")
        with gateway(table, tmp_path / "journal.jsonl") as server:
            first = ask(server, token, {"model": "m", "messages": []})
            second = ask(server, token, {"model": "m", "messages": []})

    assert (first.status_code, first.headers["content-type"], first.content) == (200, "text/html", html)
    assert (second.status_code, second.json()) == (200, COMPLETION)


def test_a_compressed_answer_reaches_the_agent_decoded(tmp_path):
    """The gateway sends the decoded body, so it must not relay the provider's ``Content-Encoding``."""
    with provider(Reply(gzip=True)) as upstream:
        table = RoutingTable({"default": ModelRoute(base_url=upstream.url)})
        token = table.mint("agent-1")
        with gateway(table, tmp_path / "journal.jsonl") as server:
            response = ask(server, token, {"model": "m", "messages": []})

    assert (response.json(), response.headers.get("content-encoding")) == (COMPLETION, None)


def test_an_unreachable_provider_gets_a_502_and_the_gateway_keeps_serving(tmp_path):
    table = RoutingTable({"default": ModelRoute(base_url=closed_port_url())})
    token = table.mint("agent-1")
    with gateway(table, tmp_path / "journal.jsonl") as server:
        response = ask(server, token, {"model": "m", "messages": []})
        health = httpx.get(server.base_url + "/health")

    assert (response.status_code, response.json()["error"]["type"], health.status_code) == (
        502,
        "api_error",
        200,
    )


def test_a_stop_of_the_run_ends_the_forwarded_request_and_closes_the_provider_connection(tmp_path):
    """A rollout that stops must not leave the provider generating for nobody."""
    control = RunControl()
    with provider(Reply(hang=True)) as upstream:
        table = RoutingTable({"default": ModelRoute(base_url=upstream.url)})
        token = table.mint("agent-1")
        with gateway(table, tmp_path / "journal.jsonl", request_policy=Stoppable(control)) as server:
            with ThreadPoolExecutor(max_workers=1) as pool:
                pending = pool.submit(ask, server, token, {"model": "m", "messages": []})
                wait_until(lambda: upstream.requests, what="the forwarded request")

                control.request_stop("rollout deadline", stop_reason="timeout")

                assert pending.result(timeout=5).status_code == 502
        assert upstream.disconnected.wait(5), "the provider connection outlived the stop"


def test_the_environment_of_a_token_points_an_openai_client_at_the_gateway(tmp_path):
    """An OpenAI client appends ``/chat/completions`` to ``OPENAI_BASE_URL``."""
    with provider() as upstream:
        table = RoutingTable({"default": ModelRoute(base_url=upstream.url)})
        token = table.mint("agent-1")
        with gateway(table, tmp_path / "journal.jsonl") as server:
            env = server.env_for(token)
            response = httpx.post(
                env["OPENAI_BASE_URL"] + "/chat/completions",
                json={"model": "m", "messages": []},
                headers={"Authorization": "Bearer " + env["OPENAI_API_KEY"]},
            )

    assert (response.status_code, len(upstream.requests)) == (200, 1)


# --- metering ---------------------------------------------------------------------------------


def test_each_relayed_request_is_journaled_with_the_usage_that_the_provider_reported(tmp_path):
    journal_path = tmp_path / "journal.jsonl"
    with provider() as upstream:
        table = RoutingTable({"default": ModelRoute(base_url=upstream.url)})
        token = table.mint("agent-1")
        with gateway(table, journal_path) as server:
            ask(server, token, {"model": "agent-model", "messages": []})
            wait_until(lambda: gateway_records(journal_path), what="the gateway record")

    assert gateway_records(journal_path) == [
        {
            "type": "gateway.request",
            "agent_id": "agent-1",
            "status": "ok",
            "requested_model": "agent-model",
            "upstream_model": "provider-model",
            "base_url": upstream.url,
            "usage": {
                "input_tokens": 11,
                "output_tokens": 7,
                "cached_input_tokens": 3,
                "cache_creation_tokens": 0,
                "reasoning_output_tokens": 2,
                "cost_usd": 0.0,
            },
            "spent_usd": 0.0,
        }
    ]


def test_a_provider_error_is_journaled_with_its_detail_and_without_the_route_key(tmp_path):
    journal_path = tmp_path / "journal.jsonl"
    refusal = {
        "error": {
            "code": "invalid_encrypted_content",
            "type": "invalid_request_error",
            "param": "messages",
            "message": "bad item in a request with Bearer route-secret, key route-secret",
        }
    }
    with provider(Reply(status=400, body=refusal)) as upstream:
        table = RoutingTable({"default": ModelRoute(base_url=upstream.url, api_key="route-secret")})
        token = table.mint("agent-1")
        with gateway(table, journal_path) as server:
            ask(server, token, {"model": "m", "messages": []})
            wait_until(lambda: gateway_records(journal_path), what="the gateway record")

    assert [(record["status"], record["error"]) for record in gateway_records(journal_path)] == [
        (
            "upstream_400",
            {
                "code": "invalid_encrypted_content",
                "type": "invalid_request_error",
                "param": "messages",
                "message": "bad item in a request with [redacted], key [redacted]",
            },
        )
    ]


def test_a_priced_answer_is_charged_to_the_slot_that_asked(tmp_path):
    with provider() as upstream:
        table = RoutingTable({"default": ModelRoute(base_url=upstream.url, pricing=ONE_DOLLAR_A_TOKEN)})
        token, other = table.mint("agent-1"), table.mint("agent-2")
        with gateway(table, tmp_path / "journal.jsonl") as server:
            ask(server, token, {"model": "m", "messages": []})
            wait_until(lambda: token.spent_usd > 0, what="the charge")

    assert (token.spent_usd, other.spent_usd) == (pytest.approx(8.0), 0.0)


@pytest.mark.parametrize("field_name", ["cost", "cost_usd"])
def test_a_cost_that_the_provider_reports_is_charged_instead_of_the_route_price(tmp_path, field_name):
    """OpenRouter reports the amount that it charged, and that amount is authoritative."""
    body = {**COMPLETION, "usage": {**COMPLETION["usage"], field_name: 0.5}}
    with provider(Reply(body=body)) as upstream:
        table = RoutingTable({"default": ModelRoute(base_url=upstream.url, pricing=ONE_DOLLAR_A_TOKEN)})
        token = table.mint("agent-1")
        with gateway(table, tmp_path / "journal.jsonl") as server:
            ask(server, token, {"model": "m", "messages": []})
            wait_until(lambda: token.spent_usd > 0, what="the charge")

    assert token.spent_usd == pytest.approx(0.5)


def test_a_slot_that_spent_its_budget_gets_a_terminal_400_and_is_not_forwarded(tmp_path):
    journal_path = tmp_path / "journal.jsonl"
    with provider() as upstream:
        table = RoutingTable({"default": ModelRoute(base_url=upstream.url, pricing=ONE_DOLLAR_A_TOKEN)})
        token = table.mint("agent-1", budget_usd=8.0)
        with gateway(table, journal_path) as server:
            ask(server, token, {"model": "m", "messages": []})
            wait_until(lambda: token.spent_usd > 0, what="the charge")

            refused = ask(server, token, {"model": "m", "messages": []})

    assert (refused.status_code, refused.json(), len(upstream.requests)) == (
        400,
        error(
            "invalid_request_error",
            "run budget exhausted: spent $8.0000 of $8.0000 -- this will not succeed on retry",
        ),
        1,
    )
    assert gateway_records(journal_path, "budget_exceeded") == [
        {
            "type": "gateway.request",
            "agent_id": "agent-1",
            "status": "budget_exceeded",
            "spent_usd": 8.0,
            "budget_usd": 8.0,
        }
    ]


def test_a_budget_on_a_route_without_prices_is_reported_once(tmp_path):
    """Such a budget never binds, because the spend stays 0."""
    journal_path = tmp_path / "journal.jsonl"
    with provider() as upstream:
        table = RoutingTable({"default": ModelRoute(base_url=upstream.url)})
        token = table.mint("agent-1", budget_usd=1.0)
        with gateway(table, journal_path) as server:
            ask(server, token, {"model": "m", "messages": []})
            ask(server, token, {"model": "m", "messages": []})
            wait_until(lambda: len(gateway_records(journal_path, "ok")) == 2, what="both gateway records")

    assert gateway_records(journal_path, "budget_unenforceable") == [
        {
            "type": "gateway.request",
            "status": "budget_unenforceable",
            "agent_id": "agent-1",
            "base_url": upstream.url,
            "reason": "route has no pricing and the provider reported no cost; budget_usd cannot bind",
        }
    ]


# --- raw model records (ADR-0015) -------------------------------------------------------------


def raw_records(journal_path: Path) -> list[dict[str, Any]]:
    """The ``gateway.raw`` records of the journal, without their envelope."""
    return [
        {key: value for key, value in record.items() if key not in ENVELOPE}
        for record in read_journal(journal_path)
        if record["type"] == "gateway.raw"
    ]


def test_each_gateway_call_writes_a_raw_record_with_step_and_bodies(tmp_path):
    """ADR-0015 C1 & C3: every gateway call writes one ``gateway.raw`` with step, status, and bodies."""
    raw_ok_bytes = (
        b'{"z_ext":{"z_key":1,"a_key":2,"m_key":3},"id":"chatcmpl-ext","object":"chat.completion",'
        b'"model":"ckpt-42","prompt_token_ids":[10,20,30],"choices":[{"index":0,'
        b'"message":{"role":"assistant","content":"pong"},"finish_reason":"stop",'
        b'"token_ids":[40,41],"logprobs":{"content":[{"token":"pong","logprob":-0.1}]},'
        b'"provider_extra":{"kept":true}}],"usage":{"prompt_tokens":3,"completion_tokens":2}}'
    )
    bad_request = error("invalid_request_error", "bad input")
    server_err = error("server_error", "try later")
    html_reply = b"<html><body>Gateway Notice</body></html>"
    nan_reply = b'{"score": NaN}'

    journal_path = tmp_path / "fresh.jsonl"
    with provider(
        Reply(body=raw_ok_bytes),
        Reply(status=400, body=bad_request),
        Reply(status=500, body=server_err),
        Reply(status=200, body=html_reply, headers={"content-type": "text/html"}),
        Reply(status=200, body=nan_reply),
    ) as upstream:
        table = RoutingTable(
            {
                "default": ModelRoute(base_url=upstream.url, upstream_model="ckpt-42"),
                "down": ModelRoute(base_url=closed_port_url()),
            }
        )
        token = table.mint("agent-1")
        with gateway(table, journal_path) as server:
            msg_step1 = [{"role": "user", "content": "step 1"}]
            req_step1 = {"z_param": "keep-order", "model": "agent-model", "messages": msg_step1}
            r1 = ask(server, token, req_step1)
            r1_400 = ask(server, token, {"model": "agent-model", "messages": msg_step1})
            r1_500 = ask(server, token, {"model": "agent-model", "messages": msg_step1})
            r2_html = ask(
                server,
                token,
                {"model": "agent-model", "messages": [*msg_step1, {"role": "user", "content": "step 2"}]},
            )
            r3_nan = ask(
                server,
                token,
                {"model": "agent-model", "messages": [*msg_step1, {"role": "user", "content": "step 3"}]},
            )
            r4_down = ask(
                server,
                token,
                {"model": "down", "messages": [*msg_step1, {"role": "user", "content": "step 4"}]},
            )
            # Pre-route refusals write no gateway.raw record.
            assert ask(server, None, {"model": "agent-model", "messages": []}).status_code == 401
            wait_until(
                lambda: len(gateway_records(journal_path)) == 6, what="all six gateway.request records"
            )

    assert r1.content == raw_ok_bytes
    assert r2_html.content == html_reply
    assert r3_nan.content == nan_reply
    assert (r1_400.status_code, r1_500.status_code, r4_down.status_code) == (400, 500, 502)

    raws = raw_records(journal_path)
    assert [(r["step"], r["status"], r["http_status"]) for r in raws] == [
        (1, "ok", 200),
        (1, "upstream_400", 400),
        (1, "upstream_500", 500),
        (2, "ok", 200),
        (3, "ok", 200),
        (4, "upstream_error", 502),
    ]
    assert list(raws[0]["request"].keys()) == ["z_param", "model", "messages"]
    assert raws[0]["request"]["model"] == "ckpt-42"
    assert list(raws[0]["response"].keys()) == [
        "z_ext",
        "id",
        "object",
        "model",
        "prompt_token_ids",
        "choices",
        "usage",
    ]
    assert list(raws[0]["response"]["z_ext"].keys()) == ["z_key", "a_key", "m_key"]
    assert raws[0]["response"]["prompt_token_ids"] == [10, 20, 30]
    assert raws[0]["response"]["choices"][0]["token_ids"] == [40, 41]
    assert raws[0]["response"]["choices"][0]["logprobs"] == {"content": [{"token": "pong", "logprob": -0.1}]}
    assert raws[0]["response"]["choices"][0]["provider_extra"] == {"kept": True}
    assert raws[1]["response"] == bad_request
    assert raws[2]["response"] == server_err
    assert raws[3]["response"] == html_reply.decode("utf-8")
    assert raws[4]["response"] == nan_reply.decode("utf-8")
    assert raws[5]["response"] == r4_down.json()
    assert [r["status"] for r in gateway_records(journal_path)] == [
        "ok",
        "upstream_400",
        "upstream_500",
        "ok",
        "ok",
        "upstream_error",
    ]

    # Resumed first_step=3 with a locally inserted reply (and retry) followed by an upstream step 4.
    inserted_msg = {"role": "assistant", "content": "Inserted reply."}

    class InsertFirstDigest:
        control = None

        def __init__(self) -> None:
            self._first: list[dict[str, Any]] | None = None

        def prepare_model_request(self, payload: dict[str, Any]) -> dict[str, Any] | LocalReply:
            msgs = payload.get("messages")
            if self._first is None:
                self._first = msgs
            if msgs == self._first:
                return LocalReply(message=inserted_msg)
            return payload

    resumed_journal = tmp_path / "resumed.jsonl"
    with provider() as upstream:
        table = RoutingTable({"default": ModelRoute(base_url=upstream.url)})
        token = table.mint("agent-1")
        with gateway(table, resumed_journal, request_policy=InsertFirstDigest(), first_step=3) as server:
            first_msgs = [{"role": "user", "content": "resume point"}]
            r_ins_1 = ask(server, token, {"model": "m", "messages": first_msgs})
            r_ins_2 = ask(server, token, {"model": "m", "messages": first_msgs})
            r_next = ask(server, token, {"model": "m", "messages": [*first_msgs, inserted_msg]})
            wait_until(lambda: len(gateway_records(resumed_journal)) == 3, what="resumed gateway records")

    assert (r_ins_1.status_code, r_ins_2.status_code, r_next.status_code) == (200, 200, 200)
    assert len(upstream.requests) == 1
    resumed_raws = raw_records(resumed_journal)
    assert [(r["step"], r["status"], r["http_status"]) for r in resumed_raws] == [
        (3, "inserted", 200),
        (3, "inserted", 200),
        (4, "ok", 200),
    ]
    assert resumed_raws[0]["response"] == r_ins_1.json()
    assert resumed_raws[1]["response"] == r_ins_2.json()
    assert resumed_raws[2]["response"] == COMPLETION


def test_no_raw_record_contains_the_provider_key_or_slot_token(tmp_path):
    """ADR-0015 C2: neither provider key nor slot token ever enters ``trajectory.jsonl``."""
    # Split so tests/repo/test_hygiene.py does not flag the fake test key as a tracked credential.
    key = "sk-" + "FAKE-provider-key-0123456789"
    echo_400 = {"error": {"message": f"Invalid Authorization: Bearer {key} (key={key})"}}
    echo_200_choice = {
        "id": "chatcmpl-choice-err",
        "object": "chat.completion",
        "model": "provider-model",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": ""},
                "finish_reason": "error",
                "error": {"code": 502, "message": f"Upstream failed using {key}"},
            }
        ],
    }
    journal_path = tmp_path / "trajectory.jsonl"
    with provider(
        Reply(status=200, body=COMPLETION),
        Reply(status=400, body=echo_400),
        Reply(status=200, body=echo_200_choice),
    ) as upstream:
        table = RoutingTable(
            {
                "default": ModelRoute(base_url=upstream.url, api_key=key),
                "bad-header": ModelRoute(base_url=upstream.url, api_key=key + "\n"),
            }
        )
        token = table.mint("agent-1")
        with gateway(table, journal_path) as server:
            r_ok = ask(server, token, {"model": "m", "messages": [{"role": "user", "content": "t1"}]})
            r_400 = ask(server, token, {"model": "m", "messages": [{"role": "user", "content": "t2"}]})
            r_choice = ask(server, token, {"model": "m", "messages": [{"role": "user", "content": "t3"}]})
            r_conn = ask(
                server, token, {"model": "bad-header", "messages": [{"role": "user", "content": "t4"}]}
            )
            wait_until(lambda: len(gateway_records(journal_path)) == 4, what="all four gateway records")

    assert (r_ok.status_code, r_400.status_code, r_choice.status_code, r_conn.status_code) == (
        200,
        400,
        200,
        502,
    )
    journal_text = journal_path.read_text(encoding="utf-8")
    assert key not in journal_text
    assert token.token not in journal_text

    raws = raw_records(journal_path)
    assert [(r["step"], r["status"], r["http_status"]) for r in raws] == [
        (1, "ok", 200),
        (2, "upstream_400", 400),
        (3, "ok", 200),
        (4, "upstream_error", 502),
    ]
    assert raws[0]["response"] == COMPLETION
    assert "[redacted]" in json.dumps(raws[1]["response"])
    assert "[redacted]" in json.dumps(raws[2]["response"])
    assert "[redacted]" in json.dumps(raws[3]["response"])


def test_c2_redacts_secrets_in_200_replies_requests_extensions_and_error_summaries(tmp_path):
    """ADR-0015 C2: redact route key and slot token across 200 replies, requests, and errors."""
    route_secret = "synth-route-secret-0123456789"
    journal_path = tmp_path / "trajectory.jsonl"

    class LocalEcho:
        control = None

        def prepare_model_request(self, payload: dict[str, Any]) -> dict[str, Any] | LocalReply:
            if payload.get("local_only"):
                return LocalReply(message={"role": "assistant", "content": f"local {route_secret}"})
            return payload

    table = RoutingTable({"down": ModelRoute(base_url=closed_port_url(), api_key=route_secret)})
    token = table.mint("agent-1")
    ok_200_body = {
        "z_ext": {"first": f"ext {route_secret}", f"key_{token.token}": "kept"},
        "id": "chatcmpl-c2-200",
        "object": "chat.completion",
        "model": f"m-{route_secret}",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": f"reply {route_secret} and {token.token}"},
                "finish_reason": "stop",
            }
        ],
    }
    ok_200_bytes = json.dumps(ok_200_body).encode()
    err_400_echo_slot = {"error": {"message": f"rejected Bearer {token.token} and {route_secret}"}}

    with provider(
        Reply(status=200, body=ok_200_bytes),
        Reply(status=400, body=err_400_echo_slot),
    ) as upstream:
        table._routes["default"] = ModelRoute(base_url=upstream.url, api_key=route_secret)
        with gateway(table, journal_path, request_policy=LocalEcho()) as server:
            r_200 = ask(
                server,
                token,
                {
                    "model": "m",
                    "messages": [{"role": "user", "content": f"req {route_secret} {token.token}"}],
                },
            )
            r_400 = ask(
                server,
                token,
                {"model": "m", "messages": [{"role": "user", "content": f"slot {token.token}"}]},
            )
            r_502 = ask(
                server,
                token,
                {"model": "down", "messages": [{"role": "user", "content": f"down {token.token}"}]},
            )
            r_local = ask(
                server,
                token,
                {
                    "model": "m",
                    "local_only": True,
                    "messages": [{"role": "user", "content": f"local {token.token}"}],
                },
            )
            wait_until(lambda: len(gateway_records(journal_path)) == 4, what="four C2 records")

    # Relayed 200 bytes to client remain unchanged.
    assert r_200.status_code == 200 and r_200.content == ok_200_bytes
    assert (r_400.status_code, r_502.status_code, r_local.status_code) == (400, 502, 200)
    assert route_secret in r_local.json()["choices"][0]["message"]["content"]

    journal_text = journal_path.read_text(encoding="utf-8")
    assert route_secret not in journal_text
    assert token.token not in journal_text

    raws = raw_records(journal_path)
    assert list(raws[0]["response"].keys()) == ["z_ext", "id", "object", "model", "choices"]
    assert list(raws[0]["response"]["z_ext"].keys()) == ["first", "key_[redacted]"]
    assert raws[0]["response"]["z_ext"]["first"] == "ext [redacted]"
    assert raws[0]["response"]["choices"][0]["message"]["content"] == "reply [redacted] and [redacted]"
    assert raws[0]["request"]["messages"][0]["content"] == "req [redacted] [redacted]"
    assert raws[1]["request"]["messages"][0]["content"] == "slot [redacted]"
    assert raws[2]["request"]["messages"][0]["content"] == "down [redacted]"
    assert raws[3]["request"]["messages"][0]["content"] == "local [redacted]"
    assert raws[3]["response"]["choices"][0]["message"]["content"] == "local [redacted]"

    reqs = gateway_records(journal_path)
    assert reqs[0]["upstream_model"] == "m-[redacted]"
    assert reqs[1]["error"] == {"message": "rejected [redacted] and [redacted]"}


def test_non_integer_usage_writes_one_raw_record_matching_client_status(tmp_path):
    """ADR-0015 C1: bad usage counts do not emit a second 502 raw record after client delivery."""
    ok_body = b'{"choices":[],"usage":{"prompt_tokens":"unknown"}}'
    err_body = b'{"error":{"message":"busy"},"usage":{"prompt_tokens":"unknown"}}'
    journal_path = tmp_path / "usage.jsonl"

    with provider(Reply(status=200, body=ok_body), Reply(status=500, body=err_body)) as upstream:
        table = RoutingTable({"default": ModelRoute(base_url=upstream.url)})
        token = table.mint("agent-1")
        with gateway(table, journal_path) as server:
            r_ok = ask(server, token, {"model": "m", "messages": [{"role": "user", "content": "a"}]})
            r_err = ask(server, token, {"model": "m", "messages": [{"role": "user", "content": "b"}]})
            wait_until(lambda: len(gateway_records(journal_path)) == 2, what="two usage records")

    assert (r_ok.status_code, r_ok.content == ok_body) == (200, True)
    assert (r_err.status_code, r_err.content == err_body) == (500, True)
    assert [(r["step"], r["status"], r["http_status"]) for r in raw_records(journal_path)] == [
        (1, "ok", 200),
        (2, "upstream_500", 500),
    ]
    assert [r["status"] for r in gateway_records(journal_path)] == ["ok", "upstream_500"]


def test_non_json_reply_is_decoded_using_declared_charset(tmp_path):
    """ADR-0015 C1 & E20: non-JSON text is decoded using its declared charset; relay bytes stay intact."""
    latin1_body = "café".encode("latin1")
    journal_path = tmp_path / "charset.jsonl"

    with provider(
        Reply(status=502, body=latin1_body, headers={"Content-Type": "text/plain; charset=iso-8859-1"})
    ) as upstream:
        table = RoutingTable({"default": ModelRoute(base_url=upstream.url)})
        token = table.mint("agent-1")
        with gateway(table, journal_path) as server:
            r = ask(server, token, {"model": "m", "messages": [{"role": "user", "content": "hi"}]})
            wait_until(lambda: gateway_records(journal_path), what="charset record")

    assert (r.status_code, r.content, r.text) == (502, latin1_body, "café")
    assert [raw["response"] for raw in raw_records(journal_path)] == ["café"]


def test_numeric_extension_values_preserve_decimal_precision_as_json_numbers(tmp_path):
    """ADR-0015 C1 & E20: high-precision and very small decimals survive on disk as JSON numbers."""
    raw_bytes = b'{"z_ext":{"a":1,"scores":[0.1234567890123456789,1e-400]},"choices":[]}'
    journal_path = tmp_path / "decimal.jsonl"

    with provider(Reply(status=200, body=raw_bytes)) as upstream:
        table = RoutingTable({"default": ModelRoute(base_url=upstream.url)})
        token = table.mint("agent-1")
        with gateway(table, journal_path) as server:
            r = ask(server, token, {"model": "m", "messages": [{"role": "user", "content": "hi"}]})
            wait_until(lambda: gateway_records(journal_path), what="decimal record")

    assert (r.status_code, r.content) == (200, raw_bytes)
    rows = [json.loads(line, parse_float=Decimal) for line in journal_path.read_bytes().splitlines()]
    [raw] = [row for row in rows if row["type"] == "gateway.raw"]
    assert list(raw["response"].keys()) == ["z_ext", "choices"]
    assert list(raw["response"]["z_ext"].keys()) == ["a", "scores"]
    assert raw["response"]["z_ext"]["scores"] == [Decimal("0.1234567890123456789"), Decimal("1E-400")]
