"""I2 contract tests: ``CheckpointableEnvironment``, ``run_with_gateway``, and ``SandboxLostError``."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest

pytest.importorskip("harbor", reason="install the harbor extra: pip install -e '.[harbor]'")

from harbor.environments.base import BaseEnvironment, ExecResult  # noqa: E402
from harbor.environments.capabilities import EnvironmentCapabilities  # noqa: E402
from harbor.models.environment_type import EnvironmentType  # noqa: E402
from harbor.models.task.config import EnvironmentConfig, NetworkPolicy  # noqa: E402
from harbor.models.trial.paths import TrialPaths  # noqa: E402

from sprout._run.events import (  # noqa: E402
    CHECKPOINT_CAPTURED,
    CHECKPOINT_FLUSH_FAILED,
    FORK_ORIGIN,
    RUN_FINISHED,
    SANDBOX_CREATED,
)
from sprout._run.journal import read_journal  # noqa: E402
from sprout.harbor import (  # noqa: E402
    CheckpointableEnvironment,
    ForkOrigin,
    SandboxDescriptor,
    SandboxLostError,
)
from sprout.harbor.agent import SproutOptions, check_environment, run_with_gateway  # noqa: E402
from tests.harbor.model import last_reply, terminal_reply  # noqa: E402
from tests.support.http import chat_server  # noqa: E402
from tests.support.paths import HARBOR_SHELL_TASK  # noqa: E402

pytestmark = pytest.mark.anyio


class FakeRemoteEnvironment(BaseEnvironment):
    """Non-Podman ``BaseEnvironment`` implementing ``CheckpointableEnvironment`` for I2 tests."""

    def __init__(
        self,
        *,
        environment_dir: Path,
        trial_dir: Path,
        backend: str = "k8s",
        sandbox_id: str = "k8s-pod-01",
        image: str = "registry.example/task:v1",
        store: str | None = "s3://bucket/prefix",
        run_user: str = "agentuser",
        fork_origin: ForkOrigin | None = None,
        network_policy: NetworkPolicy | None = None,
        snapshot_handler: Callable[[str], str | None] | None = None,
        flush_result: frozenset[str] = frozenset(),
    ) -> None:
        super().__init__(
            environment_dir=environment_dir,
            environment_name="fake-remote",
            session_id="trial__env",
            trial_paths=TrialPaths(trial_dir=trial_dir),
            task_env_config=EnvironmentConfig(docker_image=image),
            network_policy=network_policy or NetworkPolicy(),
        )
        self._backend = backend
        self._sandbox_id = sandbox_id
        self._image = image
        self._store = store
        self._run_user = run_user
        self._fork_origin = fork_origin
        self._snapshot_handler = snapshot_handler
        self._flush_result = flush_result
        self.events: list[str] = []
        self.exposed_ports: list[int] = []
        self.exposed_active = False
        self.uploaded: list[tuple[bytes, str]] = []
        self.exec_commands: list[str] = []

    @staticmethod
    def type() -> EnvironmentType:
        return EnvironmentType.DOCKER

    @property
    def capabilities(self) -> EnvironmentCapabilities:
        return EnvironmentCapabilities()

    def _validate_definition(self) -> None:
        return None

    async def start(self, force_build: bool) -> None:
        return None

    async def stop(self, delete: bool) -> None:
        return None

    async def exec(
        self,
        command: str,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        timeout_sec: int | None = None,
        user: str | int | None = None,
    ) -> ExecResult:
        self.exec_commands.append(command)
        return ExecResult(stdout="", stderr="", return_code=0)

    async def upload_file(self, source_path: Path | str, target_path: str) -> None:
        self.uploaded.append((Path(source_path).read_bytes(), target_path))

    async def upload_dir(self, source_dir: Path | str, target_dir: str) -> None:
        return None

    async def download_file(self, source_path: str, target_path: Path | str) -> None:
        return None

    async def download_dir(self, source_dir: str, target_dir: Path | str) -> None:
        return None

    # --- I2 CheckpointableEnvironment ---

    @property
    def fork_origin(self) -> ForkOrigin | None:
        return self._fork_origin

    def describe_sandbox(self) -> SandboxDescriptor:
        return SandboxDescriptor(
            backend=self._backend,
            sandbox_id=self._sandbox_id,
            image=self._image,
            store=self._store,
            run_user=self._run_user,
        )

    def gateway_bind_host(self) -> str:
        self.events.append("gateway_bind_host")
        return "127.0.0.1"

    @asynccontextmanager
    async def expose_gateway(self, port: int) -> AsyncIterator[str]:
        self.exposed_ports.append(port)
        self.exposed_active = True
        self.events.append(f"expose_enter:{port}")
        try:
            yield f"http://127.0.0.1:{port}/v1"
        finally:
            self.exposed_active = False
            self.events.append(f"expose_exit:{port}")

    async def take_snapshot(self, name: str) -> str | None:
        self.events.append(f"snapshot:{name}")
        if self._snapshot_handler is not None:
            return self._snapshot_handler(name)
        return f"k8s-{name}"

    async def flush_snapshots(self) -> frozenset[str]:
        self.events.append("flush_snapshots")
        return self._flush_result


async def _send_chat(client: httpx.AsyncClient, url: str, token: str, messages: list[dict[str, Any]]) -> Any:
    return await client.post(
        f"{url}/chat/completions",
        headers={"Authorization": f"Bearer {token}"},
        json={"model": "openai/m", "messages": messages},
    )


async def test_podman_environment_implements_checkpointable_environment(make_environment, podman_store):
    """``PodmanEnvironment`` satisfies I2 pre-start and post-start with empty flush set."""
    snapshot_id = "sprout-0123456789ab-0002-step-2"
    snap_dir = podman_store / "snapshots" / snapshot_id
    snap_dir.mkdir(parents=True)
    snap_dir.with_name(snapshot_id + ".json").write_text('{"config": {"User": "worker"}}')

    fresh = make_environment()
    assert isinstance(fresh, CheckpointableEnvironment)
    assert fresh.fork_origin is None

    resumed = make_environment(
        snapshot=snapshot_id,
        source_run_id="run-parent",
        source_step=2,
        source_trial=podman_store / "parent-trial",
    )
    assert isinstance(resumed, CheckpointableEnvironment)
    assert resumed.fork_origin == ForkOrigin(
        snapshot_id=snapshot_id,
        source_run_id="run-parent",
        source_step=2,
        source_trial=str((podman_store / "parent-trial").resolve()),
    )

    await resumed.start(force_build=False)
    try:
        desc = resumed.describe_sandbox()
        assert desc == SandboxDescriptor(
            backend="podman",
            sandbox_id=resumed.sandbox.require_id(),
            image=snapshot_id,
            store=str(podman_store),
            run_user="worker",
        )
        async with resumed.expose_gateway(43210) as url:
            assert url == "http://host.containers.internal:43210/v1"
        assert await resumed.flush_snapshots() == frozenset()
    finally:
        await resumed.stop(delete=True)


async def test_non_podman_environment_runs_with_gateway_degrades_single_failure_and_flushes(tmp_path):
    """Non-Podman I2 env passes admission, handles ID/None snapshots, and flushes before RUN_FINISHED."""
    origin = ForkOrigin(
        snapshot_id="k8s-parent-step-2",
        source_run_id="run-parent",
        source_step=2,
        source_trial="/trials/parent",
    )

    def snap(name: str) -> str | None:
        return None if name == "step-4" else f"remote-{name}"

    env = FakeRemoteEnvironment(
        environment_dir=HARBOR_SHELL_TASK / "environment",
        trial_dir=tmp_path / "trial",
        fork_origin=origin,
        snapshot_handler=snap,
    )
    assert isinstance(env, CheckpointableEnvironment)
    assert (
        check_environment(
            env,
            agent_name="SproutOpenHandsSDK",
            agent_label="OpenHands",
            options=SproutOptions(),
        )
        is env
    )

    # Fresh env without fork_origin rejects resume_message_file pre-start via fork_origin.
    fresh_env = FakeRemoteEnvironment(
        environment_dir=HARBOR_SHELL_TASK / "environment",
        trial_dir=tmp_path / "fresh",
    )
    msg_file = tmp_path / "msg.json"
    msg_file.write_text('{"role": "user", "content": "hi"}', encoding="utf-8")
    with pytest.raises(ValueError, match="resume_message_file needs a resume"):
        check_environment(
            fresh_env,
            agent_name="SproutOpenHandsSDK",
            agent_label="OpenHands",
            options=SproutOptions(resume_message_file=msg_file),
        )

    logs_dir = tmp_path / "logs"
    seen_urls: list[str] = []
    with chat_server([terminal_reply("a"), terminal_reply("b"), last_reply()]) as upstream:

        async def invoke(token: str, gateway_url: str) -> None:
            assert env.exposed_active is True
            seen_urls.append(gateway_url)
            scoped = env._merge_env(None)
            assert scoped["LLM_BASE_URL"] == gateway_url
            assert scoped["SPROUT_RESUME_MODE"] == "1"
            messages: list[dict[str, Any]] = [{"role": "user", "content": "go"}]
            async with httpx.AsyncClient(trust_env=False) as client:
                for idx in range(3):
                    resp = await _send_chat(client, gateway_url, token, messages)
                    assert resp.status_code == 200
                    msg = resp.json()["choices"][0]["message"]
                    messages = [*messages, msg]
                    for call in msg.get("tool_calls", []):
                        messages = [*messages, {"role": "tool", "tool_call_id": call["id"], "content": "ok"}]
                    env.events.append(f"turn:{idx}")

        await run_with_gateway(
            sandbox=env,
            logs_dir=logs_dir,
            slot="openhands-sdk",
            slot_version="1.0",
            model_name="openai/m",
            instruction="solve",
            persistence_dir="/var/lib/sprout-openhands",
            base_url=upstream.url,
            api_key="provider-secret",
            options=SproutOptions(),
            gateway_env=lambda token, url: {"LLM_API_KEY": token, "LLM_BASE_URL": url},
            invoke=invoke,
        )

    assert env.exposed_active is False
    assert len(env.exposed_ports) == 1
    assert seen_urls == [f"http://127.0.0.1:{env.exposed_ports[0]}/v1"]
    assert env.events[-1] == "flush_snapshots"
    assert env.events.index("snapshot:step-5") < env.events.index("flush_snapshots")

    records = read_journal(logs_dir / "trajectory.jsonl")
    fork_rec = next(r for r in records if r["type"] == FORK_ORIGIN)
    assert (fork_rec["snapshot_id"], fork_rec["source_run_id"], fork_rec["source_step"]) == (
        "k8s-parent-step-2",
        "run-parent",
        2,
    )
    sbx_rec = next(r for r in records if r["type"] == SANDBOX_CREATED)
    assert (sbx_rec["backend"], sbx_rec["sandbox_id"], sbx_rec["store"], sbx_rec["image"]) == (
        "k8s",
        "k8s-pod-01",
        "s3://bucket/prefix",
        "registry.example/task:v1",
    )
    ckpts = [r for r in records if r["type"] == CHECKPOINT_CAPTURED]
    assert [(c["step"], c["snapshot_id"], c["captured"], c["reason"], c["final"]) for c in ckpts] == [
        (3, "remote-step-3", True, "captured", False),
        (4, "", False, "failed", False),
        (5, "remote-step-5", True, "captured", True),
    ]
    assert [r for r in records if r["type"] == CHECKPOINT_FLUSH_FAILED] == []
    assert records[-1]["type"] == RUN_FINISHED and records[-1]["status"] == "completed"


async def test_flush_snapshots_non_empty_writes_journal_record_and_warns_without_failing(tmp_path, caplog):
    """Non-empty ``flush_snapshots()`` emits ``checkpoint.flush_failed`` before ``run.finished``."""
    env = FakeRemoteEnvironment(
        environment_dir=HARBOR_SHELL_TASK / "environment",
        trial_dir=tmp_path / "trial",
        flush_result=frozenset({"k8s-step-2", "k8s-step-1"}),
    )
    logs_dir = tmp_path / "logs"

    with (
        chat_server([terminal_reply("a"), last_reply()]) as upstream,
        caplog.at_level(logging.WARNING, logger="sprout.harbor.agent"),
    ):

        async def invoke(token: str, gateway_url: str) -> None:
            messages: list[dict[str, Any]] = [{"role": "user", "content": "go"}]
            async with httpx.AsyncClient(trust_env=False) as client:
                for _ in range(2):
                    resp = await _send_chat(client, gateway_url, token, messages)
                    assert resp.status_code == 200
                    msg = resp.json()["choices"][0]["message"]
                    messages = [*messages, msg]
                    for call in msg.get("tool_calls", []):
                        messages = [*messages, {"role": "tool", "tool_call_id": call["id"], "content": "ok"}]

        await run_with_gateway(
            sandbox=env,
            logs_dir=logs_dir,
            slot="openhands-sdk",
            slot_version="1.0",
            model_name="openai/m",
            instruction="solve",
            persistence_dir="/var/lib/sprout-openhands",
            base_url=upstream.url,
            api_key="provider-secret",
            options=SproutOptions(),
            gateway_env=lambda token, url: {"LLM_API_KEY": token, "LLM_BASE_URL": url},
            invoke=invoke,
        )

    records = read_journal(logs_dir / "trajectory.jsonl")
    types = [r["type"] for r in records]
    flush_idx = types.index(CHECKPOINT_FLUSH_FAILED)
    final_ckpt_idx = max(i for i, r in enumerate(records) if r["type"] == CHECKPOINT_CAPTURED)
    finish_idx = types.index(RUN_FINISHED)
    assert final_ckpt_idx < flush_idx < finish_idx
    assert records[flush_idx]["snapshot_ids"] == ["k8s-step-1", "k8s-step-2"]
    assert records[finish_idx]["status"] == "completed"
    assert "k8s-step-1" in caplog.text and "k8s-step-2" in caplog.text


async def test_sandbox_lost_error_cancels_agent_across_threads_and_rejects_subsequent_requests(tmp_path):
    """``SandboxLostError`` in gateway thread stops control, cancels agent task, and fails run."""

    def lose_disk(name: str) -> str | None:
        raise SandboxLostError(f"disk lost during {name}")

    env = FakeRemoteEnvironment(
        environment_dir=HARBOR_SHELL_TASK / "environment",
        trial_dir=tmp_path / "trial",
        snapshot_handler=lose_disk,
    )
    logs_dir = tmp_path / "logs"
    agent_cancelled = False
    second_status: int | None = None
    third_status: int | None = None
    client_done = asyncio.Event()
    loop = asyncio.get_running_loop()

    with chat_server([terminal_reply("a"), last_reply(), last_reply()]) as upstream:

        def sandbox_process(token: str, gateway_url: str) -> None:
            nonlocal second_status, third_status
            messages: list[dict[str, Any]] = [{"role": "user", "content": "go"}]
            try:
                with httpx.Client(trust_env=False, timeout=5.0) as client:
                    first = client.post(
                        f"{gateway_url}/chat/completions",
                        headers={"Authorization": f"Bearer {token}"},
                        json={"model": "openai/m", "messages": messages},
                    )
                    assert first.status_code == 200
                    msg = first.json()["choices"][0]["message"]
                    messages = [*messages, msg, {"role": "tool", "tool_call_id": "call_0", "content": "ok"}]

                    # Request 2 triggers take_snapshot("step-1") on gateway thread -> SandboxLostError.
                    second_status = client.post(
                        f"{gateway_url}/chat/completions",
                        headers={"Authorization": f"Bearer {token}"},
                        json={"model": "openai/m", "messages": messages},
                    ).status_code
                    # Request 3 arrives while gateway is still open or closing; must not reach upstream.
                    try:
                        third_status = client.post(
                            f"{gateway_url}/chat/completions",
                            headers={"Authorization": f"Bearer {token}"},
                            json={"model": "openai/m", "messages": messages},
                        ).status_code
                    except httpx.HTTPError:
                        third_status = None
            finally:
                loop.call_soon_threadsafe(client_done.set)

        async def invoke(token: str, gateway_url: str) -> None:
            nonlocal agent_cancelled
            worker = asyncio.create_task(asyncio.to_thread(sandbox_process, token, gateway_url))
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                agent_cancelled = True
                raise
            finally:
                await worker

        with pytest.raises(SandboxLostError, match="disk lost during step-1"):
            await run_with_gateway(
                sandbox=env,
                logs_dir=logs_dir,
                slot="openhands-sdk",
                slot_version="1.0",
                model_name="openai/m",
                instruction="solve",
                persistence_dir="/var/lib/sprout-openhands",
                base_url=upstream.url,
                api_key="provider-secret",
                options=SproutOptions(),
                gateway_env=lambda token, url: {"LLM_API_KEY": token, "LLM_BASE_URL": url},
                invoke=invoke,
            )

    await client_done.wait()
    assert env.exposed_active is False
    assert "flush_snapshots" not in env.events
    assert second_status == 400
    assert third_status in (400, None)
    assert agent_cancelled is True
    # Only the first model request reached upstream; the second and third were blocked locally.
    assert len(upstream.requests) == 1

    records = read_journal(logs_dir / "trajectory.jsonl")
    ckpts = [r for r in records if r["type"] == CHECKPOINT_CAPTURED]
    assert [(c["step"], c["snapshot_id"], c["captured"], c["reason"]) for c in ckpts] == [
        (1, "", False, "sandbox_lost")
    ]
    assert records[-1]["type"] == RUN_FINISHED and records[-1]["status"] == "failed"


def test_step_checkpoint_policy_latches_sandbox_lost_and_refuses_follow_up_requests(tmp_path):
    """``StepCheckpointPolicy`` latches ``SandboxLostError``, stops control, and calls ``on_fatal`` once."""
    from sprout._run.journal import JournalWriter
    from sprout.harbor.checkpoint import StepCheckpointPolicy

    fatal_calls: list[SandboxLostError] = []

    def boom(name: str) -> str | None:
        raise SandboxLostError(f"lost at {name}")

    with JournalWriter(tmp_path / "trajectory.jsonl", run_id="run-1") as journal:
        policy = StepCheckpointPolicy(
            journal=journal,
            take_snapshot=boom,
            session_ckpt="/conv",
            on_fatal=fatal_calls.append,
        )
        req1 = {"messages": [{"role": "user", "content": "1"}]}
        req2 = {"messages": [{"role": "user", "content": "1"}, {"role": "assistant", "content": "2"}]}
        assert policy.prepare_model_request(req1) is req1
        journal.emit("gateway.request", status="ok")

        with pytest.raises(ValueError, match="sandbox lost: lost at step-1"):
            policy.prepare_model_request(req2)
        assert isinstance(policy.fatal_error, SandboxLostError)
        assert policy.control.reason == "sandbox lost: lost at step-1"
        assert len(fatal_calls) == 1

        # Subsequent request is refused immediately without invoking take_snapshot or on_fatal again.
        with pytest.raises(ValueError, match="sandbox lost: lost at step-1"):
            policy.prepare_model_request(req2)
        assert len(fatal_calls) == 1
        policy.close()


async def test_sandbox_lost_error_during_capture_final_raises_and_marks_run_failed(tmp_path):
    """``SandboxLostError`` during ``capture_final()`` skips flush and marks ``run.finished`` failed."""

    def lose_on_final(name: str) -> str | None:
        raise SandboxLostError(f"final disk lost on {name}")

    env = FakeRemoteEnvironment(
        environment_dir=HARBOR_SHELL_TASK / "environment",
        trial_dir=tmp_path / "trial",
        snapshot_handler=lose_on_final,
    )
    logs_dir = tmp_path / "logs"

    with chat_server([last_reply()]) as upstream:

        async def invoke(token: str, gateway_url: str) -> None:
            async with httpx.AsyncClient(trust_env=False) as client:
                resp = await _send_chat(client, gateway_url, token, [{"role": "user", "content": "hi"}])
                assert resp.status_code == 200

        with pytest.raises(SandboxLostError, match="final disk lost on step-1"):
            await run_with_gateway(
                sandbox=env,
                logs_dir=logs_dir,
                slot="openhands-sdk",
                slot_version="1.0",
                model_name="openai/m",
                instruction="solve",
                persistence_dir="/var/lib/sprout-openhands",
                base_url=upstream.url,
                api_key="provider-secret",
                options=SproutOptions(),
                gateway_env=lambda token, url: {"LLM_API_KEY": token, "LLM_BASE_URL": url},
                invoke=invoke,
            )

    assert env.exposed_active is False
    assert "flush_snapshots" not in env.events
    records = read_journal(logs_dir / "trajectory.jsonl")
    assert records[-1]["type"] == RUN_FINISHED and records[-1]["status"] == "failed"


async def test_non_fatal_agent_error_still_flushes_captured_snapshots_before_run_finished(tmp_path):
    """B1 regression: non-fatal rollout failure still flushes earlier steps before ``run.finished``."""
    env = FakeRemoteEnvironment(
        environment_dir=HARBOR_SHELL_TASK / "environment",
        trial_dir=tmp_path / "trial",
        flush_result=frozenset({"k8s-step-1"}),
    )
    logs_dir = tmp_path / "logs"

    with chat_server([terminal_reply("a"), last_reply()]) as upstream:

        async def invoke(token: str, gateway_url: str) -> None:
            messages: list[dict[str, Any]] = [{"role": "user", "content": "go"}]
            async with httpx.AsyncClient(trust_env=False) as client:
                first = await _send_chat(client, gateway_url, token, messages)
                assert first.status_code == 200
                msg = first.json()["choices"][0]["message"]
                messages = [*messages, msg, {"role": "tool", "tool_call_id": "call_0", "content": "ok"}]
                second = await _send_chat(client, gateway_url, token, messages)
                assert second.status_code == 200
            raise TimeoutError("agent timed out after step 1")

        with pytest.raises(TimeoutError, match="agent timed out after step 1"):
            await run_with_gateway(
                sandbox=env,
                logs_dir=logs_dir,
                slot="openhands-sdk",
                slot_version="1.0",
                model_name="openai/m",
                instruction="solve",
                persistence_dir="/var/lib/sprout-openhands",
                base_url=upstream.url,
                api_key="provider-secret",
                options=SproutOptions(),
                gateway_env=lambda token, url: {"LLM_API_KEY": token, "LLM_BASE_URL": url},
                invoke=invoke,
            )

    assert env.events.count("flush_snapshots") == 1
    records = read_journal(logs_dir / "trajectory.jsonl")
    types = [r["type"] for r in records]
    ckpt_idx = types.index(CHECKPOINT_CAPTURED)
    flush_idx = types.index(CHECKPOINT_FLUSH_FAILED)
    finish_idx = types.index(RUN_FINISHED)
    assert ckpt_idx < flush_idx < finish_idx
    assert records[flush_idx]["snapshot_ids"] == ["k8s-step-1"]
    assert records[finish_idx]["status"] == "failed"


async def test_secondary_flush_error_preserves_original_rollout_error_and_normal_flush_error_propagates(
    tmp_path, caplog
):
    """B1 regression: flush failure after rollout error does not mask primary error; normal flush raises."""

    class FailingFlushEnv(FakeRemoteEnvironment):
        async def flush_snapshots(self) -> frozenset[str]:
            self.events.append("flush_snapshots")
            raise RuntimeError("daemon unreachable during flush")

    env_err = FailingFlushEnv(
        environment_dir=HARBOR_SHELL_TASK / "environment",
        trial_dir=tmp_path / "trial-err",
    )
    logs_err = tmp_path / "logs-err"
    with (
        chat_server([last_reply()]) as upstream,
        caplog.at_level(logging.WARNING, logger="sprout.harbor.agent"),
    ):

        async def failing_invoke(token: str, gateway_url: str) -> None:
            async with httpx.AsyncClient(trust_env=False) as client:
                assert (
                    await _send_chat(client, gateway_url, token, [{"role": "user", "content": "hi"}])
                ).status_code == 200
            raise TimeoutError("primary rollout timeout")

        with pytest.raises(TimeoutError, match="primary rollout timeout"):
            await run_with_gateway(
                sandbox=env_err,
                logs_dir=logs_err,
                slot="openhands-sdk",
                slot_version="1.0",
                model_name="openai/m",
                instruction="solve",
                persistence_dir="/var/lib/sprout-openhands",
                base_url=upstream.url,
                api_key="provider-secret",
                options=SproutOptions(),
                gateway_env=lambda token, url: {"LLM_API_KEY": token, "LLM_BASE_URL": url},
                invoke=failing_invoke,
            )

    assert env_err.events.count("flush_snapshots") == 1
    assert "daemon unreachable during flush" in caplog.text
    err_records = read_journal(logs_err / "trajectory.jsonl")
    flush_rec = next(r for r in err_records if r["type"] == CHECKPOINT_FLUSH_FAILED)
    assert "RuntimeError: daemon unreachable during flush" in flush_rec["error"]
    assert err_records[-1]["type"] == RUN_FINISHED and err_records[-1]["status"] == "failed"

    # On the normal path (no rollout exception), flush_snapshots() error propagates once and marks failed.
    env_ok = FailingFlushEnv(
        environment_dir=HARBOR_SHELL_TASK / "environment",
        trial_dir=tmp_path / "trial-ok",
    )
    logs_ok = tmp_path / "logs-ok"
    with chat_server([last_reply()]) as upstream:

        async def ok_invoke(token: str, gateway_url: str) -> None:
            async with httpx.AsyncClient(trust_env=False) as client:
                assert (
                    await _send_chat(client, gateway_url, token, [{"role": "user", "content": "hi"}])
                ).status_code == 200

        with pytest.raises(RuntimeError, match="daemon unreachable during flush"):
            await run_with_gateway(
                sandbox=env_ok,
                logs_dir=logs_ok,
                slot="openhands-sdk",
                slot_version="1.0",
                model_name="openai/m",
                instruction="solve",
                persistence_dir="/var/lib/sprout-openhands",
                base_url=upstream.url,
                api_key="provider-secret",
                options=SproutOptions(),
                gateway_env=lambda token, url: {"LLM_API_KEY": token, "LLM_BASE_URL": url},
                invoke=ok_invoke,
            )

    assert env_ok.events.count("flush_snapshots") == 1
    ok_records = read_journal(logs_ok / "trajectory.jsonl")
    assert ok_records[-1]["type"] == RUN_FINISHED and ok_records[-1]["status"] == "failed"


async def test_wait_for_timeout_cancellation_flushes_captured_snapshots_and_raises_timeout_error(tmp_path):
    """B1 follow-up: Harbor's ``asyncio.wait_for`` timeout (``CancelledError``) still flushes snapshots."""

    class AsyncFlushEnv(FakeRemoteEnvironment):
        async def flush_snapshots(self) -> frozenset[str]:
            await asyncio.to_thread(lambda: None)
            self.events.append("flush_snapshots")
            return self._flush_result

    env = AsyncFlushEnv(
        environment_dir=HARBOR_SHELL_TASK / "environment",
        trial_dir=tmp_path / "trial-wait-for",
    )
    logs_dir = tmp_path / "logs-wait-for"
    captured_before_hang = False

    with chat_server([terminal_reply("a"), last_reply()]) as upstream:

        async def invoke(token: str, gateway_url: str) -> None:
            nonlocal captured_before_hang
            messages: list[dict[str, Any]] = [{"role": "user", "content": "go"}]
            async with httpx.AsyncClient(trust_env=False) as client:
                first = await _send_chat(client, gateway_url, token, messages)
                assert first.status_code == 200
                msg = first.json()["choices"][0]["message"]
                messages = [*messages, msg, {"role": "tool", "tool_call_id": "call_0", "content": "ok"}]
                second = await _send_chat(client, gateway_url, token, messages)
                assert second.status_code == 200
            captured_before_hang = True
            await asyncio.Event().wait()

        with pytest.raises(TimeoutError):
            await asyncio.wait_for(
                run_with_gateway(
                    sandbox=env,
                    logs_dir=logs_dir,
                    slot="openhands-sdk",
                    slot_version="1.0",
                    model_name="openai/m",
                    instruction="solve",
                    persistence_dir="/var/lib/sprout-openhands",
                    base_url=upstream.url,
                    api_key="provider-secret",
                    options=SproutOptions(),
                    gateway_env=lambda token, url: {"LLM_API_KEY": token, "LLM_BASE_URL": url},
                    invoke=invoke,
                ),
                timeout=0.5,
            )

    assert captured_before_hang is True
    assert env.exposed_active is False
    assert env.events.count("flush_snapshots") == 1
    records = read_journal(logs_dir / "trajectory.jsonl")
    assert any(r["type"] == CHECKPOINT_CAPTURED and r["step"] == 1 and r["captured"] for r in records)
    assert records[-1]["type"] == RUN_FINISHED and records[-1]["status"] == "failed"


@pytest.mark.parametrize(
    "signal_exc",
    [KeyboardInterrupt("ctrl-c"), SystemExit(130)],
    ids=["keyboard-interrupt", "system-exit"],
)
async def test_process_exit_signals_skip_flush_and_propagate(tmp_path, signal_exc):
    """B1 follow-up: ``KeyboardInterrupt`` and ``SystemExit`` skip flush, write failed, and propagate."""

    class SignalOnGatewayExitEnv(FakeRemoteEnvironment):
        @asynccontextmanager
        async def expose_gateway(self, port: int) -> AsyncIterator[str]:
            async with super().expose_gateway(port) as url:
                yield url
            raise signal_exc

    env = SignalOnGatewayExitEnv(
        environment_dir=HARBOR_SHELL_TASK / "environment",
        trial_dir=tmp_path / "trial-signal",
    )
    logs_dir = tmp_path / "logs-signal"

    with chat_server([terminal_reply("a"), last_reply()]) as upstream:

        async def invoke(token: str, gateway_url: str) -> None:
            messages: list[dict[str, Any]] = [{"role": "user", "content": "go"}]
            async with httpx.AsyncClient(trust_env=False) as client:
                first = await _send_chat(client, gateway_url, token, messages)
                assert first.status_code == 200
                msg = first.json()["choices"][0]["message"]
                messages = [*messages, msg, {"role": "tool", "tool_call_id": "call_0", "content": "ok"}]
                second = await _send_chat(client, gateway_url, token, messages)
                assert second.status_code == 200

        with pytest.raises(type(signal_exc)) as raised:
            await run_with_gateway(
                sandbox=env,
                logs_dir=logs_dir,
                slot="openhands-sdk",
                slot_version="1.0",
                model_name="openai/m",
                instruction="solve",
                persistence_dir="/var/lib/sprout-openhands",
                base_url=upstream.url,
                api_key="provider-secret",
                options=SproutOptions(),
                gateway_env=lambda token, url: {"LLM_API_KEY": token, "LLM_BASE_URL": url},
                invoke=invoke,
            )

    assert raised.value is signal_exc
    assert env.exposed_active is False
    assert "flush_snapshots" not in env.events
    records = read_journal(logs_dir / "trajectory.jsonl")
    assert records[-1]["type"] == RUN_FINISHED and records[-1]["status"] == "failed"


async def test_async_take_snapshot_timeout_does_not_deadlock_flushes_and_stops_gateway(tmp_path):
    """B1 (P0) regression: ``wait_for`` timeout during async ``take_snapshot`` never AB-BA deadlocks."""
    snapshot_started = asyncio.Event()

    class SlowAsyncSnapshotEnv(FakeRemoteEnvironment):
        async def take_snapshot(self, name: str) -> str | None:
            self.events.append(f"snapshot:{name}")
            snapshot_started.set()
            # real-wait: yield event loop during async snapshot so wait_for cancels mid-capture
            await asyncio.sleep(0.25)
            return f"async-{name}"

        async def flush_snapshots(self) -> frozenset[str]:
            await asyncio.to_thread(lambda: None)
            self.events.append("flush_snapshots")
            return frozenset()

    env = SlowAsyncSnapshotEnv(
        environment_dir=HARBOR_SHELL_TASK / "environment",
        trial_dir=tmp_path / "trial-deadlock",
    )
    logs_dir = tmp_path / "logs-deadlock"

    with chat_server([terminal_reply("a"), last_reply()]) as upstream:

        async def invoke(token: str, gateway_url: str) -> None:
            messages: list[dict[str, Any]] = [{"role": "user", "content": "go"}]
            async with httpx.AsyncClient(trust_env=False) as client:
                first = await _send_chat(client, gateway_url, token, messages)
                assert first.status_code == 200
                msg = first.json()["choices"][0]["message"]
                messages = [*messages, msg, {"role": "tool", "tool_call_id": "call_0", "content": "ok"}]
                # Request 2 blocks on gateway thread inside SlowAsyncSnapshotEnv.take_snapshot("step-1").
                await _send_chat(client, gateway_url, token, messages)

        task = asyncio.create_task(
            run_with_gateway(
                sandbox=env,
                logs_dir=logs_dir,
                slot="openhands-sdk",
                slot_version="1.0",
                model_name="openai/m",
                instruction="solve",
                persistence_dir="/var/lib/sprout-openhands",
                base_url=upstream.url,
                api_key="provider-secret",
                options=SproutOptions(),
                gateway_env=lambda token, url: {"LLM_API_KEY": token, "LLM_BASE_URL": url},
                invoke=invoke,
            )
        )
        await asyncio.wait_for(snapshot_started.wait(), timeout=5.0)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(task, timeout=0.05)

    assert snapshot_started.is_set()
    assert env.exposed_active is False
    assert env.events.count("flush_snapshots") == 1
    with pytest.raises(httpx.ConnectError):
        httpx.get(f"http://127.0.0.1:{env.exposed_ports[0]}/health", timeout=1.0)
    records = read_journal(logs_dir / "trajectory.jsonl")
    assert records[-1]["type"] == RUN_FINISHED and records[-1]["status"] == "failed"


async def test_double_cancel_during_policy_close_still_stops_gateway_and_writes_run_finished(
    tmp_path, monkeypatch
):
    """B2 (P1) regression: second ``CancelledError`` inside ``policy.close()`` still stops the gateway."""
    import threading

    from sprout.harbor.checkpoint import StepCheckpointPolicy

    final_capture_entered = asyncio.Event()
    release_capture = asyncio.Event()
    close_entered = threading.Event()
    real_close = StepCheckpointPolicy.close

    def tracked_close(self: StepCheckpointPolicy) -> None:
        close_entered.set()
        real_close(self)

    monkeypatch.setattr(StepCheckpointPolicy, "close", tracked_close)

    class BlockingFinalSnapshotEnv(FakeRemoteEnvironment):
        async def take_snapshot(self, name: str) -> str | None:
            self.events.append(f"snapshot:{name}")
            final_capture_entered.set()
            await release_capture.wait()
            return f"final-{name}"

    env = BlockingFinalSnapshotEnv(
        environment_dir=HARBOR_SHELL_TASK / "environment",
        trial_dir=tmp_path / "trial-double-cancel",
    )
    logs_dir = tmp_path / "logs-double-cancel"

    with chat_server([last_reply()]) as upstream:

        async def invoke(token: str, gateway_url: str) -> None:
            async with httpx.AsyncClient(trust_env=False) as client:
                resp = await _send_chat(client, gateway_url, token, [{"role": "user", "content": "hi"}])
                assert resp.status_code == 200

        task = asyncio.create_task(
            run_with_gateway(
                sandbox=env,
                logs_dir=logs_dir,
                slot="openhands-sdk",
                slot_version="1.0",
                model_name="openai/m",
                instruction="solve",
                persistence_dir="/var/lib/sprout-openhands",
                base_url=upstream.url,
                api_key="provider-secret",
                options=SproutOptions(),
                gateway_env=lambda token, url: {"LLM_API_KEY": token, "LLM_BASE_URL": url},
                invoke=invoke,
            )
        )
        try:
            await asyncio.wait_for(final_capture_entered.wait(), timeout=5.0)
            # First cancel interrupts capture_final and moves run_with_gateway into finally -> policy.close().
            task.cancel()
            assert await asyncio.to_thread(close_entered.wait, 5.0)
            # Second cancel interrupts await asyncio.to_thread(policy.close); gateway must still stop.
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=5.0)

            with pytest.raises(httpx.ConnectError):
                httpx.get(f"http://127.0.0.1:{env.exposed_ports[0]}/health", timeout=1.0)
            records = read_journal(logs_dir / "trajectory.jsonl")
            assert records[-1]["type"] == RUN_FINISHED and records[-1]["status"] == "failed"
        finally:
            release_capture.set()
