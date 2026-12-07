import pandas as pd
import pytest

from ashare import bars, daily, recap
from test_daily import _snap, env, TODAY


@pytest.mark.parametrize('amount', [[None, None, None], [1e8, None, 2e8]])
def test_absent_amount_is_not_market_total(env, amount):
    snap = _snap().assign(amount=amount)
    b = bars.upsert(bars.load(), bars.from_snapshot(snap, TODAY))
    s = recap.build(str(TODAY), daily._features(b), {}, snap)['summary']
    assert s['amount'] is None
