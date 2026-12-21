"""Join an offline call ledger to serving loads and training manifests."""

import re
from collections import Counter
from dataclasses import dataclass, fields


@dataclass(frozen=True)
class Identity:
    run: str
    turn: int
    occurrence: int
    call: str
    provider: str
    operation: str


@dataclass(frozen=True)
class Attempt(Identity):
    status: str
    label: str


@dataclass(frozen=True)
class Load(Identity):
    model: str
    load_id: str
    digest: str


@dataclass(frozen=True)
class Checkpoint:
    load_id: str
    model: str
    digest: str
    sequence: str
    step: int


@dataclass(frozen=True)
class Binding:
    attempt: Attempt
    reason: str | None
    load_id: str | None = None
    digest: str | None = None
    sequence: str | None = None
    policy_step: int | None = None
    scorer_step: int | None = None


def present(*values):
    return all(isinstance(v, str) and v.strip() for v in values)


def valid_identity(item):
    return (
        present(item.call, item.provider, item.run)
        and item.operation in {"generate", "prefill"}
        and all(type(v) is int and v > 0 for v in (item.turn, item.occurrence))
    )


def resolve(attempt, loads, manifest):
    matches = [item for item in loads if item.provider == attempt.provider or item.call == attempt.call]
    if len(matches) != 1:
        return Binding(attempt, "ambiguous_load" if matches else "missing_load")
    load = matches[0]
    if not valid_identity(load) or any(
        getattr(attempt, f.name) != getattr(load, f.name) for f in fields(Identity)
    ):
        return Binding(attempt, "attempt_mismatch")
    if not present(load.model, load.load_id, load.digest) or not re.fullmatch("[a-f0-9]{64}", load.digest):
        return Binding(attempt, "invalid_load")

    def unknown(reason):
        return Binding(attempt, reason, load.load_id, load.digest)

    records = [r for r in manifest if r.load_id == load.load_id]
    if len(records) != 1:
        return unknown("ambiguous_manifest" if records else "missing_manifest")
    record = records[0]
    if record.model != load.model:
        return unknown("model_conflict")
    if record.digest != load.digest:
        return unknown("digest_conflict")
    if not present(record.sequence) or type(record.step) is not int or record.step < 0:
        return unknown("invalid_checkpoint")
    return Binding(
        attempt,
        None,
        load.load_id,
        load.digest,
        record.sequence,
        policy_step=record.step if attempt.operation == "generate" else None,
        scorer_step=record.step if attempt.operation == "prefill" else None,
    )


def bind(attempts: list[Attempt], loads: list[Load], manifest: list[Checkpoint]) -> list[Binding]:
    calls = Counter(a.call for a in attempts)
    providers = Counter(a.provider for a in attempts)
    rows = []
    for a in attempts:
        if not valid_identity(a):
            rows.append(Binding(a, "invalid_attempt"))
        elif calls[a.call] > 1:
            rows.append(Binding(a, "duplicate_call"))
        elif providers[a.provider] > 1:
            rows.append(Binding(a, "duplicate_provider"))
        else:
            rows.append(resolve(a, loads, manifest))
    return rows
