"""The mini-swe-agent program in the sandbox: persists state per step and continues on resume.

``SproutMiniSweAgent.install`` uploads this file to ``/installed-agent/run_mini_swe_agent.py`` and
places a POSIX shim at ``$HOME/.local/bin/mini-swe-agent`` that invokes it with the tool venv's
Python. It wraps ``agent.save`` to atomically write conversation state into ``$SPROUT_PERSISTENCE_DIR``
so every snapshot holds that step's history, and on resume continues ``DefaultAgent``'s loop without
clearing saved messages.

Runs inside mini-swe-agent's ``uv`` tool venv, which has no ``sprout`` package.
"""

from __future__ import annotations

import importlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any

_PERSISTENCE_ENV = "SPROUT_PERSISTENCE_DIR"
_RESUME_ENV = "SPROUT_RESUME_MODE"
_MESSAGE_FILE_ENV = "SPROUT_RESUME_MESSAGE_FILE"
_EXTRA_STEPS_ON_EXHAUSTED_RESUME = 5


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(payload, indent=2)
    fd, tmp_name = tempfile.mkstemp(prefix=".state.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        # Mode 0644 keeps snapshots readable from the host under rootless subordinate UIDs.
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _install_hooks(agent: Any, *, format_error: Any, interrupt_flow: Any) -> None:
    """Persist per-step state in ``$SPROUT_PERSISTENCE_DIR`` and replace ``run`` on resume."""
    original_save = agent.save
    persistence_dir = Path(os.environ[_PERSISTENCE_ENV])

    def save(path: Path | None, *extra_dicts: Any) -> Any:
        data = original_save(path, *extra_dicts)
        state = {
            "trajectory": data,
            "n_consecutive_format_errors": agent.n_consecutive_format_errors,
        }
        _atomic_write_json(persistence_dir / "state.json", state)
        return data

    agent.save = save

    if os.environ.get(_RESUME_ENV) != "1":
        return

    def resume_run(task: str = "", **kwargs: Any) -> Any:
        state_path = persistence_dir / "state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        trajectory = state["trajectory"]
        stats = (trajectory.get("info") or {}).get("model_stats") or {}

        agent.extra_template_vars |= {"task": task, **kwargs}
        agent.messages = list(trajectory["messages"])
        agent.cost = float(stats.get("instance_cost", 0.0))
        agent.n_calls = int(stats.get("api_calls", 0))
        agent.n_consecutive_format_errors = int(state.get("n_consecutive_format_errors", 0))

        if message_file := os.environ.get(_MESSAGE_FILE_ENV):
            # Not read_text, which turns each "\r\n" into "\n".
            text = Path(message_file).read_bytes().decode("utf-8")
            while agent.messages and agent.messages[-1].get("role") == "exit":
                agent.messages.pop()
            agent.n_consecutive_format_errors = 0
            agent.add_messages({"role": "user", "content": text})

        if agent.messages and agent.messages[-1].get("role") == "exit":
            agent.save(agent.config.output_path)
            return agent.messages[-1].get("extra", {})

        if 0 < agent.config.step_limit <= agent.n_calls:
            agent.config.step_limit = agent.n_calls + _EXTRA_STEPS_ON_EXHAUSTED_RESUME

        while True:
            try:
                agent.step()
                agent.n_consecutive_format_errors = 0
            except format_error as exc:
                agent.cost += exc.messages[0].get("extra", {}).get("cost", 0.0)
                agent.n_consecutive_format_errors += 1
                if 0 < agent.config.max_consecutive_format_errors <= agent.n_consecutive_format_errors:
                    agent.add_messages(
                        *exc.messages,
                        {
                            "role": "exit",
                            "content": "RepeatedFormatError",
                            "extra": {"exit_status": "RepeatedFormatError", "submission": ""},
                        },
                    )
                else:
                    agent.add_messages(*exc.messages)
            except interrupt_flow as exc:
                agent.add_messages(*exc.messages)
            except Exception as exc:
                agent.handle_uncaught_exception(exc)
                raise
            finally:
                agent.save(agent.config.output_path)
            if agent.messages[-1].get("role") == "exit":
                break
        return agent.messages[-1].get("extra", {})

    agent.run = resume_run


def main() -> None:
    """Wrap ``minisweagent.run.mini.get_agent`` and run Harbor's ``mini-swe-agent`` CLI."""
    exceptions_mod: Any = importlib.import_module("minisweagent.exceptions")
    mini: Any = importlib.import_module("minisweagent.run.mini")
    format_error = exceptions_mod.FormatError
    interrupt_flow = exceptions_mod.InterruptAgentFlow
    original_get_agent = mini.get_agent

    def sprout_get_agent(*args: Any, **kwargs: Any) -> Any:
        agent = original_get_agent(*args, **kwargs)
        _install_hooks(agent, format_error=format_error, interrupt_flow=interrupt_flow)
        return agent

    mini.get_agent = sprout_get_agent
    mini.app()


if __name__ == "__main__":
    main()
