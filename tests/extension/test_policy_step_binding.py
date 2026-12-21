"""C23 offline join. The three inputs are synthetic and independently mutable."""

from dataclasses import replace

import pytest

from tests.extension.policy_binding_probe import Attempt, Checkpoint, Load, bind

A, B = "a" * 64, "b" * 64


@pytest.fixture
def capture():
    attempts = [
        Attempt("demo", 4, 1, "c1", "p1", "generate", "503", "opaque"),
        Attempt("demo", 4, 2, "c2", "p2", "generate", "ok", "v999"),
        Attempt("demo", 5, 1, "c3", "p3", "prefill", "ok", "score"),
    ]
    loads = [
        Load("demo", 4, 1, "c1", "p1", "generate", "m", "L0", A),
        Load("demo", 4, 2, "c2", "p2", "generate", "m", "L1", B),
        Load("demo", 5, 1, "c3", "p3", "prefill", "m", "L2", B),
    ]
    manifest = [
        Checkpoint("L0", "m", A, "train", 0),
        Checkpoint("L1", "m", B, "train", 103),
        Checkpoint("L2", "m", B, "judge", 150),
    ]
    return attempts, loads, manifest


def inspect_join(capture):
    rows = bind(*capture)
    assert [row.attempt for row in rows] == capture[0]
    for row in rows:
        a = row.attempt
        print(
            f"{a.call}/{a.provider} turn={a.turn}.{a.occurrence} {a.status} {a.label} "
            f"load={row.load_id} seq={row.sequence} policy={row.policy_step} "
            f"scorer={row.scorer_step} reason={row.reason}"
        )
    return rows


def test_retry(capture):
    rows = inspect_join(capture)
    assert [(r.sequence, r.policy_step, r.scorer_step) for r in rows] == [
        ("train", 0, None),
        ("train", 103, None),
        ("judge", None, 150),
    ]
    assert [(r.load_id, r.digest) for r in rows] == [("L0", A), ("L1", B), ("L2", B)]
    assert all(r.reason is None for r in rows)


@pytest.mark.parametrize(
    "fault,reason",
    [
        ("missing_load", "missing_load"),
        ("missing_manifest", "missing_manifest"),
        ("wrong_occurrence", "attempt_mismatch"),
        ("wrong_digest", "digest_conflict"),
        ("wrong_model", "model_conflict"),
        ("reused_digest", "ambiguous_manifest"),
        ("duplicate_load", "ambiguous_load"),
        ("missing_sequence", "invalid_checkpoint"),
        ("duplicate_call", "duplicate_call"),
        ("duplicate_provider", "duplicate_provider"),
    ],
)
def test_unbound(capture, fault, reason):
    attempts, loads, manifest = capture
    if fault == "missing_load":
        loads.pop(1)
    elif fault == "missing_manifest":
        manifest.pop(1)
    elif fault == "wrong_occurrence":
        loads[1] = replace(loads[1], occurrence=1)
    elif fault == "wrong_digest":
        manifest[1] = replace(manifest[1], digest=A)
    elif fault == "wrong_model":
        manifest[1] = replace(manifest[1], model="other")
    elif fault == "reused_digest":
        manifest.append(replace(manifest[1], step=104))
    elif fault == "duplicate_load":
        loads.append(replace(loads[1], load_id="L2"))
    elif fault == "missing_sequence":
        manifest[1] = replace(manifest[1], sequence="")
    elif fault == "duplicate_call":
        attempts[1] = replace(attempts[1], call="c1")
    elif fault == "duplicate_provider":
        attempts[1] = replace(attempts[1], provider="p1")
    first, retry, scorer = inspect_join(capture)
    assert (retry.policy_step, retry.sequence, retry.scorer_step, retry.reason) == (None, None, None, reason)
    if fault in {"duplicate_call", "duplicate_provider"}:
        assert first.policy_step is None and first.reason == reason
    else:
        assert first.policy_step == 0
    assert scorer.scorer_step == 150 and scorer.policy_step is None


@pytest.mark.parametrize(
    "bad", [True, -1, 103.0, "103", None], ids=["bool", "negative", "float", "text", "null"]
)
def test_invalid_step(capture, bad):
    manifest = capture[2]
    manifest[1] = replace(manifest[1], step=bad)
    print(f"candidate={bad!r}")
    row = inspect_join(capture)[1]
    assert row.policy_step is None and row.reason == "invalid_checkpoint"
