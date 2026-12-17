"""``StepCheckpointPolicy`` behind a real gateway, with a scripted provider and scripted snapshots."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest

from sprout._run.events import Usage
from sprout._run.journal import JournalWriter, read_journal
from sprout.gateway.routing import DEFAULT_ROUTE, ModelRoute, RoutingTable
from sprout.gateway.server import GatewayServer
from sprout.harbor.checkpoint import StepCheckpointPolicy
from tests.gateway.test_server import Reply
from tests.gateway.test_server import provider as raw_provider
from tests.harbor.model import last_reply, terminal_reply
from tests.support.http import chat_server, silent_endpoint
from tests.support.waiting import wait_until

TASK = {"role": "user", "content": "Solve the task."}


class Sandbox:
    """Snapshots by name. A step in ``failures`` has none. ``events`` is the order of what happened."""

    def __init__(self, failures: tuple[int, ...] = ()) -> None:
        self.failures = failures
        self.events: list[str] = []

    def take_snapshot(self, name: str) -> str | None:
        self.events.append(name)
        return None if int(name.removeprefix("step-")) in self.failures else f"sbx-{name}"


class Agent:
    """An agent whose history grows by each reply and the result of each tool call, as OpenHands's does."""

    def __init__(self, url: str, token: str, sandbox: Sandbox) -> None:
        self._url, self._token, self._sandbox = url, token, sandbox
        self.messages: list[dict[str, Any]] = [TASK]

    def request(self) -> httpx.Response:
        """Send the history. The provider's reply does not enter it."""
        return httpx.post(
            f"{self._url}/v1/chat/completions",
            json={"model": "m", "messages": self.messages},
            headers={"Authorization": f"Bearer {self._token}"},
            timeout=10,
        )

    def turn(self) -> None:
        """Send the history, run each tool call of the reply, and add the reply and the results."""
        response = self.request()
        assert response.status_code == 200, response.text
        message = response.json()["choices"][0]["message"]
        self.messages = [*self.messages, message]
        for call in message.get("tool_calls", []):
            self._sandbox.events.append("tool call")
            result = {"role": "tool", "tool_call_id": call["id"], "content": "ok"}
            self.messages = [*self.messages, result]


class Run:
    """One run of an agent through the gateway, and the checkpoints that its journal names."""

    def __init__(
        self,
        agent: Agent,
        policy: StepCheckpointPolicy,
        journal_path: Path,
        requests: list[dict[str, Any]] | None = None,
    ) -> None:
        self.agent, self.policy = agent, policy
        self._journal_path = journal_path
        self.requests: list[dict[str, Any]] = requests if requests is not None else []

    def checkpoints(self, *keys: str) -> list[tuple[Any, ...]]:
        records = read_journal(self._journal_path)
        return [tuple(r[key] for key in keys) for r in records if r["type"] == "checkpoint.captured"]


@contextmanager
def running(
    tmp_path: Path,
    sandbox: Sandbox,
    *replies: Any,
    first_step: int = 1,
    inserted_message: dict[str, Any] | None = None,
) -> Iterator[Run]:
    path = tmp_path / "trajectory.jsonl"
    with chat_server(list(replies)) as provider:
        with running_against(
            provider.url,
            path,
            sandbox,
            first_step=first_step,
            inserted_message=inserted_message,
            requests=provider.requests,
        ) as run:
            yield run


@contextmanager
def running_against(
    url: str,
    path: Path,
    sandbox: Sandbox | None,
    *,
    first_step: int = 1,
    inserted_message: dict[str, Any] | None = None,
    requests: list[dict[str, Any]] | None = None,
) -> Iterator[Run]:
    """A run whose journal is ``path``, with the provider at ``url``."""
    with JournalWriter(path, run_id="run-1") as journal:
        table = RoutingTable({DEFAULT_ROUTE: ModelRoute(base_url=url, api_key="key")})
        token = table.mint("agent", run_id="run-1").token
        policy = StepCheckpointPolicy(
            journal=journal,
            take_snapshot=sandbox.take_snapshot if sandbox is not None else None,
            session_ckpt="/conversation",
            first_step=first_step,
            inserted_message=inserted_message,
        )
        with GatewayServer(table, journal=journal, request_policy=policy) as server:
            yield Run(Agent(server.base_url, token, sandbox or Sandbox()), policy, path, requests)


def test_each_reply_is_one_step_captured_after_its_tool_calls(tmp_path):
    sandbox = Sandbox()
    with running(tmp_path, sandbox, terminal_reply("a"), terminal_reply("b"), last_reply()) as run:
        for _ in range(3):
            run.agent.turn()
        run.policy.capture_final()

        assert sandbox.events == ["tool call", "step-1", "tool call", "step-2", "step-3"]
        assert run.checkpoints("step", "snapshot_id", "captured", "reason", "final") == [
            (1, "sbx-step-1", True, "captured", False),
            (2, "sbx-step-2", True, "captured", False),
            (3, "sbx-step-3", True, "captured", True),
        ]


def test_a_checkpoint_says_what_it_holds_and_who_captured_it(tmp_path):
    with running(tmp_path, Sandbox(), last_reply()) as run:
        run.agent.turn()
        run.policy.capture_final()

        assert run.checkpoints("disk_only", "session_ckpt", "source") == [(True, "/conversation", "gateway")]


def test_parallel_tool_calls_are_one_step(tmp_path):
    sandbox = Sandbox()
    with running(tmp_path, sandbox, terminal_reply("a", "b"), last_reply()) as run:
        run.agent.turn()
        run.agent.turn()

        assert sandbox.events == ["tool call", "tool call", "step-1"]


def test_an_identical_retry_captures_nothing(tmp_path):
    sandbox = Sandbox()
    overloaded = (503, {"error": {"message": "overloaded"}})
    with running(
        tmp_path, sandbox, terminal_reply("a"), overloaded, terminal_reply("b"), last_reply()
    ) as run:
        run.agent.turn()
        assert run.agent.request().status_code == 503
        run.agent.turn()
        run.agent.turn()
        run.policy.capture_final()

        assert run.checkpoints("step", "snapshot_id") == [
            (1, "sbx-step-1"),
            (2, "sbx-step-2"),
            (3, "sbx-step-3"),
        ]


def test_a_malformed_reply_is_one_step(tmp_path):
    """OpenHands answers a tool call that it cannot parse with an error, and asks the model again."""
    malformed = terminal_reply("a")
    malformed["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] = '{"command": '
    sandbox = Sandbox()
    with running(tmp_path, sandbox, malformed, terminal_reply("b"), last_reply()) as run:
        for _ in range(3):
            run.agent.turn()

        assert run.checkpoints("step", "snapshot_id") == [(1, "sbx-step-1"), (2, "sbx-step-2")]


def test_a_failed_snapshot_names_no_snapshot_and_the_request_goes_on(tmp_path):
    with running(
        tmp_path, Sandbox(failures=(2,)), terminal_reply("a"), terminal_reply("b"), last_reply()
    ) as run:
        for _ in range(3):
            run.agent.turn()  # A request that the gateway refused fails here.
        run.policy.capture_final()

        assert run.checkpoints("step", "snapshot_id", "captured", "reason") == [
            (1, "sbx-step-1", True, "captured"),
            (2, "", False, "failed"),
            (3, "sbx-step-3", True, "captured"),
        ]


def test_a_resume_from_step_2_captures_step_3_next(tmp_path):
    """Its first request is the one after step 2, whose snapshot exists already."""
    sandbox = Sandbox()
    with running(tmp_path, sandbox, terminal_reply("c"), last_reply(), first_step=3) as run:
        run.agent.turn()
        run.agent.turn()
        run.policy.capture_final()

        assert sandbox.events == ["tool call", "step-3", "step-4"]
        assert run.checkpoints("step", "final") == [(3, False), (4, True)]


def test_a_run_without_a_model_request_has_no_final_step(tmp_path):
    sandbox = Sandbox()
    with running(tmp_path, sandbox) as run:
        run.policy.capture_final()

    assert sandbox.events == []


def test_an_agent_that_outlives_its_run_captures_nothing_more(tmp_path):
    sandbox = Sandbox()
    with running(tmp_path, sandbox, terminal_reply("a")) as run:
        run.agent.turn()
        run.policy.close()

        assert run.agent.request().status_code == 400

    assert sandbox.events == ["tool call"]


def test_the_end_of_a_run_cancels_an_unanswered_request_and_waits_for_its_record(tmp_path):
    """The journal closes right after ``close``, so the record must be in it by then."""
    path = tmp_path / "trajectory.jsonl"
    with silent_endpoint(1) as (url, opened), ThreadPoolExecutor(max_workers=1) as pool:
        with running_against(url, path, Sandbox()) as run:
            pending = pool.submit(run.agent.request)
            assert opened.wait(5), "the gateway did not forward the request"

            run.policy.close()

            [record] = [r for r in read_journal(path) if r["type"] == "gateway.request"]
            assert pending.result(timeout=5).status_code == 502
    assert (record["status"], record["error"]) == (
        "upstream_error",
        "RunAborted: the agent's run is over",
    )


def test_the_end_of_a_run_waits_for_a_capture_in_progress_and_the_request_behind_it(tmp_path):
    capturing, go_on = threading.Event(), threading.Event()

    class SlowSandbox(Sandbox):
        def take_snapshot(self, name: str) -> str | None:
            capturing.set()
            assert go_on.wait(5)
            return super().take_snapshot(name)

    with running(tmp_path, SlowSandbox(), terminal_reply("a"), last_reply()) as run:
        run.agent.turn()
        with ThreadPoolExecutor(max_workers=2) as pool:
            pending = pool.submit(run.agent.request)
            assert capturing.wait(5)
            closing = pool.submit(run.policy.close)
            wait_until(lambda: run.policy.control.reason, what="the stop of the run")
            assert not closing.done()
            go_on.set()
            closing.result(timeout=5)

            assert run.checkpoints("step", "snapshot_id") == [(1, "sbx-step-1")]
            statuses = [
                r["status"]
                for r in read_journal(tmp_path / "trajectory.jsonl")
                if r["type"] == "gateway.request"
            ]
            assert (statuses, pending.result(timeout=5).status_code) == (["ok", "upstream_error"], 502)


@pytest.mark.parametrize("change", [{"temperature": 0.5}, {"tools": []}], ids=str)
def test_the_policy_returns_each_request_unchanged(tmp_path, change):
    with running(tmp_path, Sandbox()) as run:
        payload = {"messages": [TASK], **change}

        assert run.policy.prepare_model_request(payload) is payload


def test_an_inserted_message_answers_the_first_request_locally_and_forwards_the_rest(tmp_path):
    inserted = {
        "role": "assistant",
        "content": "Check the log first.",
        "tool_calls": [
            {
                "id": "call_inserted_1",
                "type": "function",
                "function": {"name": "terminal", "arguments": '{"command": "echo inserted >> log.txt"}'},
            }
        ],
    }
    sandbox = Sandbox()
    with running(
        tmp_path,
        sandbox,
        terminal_reply("d"),
        last_reply(),
        first_step=3,
        inserted_message=inserted,
    ) as run:
        run.agent.turn()
        assert run.requests == []
        before_req_4 = list(run.agent.messages)

        run.agent.turn()
        before_req_5 = list(run.agent.messages)

        run.agent.turn()
        run.policy.capture_final()

        assert len(run.requests) == 2
        assert run.requests[0] == {"model": "m", "messages": before_req_4}
        assert run.requests[1] == {"model": "m", "messages": before_req_5}
        assert sandbox.events == ["tool call", "step-3", "tool call", "step-4", "step-5"]
        assert run.checkpoints("step", "final") == [(3, False), (4, False), (5, True)]


def test_an_identical_retry_of_the_first_request_still_gets_the_inserted_message_locally(tmp_path):
    inserted = {
        "role": "assistant",
        "content": "Check the log first.",
        "tool_calls": [
            {
                "id": "call_inserted_1",
                "type": "function",
                "function": {"name": "terminal", "arguments": '{"command": "echo inserted >> log.txt"}'},
            }
        ],
    }
    sandbox = Sandbox()
    with running(
        tmp_path,
        sandbox,
        terminal_reply("d"),
        last_reply(),
        first_step=3,
        inserted_message=inserted,
    ) as run:
        dropped = run.agent.request()
        assert dropped.status_code == 200
        assert dropped.json()["choices"][0]["message"] == inserted
        assert (run.requests, sandbox.events) == ([], [])

        run.agent.turn()
        assert run.requests == []
        assert sandbox.events == ["tool call"]
        before_req_4 = list(run.agent.messages)

        run.agent.turn()
        run.agent.turn()
        run.policy.capture_final()
        run.policy.close()

        assert len(run.requests) == 2
        assert run.requests[0] == {"model": "m", "messages": before_req_4}
        assert sandbox.events == ["tool call", "step-3", "tool call", "step-4", "step-5"]
        assert run.checkpoints("step", "final") == [(3, False), (4, False), (5, True)]

    gateway_records = [
        r for r in read_journal(tmp_path / "trajectory.jsonl") if r["type"] == "gateway.request"
    ]
    assert [r["status"] for r in gateway_records] == ["inserted", "inserted", "ok", "ok"]
    assert all(r["usage"] == Usage().as_dict() for r in gateway_records[:2])


@pytest.mark.parametrize(
    "inserted",
    [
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
        },
        {"role": "assistant", "content": "Done."},
    ],
    ids=["with-tool-call", "text-only"],
)
def test_an_inserted_answer_is_journaled_with_zero_usage_and_close_does_not_wait(tmp_path, inserted):
    with running(tmp_path, Sandbox(), first_step=3, inserted_message=inserted) as run:
        run.agent.turn()
        started = time.monotonic()
        run.policy.close()
        elapsed = time.monotonic() - started

    assert run.requests == []
    assert elapsed < 1.0
    [record] = [r for r in read_journal(tmp_path / "trajectory.jsonl") if r["type"] == "gateway.request"]
    assert (record["status"], record["usage"], record["spent_usd"]) == ("inserted", Usage().as_dict(), 0.0)


def test_disabling_snapshots_skips_captures_but_keeps_step_counts_and_close_semantics(tmp_path):
    """ADR-0012 UC-7: ``take_snapshot=None`` skips checkpoints while advancing ``_step`` and keeping close."""
    path = tmp_path / "trajectory.jsonl"
    with chat_server([terminal_reply("a"), terminal_reply("b"), last_reply()]) as provider:
        with running_against(provider.url, path, None, requests=provider.requests) as run:
            for _ in range(3):
                run.agent.turn()
            run.policy.capture_final()
            run.policy.close()
            assert run.policy._step == 3
            assert run.agent.request().status_code == 400
            assert run.checkpoints("step") == []

    # Open requests are still cancelled and waited for when snapshots are off.
    cancel_path = tmp_path / "cancel.jsonl"
    with silent_endpoint(1) as (url, opened), ThreadPoolExecutor(max_workers=1) as pool:
        with running_against(url, cancel_path, None) as run:
            pending = pool.submit(run.agent.request)
            assert opened.wait(5)
            run.policy.close()
            assert pending.result(timeout=5).status_code == 502
            assert run.checkpoints("step") == []
    assert [r["status"] for r in read_journal(cancel_path) if r["type"] == "gateway.request"] == [
        "upstream_error"
    ]

    # Pending assistant message at final step still raises when snapshots are off.
    ended_path = tmp_path / "ended.jsonl"
    with running_against(
        "http://127.0.0.1:1", ended_path, None, inserted_message={"role": "assistant"}
    ) as run:
        with pytest.raises(ValueError, match="not inserted"):
            run.policy.capture_final()


def test_raw_records_match_step_numbers_across_retries_resumes_and_inserted_replies(tmp_path):
    """ADR-0015 C1 & C3: ``gateway.raw`` steps match checkpoints across retries, resumes, and inserts."""
    fresh_dir = tmp_path / "fresh"
    overloaded = (503, {"error": {"message": "overloaded"}})
    with running(
        fresh_dir, Sandbox(), terminal_reply("a"), overloaded, terminal_reply("b"), last_reply()
    ) as run:
        run.agent.turn()
        assert run.agent.request().status_code == 503
        run.agent.turn()
        run.agent.turn()
        run.policy.capture_final()
        started = time.monotonic()
        run.policy.close()
        elapsed_fresh = time.monotonic() - started
        fresh_checkpoints = run.checkpoints("step", "final")

    assert elapsed_fresh < 1.0
    fresh_records = read_journal(fresh_dir / "trajectory.jsonl")
    fresh_raws = [r for r in fresh_records if r["type"] == "gateway.raw"]
    fresh_reqs = [r for r in fresh_records if r["type"] == "gateway.request"]
    assert [(r["step"], r["status"], r["http_status"]) for r in fresh_raws] == [
        (1, "ok", 200),
        (2, "upstream_503", 503),
        (2, "ok", 200),
        (3, "ok", 200),
    ]
    assert [r["status"] for r in fresh_reqs] == ["ok", "upstream_503", "ok", "ok"]
    assert fresh_checkpoints == [(1, False), (2, False), (3, True)]

    resumed_dir = tmp_path / "resumed"
    inserted = {
        "role": "assistant",
        "content": "Check the log first.",
        "tool_calls": [
            {
                "id": "call_inserted_1",
                "type": "function",
                "function": {"name": "terminal", "arguments": '{"command": "echo inserted >> log.txt"}'},
            }
        ],
    }
    with running(
        resumed_dir,
        Sandbox(),
        terminal_reply("d"),
        last_reply(),
        first_step=3,
        inserted_message=inserted,
    ) as run:
        assert run.agent.request().status_code == 200
        run.agent.turn()
        run.agent.turn()
        run.agent.turn()
        run.policy.capture_final()
        started = time.monotonic()
        run.policy.close()
        elapsed_resumed = time.monotonic() - started
        resumed_checkpoints = run.checkpoints("step", "final")

    assert elapsed_resumed < 1.0
    resumed_records = read_journal(resumed_dir / "trajectory.jsonl")
    resumed_raws = [r for r in resumed_records if r["type"] == "gateway.raw"]
    resumed_reqs = [r for r in resumed_records if r["type"] == "gateway.request"]
    assert [(r["step"], r["status"], r["http_status"]) for r in resumed_raws] == [
        (3, "inserted", 200),
        (3, "inserted", 200),
        (4, "ok", 200),
        (5, "ok", 200),
    ]
    assert resumed_raws[0]["response"]["choices"][0]["message"] == inserted
    assert [r["status"] for r in resumed_reqs] == ["inserted", "inserted", "ok", "ok"]
    assert resumed_checkpoints == [(3, False), (4, False), (5, True)]


def test_steps_are_numbered_in_raw_records_when_snapshots_are_off(tmp_path):
    """ADR-0015 C7: ``take_snapshot=None`` still numbers every ``gateway.raw`` step (fresh and resumed)."""
    fresh_path = tmp_path / "no-snap-fresh.jsonl"
    transient = (500, {"error": {"message": "temporary failure"}})
    with chat_server([terminal_reply("a"), transient, terminal_reply("b"), last_reply()]) as provider:
        with running_against(provider.url, fresh_path, None, requests=provider.requests) as run:
            run.agent.turn()
            assert run.agent.request().status_code == 500
            run.agent.turn()
            run.agent.turn()
            run.policy.capture_final()
            run.policy.close()
            assert run.policy._step == 3
            assert run.checkpoints("step") == []

    fresh_raws = [r for r in read_journal(fresh_path) if r["type"] == "gateway.raw"]
    assert [(r["step"], r["status"], r["http_status"]) for r in fresh_raws] == [
        (1, "ok", 200),
        (2, "upstream_500", 500),
        (2, "ok", 200),
        (3, "ok", 200),
    ]

    resumed_path = tmp_path / "no-snap-resumed.jsonl"
    inserted = {
        "role": "assistant",
        "content": "Inserted with snapshots off.",
        "tool_calls": [
            {
                "id": "call_inserted_nosnap",
                "type": "function",
                "function": {"name": "terminal", "arguments": '{"command": "echo ok"}'},
            }
        ],
    }
    with chat_server([last_reply()]) as provider:
        with running_against(
            provider.url,
            resumed_path,
            None,
            first_step=3,
            inserted_message=inserted,
            requests=provider.requests,
        ) as run:
            run.agent.turn()
            run.agent.turn()
            run.policy.capture_final()
            run.policy.close()
            assert run.policy._step == 4
            assert run.checkpoints("step") == []

    resumed_raws = [r for r in read_journal(resumed_path) if r["type"] == "gateway.raw"]
    assert [(r["step"], r["status"], r["http_status"]) for r in resumed_raws] == [
        (3, "inserted", 200),
        (4, "ok", 200),
    ]
    assert resumed_raws[0]["response"]["choices"][0]["message"] == inserted


def test_out_of_range_usage_count_still_writes_summary_and_close_returns_immediately(tmp_path):
    """ADR-0015 C3 & E20: an overflowing usage count keeps client bytes, summary, and fast ``close()``."""
    body = b'{"choices":[],"usage":{"prompt_tokens":1e400}}'
    journal_path = tmp_path / "overflow.jsonl"

    with raw_provider(Reply(body=body)) as upstream:
        with running_against(upstream.url, journal_path, None) as run:
            response = run.agent.request()
            started = time.monotonic()
            run.policy.close()
            elapsed = time.monotonic() - started

    assert response.status_code == 200
    assert response.content == body
    assert elapsed < 1.0
    records = read_journal(journal_path)
    raws = [r for r in records if r["type"] == "gateway.raw"]
    reqs = [r for r in records if r["type"] == "gateway.request"]
    assert [(r["step"], r["status"], r["http_status"]) for r in raws] == [(1, "ok", 200)]
    assert [r["status"] for r in reqs] == ["ok"]
    assert reqs[0]["usage"]["input_tokens"] == 0
