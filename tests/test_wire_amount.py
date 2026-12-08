import pandas as pd
import pytest

from ashare import bars, daily, recap, report
from test_daily import _snap, env, TODAY


@pytest.mark.parametrize('amount', [[None, None, None], [1e8, None, 2e8]])
def test_absent_amount_is_not_market_total(env, amount):
    snap = _snap().assign(amount=amount)
    b = bars.upsert(bars.load(), bars.from_snapshot(snap, TODAY))
    s = recap.build(str(TODAY), daily._features(b), {}, snap)['summary']
    assert s['amount'] is None


def test_partial_snapshot_keeps_independent_pools_not_market_totals(env):
    snap = _snap().assign(pct=[2., None, 0.])
    f = daily._features(bars.upsert(bars.load(), bars.from_snapshot(snap, TODAY)))
    pools = {'dt': pd.DataFrame({'code': [snap.code.iloc[0]]}), 'zb': pd.DataFrame(columns=['code'])}
    s = recap.build(str(TODAY), f, pools, snap.iloc[:2], typical=3)['summary']
    assert s['up'] is s['down'] is s['amount'] is None
    assert s['dt'] == 1 and s['zb'] == 0 and '只取到 2 只' in s['source']
    complete = dict(day='2026-12-09', amount=100)
    for previous in (s, dict(day='2026-12-07', amount=75, source='快照只取到 2 只')):
        assert report.amount_text(complete, [previous]) == '主板成交 100 亿'
    s = recap.build(str(TODAY), f, pools, snap, typical=3)['summary']
    assert s['up'] is s['down'] is None and s['amount'] is not None
    zero = recap.build(str(TODAY), f, pools, snap.assign(pct=0.), typical=3)['summary']
    assert zero['up'] == zero['down'] == 0
