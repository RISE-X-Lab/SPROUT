"""``SproutOpenHandsSDK`` on fakes: what it refuses, what the sandbox gets, and what its journal says.

``test_live.py`` runs the real agent in a real sandbox.
"""

from __future__ import annotations

import pytest

pytest.importorskip("harbor", reason="install the harbor extra: pip install -e '.[harbor]'")

from harbor.agents.installed.openhands_sdk import OpenHandsSDK  # noqa: E402
from harbor.models.agent.context import AgentContext  # noqa: E402
from harbor.models.task.config import NetworkMode, NetworkPolicy  # noqa: E402

from sprout.harbor import SproutOpenHandsSDK, openhands  # noqa: E402
from sprout.worker.run.journal import read_journal  # noqa: E402

pytestmark = pytest.mark.anyio

CONNECTION = {"LLM_API_KEY": "provider-key", "LLM_BASE_URL": "http://provider.example/v1"}


@pytest.fixture
def agent(tmp_path, monkeypatch) -> SproutOpenHandsSDK:
    monkeypatch.setattr(openhands, "_host_address", lambda: "127.0.0.1")
    return SproutOpenHandsSDK(
        logs_dir=tmp_path, model_name="openai/m", extra_env={**CONNECTION, "LANG": "C.UTF-8"}
    )


@pytest.fixture
async def environment(make_environment):
    """A started environment on the fakes."""
    started = make_environment()
    await started.start(force_build=False)
    yield started
    await started.stop(delete=True)


def test_the_commands_of_the_agent_get_its_variables_without_the_providers_connection(agent):
    assert agent.extra_env == {"LANG": "C.UTF-8"}


async def test_another_environment_is_refused(agent):
    with pytest.raises(ValueError, match="needs --env sprout.harbor:PodmanEnvironment"):
        await agent.run("Solve the task.", object(), AgentContext())


async def test_a_task_without_a_network_is_refused(agent, make_environment):
    offline = make_environment(network_policy=NetworkPolicy(network_mode=NetworkMode.NO_NETWORK))

    with pytest.raises(ValueError, match="needs a network"):
        await agent.run("Solve the task.", offline, AgentContext())


async def test_a_run_without_a_base_url_is_refused(tmp_path, monkeypatch, environment):
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    agent = SproutOpenHandsSDK(logs_dir=tmp_path, model_name="openai/m")

    with pytest.raises(ValueError, match="set LLM_BASE_URL"):
        await agent.run("Solve the task.", environment, AgentContext())


async def test_the_sandbox_gets_a_token_of_the_gateway_in_the_place_of_the_providers_key(
    agent, environment, monkeypatch
):
    seen = {}

    async def run(self, instruction, environment, context):
        seen.update(environment._merge_env(None))

    monkeypatch.setattr(OpenHandsSDK, "run", run)

    await agent.run("Solve the task.", environment, AgentContext())

    assert seen["LLM_API_KEY"] not in ("", "provider-key")
    assert seen["LLM_BASE_URL"].startswith("http://host.containers.internal:")


async def test_a_run_that_fails_ends_its_journal_as_failed(agent, environment, monkeypatch, tmp_path):
    async def run(self, instruction, environment, context):
        raise TimeoutError("the agent phase is over")

    monkeypatch.setattr(OpenHandsSDK, "run", run)

    with pytest.raises(TimeoutError):
        await agent.run("Solve the task.", environment, AgentContext())

    records = read_journal(tmp_path / "trajectory.jsonl")
    assert [record["type"] for record in records] == ["sandbox.created", "run.started", "run.finished"]
    assert records[-1]["status"] == "failed"
