from datetime import date

import pytest

from ashare import sources

ROW = {'c': '600001', 'm': 1, 'n': '甲', 'p': 11000, 'zdp': 10.0, 'amount': 1e8, 'ltsz': 1e9, 'hs': 2.0,
       'lbc': 1, 'fbt': 93000, 'lbt': 101500, 'fund': 1e7, 'zbc': 0, 'hybk': '电力'}


@pytest.fixture
def api(monkeypatch):
    """假接口：qdate 永远是 12-04；12-03 有数据，周六和太早的日子是空表，12-05 给 12-04 的数据。"""
    def fake(url, params):
        d = params['date']
        rows = [ROW, {**ROW, 'c': '300001', 'm': 0}] if d in ('20261203', '20261204', '20261205') else []
        return {'data': {'qdate': 20261204, 'pool': rows}}
    monkeypatch.setattr(sources, 'get_json', fake)


def test_pool_dates(api):
    got, df = sources.pool('zt', date(2026, 12, 3))
    assert got == date(2026, 12, 3)
    assert df['code'].tolist() == ['sh600001']            # 创业板去掉
    assert df['close'].iloc[0] == 11.0 and df['first_seal'].iloc[0] == '09:30' and df['last_seal'].iloc[0] == '10:15'
    assert sources.pool('zt', date(2026, 12, 5))[0] == date(2026, 12, 4)
    assert sources.pool('zt', date(2026, 11, 28))[0] is None
    assert sources.pool('zt', date(2026, 9, 1))[0] is None


def test_pool_refetches_until_clean(monkeypatch):
    """坏回包的行数照样等于 tc，只是有重复、漏票：重取到干净的为止；一直不干净就报错，不能拿来用。"""
    dirty, clean = [ROW, ROW], [ROW, {**ROW, 'c': '600002'}]
    replies = [dirty, dirty, clean]
    monkeypatch.setattr(sources, 'POOL_WAIT', 0)
    monkeypatch.setattr(sources, 'get_json',
                        lambda url, params: {'data': {'qdate': 20261204, 'tc': 2, 'pool': replies.pop(0)}})
    assert sources.pool('zt', date(2026, 12, 3))[1]['code'].tolist() == ['sh600001', 'sh600002']
    assert not replies
    monkeypatch.setattr(sources, 'get_json', lambda url, params: {'data': {'qdate': 20261204, 'tc': 2, 'pool': dirty}})
    with pytest.raises(sources.PoolError):
        sources.pool('zt', date(2026, 12, 3))
