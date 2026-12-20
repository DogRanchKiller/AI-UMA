import pandas as pd
import pytest

from ashare import evo_r1 as r


def bars(n=44):
    return pd.DataFrame([dict(code='sh600000', date=str(d.date()), n=50+i, open=10., close=10.,
                              high=10., low=10., preclose=10., volume=100., amount=3e8, lu=11., ld=9.,
                              first=False, ladder=False, breakout=False, pullback=False, boards=0, isST=0)
                         for i,d in enumerate(pd.bdate_range('2021-01-04', periods=n))])


def panel(f, halted=()):
    return r.Panel(f, f.loc[list(halted), ['date', 'code']])


def test_signal_uses_closed_history_and_excludes_st():
    f = bars()
    f.loc[18, ['boards','ladder']] = [2, True]
    f.loc[19, ['volume','close','high']] = [50., 10.1, 10.1]
    f.loc[20, 'preclose'] = 10.1
    assert panel(f.iloc[:20]).signals['A'] == panel(f).signals['A'] == {19: 0}
    f.loc[13, 'isST'] = 1
    assert not panel(f).signals['A']


def test_limit_needs_cross_and_no_fill_on_ex_date():
    p = panel(bars())
    p.low[1,0] = 970
    assert r.buy(p, 0, 1, 0, 'C', 400000)[0] == 0
    p.low[1,0] = 969
    assert r.buy(p, 0, 1, 0, 'C', 400000) == (400, 970, '')
    assert r.buy(p, 0, 1, 0, 'C', 400000, '半量成交') == (200, 970, '')
    p.preclose[1,0] = 950
    assert r.buy(p, 0, 1, 0, 'C', 400000)[2] == '除权换价'


def test_stop_respects_t1_halt_limit_and_occupancy():
    p = panel(bars())
    p.close[6,0] = p.low[6,0] = 920
    p.halt[7,0] = True
    p.preclose[8,0] = 920
    p.open[8,0] = p.ld[8,0] = p.close[8,0] = 828
    p.preclose[9,0], p.open[9,0], p.ld[9,0] = 828, 810, 745
    p.open[11,0] = 1020
    stats, rows, nav, _ = r.simulate(p, {5:0, 6:0, 9:0, 10:0}, 'A', 2, 0, 44)
    assert stats['counts']['资金占用'] == 2 and stats['n'] == 1
    assert rows[0]['fills'][-1]['price'] == 810 and rows[0]['end'] == p.days[9]
    assert rows[0]['fills'][-1]['fee'] == 743
    assert rows[0]['pnl'] == -58543
    assert nav[6] == nav[7] and (nav[9:] == rows[0]['after']).all()
    assert stats['drawdown'] == pytest.approx(-stats['net'])


def test_add_batch_cannot_exit_on_its_first_day():
    p = panel(bars())
    p.close[6,0] = p.high[6,0] = 1040
    p.preclose[7,0], p.open[7,0], p.low[7,0], p.close[7,0] = 1040, 1040, 910, 950
    p.preclose[8,0], p.open[8,0] = 950, 940
    last, issue, events, _, _ = r.cycle(p, 5, 0, 'A', 4, '', r.CAPITAL, 400000, 44)
    assert not issue and last == 8
    assert [(e['action'],e['qty']) for e in events] == [('买入',200),('加仓',100),('止损',-200),('收盘止损',-100)]
    assert events[-1]['day'] == p.days[8]


def test_gap_and_unfinished_cannot_be_recycled():
    p = panel(bars())
    p.open[7,0] = 0
    s, rows, *_ = r.simulate(p, {5:0, 10:0}, 'A', 1, 0, 44)
    assert s['issues'] and not s['n'] and len(rows) == 1
    assert r.cycle(p, 5, 0, 'A', 2, '', r.CAPITAL, 400000, 7)[1] == '期末未结'


def test_holdout_cannot_trigger_design():
    old = {v:{'name':k} for k,v in r.PARENTS.items()}
    f = pd.DataFrame([dict(version='7cd584', part='history', start='d', end='e', codes='x',
                           net=.99, gross=.995, delayed=int(i < 5)) for i in range(60)])
    assert not r.proposals(pd.concat([f, f.assign(part='holdout', delayed=1)]), old)
    f.loc[5, 'delayed'] = 1
    assert list(r.proposals(f, old)) == ['A']
