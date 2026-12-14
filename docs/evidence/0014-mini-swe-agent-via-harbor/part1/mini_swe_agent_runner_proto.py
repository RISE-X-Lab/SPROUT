"""ADR-0014 Part 1 prototype sandbox runner for mini-swe-agent==2.4.6.

Uploaded to ``/installed-agent/run_mini_swe_agent.py`` inside the sandbox and invoked
through the POSIX shim at ``$HOME/.local/bin/mini-swe-agent``. Uses only the Python
standard library and ``minisweagent`` (no ``sprout`` package inside the sandbox).
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from minisweagent.exceptions import FormatError, InterruptAgentFlow
from minisweagent.run import mini

_PERSISTENCE_ENV = "SPROUT_PERSISTENCE_DIR"
_RESUME_ENV = "SPROUT_RESUME_MODE"
_MESSAGE_FILE_ENV = "SPROUT_RESUME_MESSAGE_FILE"


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(payload, indent=2)
    fd, tmp_name = tempfile.mkstemp(prefix=".state.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _install_hooks(agent: Any) -> None:
    original_save = agent.save
    persistence_dir = os.environ.get(_PERSISTENCE_ENV)

    def save(path: Path | None, *extra_dicts: Any) -> dict[str, Any]:
        data = original_save(path, *extra_dicts)
        if persistence_dir:
            state = {
                "trajectory": data,
                "n_consecutive_format_errors": agent.n_consecutive_format_errors,
            }
            _atomic_write_json(Path(persistence_dir) / "state.json", state)
        return data

    agent.save = save

    if os.environ.get(_RESUME_ENV) != "1":
        return

    def resume_run(task: str = "", **kwargs: Any) -> dict[str, Any]:
        if not persistence_dir:
            raise RuntimeError(f"{_PERSISTENCE_ENV} must be set when {_RESUME_ENV}=1")
        state_path = Path(persistence_dir) / "state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        trajectory = state["trajectory"]
        stats = (trajectory.get("info") or {}).get("model_stats") or {}

        agent.extra_template_vars |= {"task": task, **kwargs}
        agent.messages = list(trajectory["messages"])
        agent.cost = float(stats.get("instance_cost", 0.0))
        agent.n_calls = int(stats.get("api_calls", 0))
        agent.n_consecutive_format_errors = int(state.get("n_consecutive_format_errors", 0))

        message_file = os.environ.get(_MESSAGE_FILE_ENV)
        if message_file:
            text = Path(message_file).read_bytes().decode("utf-8")
            while agent.messages and agent.messages[-1].get("role") == "exit":
                agent.messages.pop()
            agent.n_consecutive_format_errors = 0
            agent.add_messages({"role": "user", "content": text})

        if agent.messages and agent.messages[-1].get("role") == "exit":
            agent.save(agent.config.output_path)
            return agent.messages[-1].get("extra", {})

        while True:
            try:
                agent.step()
                agent.n_consecutive_format_errors = 0
            except FormatError as exc:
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
            except InterruptAgentFlow as exc:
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
    original_get_agent = mini.get_agent

    def sprout_get_agent(*args: Any, **kwargs: Any) -> Any:
        agent = original_get_agent(*args, **kwargs)
        _install_hooks(agent)
        return agent

    mini.get_agent = sprout_get_agent
    mini.app()


if __name__ == "__main__":
    main()
