"""用内存行情验证精度档、生产指标、同行剔除和简报的趋势分母。"""
from hashlib import sha256

import pandas as pd
import pytest

from ashare import finance_trend as trend


def test_preclose_evidence_requires_both_prices_in_window(monkeypatch):
    days = ['2026-12-01', '2026-12-02', '2026-12-03']
    raw = pd.DataFrame([
        ('2026-11-30', 'sh600001', 10., 9.),
        (days[0], 'sh600001', 10., 10.),
        (days[1], 'sh600002', 10., 9.99),
        (days[2], 'sh600003', 10., None),
        (days[2], 'sh600004', None, 10.),
    ], columns=['day', 'code', 'preclose', 'study_preclose']).to_parquet(index=False)
    digest = sha256(raw).hexdigest()
    monkeypatch.setattr(trend, '_PRECISION', digest)

    def read(path):
        assert path == trend._TREE / 'data/precision-test' / f'{digest}.parquet'
        return raw

    monkeypatch.setattr(trend.Path, 'read_bytes', read)
    excluded, evidence = trend._preclose_evidence(days)
    assert excluded == {'sh600002'}
    assert evidence == dict(days=days[:2], sessions=2, uncovered_sessions=1, paired_rows=2, conflict_rows=1)
    raw += b'!'
    with pytest.raises(ValueError, match='锁定版本不符'):
        trend._preclose_evidence(days)


@pytest.fixture
def quotes():
    days = [str(d.date()) for d in pd.date_range('2026-09-16', trend._DAY)
            if trend.exchange_calendar.is_session(d.date())]
    assert len(days) == 60
    codes = ['sh600001', 'sh600002', 'sh600003']
    market = pd.DataFrame(dict(code=codes, name=['甲公司', '乙公司', '丙公司'], industry='原标签',
                               trade_date=days[-1], close=[11., 10., 9.], pct=[10., 0., -10.], volume=100))
    bars = pd.DataFrame([dict(date=day, code=row.code, close=row.close if day == days[-1] else 10.,
                              open=10., high=11., low=9., preclose=10., adj=1., volume=100)
                         for day in days for row in market.itertuples()])
    return market, bars, days, dict.fromkeys(codes, '01')


def test_remove_conflicts_before_peer_median_and_grouping(quotes):
    full = trend._measure(*quotes, set())
    assert full.n20.tolist() == [2, 2, 2]
    assert full.peer20.tolist() == pytest.approx([15, 0, -15])
    pair = trend._measure(*quotes, {'sh600003'})
    assert pair.n20.tolist() == [1, 1]
    assert pair.peer20.tolist() == pytest.approx([10, -10])
    assert pair.ma20.iloc[0] == pytest.approx(10.05)
    assert pair.ma60.iloc[0] == pytest.approx(10 + 1 / 60)
    count, groups = trend._brief(pair)
    assert count == 2 and [g['industry'] for g in groups] == ['01']
    assert [r['code'] for r in groups[0]['rows']] == ['sh600001']
    assert groups[0]['rows'][0]['basis'][0]['peer'] == pytest.approx(10)
    alone = trend._measure(*quotes, {'sh600002', 'sh600003'})
    assert alone.n20.tolist() == [0] and alone.peer20.isna().all()
    assert trend._brief(alone) == (0, [])


@pytest.mark.parametrize('offset, valid20, valid_peer', [(-60, True, True), (-21, True, False), (-2, False, False)])
def test_gap_cannot_be_skipped_or_filled(quotes, offset, valid20, valid_peer):
    market, bars, days, mapping = quotes
    gap = bars.date.eq(days[offset]) & bars.code.eq('sh600001')
    frame = trend._measure(market, bars.loc[~gap], days, mapping, set())
    row = frame.loc['sh600001']
    assert pd.isna(row.ma60) and pd.notna(row.ma20) == valid20
    assert pd.notna(row.peer20) == valid_peer
    assert frame.at['sh600002', 'n20'] == (2 if valid_peer else 1)
    assert trend._brief(frame) == (2, [])


def test_unknown_industry_and_mismatched_close_do_not_supply_peers(quotes):
    market, bars, days, mapping = quotes
    del mapping['sh600002']
    market.loc[market.code.eq('sh600003'), 'close'] = 9.01
    frame = trend._measure(market, bars, days, mapping, set())
    assert frame.at['sh600002', 'industry'] == ''
    assert frame.loc['sh600003', ['ma20', 'ma60']].isna().all()
    assert frame.peer20.isna().all()
    assert trend._brief(frame) == (0, [])
