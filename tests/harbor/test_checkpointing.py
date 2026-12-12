"""``StepCheckpointPolicy`` behind a real gateway, with a scripted provider and scripted snapshots."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest

from sprout.harbor.checkpoint import StepCheckpointPolicy
from sprout.worker.gateway.routing import DEFAULT_ROUTE, ModelRoute, RoutingTable
from sprout.worker.gateway.server import GatewayServer
from sprout.worker.run.journal import JournalWriter, read_journal
from tests.harbor.model import last_reply, terminal_reply
from tests.support.http import chat_server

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

    def __init__(self, agent: Agent, policy: StepCheckpointPolicy, journal_path: Path) -> None:
        self.agent, self.policy = agent, policy
        self._journal_path = journal_path

    def checkpoints(self, *keys: str) -> list[tuple[Any, ...]]:
        records = read_journal(self._journal_path)
        return [tuple(r[key] for key in keys) for r in records if r["type"] == "checkpoint.captured"]


@contextmanager
def running(tmp_path: Path, sandbox: Sandbox, *replies: Any, first_step: int = 1) -> Iterator[Run]:
    path = tmp_path / "trajectory.jsonl"
    with chat_server(list(replies)) as provider, JournalWriter(path, run_id="run-1") as journal:
        table = RoutingTable({DEFAULT_ROUTE: ModelRoute(base_url=provider.url, api_key="key")})
        token = table.mint("agent", run_id="run-1").token
        policy = StepCheckpointPolicy(
            journal=journal,
            take_snapshot=sandbox.take_snapshot,
            session_ckpt="/conversation",
            first_step=first_step,
        )
        with GatewayServer(table, journal=journal, request_policy=policy) as server:
            yield Run(Agent(server.base_url, token, sandbox), policy, path)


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


@pytest.mark.parametrize("change", [{"temperature": 0.5}, {"tools": []}], ids=str)
def test_the_policy_returns_each_request_unchanged(tmp_path, change):
    with running(tmp_path, Sandbox()) as run:
        payload = {"messages": [TASK], **change}

        assert run.policy.prepare_model_request(payload) is payload
