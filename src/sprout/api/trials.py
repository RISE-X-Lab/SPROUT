"""Async ``run`` and ``resume`` entry points over Harbor's ``Trial`` and ``TrialConfig``."""

from __future__ import annotations

import copy
import json
import re
import warnings
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from sprout.api.errors import InvalidResumeError, SnapshotNotFoundError, SproutError, TrialNotFoundError
from sprout.api.snapshots import inspect_snapshots
from sprout.api.types import TrialRun

_AGENT_ALIASES: dict[str, str] = {
    "openhands": "sprout.harbor:SproutOpenHandsSDK",
}
_PODMAN_ENV_IMPORT = "sprout.harbor:PodmanEnvironment"
_SENSITIVE_KEY_RE = re.compile(r"(KEY|SECRET|TOKEN|PASSWORD|CREDENTIAL|AUTH)", re.IGNORECASE)


def _is_bool(value: object) -> bool:
    return isinstance(value, bool)


def _is_positive_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def _resolve_agent(agent: object) -> str:
    if isinstance(agent, str):
        if agent in _AGENT_ALIASES:
            return _AGENT_ALIASES[agent]
        if ":" in agent:
            return agent
    expected = ", ".join(sorted(_AGENT_ALIASES))
    raise SproutError(f"unknown agent {agent!r}; expected {expected} or 'module:Class'")


def _read_json_dict(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _read_recorded_task_identity(source_dir: Path) -> tuple[str | None, str | None]:
    """Return ``(lock_digest, result_checksum)`` recorded by Harbor in ``source_dir``, if present."""
    lock_data = _read_json_dict(source_dir / "lock.json")
    lock_task = lock_data.get("task") if lock_data is not None else None
    raw_digest = lock_task.get("digest") if isinstance(lock_task, dict) else None
    expected_digest = raw_digest if isinstance(raw_digest, str) and raw_digest.startswith("sha256:") else None

    result_data = _read_json_dict(source_dir / "result.json")
    raw_checksum = result_data.get("task_checksum") if result_data is not None else None
    expected_checksum = raw_checksum if isinstance(raw_checksum, str) and raw_checksum else None
    return expected_digest, expected_checksum


def _origin_cwd_from_trials_dir(source_dir: Path, raw_trials_dir: object) -> Path | None:
    """Derive the launch directory when ``config.json`` recorded a relative ``trials_dir``."""
    if not isinstance(raw_trials_dir, str) or not raw_trials_dir.strip():
        return None
    trials_path = Path(raw_trials_dir).expanduser()
    if trials_path.is_absolute() or ".." in trials_path.parts:
        return None
    parts = trials_path.parts
    parent = source_dir.parent
    if not parts:
        return parent
    if len(parent.parts) > len(parts) and parent.parts[-len(parts) :] == parts:
        return parent.parents[len(parts) - 1]
    return None


def _matches_recorded_task(
    candidate: Path,
    *,
    expected_digest: str | None,
    expected_checksum: str | None,
) -> bool:
    if not candidate.is_dir():
        return False
    if expected_digest is not None:
        from harbor.publisher.packager import Packager

        content_hash, _ = Packager.compute_content_hash(candidate)
        if f"sha256:{content_hash}" != expected_digest:
            return False
    if expected_checksum is not None:
        from harbor.models.task.task import Task

        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                actual_checksum = str(Task(task_dir=candidate).checksum)
        except (OSError, ValueError):
            return False
        if actual_checksum != expected_checksum:
            return False
    return True


def _resolve_local_task_path(source_dir: Path, raw_config: dict[str, Any], data: dict[str, Any]) -> None:
    """Resolve a relative local task path using source trial metadata, or raise ``InvalidResumeError``."""
    raw_task = data.get("task")
    if not isinstance(raw_task, dict):
        return
    if raw_task.get("name") is not None or raw_task.get("git_url") is not None:
        return
    raw_path = raw_task.get("path")
    if not isinstance(raw_path, str) or not raw_path.strip():
        return
    task_path = Path(raw_path).expanduser()
    if task_path.is_absolute():
        return

    expected_digest, expected_checksum = _read_recorded_task_identity(source_dir)
    has_identity = expected_digest is not None or expected_checksum is not None
    origin_cwd = _origin_cwd_from_trials_dir(source_dir, raw_config.get("trials_dir"))

    candidates: list[Path] = []
    if origin_cwd is not None:
        candidates.append((origin_cwd / task_path).resolve())
    if has_identity:
        for base in (source_dir.parent.parent, Path.cwd()):
            candidate = (base / task_path).resolve()
            if candidate not in candidates:
                candidates.append(candidate)

    for candidate in candidates:
        if _matches_recorded_task(
            candidate,
            expected_digest=expected_digest,
            expected_checksum=expected_checksum,
        ):
            task_data = dict(raw_task)
            task_data["path"] = str(candidate)
            data["task"] = task_data
            return

    raise InvalidResumeError(
        f"cannot identify local task {raw_path!r} from source trial {source_dir}; "
        "recorded relative task path cannot be verified against the source trial"
    )


def _clean_inherited_env(raw_env: object) -> dict[str, str]:
    """Drop Harbor's redacted ``****`` sensitive placeholders while keeping ``${VAR}`` templates."""
    if not isinstance(raw_env, dict):
        return {}
    cleaned: dict[str, str] = {}
    for key, value in raw_env.items():
        key_str, value_str = str(key), str(value)
        if _SENSITIVE_KEY_RE.search(key_str) and "****" in value_str:
            continue
        cleaned[key_str] = value_str
    return cleaned


async def _execute_trial(config: Any, *, exists_error: type[SproutError] = SproutError) -> TrialRun:
    target_dir = (Path(config.trials_dir) / str(config.trial_name)).resolve()
    if target_dir.exists():
        raise exists_error(f"trial directory already exists: {target_dir}")

    from harbor.trial.trial import Trial

    trial = await Trial.create(config)
    result = await trial.run()
    trial_dir = (Path(config.trials_dir) / str(result.trial_name)).resolve()
    verifier = result.verifier_result
    rewards = dict(verifier.rewards) if verifier is not None and verifier.rewards is not None else None
    exc = result.exception_info
    return TrialRun(
        trial_name=str(result.trial_name),
        trial_dir=trial_dir,
        task_name=str(result.task_name),
        rewards=rewards,
        exception_type=str(exc.exception_type) if exc is not None else None,
        exception_message=str(exc.exception_message) if exc is not None else None,
        started_at=result.started_at.isoformat() if result.started_at is not None else None,
        finished_at=result.finished_at.isoformat() if result.finished_at is not None else None,
    )


async def run(
    task: str | Path,
    *,
    model: str,
    agent: str = "openhands",
    snapshots: bool = True,
    trials_dir: str | Path = Path("trials"),
    trial_name: str | None = None,
    store: str | Path | None = None,
    podman_bin: str | None = None,
    agent_env: Mapping[str, str] | None = None,
    agent_kwargs: Mapping[str, Any] | None = None,
    timeout_multiplier: float = 1.0,
) -> TrialRun:
    """Run one Harbor trial on ``PodmanEnvironment`` and return its structured ``TrialRun``."""
    if not _is_bool(snapshots):
        raise SproutError(f"snapshots must be a bool, got {snapshots!r}")
    if not isinstance(model, str) or not model.strip():
        raise SproutError("model must be a non-empty string")
    agent_import_path = _resolve_agent(agent)
    task_path = Path(task).expanduser().resolve()
    if not task_path.is_dir():
        raise SproutError(f"task directory not found: {task_path}")

    resolved_agent_kwargs = dict(agent_kwargs) if agent_kwargs is not None else {}
    if resolved_agent_kwargs.get("resume_message_file") is not None:
        raise InvalidResumeError("resume_message_file needs a resume; use sprout.resume() instead")
    resolved_agent_kwargs.pop("snapshots", None)
    if snapshots is False:
        resolved_agent_kwargs["snapshots"] = False

    env_kwargs: dict[str, Any] = {}
    if store is not None:
        env_kwargs["store"] = str(Path(store).expanduser().resolve())
    if podman_bin is not None:
        env_kwargs["podman_bin"] = podman_bin

    agent_cfg: dict[str, Any] = {
        "import_path": agent_import_path,
        "model_name": model,
        "kwargs": resolved_agent_kwargs,
    }
    if agent_env is not None:
        agent_cfg["env"] = dict(agent_env)

    config_data: dict[str, Any] = {
        "task": {"path": str(task_path)},
        "trial_name": trial_name or "",
        "trials_dir": str(Path(trials_dir).expanduser().resolve()),
        "timeout_multiplier": timeout_multiplier,
        "agent": agent_cfg,
        "environment": {
            "import_path": _PODMAN_ENV_IMPORT,
            "delete": True,
            "kwargs": env_kwargs,
        },
    }

    from harbor.models.trial.config import TrialConfig

    try:
        config = TrialConfig.model_validate(config_data)
    except ValueError as error:
        raise SproutError(f"invalid trial configuration: {error}") from error
    return await _execute_trial(config)


async def resume(
    source_trial: str | Path,
    *,
    step: int,
    message_file: str | Path | None = None,
    snapshots: bool = True,
    trials_dir: str | Path | None = None,
    trial_name: str | None = None,
    model: str | None = None,
    store: str | Path | None = None,
    podman_bin: str | None = None,
    agent_env: Mapping[str, str] | None = None,
) -> TrialRun:
    """Resume a trial from ``step``'s snapshot, validating all inputs before starting a container."""
    if not _is_positive_int(step):
        raise InvalidResumeError(f"step must be an integer >= 1, got {step!r}")
    if not _is_bool(snapshots):
        raise InvalidResumeError(f"snapshots must be a bool, got {snapshots!r}")

    resolved_message_file: Path | None = None
    if message_file is not None:
        from sprout.harbor.openhands import load_resume_message

        resolved_message_file = Path(message_file).expanduser().resolve()
        try:
            load_resume_message(resolved_message_file)
        except ValueError as error:
            raise InvalidResumeError(str(error)) from error

    source_dir = Path(source_trial).expanduser().resolve()
    config_file = source_dir / "config.json"
    journal_file = source_dir / "agent" / "trajectory.jsonl"
    if not source_dir.is_dir():
        raise TrialNotFoundError(f"source trial directory not found: {source_dir}")
    if not config_file.is_file():
        raise TrialNotFoundError(f"source trial config.json not found: {config_file}")
    if not journal_file.is_file():
        raise TrialNotFoundError(f"source trial journal not found: {journal_file}")

    try:
        raw_config = json.loads(config_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise TrialNotFoundError(f"cannot read {config_file}: {error}") from error
    if not isinstance(raw_config, dict):
        raise TrialNotFoundError(f"invalid config.json in {source_dir}: expected a JSON object")

    snapshot_list, run_ids = inspect_snapshots(source_dir, store=store)
    if snapshot_list.swept:
        raise SnapshotNotFoundError(f"snapshots for {source_dir} were already swept")
    info = next((item for item in snapshot_list.snapshots if item.step == step), None)
    if info is None:
        raise SnapshotNotFoundError(f"step {step} has no checkpoint in {source_dir}")
    if not info.captured or not info.snapshot_id:
        raise SnapshotNotFoundError(f"step {step} in {source_dir} has no captured snapshot ({info.reason})")
    if info.store_status != "present":
        snapshots_dir = snapshot_list.store / "snapshots"
        raise SnapshotNotFoundError(
            f"snapshot {info.snapshot_id!r} for step {step} is not present in {snapshots_dir}"
        )
    source_run_id = run_ids.get(step, "")
    if not source_run_id:
        raise TrialNotFoundError(f"step {step} in {source_dir} has no run_id in its checkpoint record")

    data = copy.deepcopy(raw_config)
    _resolve_local_task_path(source_dir, raw_config, data)
    data["trial_name"] = trial_name or ""
    data["job_id"] = None
    if trials_dir is not None:
        data["trials_dir"] = str(Path(trials_dir).expanduser().resolve())

    env_data = dict(data.get("environment") or {})
    env_kwargs = dict(env_data.get("kwargs") or {})
    env_kwargs.pop("runtime_bin", None)
    env_kwargs.update(
        {
            "snapshot": info.snapshot_id,
            "source_run_id": source_run_id,
            "source_step": step,
            "store": str(snapshot_list.store),
        }
    )
    if podman_bin is not None:
        env_kwargs["podman_bin"] = podman_bin
    env_data["kwargs"] = env_kwargs
    data["environment"] = env_data

    agent_data = dict(data.get("agent") or {})
    if model is not None:
        agent_data["model_name"] = model
    agent_kwargs = dict(agent_data.get("kwargs") or {})
    agent_kwargs.pop("resume_message_file", None)
    agent_kwargs.pop("snapshots", None)
    if resolved_message_file is not None:
        agent_kwargs["resume_message_file"] = str(resolved_message_file)
    if snapshots is False:
        agent_kwargs["snapshots"] = False
    agent_data["kwargs"] = agent_kwargs

    cleaned_env = _clean_inherited_env(agent_data.get("env"))
    if agent_env is not None:
        cleaned_env.update(agent_env)
    if cleaned_env:
        agent_data["env"] = cleaned_env
    else:
        agent_data.pop("env", None)
    data["agent"] = agent_data

    from harbor.models.trial.config import TrialConfig

    try:
        config = TrialConfig.model_validate(data)
    except ValueError as error:
        raise TrialNotFoundError(f"invalid source trial config in {source_dir}: {error}") from error
    target_dir = (Path(config.trials_dir) / config.trial_name).resolve()
    if target_dir.is_relative_to(source_dir) or source_dir.is_relative_to(target_dir):
        raise InvalidResumeError(
            f"resumed trial directory {target_dir} must not overlap source trial {source_dir}"
        )
    return await _execute_trial(config, exists_error=InvalidResumeError)
