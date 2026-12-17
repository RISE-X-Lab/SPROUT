"""ADR-0016 C1: public top-level ``sprout`` async API surface, lazy imports, and typed contracts."""

from __future__ import annotations

import dataclasses
import inspect
from pathlib import Path

import pytest

import sprout
from tests.repo.test_layering import modules_loaded_by
from tests.support.paths import HARBOR_SHELL_TASK

EXPECTED_ALL = [
    "ExportError",
    "InvalidResumeError",
    "SnapshotInfo",
    "SnapshotList",
    "SnapshotNotFoundError",
    "SproutError",
    "SweepResult",
    "TrialNotFoundError",
    "TrialRun",
    "export",
    "list_snapshots",
    "resume",
    "run",
    "sweep",
]


def test_sprout_all_exposes_public_async_api_types_and_errors():
    assert sorted(sprout.__all__) == EXPECTED_ALL
    for name in EXPECTED_ALL:
        assert hasattr(sprout, name)

    for fn_name in ("run", "list_snapshots", "resume", "export", "sweep"):
        assert inspect.iscoroutinefunction(getattr(sprout, fn_name)), fn_name

    # ADR-0016 C1 & ADR-0015 E20/E23: export has no include_parent switch.
    export_params = list(inspect.signature(sprout.export).parameters)
    assert export_params == ["target", "output"]

    # ADR-0017 C6: message_file is the sole message parameter on resume.
    resume_params = inspect.signature(sprout.resume).parameters
    assert [name for name in resume_params if "message" in name] == ["message_file"]


def test_import_sprout_does_not_load_harbor_or_internal_runtime_modules():
    loaded = modules_loaded_by("import sprout")

    assert "sprout" in loaded
    forbidden_prefixes = (
        "harbor",
        "httpx",
        "pydantic",
        "sprout.harbor",
        "sprout.gateway",
        "sprout._run",
        "sprout_sandbox",
    )
    offenders = [
        module
        for module in loaded
        if any(module == prefix or module.startswith(prefix + ".") for prefix in forbidden_prefixes)
    ]
    assert offenders == []


def test_result_and_error_types_expose_expected_contracts():
    assert issubclass(sprout.ExportError, sprout.SproutError)
    assert issubclass(sprout.InvalidResumeError, sprout.SproutError)
    assert issubclass(sprout.InvalidResumeError, ValueError)
    assert issubclass(sprout.SnapshotNotFoundError, sprout.SproutError)
    assert issubclass(sprout.TrialNotFoundError, sprout.SproutError)

    for cls in (sprout.TrialRun, sprout.SnapshotInfo, sprout.SnapshotList, sprout.SweepResult):
        assert dataclasses.is_dataclass(cls)

    ok_run = sprout.TrialRun(
        trial_name="t1",
        trial_dir=Path("/path/to/trials/t1"),
        task_name="shell-task",
        rewards={"reward": 1.0},
    )
    assert ok_run.ok is True
    assert ok_run.reward == 1.0
    with pytest.raises(dataclasses.FrozenInstanceError):
        ok_run.trial_name = "other"  # type: ignore[misc]

    single_key = sprout.TrialRun(
        trial_name="t2", trial_dir=Path("/path/to/trials/t2"), task_name="t", rewards={"score": 0.5}
    )
    multi_key = sprout.TrialRun(
        trial_name="t3", trial_dir=Path("/path/to/trials/t3"), task_name="t", rewards={"a": 1, "b": 2}
    )
    failed_run = sprout.TrialRun(
        trial_name="t4",
        trial_dir=Path("/path/to/trials/t4"),
        task_name="t",
        rewards=None,
        exception_type="ValueError",
        exception_message="boom",
    )
    assert (single_key.reward, multi_key.reward, failed_run.reward, failed_run.ok) == (0.5, None, None, False)


@pytest.mark.anyio
async def test_run_rejects_invalid_inputs_before_harbor_runs(tmp_path):
    with pytest.raises(sprout.SproutError, match="unknown agent"):
        await sprout.run(HARBOR_SHELL_TASK, model="openai/m", agent="unknown")
    with pytest.raises(sprout.SproutError, match="non-empty"):
        await sprout.run(HARBOR_SHELL_TASK, model="   ")
    with pytest.raises(sprout.SproutError, match="task directory not found"):
        await sprout.run(tmp_path / "missing-task", model="openai/m")
    with pytest.raises(sprout.SproutError, match="snapshots must be a bool"):
        await sprout.run(HARBOR_SHELL_TASK, model="openai/m", snapshots="no")  # type: ignore[arg-type]
