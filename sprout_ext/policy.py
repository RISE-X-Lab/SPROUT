"""Trusted load manifests and immutable delivery evidence. No trainer threshold here."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256
from typing import Any, TypeGuard

from psycopg import Connection

from sprout._run.journal import encode_json
from sprout_ext.history import Withheld
from sprout_ext.store import Store

Row = dict[str, Any]


@dataclass(frozen=True)
class Policy:
    """Opt in per request. Requirements do not authorize a scoring call."""

    require_generated: bool = True
    require_prefill: bool = False
    inserted_loss: bool = False
    masked_calls: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not all(
            type(flag) is bool for flag in (self.require_generated, self.require_prefill, self.inserted_loss)
        ):
            raise ValueError("expected policy flags")
        if not isinstance(self.masked_calls, (list, tuple)) or not all(
            isinstance(call, str) and call for call in self.masked_calls
        ):
            raise ValueError("expected masked call IDs")
        object.__setattr__(self, "masked_calls", tuple(self.masked_calls))


@dataclass(frozen=True)
class Insertion:
    """Trusted tokenizer's half-open span in the exact serialized prompt."""

    prompt: tuple[int, ...]
    start: int
    pieces: tuple[str, ...]
    text: str
    tokenizer: str
    template: str
    score: bool = False

    @property
    def context_digest(self) -> str:
        return body_hash(dict(prompt=self.prompt, tokenizer=self.tokenizer, template=self.template))

    def aligned(self, prompt: Any) -> bool:
        return (
            _ids(prompt)
            and tuple(prompt) == self.prompt
            and type(self.start) is int
            and 0 <= self.start < self.start + len(self.pieces) <= len(prompt)
            and all(self.pieces)
            and "".join(self.pieces) == self.text
            and bool(self.tokenizer and self.template)
        )


Locate = Callable[[Row, Row], Insertion | None]


def install(db: Connection) -> None:
    db.execute("""
        ALTER TABLE sample_requests ADD COLUMN IF NOT EXISTS policy JSONB,
            ADD COLUMN IF NOT EXISTS issue TEXT, ADD COLUMN IF NOT EXISTS decision JSONB,
            ADD COLUMN IF NOT EXISTS revisions TEXT[];
        CREATE TABLE IF NOT EXISTS policy_loads (
            experiment TEXT, version TEXT, model TEXT NOT NULL, digest TEXT NOT NULL,
            sequence TEXT NOT NULL, step BIGINT NOT NULL, conflicting BOOLEAN NOT NULL DEFAULT FALSE,
            PRIMARY KEY(experiment,version)
        );
        CREATE TABLE IF NOT EXISTS policy_calls (
            attempt TEXT, chat TEXT, body_hash TEXT NOT NULL, insertion TEXT, scoring TEXT,
            PRIMARY KEY(attempt,chat), UNIQUE(attempt,scoring),
            FOREIGN KEY(attempt,chat) REFERENCES ledger_calls,
            FOREIGN KEY(attempt,scoring) REFERENCES ledger_calls
        );
        CREATE TABLE IF NOT EXISTS policy_rescores (
            position BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            attempt TEXT, chat TEXT, scoring_attempt TEXT, revision TEXT UNIQUE,
            scorer JSONB NOT NULL, scores TEXT NOT NULL,
            FOREIGN KEY(attempt,chat) REFERENCES policy_calls,
            FOREIGN KEY(scoring_attempt,revision) REFERENCES ledger_calls
        )
    """)


def register_load(
    store: Store, experiment: str, model: str, version: str, digest: str, sequence: str, step: int
) -> bool:
    """Trainer-only after confirmed load. A reused opaque ID with different facts stays quarantined."""
    if not (
        all(isinstance(v, str) and v.strip() for v in (experiment, model, version, sequence))
        and isinstance(digest, str)
        and re.fullmatch("[a-f0-9]{64}", digest)
        and type(step) is int
        and 0 <= step < 2**63
    ):
        raise ValueError("invalid checkpoint")
    with store.transaction() as db:
        row = db.execute(
            """INSERT INTO policy_loads AS p(experiment,version,model,digest,sequence,step)
            VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT(experiment,version) DO UPDATE SET
            conflicting=p.conflicting OR (p.model,p.digest,p.sequence,p.step) IS DISTINCT FROM
            (excluded.model,excluded.digest,excluded.sequence,excluded.step) RETURNING conflicting""",
            (experiment, version, model, digest, sequence, step),
        ).fetchone()
        return bool(row and not row[0])


def body_hash(data: Row) -> str:
    return sha256(encode_json(data).encode()).hexdigest()


def _ids(items: Any) -> TypeGuard[list[int]]:
    return isinstance(items, list) and all(type(i) is int and i >= 0 for i in items)


def _prob(p: Any) -> bool:
    return type(p) in (int, float, Decimal) and -1e308 <= p <= 0 and math.isfinite(p)


def scored(span: Insertion, meta: Row) -> list[Any] | None:
    rows = meta.get("input_token_logprobs")
    if not isinstance(rows, list) or len(rows) != len(span.prompt):
        return None
    for i, (token, row) in enumerate(zip(span.prompt, rows, strict=True)):
        if (
            not isinstance(row, list)
            or len(row) != 3
            or type(row[1]) is not int
            or row[1] != token
            or (i and not _prob(row[0]))
        ):
            return None
    selected = rows[span.start : span.start + len(span.pieces)]
    if not all(
        _prob(row[0]) and (row[2] is None or row[2] == piece)
        for row, piece in zip(selected, span.pieces, strict=True)
    ):
        return None
    return [row[0] for row in selected]


def _versions(meta: Row, n: int) -> list[tuple[str | None, str | None]]:
    scalar = meta.get("weight_version")
    spans = meta.get("weight_versions")
    invalid: list[tuple[str | None, str | None]] = [(None, "conflicting")] * n
    if scalar is not None and (not isinstance(scalar, str) or not scalar.strip()):
        return invalid
    if spans is None:
        return [(scalar, None if scalar else "missing")] * n
    if not isinstance(spans, list):
        return invalid
    result: list[tuple[str | None, str | None]] = [(None, "missing")] * n
    for span in spans:
        if not isinstance(span, dict):
            return invalid
        start, end, v = span.get("start"), span.get("end"), span.get("version")
        if not (
            type(start) is type(end) is int and 0 <= start < end <= n and isinstance(v, str) and v.strip()
        ):
            return invalid
        for i in range(start, end):
            result[i] = (v, None) if result[i][1] == "missing" else (None, "conflicting")
    if scalar and not any(v == scalar for v, _ in result):
        return invalid
    return result


def _probabilities(choice: Row, ids: list[int]) -> list[Any] | None:
    data = choice.get("logprobs")
    scores = data.get("content") if isinstance(data, dict) else None
    if not isinstance(scores, list) or len(scores) != len(ids):
        return None
    content = bytearray()
    for pos, (token, row) in enumerate(zip(ids, scores, strict=True)):
        if (
            not isinstance(row, dict)
            or not _prob(row.get("logprob"))
            or type(row.get("token_id", token)) is not int
            or type(row.get("index", pos)) is not int
            or row.get("token_id", token) != token
            or row.get("index", pos) != pos
        ):
            return None
        piece = row.get("bytes")
        if piece is None and isinstance(row.get("token"), str):
            piece = list(row["token"].encode())
        if not _ids(piece) or any(b > 255 for b in piece):
            return None
        content.extend(piece)
    message = choice.get("message")
    if isinstance(message, dict) and not message.get("tool_calls"):
        reasoning = message.get("reasoning_content")
        answer = message.get("content")
        if reasoning is None:
            reasoning = ""
        if answer is None:
            answer = ""
        if not isinstance(reasoning, str) or not isinstance(answer, str):
            return None
        expected = (reasoning + answer).encode()
        # SGLang omits a matched stop from the message but still scores it.
        # Reconstruct only the comparison bytes. Never trim the agent's text.
        stop = choice.get("matched_stop")
        if (
            expected != content
            and choice.get("finish_reason") == "stop"
            and type(stop) is int
            and ids
            and ids[-1] == stop
            and scores[-1].get("token") == "<|im_end|>"
            and scores[-1].get("bytes") == list(b"<|im_end|>")
        ):
            expected += b"<|im_end|>"
        if expected != content:
            return None
    return [row["logprob"] for row in scores]


def summary(tokens: list[Row]) -> Row:
    selected = [t for t in tokens if t["origin"] == "generated" and t["loss_mask"]]
    known = [t for t in selected if t["policy_step"] is not None]
    groups = {(t["model"], t["sequence"]) for t in known}
    steps = [t["policy_step"] for t in known] if len(groups) == 1 else []
    reasons = {t["reason"] for t in selected if t["reason"]}
    if len(groups) > 1:
        reasons.add("different_sequence")
    return dict(
        min_policy_step=min(steps, default=None),
        max_policy_step=max(steps, default=None),
        sequence=known[0]["sequence"] if steps else None,
        has_unknown_policy=len(known) != len(selected),
        count=len(selected),
        reasons=sorted(reasons),
    )


def bindings(db: Connection, experiment: str) -> Callable[..., Row]:
    loads = {
        v: (m, d, s, k, c)
        for v, m, d, s, k, c in db.execute(
            "SELECT version,model,digest,sequence,step,conflicting FROM policy_loads WHERE experiment=%s",
            (experiment,),
        )
    }

    def bind(model: str, v: str | None, reason: str | None, digest: str | None = None) -> Row:
        load = loads.get(v) if v else None
        if load and (load[4] or load[0] != model or digest is not None and digest != load[1]):
            reason = "conflicting"
        elif not load and not reason:
            reason = "unregistered"
        return dict(
            weight_version=v,
            model=model,
            reason=reason,
            weights_sha256=load[1] if load and not reason else None,
            sequence=load[2] if load and not reason else None,
            policy_step=load[3] if load and not reason else None,
        )

    return bind


def evidence(
    db: Connection,
    experiment: str,
    records: tuple[Row, ...],
    calls: list[Row],
    options: Policy,
    search: str | None = None,
) -> Row:
    bind = bindings(db, experiment)
    generated: list[Row] = []
    seen: set[str] = set()
    insertions: list[Row] = []
    for record, call in zip(records, calls, strict=True):
        if call["source"] == "inserted":
            insertions.append(dict(origin="inserted", call=call["call"], loss_mask=[], logprobs=None))
            continue
        if record["status"] != "ok":
            continue
        response = record["response"]
        row = db.execute(
            "SELECT body_hash,insertion FROM policy_calls WHERE attempt=%s AND chat=%s",
            (call["attempt"], call["call"]),
        ).fetchone()
        if not row or not isinstance(response, dict) or row[0] != body_hash(response):
            raise Withheld("unverified response")
        identifier = response.get("id")
        if not isinstance(identifier, str) or not identifier or identifier in seen:
            raise Withheld("ambiguous provider identity")
        seen.add(identifier)
        choices = response.get("choices")
        if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
            raise Withheld("ambiguous generation")
        choice = choices[0]
        ids = choice.get("response_token_ids")
        prompt = choice.get("prompt_token_ids")
        if not _ids(ids) or not _ids(prompt):
            raise Withheld("missing token IDs")
        probs = _probabilities(choice, ids)
        if probs is None and options.require_generated:
            raise Withheld("generated alignment")
        meta = response.get("metadata")
        if not isinstance(meta, dict):
            meta = {}
        model = response.get("model")
        if not isinstance(model, str):
            model = ""
        for i, (version, reason) in enumerate(_versions(meta, len(ids))):
            generated.append(
                dict(
                    origin="generated",
                    call=call["call"],
                    run=call["run"],
                    seq=call["seq"],
                    offset=i,
                    token_id=ids[i],
                    logprob=probs[i] if probs else None,
                    loss_mask=int(call["call"] not in options.masked_calls),
                    **bind(model, version, reason, meta.get("weights_sha256")),
                )
            )
        if row[1]:
            span = json.loads(row[1], parse_float=Decimal)
            # Older rows have only a version label. Never infer a past binding from current loads.
            scorer = span.pop("scorer", None)
            if scorer is None:
                scorer = dict(policy_step=None, reason="missing", sequence=None, weights_sha256=None)
            else:
                span["scorer_version"] = scorer["weight_version"]
            # Select only while building a new envelope. Poll never consults later revisions.
            latest = db.execute(
                """SELECT r.scoring_attempt,r.revision,r.scorer,r.scores,
                          c.actual,c.pending,c.conflict,c.receipt
                   FROM policy_rescores r JOIN ledger_attempts a ON a.attempt=r.scoring_attempt
                   JOIN ledger_calls c ON c.attempt=a.attempt AND c.call_id=r.revision
                   WHERE a.account=%s AND r.attempt=%s AND r.chat=%s
                   ORDER BY r.position DESC LIMIT 1 FOR SHARE OF c""",
                (search, call["attempt"], call["call"]),
            ).fetchone()
            if latest:
                attempt, revision, scorer, scores, actual, pending, conflict, receipt = latest
                if conflict or pending or actual is None or not receipt:
                    raise Withheld("unsettled rescore")
                span.update(
                    scoring_attempt=attempt,
                    revision=revision,
                    scorer_version=scorer["weight_version"],
                    logprobs=json.loads(scores, parse_float=Decimal),
                    score_issue=None,
                )
                call["prefill"] = dict(
                    units=receipt["units"],
                    cost=str(actual),
                    pending=str(pending),
                    provider_request=receipt["request_id"],
                )
            if span["revision"] and not call.get("prefill", {}).get("units"):
                span["logprobs"] = None
            enabled = options.inserted_loss and span["logprobs"] is not None
            insertions.append(
                dict(
                    **span,
                    origin="inserted",
                    call=call["call"],
                    scorer_step=scorer["policy_step"],
                    scorer_reason=scorer["reason"],
                    scorer_sequence=scorer["sequence"],
                    scorer_digest=scorer["weights_sha256"],
                    loss_mask=[int(enabled)] * len(span["token_ids"]),
                    **call.get("prefill", {}),
                )
            )
    if set(options.masked_calls) - {token["call"] for token in generated}:
        raise Withheld("unknown masked call")
    if options.require_prefill and any(i["logprobs"] is None for i in insertions):
        raise Withheld("insertion alignment")
    return dict(generated=generated, insertions=insertions, summary=summary(generated))
