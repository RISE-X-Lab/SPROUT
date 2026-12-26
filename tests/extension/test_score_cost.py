"""C19. Drive prefill through the funded gateway, including delayed settlement."""

import json
from decimal import Decimal

import httpx
import pytest

from sprout_ext.coord.leases import LeaseLost
from sprout_ext.coord.ledger import Denied, FundedLeases, Ledger, Receipt
from sprout_ext.coord.service import _digest
from sprout_ext.rl.meter import Meter, UpstreamError
from tests.extension.test_accounting import Study


def test_prefill_budget(store):
    s = Study(store)
    s.book = Ledger(store, "scores")
    s.book.open("study", Decimal(10), dict(input=Decimal(1), output=Decimal(0)))
    s.bound = dict(input=6, output=1)
    s.leases = FundedLeases(s.service, lambda *_: True, s.book, lambda _: s.bound)
    lease = s.claim()
    calls = []

    def engine(request):
        assert request.url.path == "/generate"
        count = len(json.loads(request.content)["input_ids"])
        calls.append(count)
        if count == 3:
            raise httpx.ReadTimeout("lost response")
        return httpx.Response(200, json=dict(meta_info=dict(prompt_tokens=count, completion_tokens=0)))

    meter = Meter(
        s.leases,
        base_url="http://localhost",
        upstream="http://localhost",
        bounds=lambda _: s.bound,
        transport=httpx.MockTransport(engine),
    )
    with meter.gateway(s.worker, lease) as route:

        def score(key, n, bound=True):
            meter._metered(
                s.worker,
                lease,
                _digest(route.api_key),
                key,
                dict(input=n, output=1) if bound else {},
                json.dumps(dict(input_ids=list(range(n)), sampling_params=dict(max_new_tokens=0))).encode(),
                prefill=True,
            )

        with pytest.raises(Denied):
            score("missing", 1, False)
        score("first", 6)
        with pytest.raises(UpstreamError):
            score("delayed", 3)
        s.check(6, 3, 1)
        with pytest.raises(Denied):
            score("rejected", 2)
        score("last", 1)
        s.check(7, 3, 0)
        with store.transaction() as db:
            db.execute("UPDATE task_leases SET expires_at=0 WHERE attempt=%s", (lease.attempt,))
        with pytest.raises(LeaseLost):
            score("expired", 1)
    assert calls == [6, 3, 1]
    late = Receipt("provider", Decimal(4))
    assert s.book.settle(lease.attempt, "delayed", late) == "settled"
    assert s.book.settle(lease.attempt, "delayed", late) == "duplicate"
    s.check(11, 0, 0, frozen=True)
    assert s.book.settle(lease.attempt, "delayed", Receipt("provider", Decimal(3))) == "conflict"
    row = next(r for r in s.book.entries(lease.attempt) if r.call_id == "delayed")
    assert row.conflict and row.receipt == late
    print("prefill sends=6,3,1 missing=0 denied=0 expired=0 duplicate=ignored conflict=held")
