"""ADR-0015 C4-C8, C11 & EM Decision 4 tests for ``sprout export`` and :func:`sprout.export`.

Fast tests cover the 12-key schema, extension field / decimal / charset preservation, recursive
multi-level parent-chain joining, inserted user/assistant messages, snapshot-off export, retries,
and exit-2 validation errors with zero Podman or btrfs usage.

The two ``slow`` tests run real ``SproutOpenHandsSDK`` (``openhands-sdk==1.68.0``) and
``SproutMiniSweAgent`` (``mini-swe-agent==2.4.6``) trials on rootless Podman + btrfs against a
local scripted raw-bytes endpoint. Run alone on an exclusive store:

    python3 -m pytest tests/cli/test_export.py -m slow
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

import sprout
from sprout._run.events import CHECKPOINT_CAPTURED, FORK_ORIGIN, GATEWAY_RAW
from sprout._run.export import EXPORT_KEYS
from sprout._run.journal import JournalWriter
from sprout.cli import main
from tests.gateway.test_server import Reply, gateway, provider
from tests.harbor.model import OPENHANDS_VERSION, last_reply, terminal_reply
from tests.sprout_sandbox.harbor_trials import live_harbor_store
from tests.sprout_sandbox.live import Leftovers, remove_leftovers
from tests.support.paths import HARBOR_SHELL_TASK
from tests.support.waiting import wait_until

RL_FIELDS = {
    "reward",
    "rewards",
    "return",
    "advantage",
    "advantages",
    "logprob",
    "logprobs",
    "token_ids",
    "prompt_token_ids",
}


def _make_trial(
    trial_dir: Path,
    *,
    run_id: str,
    raw_steps: list[dict[str, Any]],
    checkpoints: list[dict[str, Any]] = (),  # type: ignore[assignment]
    fork_origin: dict[str, Any] | None = None,
    extra_events: list[tuple[str, dict[str, Any]]] = (),  # type: ignore[assignment]
) -> Path:
    journal_path = trial_dir / "agent" / "trajectory.jsonl"
    with JournalWriter(
        journal_path, run_id=run_id, agent_id="openhands-sdk", sandbox_id=f"sbx-{run_id}"
    ) as jw:
        if fork_origin is not None:
            jw.emit(FORK_ORIGIN, **fork_origin)
        for event_type, payload in extra_events:
            jw.emit(event_type, **payload)
        for raw in raw_steps:
            jw.emit(GATEWAY_RAW, **raw)
        for ckpt in checkpoints:
            jw.emit(CHECKPOINT_CAPTURED, **ckpt)
    return trial_dir


def _raw_step(
    step: int,
    *,
    status: str = "ok",
    http_status: int = 200,
    request: dict[str, Any] | None = None,
    response: Any = None,
) -> dict[str, Any]:
    return {
        "step": step,
        "status": status,
        "http_status": http_status,
        "request": request
        if request is not None
        else {"model": "scripted", "messages": [{"role": "user", "content": f"prompt-{step}"}]},
        "response": response
        if response is not None
        else {
            "id": f"chatcmpl-step-{step}",
            "object": "chat.completion",
            "model": "scripted",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": f"reply-{step}"},
                    "finish_reason": "stop",
                }
            ],
        },
    }


def _load_jsonl_decimal(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line, parse_float=Decimal) for line in path.read_bytes().splitlines()]


def _raw_ext_bytes(payload: dict[str, Any], *, precision_scores: bool = True) -> bytes:
    """Serialize a completion dict with exact high-precision and 1e-400 JSON numbers."""
    text = json.dumps(payload, ensure_ascii=False)
    if precision_scores:
        marker = '"__SCORES__"'
        assert marker in text
        text = text.replace(marker, "[0.1234567890123456789, 1e-400]", 1)
    return text.encode("utf-8")


def _openhands_ext_reply(command: str, tag: str) -> bytes:
    base = terminal_reply(command)
    choice = dict(base["choices"][0])
    choice["message"] = dict(choice["message"])
    choice["message"]["tool_calls"] = [
        {**call, "id": f"call_{tag}"} for call in choice["message"]["tool_calls"]
    ]
    choice["token_ids"] = [201, 202, 203]
    tag_bytes = list(tag.encode("utf-8"))
    choice["logprobs"] = {
        "content": [
            {
                "token": tag,
                "logprob": -0.05,
                "bytes": tag_bytes,
                "top_logprobs": [{"token": tag, "logprob": -0.05, "bytes": tag_bytes}],
            }
        ],
        "refusal": None,
    }
    choice["unknown_ext"] = {"kept": True, "tag": tag}
    payload = {
        "z_ext": {"z_key": 1, "a_key": 2, "scores": "__SCORES__"},
        "id": f"chatcmpl-oh-{tag}",
        "object": "chat.completion",
        "model": "scripted",
        "prompt_token_ids": [101, 102, 103],
        "choices": [choice],
        "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
    }
    return _raw_ext_bytes(payload)


def _mini_ext_reply(command: str, tag: str) -> bytes:
    tag_bytes = list(tag.encode("utf-8"))
    payload = {
        "z_ext": {"z_key": 1, "a_key": 2, "scores": "__SCORES__"},
        "id": f"chatcmpl-mini-{tag}",
        "object": "chat.completion",
        "model": "scripted",
        "prompt_token_ids": [301, 302, 303],
        "choices": [
            {
                "index": 0,
                "finish_reason": "tool_calls",
                "message": {
                    "role": "assistant",
                    "content": f"Step {tag}.",
                    "tool_calls": [
                        {
                            "id": f"call_{tag}",
                            "type": "function",
                            "function": {"name": "bash", "arguments": json.dumps({"command": command})},
                        }
                    ],
                },
                "token_ids": [401, 402],
                "logprobs": {
                    "content": [
                        {
                            "token": tag,
                            "logprob": -0.125,
                            "bytes": tag_bytes,
                            "top_logprobs": [{"token": tag, "logprob": -0.125, "bytes": tag_bytes}],
                        }
                    ],
                    "refusal": None,
                },
                "unknown_ext": {"kept": True, "tag": tag},
            }
        ],
        "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
    }
    return _raw_ext_bytes(payload)


def test_exported_lines_contain_only_the_spec_keys_and_no_rl_fields(tmp_path):
    """ADR-0015 C4: every exported line has exactly the 12 spec keys and no RL fields."""
    root = _make_trial(
        tmp_path / "root",
        run_id="run-root",
        raw_steps=[_raw_step(1), _raw_step(2)],
        checkpoints=[
            {"step": 1, "snapshot_id": "snap-r1", "captured": True},
            {"step": 2, "snapshot_id": "snap-r2", "captured": True},
        ],
    )
    resumed = _make_trial(
        tmp_path / "resumed",
        run_id="run-branch",
        fork_origin={
            "snapshot_id": "snap-r1",
            "source_run_id": "run-root",
            "source_step": 1,
            "branch_step": 1,
            "source_trial": str(root.resolve()),
        },
        raw_steps=[_raw_step(2)],
        checkpoints=[{"step": 2, "snapshot_id": "snap-b2", "captured": True}],
    )
    nosnap = _make_trial(
        tmp_path / "nosnap",
        run_id="run-nosnap",
        raw_steps=[_raw_step(1), _raw_step(2)],
    )

    for name, trial_dir in (("root", root), ("resumed", resumed), ("nosnap", nosnap)):
        out = tmp_path / f"{name}.jsonl"
        assert main(["export", str(trial_dir), "-o", str(out)]) == 0
        rows = _load_jsonl_decimal(out)
        assert len(rows) == 2
        for row in rows:
            assert tuple(row.keys()) == EXPORT_KEYS
            assert not (set(row.keys()) & RL_FIELDS)


def test_export_preserves_raw_request_and_response_extension_fields(tmp_path, capsys):
    """ADR-0015 C5 (fast) & E20: field-level fidelity including decimals, charset, and key order."""
    from sprout.gateway import ModelRoute, RoutingTable
    from tests.gateway.test_server import ask, gateway_records

    raw_ok = (
        b'{"z_ext":{"z_key":1,"a_key":2,"scores":[0.1234567890123456789,1e-400]},'
        b'"id":"chatcmpl-ext","object":"chat.completion","model":"scripted",'
        b'"prompt_token_ids":[10,20,30],"choices":[{"index":0,'
        b'"message":{"role":"assistant","content":"pong"},'
        b'"finish_reason":"stop","token_ids":[40,41],'
        b'"logprobs":{"content":[{"token":"pong","logprob":-0.05}]},'
        b'"unknown_ext":{"kept":true}}],"usage":{"prompt_tokens":3,"completion_tokens":2}}'
    )
    latin1_body = "café".encode("latin1")
    trial_dir = tmp_path / "fidelity-trial"
    journal_path = trial_dir / "agent" / "trajectory.jsonl"

    with provider(
        Reply(status=200, body=raw_ok),
        Reply(status=502, body=latin1_body, headers={"Content-Type": "text/plain; charset=iso-8859-1"}),
    ) as upstream:
        table = RoutingTable({"default": ModelRoute(base_url=upstream.url)})
        token = table.mint("agent-1")
        with gateway(table, journal_path) as server:
            ask(
                server,
                token,
                {"z_req": "order", "model": "scripted", "messages": [{"role": "user", "content": "s1"}]},
            )
            ask(
                server,
                token,
                {"model": "scripted", "messages": [{"role": "user", "content": "s2"}]},
            )
            wait_until(lambda: len(gateway_records(journal_path)) == 2, what="two gateway records")

    out_file = tmp_path / "out.jsonl"
    assert main(["export", str(trial_dir), "-o", str(out_file)]) == 0
    assert capsys.readouterr().out == ""

    assert main(["export", str(trial_dir)]) == 0
    stdout_bytes = capsys.readouterr().out.encode("utf-8")
    assert stdout_bytes == out_file.read_bytes()

    rows = _load_jsonl_decimal(out_file)
    assert [(r["step"], r["status"], r["http_status"]) for r in rows] == [
        (1, "ok", 200),
        (2, "upstream_502", 502),
    ]
    assert list(rows[0]["request"].keys()) == ["z_req", "model", "messages"]
    assert list(rows[0]["response"].keys()) == [
        "z_ext",
        "id",
        "object",
        "model",
        "prompt_token_ids",
        "choices",
        "usage",
    ]
    assert list(rows[0]["response"]["z_ext"].keys()) == ["z_key", "a_key", "scores"]
    assert rows[0]["response"]["z_ext"]["scores"] == [Decimal("0.1234567890123456789"), Decimal("1E-400")]
    assert rows[0]["response"]["prompt_token_ids"] == [10, 20, 30]
    assert rows[0]["response"]["choices"][0]["token_ids"] == [40, 41]
    assert rows[0]["response"]["choices"][0]["logprobs"] == {
        "content": [{"token": "pong", "logprob": Decimal("-0.05")}]
    }
    assert rows[0]["response"]["choices"][0]["unknown_ext"] == {"kept": True}
    assert rows[1]["response"] == "café"

    api_rows = asyncio.run(sprout.export(trial_dir))
    assert api_rows[0]["response"]["choices"][0]["logprobs"]["content"][0]["logprob"] == -0.05
    assert api_rows[0]["response"]["z_ext"]["scores"] == [
        Decimal("0.1234567890123456789"),
        Decimal("1E-400"),
    ]
    assert api_rows[1]["response"] == "café"


def test_export_joins_multi_level_fork_and_marks_parent_source_step(tmp_path):
    """ADR-0015 C6 & E17: two-level fork (T0 -> T1 at step 2 -> T2 at step 3) joins recursively."""
    t0 = _make_trial(
        tmp_path / "T0",
        run_id="run-T0",
        raw_steps=[_raw_step(1), _raw_step(2), _raw_step(3), _raw_step(4)],
        checkpoints=[{"step": s, "snapshot_id": f"snap-T0-{s}", "captured": True} for s in range(1, 5)],
        extra_events=[
            (
                "snapshots.swept",
                {"backend": "podman", "deleted": 4, "failed": 0},
            )
        ],
    )
    t1 = _make_trial(
        tmp_path / "T1",
        run_id="run-T1",
        fork_origin={
            "snapshot_id": "snap-T0-2",
            "source_run_id": "run-T0",
            "source_step": 2,
            "branch_step": 2,
            "source_trial": str(t0.resolve()),
        },
        raw_steps=[_raw_step(3), _raw_step(4)],
        checkpoints=[{"step": s, "snapshot_id": f"snap-T1-{s}", "captured": True} for s in (3, 4)],
    )
    t2 = _make_trial(
        tmp_path / "T2",
        run_id="run-T2",
        fork_origin={
            "snapshot_id": "snap-T1-3",
            "source_run_id": "run-T1",
            "source_step": 3,
            "branch_step": 3,
            "source_trial": str(t1.resolve()),
        },
        raw_steps=[_raw_step(4), _raw_step(5)],
        checkpoints=[{"step": s, "snapshot_id": f"snap-T2-{s}", "captured": True} for s in (4, 5)],
    )

    out = tmp_path / "branch.jsonl"
    assert main(["export", str(t2), "-o", str(out)]) == 0
    rows = _load_jsonl_decimal(out)

    t0_abs, t1_abs, t2_abs = str(t0.resolve()), str(t1.resolve()), str(t2.resolve())
    assert [
        (
            r["step"],
            r["trial"],
            r["run_id"],
            r["parent"],
            r["parent_run_id"],
            r["source_step"],
            r["from_parent"],
            r["snapshot_id"],
        )
        for r in rows
    ] == [
        (1, t0_abs, "run-T0", None, None, None, True, "snap-T0-1"),
        (2, t0_abs, "run-T0", None, None, None, True, "snap-T0-2"),
        (3, t1_abs, "run-T1", t0_abs, "run-T0", 2, True, "snap-T1-3"),
        (4, t2_abs, "run-T2", t1_abs, "run-T1", 3, False, "snap-T2-4"),
        (5, t2_abs, "run-T2", t1_abs, "run-T1", 3, False, "snap-T2-5"),
    ]


def test_export_includes_inserted_user_and_assistant_messages(tmp_path):
    """ADR-0015 C6: exported branch preserves inserted user messages and status='inserted' replies."""
    t0 = _make_trial(
        tmp_path / "T0",
        run_id="run-T0",
        raw_steps=[_raw_step(1), _raw_step(2)],
        checkpoints=[
            {"step": 1, "snapshot_id": "snap-1", "captured": True},
            {"step": 2, "snapshot_id": "snap-2", "captured": True},
        ],
    )
    user_text = "  Check logs first.\r\n检查 — café  "
    t_user = _make_trial(
        tmp_path / "T_user",
        run_id="run-user",
        fork_origin={
            "snapshot_id": "snap-2",
            "source_run_id": "run-T0",
            "source_step": 2,
            "branch_step": 2,
            "source_trial": str(t0.resolve()),
        },
        raw_steps=[
            _raw_step(
                3,
                request={
                    "model": "scripted",
                    "messages": [
                        {"role": "user", "content": "prompt-1"},
                        {"role": "assistant", "content": "reply-2"},
                        {"role": "user", "content": user_text},
                    ],
                },
            )
        ],
    )
    inserted_reply = {
        "id": "chatcmpl-sprout-local",
        "object": "chat.completion",
        "created": 1700000000,
        "model": "scripted",
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": "Inserted action.",
                    "tool_calls": [
                        {
                            "id": "call_ins_1",
                            "type": "function",
                            "function": {"name": "terminal", "arguments": '{"command": "echo hi"}'},
                        }
                    ],
                },
                "finish_reason": "tool_calls",
            }
        ],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    }
    t_asst = _make_trial(
        tmp_path / "T_asst",
        run_id="run-asst",
        fork_origin={
            "snapshot_id": "snap-2",
            "source_run_id": "run-T0",
            "source_step": 2,
            "branch_step": 2,
            "source_trial": str(t0.resolve()),
        },
        raw_steps=[
            _raw_step(3, status="inserted", http_status=200, response=inserted_reply),
            _raw_step(4, status="ok", http_status=200),
        ],
    )

    user_rows = asyncio.run(sprout.export(t_user))
    assert [r["step"] for r in user_rows] == [1, 2, 3]
    assert user_rows[2]["request"]["messages"][-1] == {"role": "user", "content": user_text}

    asst_rows = asyncio.run(sprout.export(t_asst))
    assert [(r["step"], r["status"], r["http_status"], r["from_parent"]) for r in asst_rows] == [
        (1, "ok", 200, True),
        (2, "ok", 200, True),
        (3, "inserted", 200, False),
        (4, "ok", 200, False),
    ]
    assert asst_rows[2]["response"] == inserted_reply


def test_export_missing_parent_or_step_fails_without_writing_output(tmp_path, capsys):
    """ADR-0015 C6: missing parent, mismatched run_id, cycle, gap, or reverse steps exit 2 with no file."""
    missing_parent = _make_trial(
        tmp_path / "missing-parent",
        run_id="run-mp",
        fork_origin={
            "snapshot_id": "snap-2",
            "source_run_id": "run-gone",
            "source_step": 2,
            "branch_step": 2,
            "source_trial": str((tmp_path / "does-not-exist").resolve()),
        },
        raw_steps=[_raw_step(3)],
    )

    wrong_parent = _make_trial(
        tmp_path / "wrong-parent", run_id="run-actual", raw_steps=[_raw_step(1), _raw_step(2)]
    )
    run_id_mismatch = _make_trial(
        tmp_path / "run-id-mismatch",
        run_id="run-child",
        fork_origin={
            "snapshot_id": "snap-2",
            "source_run_id": "run-expected",
            "source_step": 2,
            "branch_step": 2,
            "source_trial": str(wrong_parent.resolve()),
        },
        raw_steps=[_raw_step(3)],
    )

    short_parent = _make_trial(tmp_path / "short-parent", run_id="run-short", raw_steps=[_raw_step(1)])
    missing_parent_step = _make_trial(
        tmp_path / "missing-parent-step",
        run_id="run-mps",
        fork_origin={
            "snapshot_id": "snap-2",
            "source_run_id": "run-short",
            "source_step": 2,
            "branch_step": 2,
            "source_trial": str(short_parent.resolve()),
        },
        raw_steps=[_raw_step(3)],
    )

    cycle_a = tmp_path / "cycle-a"
    cycle_b = tmp_path / "cycle-b"
    _make_trial(
        cycle_a,
        run_id="run-a",
        fork_origin={
            "snapshot_id": "snap-1",
            "source_run_id": "run-b",
            "source_step": 1,
            "branch_step": 1,
            "source_trial": str(cycle_b.resolve()),
        },
        raw_steps=[_raw_step(2)],
    )
    _make_trial(
        cycle_b,
        run_id="run-b",
        fork_origin={
            "snapshot_id": "snap-1",
            "source_run_id": "run-a",
            "source_step": 1,
            "branch_step": 1,
            "source_trial": str(cycle_a.resolve()),
        },
        raw_steps=[_raw_step(2)],
    )

    step_gap = _make_trial(tmp_path / "step-gap", run_id="run-gap", raw_steps=[_raw_step(1), _raw_step(3)])
    non_monotonic = _make_trial(
        tmp_path / "non-monotonic", run_id="run-nm", raw_steps=[_raw_step(1), _raw_step(3), _raw_step(2)]
    )

    cases = [
        ("missing-parent", missing_parent, "not found"),
        ("run-id-mismatch", run_id_mismatch, "run_id"),
        ("missing-parent-step", missing_parent_step, "missing step"),
        ("cycle", cycle_a, "cycle"),
        ("step-gap", step_gap, "missing step"),
        ("non-monotonic", non_monotonic, "non-monotonic"),
    ]
    for label, target, expected_msg in cases:
        out_file = tmp_path / "never-created" / f"{label}.jsonl"
        rc = main(["export", str(target), "-o", str(out_file)])
        err = capsys.readouterr().err
        assert rc == 2, (label, err)
        assert expected_msg in err.lower(), (label, err)
        assert not out_file.exists()
        with pytest.raises(sprout.ExportError):
            asyncio.run(sprout.export(target, output=out_file))
        assert not out_file.exists()


def test_export_without_snapshots_sets_snapshot_id_null_and_joins_parent(tmp_path):
    """ADR-0015 C7: snapshots=false baseline and resumed leaf export with snapshot_id=null."""
    baseline_nosnap = _make_trial(
        tmp_path / "baseline-nosnap",
        run_id="run-ns",
        raw_steps=[_raw_step(1), _raw_step(2), _raw_step(3)],
    )
    base_rows = asyncio.run(sprout.export(baseline_nosnap))
    assert [r["step"] for r in base_rows] == [1, 2, 3]
    assert all(
        r["snapshot_id"] is None and r["parent"] is None and r["from_parent"] is False for r in base_rows
    )

    parent_with_failed_step = _make_trial(
        tmp_path / "parent",
        run_id="run-p",
        raw_steps=[_raw_step(1), _raw_step(2)],
        checkpoints=[
            {"step": 1, "snapshot_id": "", "captured": False},
            {"step": 2, "snapshot_id": "snap-p2", "captured": True},
        ],
    )
    leaf_nosnap = _make_trial(
        tmp_path / "leaf-nosnap",
        run_id="run-leaf",
        fork_origin={
            "snapshot_id": "snap-p2",
            "source_run_id": "run-p",
            "source_step": 2,
            "branch_step": 2,
            "source_trial": str(parent_with_failed_step.resolve()),
        },
        raw_steps=[_raw_step(3), _raw_step(4)],
    )
    out = tmp_path / "leaf.jsonl"
    assert main(["export", str(leaf_nosnap), "-o", str(out)]) == 0
    leaf_rows = _load_jsonl_decimal(out)
    assert [
        (r["step"], r["snapshot_id"], r["from_parent"], r["parent"], r["source_step"]) for r in leaf_rows
    ] == [
        (1, None, True, None, None),
        (2, "snap-p2", True, None, None),
        (3, None, False, str(parent_with_failed_step.resolve()), 2),
        (4, None, False, str(parent_with_failed_step.resolve()), 2),
    ]


def test_export_refuses_trial_without_raw_records_or_parent_path(tmp_path, capsys):
    """ADR-0015 C8: pre-ADR-0015 trial without gateway.raw or resumed trial without source_trial exits 2."""
    pre_adr = _make_trial(
        tmp_path / "pre-adr0015",
        run_id="run-old",
        raw_steps=[],
        extra_events=[
            (
                "gateway.request",
                {"status": "ok", "requested_model": "m", "upstream_model": "m"},
            )
        ],
    )
    no_parent_path = _make_trial(
        tmp_path / "resumed-no-source-trial",
        run_id="run-manual-resume",
        fork_origin={
            "snapshot_id": "snap-2",
            "source_run_id": "run-src",
            "source_step": 2,
            "branch_step": 2,
            "source_trial": None,
        },
        raw_steps=[_raw_step(3)],
    )

    for label, target, needle in (
        ("no-raw", pre_adr, "no raw model records"),
        ("no-parent", no_parent_path, "source_trial"),
    ):
        out = tmp_path / f"{label}.jsonl"
        rc = main(["export", str(target), "-o", str(out)])
        err = capsys.readouterr().err
        assert rc == 2, (label, err)
        assert needle in err.lower(), (label, err)
        assert not out.exists()


def test_export_preserves_retries_in_execution_order(tmp_path):
    """ADR-0015 C11: retries of one step export in execution order with non-decreasing step numbers."""
    t0 = _make_trial(
        tmp_path / "retry-root",
        run_id="run-r0",
        raw_steps=[
            _raw_step(1, status="ok", http_status=200),
            _raw_step(2, status="upstream_500", http_status=500, response={"error": {"message": "retry"}}),
            _raw_step(2, status="ok", http_status=200),
        ],
        checkpoints=[
            {"step": 1, "snapshot_id": "snap-1", "captured": True},
            {"step": 2, "snapshot_id": "snap-2", "captured": True},
        ],
    )
    t1 = _make_trial(
        tmp_path / "retry-branch",
        run_id="run-r1",
        fork_origin={
            "snapshot_id": "snap-2",
            "source_run_id": "run-r0",
            "source_step": 2,
            "branch_step": 2,
            "source_trial": str(t0.resolve()),
        },
        raw_steps=[
            _raw_step(3, status="upstream_503", http_status=503, response={"error": {"message": "busy"}}),
            _raw_step(3, status="ok", http_status=200),
            _raw_step(4, status="ok", http_status=200),
        ],
    )

    rows = asyncio.run(sprout.export(t1))
    assert [(r["step"], r["status"], r["http_status"], r["from_parent"]) for r in rows] == [
        (1, "ok", 200, True),
        (2, "upstream_500", 500, True),
        (2, "ok", 200, True),
        (3, "upstream_503", 503, False),
        (3, "ok", 200, False),
        (4, "ok", 200, False),
    ]
    steps = [r["step"] for r in rows]
    assert steps == sorted(steps)


def test_export_refuses_overwriting_target_or_parent_source_journal(tmp_path, capsys):
    """ADR-0015 C5/C6: refusing to overwrite target, parent, or grandparent journals leaves bytes intact."""
    t0 = _make_trial(tmp_path / "T0", run_id="run-T0", raw_steps=[_raw_step(1), _raw_step(2)])
    t1 = _make_trial(
        tmp_path / "T1",
        run_id="run-T1",
        fork_origin={
            "snapshot_id": "snap-T0-2",
            "source_run_id": "run-T0",
            "source_step": 2,
            "branch_step": 2,
            "source_trial": str(t0.resolve()),
        },
        raw_steps=[_raw_step(3)],
    )
    t2 = _make_trial(
        tmp_path / "T2",
        run_id="run-T2",
        fork_origin={
            "snapshot_id": "snap-T1-3",
            "source_run_id": "run-T1",
            "source_step": 3,
            "branch_step": 3,
            "source_trial": str(t1.resolve()),
        },
        raw_steps=[_raw_step(4)],
    )
    journals = [t / "agent" / "trajectory.jsonl" for t in (t0, t1, t2)]
    before = [j.read_bytes() for j in journals]

    # Exact CLI reproduction from the trial's agent/ directory using direct and missing-dir/../ paths.
    for idx, victim in enumerate((t0, t1, t2)):
        for rel in ("trajectory.jsonl", f"fresh_cli_{idx}/../trajectory.jsonl"):
            res = subprocess.run(
                [sys.executable, "-m", "sprout", "export", str(t2), "-o", rel],
                cwd=victim / "agent",
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert res.returncode == 2, (victim.name, rel, res.stderr)
            assert "overwrite source journal" in res.stderr.lower(), res.stderr
            assert [j.read_bytes() for j in journals] == before

    # Symlink, hard link, direct paths, and missing-dir/../ paths across target, parent, and grandparent.
    link = tmp_path / "alias.jsonl"
    link.symlink_to(journals[0])
    hardlink = tmp_path / "hardlink.jsonl"
    hardlink.hardlink_to(journals[0])
    cases: list[tuple[Path, Path]] = [(t0, journals[0]), (t0, link), (t0, hardlink)]
    for idx, victim in enumerate((t0, t1, t2)):
        cases.append((t2, victim / "agent" / "trajectory.jsonl"))
        cases.append((t2, victim / "agent" / f"fresh_cli_direct_{idx}" / ".." / "trajectory.jsonl"))

    for target, dest in cases:
        rc = main(["export", str(target), "-o", str(dest)])
        err = capsys.readouterr().err
        assert rc == 2, (target, dest, err)
        assert "overwrite source journal" in err.lower(), err
        assert [j.read_bytes() for j in journals] == before

    api_cases: list[tuple[Path, Path]] = [(t0, journals[0]), (t0, link), (t0, hardlink)]
    for idx, victim in enumerate((t0, t1, t2)):
        api_cases.append((t2, victim / "agent" / "trajectory.jsonl"))
        api_cases.append((t2, victim / "agent" / f"fresh_api_{idx}" / ".." / "trajectory.jsonl"))

    for target, dest in api_cases:
        with pytest.raises(sprout.ExportError, match="overwrite source journal"):
            asyncio.run(sprout.export(target, output=dest))
        assert [j.read_bytes() for j in journals] == before

    # All source journals remain intact and readable on a subsequent export to a distinct file.
    out_file = tmp_path / "out.jsonl"
    assert main(["export", str(t2), "-o", str(out_file)]) == 0
    assert [r["step"] for r in _load_jsonl_decimal(out_file)] == [1, 2, 3, 4]


@pytest.fixture(scope="module")
def live_store() -> Iterator[Path]:
    """Exclusive live Podman + btrfs store for the two slow export tests."""
    store = live_harbor_store()
    before = Leftovers.now(store)
    yield store
    asyncio.run(remove_leftovers(store, before))


@pytest.mark.slow
def test_export_real_openhands_preserves_logprobs_token_ids_and_unknown_field(
    live_store: Path, tmp_path: Path
):
    """ADR-0015 C5 (slow): real openhands-sdk==1.68.0 trial exported with extension fields verbatim."""
    replies = (
        Reply(body=_openhands_ext_reply("mkdir -p /app && echo one > /app/one.txt", "step1")),
        Reply(body=_openhands_ext_reply("printf 'ready\\n' > /app/answer.txt", "step2")),
        Reply(body=json.dumps(last_reply("Done.")).encode("utf-8")),
    )
    trials_dir = tmp_path / "trials"
    with provider(*replies) as model:
        trial = asyncio.run(
            sprout.run(
                HARBOR_SHELL_TASK,
                model="openai/scripted",
                agent="openhands",
                trials_dir=trials_dir,
                trial_name="oh-export-slow",
                store=live_store,
                timeout_multiplier=2.0,
                agent_kwargs={"version": OPENHANDS_VERSION},
                agent_env={"LLM_API_KEY": "scripted-export-test-key", "LLM_BASE_URL": model.url + "/v1"},
            )
        )
    try:
        assert trial.ok is True and trial.reward == 1.0
        out_file = tmp_path / "oh-export.jsonl"
        completed = subprocess.run(
            [sys.executable, "-m", "sprout", "export", str(trial.trial_dir), "-o", str(out_file)],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert completed.returncode == 0, completed.stderr

        rows = _load_jsonl_decimal(out_file)
        assert [r["step"] for r in rows] == [1, 2, 3]
        for row in rows:
            assert tuple(row.keys()) == EXPORT_KEYS
            assert not (set(row.keys()) & RL_FIELDS)
            assert row["snapshot_id"] is not None
            assert row["parent"] is None and row["from_parent"] is False

        resp1 = rows[0]["response"]
        assert list(resp1.keys()) == [
            "z_ext",
            "id",
            "object",
            "model",
            "prompt_token_ids",
            "choices",
            "usage",
        ]
        assert list(resp1["z_ext"].keys()) == ["z_key", "a_key", "scores"]
        assert resp1["z_ext"]["scores"] == [Decimal("0.1234567890123456789"), Decimal("1E-400")]
        assert resp1["prompt_token_ids"] == [101, 102, 103]
        assert resp1["choices"][0]["token_ids"] == [201, 202, 203]
        assert resp1["choices"][0]["logprobs"]["content"][0]["token"] == "step1"
        assert resp1["choices"][0]["logprobs"]["content"][0]["logprob"] == Decimal("-0.05")
        assert resp1["choices"][0]["unknown_ext"] == {"kept": True, "tag": "step1"}
    finally:
        asyncio.run(sprout.sweep(trial.trial_dir))


@pytest.mark.slow
def test_export_real_mini_swe_agent_preserves_logprobs_token_ids_and_unknown_field(
    live_store: Path, tmp_path: Path
):
    """ADR-0015 EM Decision 4 (slow): real SproutMiniSweAgent trial exports 12 keys & extension fields."""
    replies = (
        Reply(body=_mini_ext_reply("mkdir -p /app && echo one > /app/one.txt", "step1")),
        Reply(body=_mini_ext_reply("printf 'ready\\n' > /app/answer.txt", "step2")),
        Reply(body=_mini_ext_reply("echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT", "step3")),
    )
    trials_dir = tmp_path / "trials"
    with provider(*replies) as model:
        trial = asyncio.run(
            sprout.run(
                HARBOR_SHELL_TASK,
                model="openai/scripted",
                agent="mini-swe-agent",
                trials_dir=trials_dir,
                trial_name="mini-export-slow",
                store=live_store,
                timeout_multiplier=2.0,
                agent_env={
                    "OPENAI_API_KEY": "scripted-export-test-key",
                    "OPENAI_BASE_URL": model.url + "/v1",
                },
            )
        )
    try:
        assert trial.ok is True and trial.reward == 1.0
        out_file = tmp_path / "mini-export.jsonl"
        completed = subprocess.run(
            [sys.executable, "-m", "sprout", "export", str(trial.trial_dir), "-o", str(out_file)],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert completed.returncode == 0, completed.stderr

        rows = _load_jsonl_decimal(out_file)
        assert [r["step"] for r in rows] == [1, 2, 3]
        for row in rows:
            assert tuple(row.keys()) == EXPORT_KEYS
            assert not (set(row.keys()) & RL_FIELDS)
            assert row["snapshot_id"] is not None
            assert row["parent"] is None and row["from_parent"] is False

        resp1 = rows[0]["response"]
        assert list(resp1.keys()) == [
            "z_ext",
            "id",
            "object",
            "model",
            "prompt_token_ids",
            "choices",
            "usage",
        ]
        assert list(resp1["z_ext"].keys()) == ["z_key", "a_key", "scores"]
        assert resp1["z_ext"]["scores"] == [Decimal("0.1234567890123456789"), Decimal("1E-400")]
        assert resp1["prompt_token_ids"] == [301, 302, 303]
        assert resp1["choices"][0]["token_ids"] == [401, 402]
        assert resp1["choices"][0]["logprobs"]["content"][0]["token"] == "step1"
        assert resp1["choices"][0]["logprobs"]["content"][0]["logprob"] == Decimal("-0.125")
        assert resp1["choices"][0]["unknown_ext"] == {"kept": True, "tag": "step1"}
    finally:
        asyncio.run(sprout.sweep(trial.trial_dir))
