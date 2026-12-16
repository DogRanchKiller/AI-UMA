import pandas as pd
import pytest

from ashare import entry_audit, patterns


def _bars(code, rows):
    return [dict(code=code, date=f'2026-12-{day:02}', open=o, high=max(o, c), low=low,
                 close=c, preclose=pre, adj=adj, volume=100.)
            for day, o, low, c, pre, adj in rows]


def test_split_gap_t_plus_one_and_deferred_exit():
    # 除权后开盘比前收高 4%，当日低点穿止损但不能卖。次日一字跌停，再等到开板。
    rows = _bars('sh600000', [(1, 10, 10, 10, 10, 1), (2, 5.2, 4.7, 5, 5, 2),
                              (3, 4.5, 4.5, 4.5, 5, 2), (4, 4.3, 4.2, 4.4, 4.5, 2)])
    f = patterns.signals(patterns.features(pd.DataFrame(rows)))
    f.loc[0, 'first'] = True
    _, hits = entry_audit.evaluate(f, f['first'])
    r = hits.iloc[0]
    assert r.gap == pytest.approx(.04)
    assert r.intraday == pytest.approx(5 / 5.2 - 1)
    assert r.after_close == pytest.approx(-.7 / 5.2)
    assert r.gross == pytest.approx(4.3 / 5.2 - 1)
    assert r.rule == pytest.approx(4.3 / 5.2 - 1 - .003)
    assert (r.buy_date, r.exit_date) == ('2026-12-02', '2026-12-04')


def test_blocked_and_unresolved_do_not_become_settled():
    first = (1, 10, 10, 10, 10, 1)
    rows = _bars('sh600000', [first, (2, 11, 11, 11, 10, 1)])
    rows += _bars('sh600001', [first, (3, 10, 10, 10, 10, 1)])
    rows += _bars('sh600002', [first, (2, 10, 10, 10, 10, 1), (3, 10, 9.3, 10, 10, 1)])
    f = patterns.signals(patterns.features(pd.DataFrame(rows)))
    f['ladder'] = True
    market, hits = entry_audit.evaluate(f, f.ladder)
    assert market.iloc[0][['eligible', 'blocked', 'settled']].tolist() == [3, 2, 1]
    assert market.iloc[0].net_sum == pytest.approx(-.073)
    assert hits.loc[hits.blocked, 'cash'].eq(0).all()
    assert hits.loc[hits.buy.isna() | (hits.buy.eq(1) & hits.rule.isna()), 'cash'].isna().all()
    assert hits.loc[hits.blocked, 'gap'].dropna().tolist() == [.1]


def test_day_weight_and_cash_denominator(monkeypatch):
    monkeypatch.setattr(entry_audit, 'KEYS', ['first'])
    dates = ['2020-01-02', '2020-01-03']
    base = pd.DataFrame(dict(net=[.01, .03], intraday=[.0, .0], cash=[.01, .03]), index=dates)
    t = pd.DataFrame(dict(date=[dates[0]] * 3 + [dates[1]], setup='first',
                          rule=[.06, .06, None, -.04], buy=[1, 1, 0, 1], gap=[0, 0, .10, 0],
                          blocked=[False, False, True, False], cash=[.06, .06, 0, -.04],
                          gross=[.063, .063, None, -.037], intraday=0., after_close=0.,
                          exit=['收盘卖', '收盘卖', '开盘涨停，买不进', '收盘卖'], stop_open=False, stop_dt=False))
    summary, _ = entry_audit.summarize(base, t)
    r = summary.iloc[0]
    assert r.net == pytest.approx(.08 / 3)
    assert r.daily_net == pytest.approx(.01)
    assert r.excess == pytest.approx(-.01)
    assert r.cash_excess == pytest.approx(-.02)


def test_prefix_preserves_adjustment_scale_and_rejects_bad_seam(tmp_path):
    days = ['2026-04-29', '2026-04-30', '2026-05-06']
    frame = pd.DataFrame({'date': days, 'code': 'sh600000', 'close': 9., 'preclose': 9., 'adj': 1.})
    local = pd.DataFrame({'date': days[-1], 'code': ['sh600185', 'sh600567'],
                          'close': 6., 'preclose': 5., 'adj': 2.})
    frame = pd.concat([frame, local], ignore_index=True)
    frame.iloc[:1].assign(code='sh600069').to_csv(tmp_path/'extra_bars.csv.gz', index=False)
    bars = pd.DataFrame({'date': days * 2, 'code': ['sh600185']*3 + ['sh600567']*3,
                         'close': [10., 5., 6.]*2, 'preclose': [10., 5., 5.]*2,
                         'open': 6., 'low': 5., 'high': 10., 'volume': 3., 'amount': 1800.})
    bars.to_csv(tmp_path/'prefix_bao.csv.gz', index=False)
    result = entry_audit.extend_history(frame, tmp_path)
    assert len(result) == 10
    one = result.loc[result.code.eq('sh600567')]
    assert (one.close * one.adj).tolist() == [10., 10., 12.]
    assert one.volume.iloc[0] == 3.
    frame.loc[frame.code.eq('sh600185'), 'preclose'] = 4.
    with pytest.raises(ValueError, match='无法接续'):
        entry_audit.extend_history(frame, tmp_path)
