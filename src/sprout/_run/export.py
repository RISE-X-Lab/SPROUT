"""Export raw model records from a trial journal, recursively joining its parent chain.

This module uses only Python stdlib and :mod:`sprout._run` (no Harbor, Podman, or btrfs).
"""

from __future__ import annotations

import json
import math
from decimal import Decimal
from pathlib import Path
from typing import Any

from sprout._run.events import CHECKPOINT_CAPTURED, FORK_ORIGIN, GATEWAY_RAW
from sprout._run.journal import encode_json

#: Closed 12-key schema of every exported JSONL record (ADR-0015 E17).
EXPORT_KEYS: tuple[str, ...] = (
    "step",
    "trial",
    "run_id",
    "parent",
    "parent_run_id",
    "source_step",
    "from_parent",
    "snapshot_id",
    "status",
    "http_status",
    "request",
    "response",
)


def _parse_json_number(token: str) -> float | Decimal:
    """Keep ordinary JSON floats as ``float``, and high-precision/out-of-range ones as ``Decimal``."""
    value = float(token)
    exact = Decimal(token)
    if math.isfinite(value) and Decimal(repr(value)) == exact:
        return value
    return exact


def _resolve_journal(target: Path) -> Path:
    expanded = target.expanduser()
    if not expanded.exists():
        raise ValueError(f"trial target not found: {target}")
    journal = expanded / "agent" / "trajectory.jsonl" if expanded.is_dir() else expanded
    if not journal.is_file():
        raise ValueError(f"trial journal not found: {journal}")
    return journal.resolve()


def _trial_label(journal_abs: Path) -> str:
    if journal_abs.name == "trajectory.jsonl" and journal_abs.parent.name == "agent":
        return str(journal_abs.parent.parent)
    return str(journal_abs)


def _load_events(journal_abs: Path) -> list[dict[str, Any]]:
    try:
        raw_lines = journal_abs.read_bytes().splitlines(keepends=True)
    except OSError as error:
        raise ValueError(f"cannot read trial journal {journal_abs}: {error}") from error
    events: list[dict[str, Any]] = []
    for line_no, raw in enumerate(raw_lines, start=1):
        if not raw.endswith(b"\n") or not raw.strip():
            continue
        try:
            item = json.loads(raw.decode("utf-8"), parse_float=_parse_json_number)
        except (UnicodeDecodeError, ValueError) as error:
            raise ValueError(f"invalid JSON in {journal_abs}:{line_no}: {error}") from error
        if not isinstance(item, dict):
            raise ValueError(f"expected JSON object in {journal_abs}:{line_no}")
        events.append(item)
    return events


def _load_chain(
    target: Path,
    *,
    is_target: bool,
    max_step: int | None,
    visited: frozenset[Path],
    expected_run_id: str | None,
) -> tuple[str, list[dict[str, Any]]]:
    journal_abs = _resolve_journal(target)
    trial_label = _trial_label(journal_abs)
    if journal_abs in visited:
        raise ValueError(f"parent trial cycle detected at {trial_label}")

    events = _load_events(journal_abs)
    raw_events = [event for event in events if event.get("type") == GATEWAY_RAW]
    if not raw_events:
        raise ValueError(f"no raw model records in {journal_abs}")

    trial_run_id = raw_events[0].get("run_id")
    if not isinstance(trial_run_id, str) or not trial_run_id:
        raise ValueError(f"missing run_id in {journal_abs}")
    if expected_run_id is not None and trial_run_id != expected_run_id:
        raise ValueError(
            f"parent trial {trial_label} has run_id {trial_run_id!r}, expected {expected_run_id!r}"
        )

    snapshots_by_step = {
        event["step"]: (
            event["snapshot_id"] if event.get("captured", True) and event.get("snapshot_id") else None
        )
        for event in events
        if event.get("type") == CHECKPOINT_CAPTURED and type(event.get("step")) is int
    }

    fork_origin = next((event for event in events if event.get("type") == FORK_ORIGIN), None)
    parent_label: str | None = None
    parent_run_id: str | None = None
    source_step: int | None = None
    parent_records: list[dict[str, Any]] = []

    if fork_origin is not None:
        raw_source_step = fork_origin.get("source_step")
        if type(raw_source_step) is not int or raw_source_step < 1:
            raise ValueError(f"invalid fork.origin source_step in {journal_abs}: {raw_source_step!r}")
        raw_source_run_id = fork_origin.get("source_run_id")
        if not isinstance(raw_source_run_id, str) or not raw_source_run_id:
            raise ValueError(f"missing fork.origin source_run_id in {journal_abs}")
        raw_source_trial = fork_origin.get("source_trial")
        if not isinstance(raw_source_trial, str) or not raw_source_trial.strip():
            raise ValueError(f"resumed trial {trial_label} has no recorded source_trial parent path")

        source_step = raw_source_step
        parent_run_id = raw_source_run_id
        parent_limit = min(source_step, max_step) if max_step is not None else source_step
        parent_label, parent_records = _load_chain(
            Path(raw_source_trial),
            is_target=False,
            max_step=parent_limit,
            visited=visited | {journal_abs},
            expected_run_id=parent_run_id,
        )
        parent_steps = {record["step"] for record in parent_records}
        missing_parent = [s for s in range(1, parent_limit + 1) if s not in parent_steps]
        if missing_parent:
            raise ValueError(f"parent trial {parent_label} is missing step(s) {missing_parent}")

    own_records: list[dict[str, Any]] = []
    for event in raw_events:
        step = event.get("step")
        status = event.get("status")
        http_status = event.get("http_status")
        if type(step) is not int or step < 1:
            raise ValueError(f"invalid gateway.raw step in {journal_abs}: {step!r}")
        if not isinstance(status, str) or type(http_status) is not int:
            raise ValueError(f"invalid gateway.raw status/http_status in {journal_abs} at step {step}")
        if "request" not in event or "response" not in event:
            raise ValueError(f"missing request/response in {journal_abs} at step {step}")
        if source_step is not None and step <= source_step:
            raise ValueError(f"resumed trial {trial_label} has step {step} <= source_step {source_step}")
        if max_step is not None and step > max_step:
            continue
        own_records.append(
            {
                "step": step,
                "trial": trial_label,
                "run_id": trial_run_id,
                "parent": parent_label,
                "parent_run_id": parent_run_id,
                "source_step": source_step,
                "from_parent": not is_target,
                "snapshot_id": snapshots_by_step.get(step),
                "status": status,
                "http_status": http_status,
                "request": event["request"],
                "response": event["response"],
            }
        )

    combined = [*parent_records, *own_records]
    for prev, curr in zip(combined, combined[1:], strict=False):
        if curr["step"] < prev["step"]:
            raise ValueError(
                f"non-monotonic step order in {trial_label}: step {curr['step']} after {prev['step']}"
            )
    if is_target:
        if not combined:
            raise ValueError(f"no raw model records in {journal_abs}")
        present = {record["step"] for record in combined}
        last_step = combined[-1]["step"]
        missing = [s for s in range(1, last_step + 1) if s not in present]
        if missing:
            raise ValueError(f"trial {trial_label} is missing step(s) {missing}")

    return trial_label, combined


def export_records(target: str | Path) -> list[dict[str, Any]]:
    """Return all exported raw model records for ``target``, joining its full parent chain."""
    _, records = _load_chain(
        Path(target),
        is_target=True,
        max_step=None,
        visited=frozenset(),
        expected_run_id=None,
    )
    return records


def write_export(records: list[dict[str, Any]], output: str | Path) -> Path:
    """Write ``records`` as UTF-8 JSONL to ``output`` preserving exact JSON numbers and key order."""
    out_path = Path(output).expanduser()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8") as fh:
        for record in records:
            fh.write(encode_json(record) + "\n")
    return out_path
