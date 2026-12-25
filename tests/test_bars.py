from datetime import date

import pandas as pd
import pytest

from ashare import bars, patterns, rules
from helpers import make_bars, trading_days


def test_partial_day_counts_unique_symbols():
    days = trading_days(4)
    frame = pd.concat([make_bars(f'sh{600000+i}', [10.] * 4, days=days) for i in range(20)])
    thin = frame[frame.date == days[2]].iloc[:18]
    frame = pd.concat([frame[frame.date != days[2]], thin, thin.iloc[:2]])
    assert bars.missing_days(frame, list(map(date.fromisoformat,days)),days[0]) == [date.fromisoformat(days[2])]


def test_suspension_requires_evidence_and_never_creates_a_trade(monkeypatch):
    days = ['2026-12-21','2026-12-22','2026-12-23']
    code = 'sh603360'
    stock = make_bars(code,[13.13,11.82],days=days[::2]).assign(adj=[6.70439,float('nan')])
    frame = pd.concat([stock, make_bars('sh600000',[10.]*3,days=days)],ignore_index=True)
    verified = set()
    def lookup(*args, suspended, **kw):
        suspended.update(verified)
        return frame.iloc[:0]
    monkeypatch.setattr(bars,'_baostock_days',lookup)
    def repair(traded):
        return bars.repair_chains(frame,list(map(date.fromisoformat,days)),traded,float('inf'),print)
    assert repair({}).adj.isna().any()
    verified.add((code,days[1]))
    assert repair({code:{days[1]}}).adj.isna().any()
    result = repair({}).query('code == @code')
    assert list(result.date) == days[::2] and list(result.adj) == [6.70439,6.70439]
    monkeypatch.setattr(bars,'_baostock_days',lambda *a, **kw:pytest.fail('日包已核实停牌'))
    fixed = bars.repair_chains(frame,list(map(date.fromisoformat,days)),{},float('inf'),print,
                               halts={days[1]:{code}})
    assert fixed.query('code == @code')[['date','adj']].values.tolist() == [[days[0],6.70439],[days[2],6.70439]]


def test_upsert_replaces_same_day_and_chains_adj_on_ex_dividend():
    b = make_bars('sz000001', [10.0, 10.2, 10.4])
    b['adj'] = 2.0
    days = trading_days(5)
    # 第 4 天除息：昨收 10.4 → 10.0
    new = pd.DataFrame({'date': days[3:5], 'code': 'sz000001', 'open': [10.0, 10.1], 'high': [10.2, 10.3],
                        'low': [9.9, 10.0], 'close': [10.1, 10.2], 'preclose': [10.0, 10.1],
                        'volume': [1000.0, 1000.0], 'amount': [1e6, 1e6]})
    out = bars.upsert(b, new)
    assert out['adj'].tolist()[:3] == [2.0, 2.0, 2.0]
    assert out['adj'].iloc[3] == pytest.approx(2.0 * 10.4 / 10.0)
    assert out['adj'].iloc[4] == pytest.approx(out['adj'].iloc[3])
    # 同一天重跑：以新行为准，不重复
    again = bars.upsert(out, new.assign(close=[10.15, 10.2]))
    assert len(again) == 5 and again['close'].iloc[3] == 10.15


def test_upsert_middle_day_recomputes_later_rows():
    days = trading_days(4)
    b = make_bars('sh600000', [10.0, 10.0, 10.0, 10.0], days=days)
    b = b.drop(index=2)            # 漏了第 3 天
    b.loc[3, 'preclose'] = 9.0      # 第 4 天昨收对不上
    b['adj'] = 1.0
    hole = make_bars('sh600000', [10.0, 9.0], days=days[1:3]).iloc[[1]]
    hole['preclose'] = 10.0
    out = bars.upsert(b, hole)
    assert out['date'].tolist() == days
    assert out['adj'].tolist() == pytest.approx([1.0, 1.0, 1.0, 1.0])


def test_new_code_starts_at_adj_one():
    out = bars.upsert(make_bars('sz000001', [10.0]), make_bars('sz000002', [5.0, 5.5]))
    assert out[out['code'] == 'sz000002']['adj'].tolist() == [1.0, 1.0]


def test_missing_days_and_holes():
    days = trading_days(6)
    b = pd.concat([make_bars(c, [10.0] * 6, days=days) for c in ('sz000001', 'sz000002', 'sz000003')])
    b = b[b['date'] != days[4]]
    assert bars.missing_days(b, [date.fromisoformat(d) for d in days], days[0]) == [date.fromisoformat(days[4])]

    one = make_bars('sz000009', [10.0, 10.5, 11.0, 11.5, 12.0, 12.5], days=days)
    gap = one.drop(index=[2, 3])                    # 漏了两天，第 5 天昨收 11.5 对不上 10.5
    susp = one.drop(index=[2, 3]).copy()
    susp.loc[4, 'preclose'] = 10.5                  # 停牌：复牌昨收就是停牌前收盘
    tdays = [date.fromisoformat(d) for d in days]
    assert bars.holes(gap, tdays) == [('sz000009', tdays[2], tdays[3])]
    assert bars.holes(susp, tdays) == []


def test_save_load_roundtrip(tmp_path):
    b = bars.upsert(bars.load(tmp_path / 'none.csv.gz'), make_bars('sz000001', [10.0, 10.123456]))
    p = tmp_path / 'b.csv.gz'
    bars.save(b, p)
    back = bars.load(p)
    assert back['code'].tolist() == ['sz000001', 'sz000001']
    assert back['close'].tolist() == pytest.approx([10.0, 10.123456])


@pytest.mark.parametrize('low,reason,gross', [(9.30, '止损', -.07), (9.31, '收盘卖', .011)])
def test_ex_dividend_stop_survives_disk_roundtrip(tmp_path, low, reason, gross):
    days = trading_days(3)
    history = make_bars('sh600001', [10.01, 10.01], days=days[:2], adj=1.2345678)
    ex_day = make_bars('sh600001', [10.11], days=days[2:], opens=[10.10], highs=[10.20], lows=[low])
    frame = bars.upsert(history, ex_day.assign(preclose=10.00))
    path = tmp_path / 'bars.csv.gz'
    bars.save(frame, path)
    back = bars.load(path)
    for data in (frame, back):
        f = rules.prepare(patterns.features(data))
        result = patterns.outcomes(f, [0]).iloc[0]
        matrix = rules.forward(f, [0])
        offset, price = rules.buy(matrix, 'open')
        returns, _ = rules.sell(matrix, offset, price, 'weak', -.07)
        assert result['exit'] == reason
        assert result['rule'] == pytest.approx(gross - patterns.COST)
        assert returns[0] == pytest.approx(gross - patterns.COST)
    pd.testing.assert_frame_equal(back[bars.COLS], frame[bars.COLS], check_exact=True, check_dtype=False)


def test_seed_derives_preclose_from_adj(tmp_path):
    raw = pd.DataFrame({'date': ['2026-01-05', '2026-01-06', '2026-01-07'], 'open': [10, 9, 9.1],
                        'close': [10.0, 9.1, 9.2], 'high': [10, 9.2, 9.3], 'low': [10, 8.9, 9.0],
                        'volume': [100.0, 100.0, 0.0], 'amount': [1e5, 1e5, 0], 'adj_factor': [1.0, 1.1, 1.1]})
    raw.to_csv(tmp_path / 'sz000001.csv', index=False, encoding='utf-8-sig')
    raw.to_csv(tmp_path / 'sz300750.csv', index=False, encoding='utf-8-sig')
    out = bars.seed('2026-01-01', tmp_path)
    assert out['code'].unique().tolist() == ['sz000001']
    assert out['date'].tolist() == ['2026-01-05', '2026-01-06']  # 首个成交日保留，停牌日去掉
    assert pd.isna(out.preclose.iloc[0]) and out.adj.iloc[0] == 1.0
    assert out['preclose'].iloc[1] == pytest.approx(round(10.0 / 1.1, 2))


def test_seed_counts_sixth_session_for_price_limits(tmp_path):
    from ashare import patterns

    raw = make_bars('sh600001', [10., 10., 10., 10., 10., 11.]).rename(columns={'adj':'adj_factor'})
    raw.to_csv(tmp_path/'sh600001.csv',index=False)
    f = patterns.features(bars.seed('2026-01-01',tmp_path))
    assert f['n'].tolist() == [1,2,3,4,5,6]
    assert f.lu.isna().tolist() == [True,True,True,True,True,False]
    assert pd.isna(f.pct.iat[0]) and f.zt.iat[-1]
