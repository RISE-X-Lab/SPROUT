"""Live Podman + btrfs tests for Sprout's public async Python API (ADR-0016 C3, C4, C8).

Runs real ``PodmanEnvironment`` + ``SproutOpenHandsSDK`` trials against local scripted chat endpoints
through ``import sprout`` alone, verifying concurrent ``asyncio.gather`` execution, ``snapshots=False``,
async ``sweep``, and concurrent cold-image base extraction. Run alone on an exclusive store:

    python3 -m pytest tests/api/test_api_live.py -m slow
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("harbor", reason="install the harbor extra: pip install -e '.[harbor]'")

import sprout  # noqa: E402
from sprout._run.journal import read_journal  # noqa: E402
from tests.harbor.model import OPENHANDS_VERSION, last_reply, terminal_reply  # noqa: E402
from tests.sprout_sandbox.harbor_trials import live_harbor_store  # noqa: E402
from tests.sprout_sandbox.live import (  # noqa: E402
    LIVE_IMAGE,
    Leftovers,
    built_image,
    image_id,
    remove_leftovers,
)
from tests.support.http import chat_server  # noqa: E402
from tests.support.paths import HARBOR_SHELL_TASK  # noqa: E402

pytestmark = [pytest.mark.slow, pytest.mark.anyio]

PROVIDER_KEY = "provider-key-of-api-live-test"
REPLIES = [
    terminal_reply("mkdir -p /app && echo one > /app/one.txt"),
    terminal_reply("echo two > /app/two.txt", "echo three > /app/three.txt"),
    terminal_reply("printf 'ready\\n' > /app/answer.txt"),
    last_reply(),
]
RESUMED_PLAIN_REPLIES = REPLIES[2:]
RESUMED_GUIDED_REPLIES = [
    terminal_reply("printf 'ready\\n' > /app/answer.txt && echo guided > /app/guided.txt"),
    last_reply(),
]
GUIDED_USER_MESSAGE = "Also record guided mode in /app/guided.txt before writing /app/answer.txt."


def _tree_hashes(root: Path) -> dict[str, str]:
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _btrfs_ro(snapshot: Path) -> str:
    result = subprocess.run(
        ["btrfs", "property", "get", str(snapshot), "ro"], capture_output=True, text=True, check=True
    )
    return result.stdout.strip()


def _text_of(message: dict[str, Any]) -> str:
    content = message["content"]
    if isinstance(content, str):
        return content
    [part] = content
    return str(part["text"])


def _result_reward(trial_dir: Path) -> float | int | None:
    result = json.loads((trial_dir / "result.json").read_text(encoding="utf-8"))
    assert not result.get("exception_info"), result["exception_info"]
    rewards = (result.get("verifier_result") or {}).get("rewards") or {}
    return rewards.get("reward")


@pytest.fixture(scope="module")
def live_store() -> Iterator[Path]:
    """Exclusive live btrfs store; removes only artifacts created during this module."""
    store = live_harbor_store()
    before = Leftovers.now(store)
    yield store
    asyncio.run(remove_leftovers(store, before))


async def test_uc1_parallel_resume(live_store: Path, tmp_path: Path):
    """UC-1 (C3) live: run, list_snapshots, two parallel resumes (one guided), and async sweep."""
    trials_dir = tmp_path / "trials"
    with chat_server(REPLIES) as base_model:
        baseline = await sprout.run(
            HARBOR_SHELL_TASK,
            model="openai/scripted",
            trials_dir=trials_dir,
            store=live_store,
            timeout_multiplier=2.0,
            agent_kwargs={"version": OPENHANDS_VERSION},
            agent_env={"LLM_API_KEY": PROVIDER_KEY, "LLM_BASE_URL": base_model.url + "/v1"},
        )

    assert baseline.ok is True
    assert baseline.reward == 1.0 == _result_reward(baseline.trial_dir)
    listed = await sprout.list_snapshots(baseline.trial_dir)
    assert [info.step for info in listed.snapshots] == [1, 2, 3, 4]
    assert all(info.resumable and info.store_status == "present" for info in listed.snapshots)

    step2 = listed.snapshots[1]
    step2_path = live_store / "snapshots" / step2.snapshot_id
    source_before = _tree_hashes(baseline.trial_dir)

    user_msg_file = tmp_path / "user_message.json"
    user_msg_file.write_text(json.dumps({"role": "user", "content": GUIDED_USER_MESSAGE}), encoding="utf-8")

    with (
        chat_server(RESUMED_PLAIN_REPLIES) as plain_model,
        chat_server(RESUMED_GUIDED_REPLIES) as guided_model,
    ):
        branch_plain, branch_guided = await asyncio.gather(
            sprout.resume(
                baseline.trial_dir,
                step=2,
                trials_dir=trials_dir,
                agent_env={"LLM_API_KEY": PROVIDER_KEY, "LLM_BASE_URL": plain_model.url + "/v1"},
            ),
            sprout.resume(
                baseline.trial_dir,
                step=2,
                message_file=user_msg_file,
                trials_dir=trials_dir,
                agent_env={"LLM_API_KEY": PROVIDER_KEY, "LLM_BASE_URL": guided_model.url + "/v1"},
            ),
        )

    for branch in (branch_plain, branch_guided):
        assert isinstance(branch, sprout.TrialRun)
        assert branch.ok is True
        assert branch.reward == 1.0 == _result_reward(branch.trial_dir)
        assert branch.trial_dir.is_dir()

    assert len(plain_model.requests) == len(RESUMED_PLAIN_REPLIES)
    assert len(guided_model.requests) == len(RESUMED_GUIDED_REPLIES)
    guided_last = guided_model.requests[0]["messages"][-1]
    assert (guided_last["role"], _text_of(guided_last)) == ("user", GUIDED_USER_MESSAGE)

    # Step-2 source snapshot stays read-only, unchanged, and named by the source journal.
    assert _btrfs_ro(step2_path) == "ro=true"
    assert {p.name for p in (step2_path / "app").iterdir()} == {"one.txt", "two.txt", "three.txt"}
    assert _tree_hashes(baseline.trial_dir) == source_before
    source_ckpts = [
        r
        for r in read_journal(baseline.trial_dir / "agent" / "trajectory.jsonl")
        if r["type"] == "checkpoint.captured"
    ]
    assert source_ckpts[1]["snapshot_id"] == step2.snapshot_id

    # Sweep all trials inside the active event loop (C8).
    for trial in (branch_plain, branch_guided, baseline):
        swept = await sprout.sweep(trial.trial_dir)
        assert swept.dry_run is False and swept.already_swept is False
        assert swept.failed == 0 and swept.deleted == len(swept.snapshot_ids) > 0
        remaining = {p.name for p in (live_store / "snapshots").iterdir()}
        assert not (remaining & set(swept.snapshot_ids))


async def test_uc2_parallel_no_snapshots(live_store: Path, tmp_path: Path):
    """UC-2 (C4) live: two ``run(snapshots=False)`` and one ``resume(snapshots=False)`` add 0 snapshots."""
    trials_dir = tmp_path / "trials"
    with chat_server(REPLIES) as base_model:
        source = await sprout.run(
            HARBOR_SHELL_TASK,
            model="openai/scripted",
            trials_dir=trials_dir,
            store=live_store,
            timeout_multiplier=2.0,
            agent_kwargs={"version": OPENHANDS_VERSION},
            agent_env={"LLM_API_KEY": PROVIDER_KEY, "LLM_BASE_URL": base_model.url + "/v1"},
        )
    listed = await sprout.list_snapshots(source.trial_dir)
    step2_path = live_store / "snapshots" / listed.snapshots[1].snapshot_id
    snapshots_before = sorted(p.name for p in (live_store / "snapshots").iterdir())

    try:
        with (
            chat_server(REPLIES) as model_1,
            chat_server(REPLIES) as model_2,
            chat_server(RESUMED_PLAIN_REPLIES) as model_3,
        ):
            run_1, run_2, resumed = await asyncio.gather(
                sprout.run(
                    HARBOR_SHELL_TASK,
                    model="openai/scripted",
                    snapshots=False,
                    trials_dir=trials_dir,
                    store=live_store,
                    timeout_multiplier=2.0,
                    agent_kwargs={"version": OPENHANDS_VERSION},
                    agent_env={"LLM_API_KEY": PROVIDER_KEY, "LLM_BASE_URL": model_1.url + "/v1"},
                ),
                sprout.run(
                    HARBOR_SHELL_TASK,
                    model="openai/scripted",
                    snapshots=False,
                    trials_dir=trials_dir,
                    store=live_store,
                    timeout_multiplier=2.0,
                    agent_kwargs={"version": OPENHANDS_VERSION},
                    agent_env={"LLM_API_KEY": PROVIDER_KEY, "LLM_BASE_URL": model_2.url + "/v1"},
                ),
                sprout.resume(
                    source.trial_dir,
                    step=2,
                    snapshots=False,
                    trials_dir=trials_dir,
                    agent_env={"LLM_API_KEY": PROVIDER_KEY, "LLM_BASE_URL": model_3.url + "/v1"},
                ),
            )

        snapshots_after = sorted(p.name for p in (live_store / "snapshots").iterdir())
        assert snapshots_after == snapshots_before
        assert _btrfs_ro(step2_path) == "ro=true"

        for result in (run_1, run_2, resumed):
            assert isinstance(result, sprout.TrialRun)
            assert result.ok is True
            assert result.trial_dir.is_dir()
            assert result.rewards == {"reward": 1.0}
            assert result.reward == 1.0 == _result_reward(result.trial_dir)
            assert (await sprout.list_snapshots(result.trial_dir)).snapshots == ()

        with pytest.raises(sprout.SnapshotNotFoundError):
            await sprout.resume(run_1.trial_dir, step=1, trials_dir=trials_dir)
    finally:
        await sprout.sweep(source.trial_dir)


async def test_c8_concurrent_cold_image_starts(live_store: Path, tmp_path: Path):
    """C8 live: two concurrent first runs of a cold image both extract/reuse the base and start."""
    tag = "localhost/sprout-test-cold-race:latest"
    dockerfile = f"FROM {LIVE_IMAGE}\nRUN echo cold-race > /etc/cold-race\n"
    async with built_image(tag, dockerfile, context=tmp_path, store=live_store) as image:
        digest = await image_id(image)
        base_dir = live_store / "bases" / digest
        assert not base_dir.exists()

        cold_task = Path(shutil.copytree(HARBOR_SHELL_TASK, tmp_path / "cold-task"))
        task_toml = (cold_task / "task.toml").read_text(encoding="utf-8")
        (cold_task / "task.toml").write_text(
            task_toml.replace('docker_image = "python:3.11-slim"', f'docker_image = "{image}"'),
            encoding="utf-8",
        )
        trials_dir = tmp_path / "trials"

        first, second = await asyncio.gather(
            sprout.run(
                cold_task,
                model="openai/scripted",
                agent="harbor.agents.nop:NopAgent",
                trials_dir=trials_dir,
                store=live_store,
            ),
            sprout.run(
                cold_task,
                model="openai/scripted",
                agent="harbor.agents.nop:NopAgent",
                trials_dir=trials_dir,
                store=live_store,
            ),
        )

        assert first.ok is True and second.ok is True
        assert first.trial_dir.is_dir() and second.trial_dir.is_dir()
        assert base_dir.is_dir() and base_dir.with_name(base_dir.name + ".json").is_file()
        assert _btrfs_ro(base_dir) == "ro=true"
        assert [p.name for p in (live_store / "bases").glob(f"{digest}.partial-*")] == []
