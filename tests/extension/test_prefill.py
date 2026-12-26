"""C17. A new funded scoring task must not rewrite outstanding deliveries."""

import json
from dataclasses import replace
from decimal import Decimal

import httpx
import pytest

from sprout_ext.coord.client import RootOptions, submit
from sprout_ext.coord.ledger import Denied, FundedLeases
from sprout_ext.coord.service import Principal
from sprout_ext.rl.meter import Meter
from sprout_ext.rl.policy import Insertion, register_load
from sprout_ext.rl.sampling import Sampling
from tests.extension.test_policy import another, rollout
from tests.extension.test_submission import worker_host as worker_host
from tests.extension.test_submission import worker_study as worker_study


def score_task(r, upstream, *, transport=None, capacity=128):
    worker = Principal("B", "worker", "study")
    bearer = r.s.service.login(r.s.keys[worker])[1]
    task = submit(
        r.s.service, r.write, "study", "rescore", r.bundle, options=RootOptions(search="tree", prefill=True)
    )
    bound = dict(input=capacity, output=1)
    leases = FundedLeases(r.s.service, lambda _, __, t: t.task_id == task.task_id, r.book, lambda _: bound)
    lease = leases.claim(bearer, "study", task.task_id, "scoring").lease
    meter = Meter(
        leases,
        base_url="http://localhost",
        upstream=upstream,
        mount=False,
        transport=transport,
        bounds=lambda _: bound,
        read_timeout=120,
    )
    return meter, bearer, lease


@pytest.mark.parametrize("version", ["new", "late", None])
def test_rescore_replay(worker_study, store, monkeypatch, version):
    r = rollout(worker_study, store, monkeypatch)
    (first,) = r.feed.poll(r.s.reader)
    (old,) = json.loads(first["payload"])["policy"]["insertions"]
    assert old["scorer_step"] == 140 and old["logprobs"] == [-0.3, 0]
    register_load(store, "study", "example-model", "new", "b" * 64, "seq", 150)
    calls = []

    def engine(request):
        assert request.url.path == "/generate"
        query = json.loads(request.content)
        assert query["input_ids"] == [1, 2, 3, 4] and query["logprob_start_len"] == 0
        calls.append(request.headers["X-Client-Request-Id"])
        rows = [[None, 1, None], [-0.2, 2, " "], [-0.5, 3, "字"], [-1, 4, "!"]]
        return httpx.Response(
            200,
            json=dict(
                meta_info=dict(
                    input_token_logprobs=rows, prompt_tokens=4, completion_tokens=0, weight_version=version
                )
            ),
        )

    meter, token, lease = score_task(r, "http://localhost", transport=httpx.MockTransport(engine))
    span = Insertion((1, 2, 3, 4), 1, (" ", "字"), " 字", "tok1", "template1", score=True)
    for invalid in (replace(span, prompt=(9, 2, 3, 4)), replace(span, start=2), replace(span, score=False)):
        with pytest.raises(Denied):
            meter.rescore(token, lease, first["delivery"], old["call"], invalid)
    assert not calls
    revision = meter.rescore(token, lease, first["delivery"], old["call"], span)
    assert calls == [revision] and revision != old["revision"]
    (bill,) = r.book.entries(lease.attempt)
    assert bill.call_id == revision and bill.actual == Decimal(".004")
    if version == "late":
        # Later registration must not rewrite a revision captured without a step.
        register_load(store, "study", "example-model", "late", "c" * 64, "seq", 160)
    (second,) = another(r, "later").poll(r.s.reader)
    assert second["delivery"] != first["delivery"] and second["score_revision"] == [revision]
    (new,) = json.loads(second["payload"])["policy"]["insertions"]
    assert new["origin"] == "inserted" and new["loss_mask"] == [0, 0]
    assert new["logprobs"] == [-0.2, -0.5] and new["scorer_version"] == version
    assert new["scorer_step"] == (150 if version == "new" else None)
    assert new["scorer_reason"] == {"new": None, "late": "unregistered", None: "missing"}[version]
    assert new["scoring_attempt"] == lease.attempt and new["cost"] == str(bill.actual)
    assert Sampling(r.s.service, r.scope, scoped=True).poll(r.s.reader) == [first]
    print("d1=unchanged d2=new revision scorer_step=", new["scorer_step"], "prefill_calls=1")
