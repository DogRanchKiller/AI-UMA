import numpy as np
import pandas as pd
import pytest

from ashare import evo_r20 as r20, evo_r21_signals as signals


def panel(close, volume, dip=None):
    dates = pd.bdate_range('2025-01-02', periods=len(close)).strftime('%Y-%m-%d')
    rows = []
    for i, day in enumerate(dates):
        for j, cents in enumerate(close[i]):
            c = cents/100
            pre = close[max(0, i-1), j]/100
            rows.append(dict(date=day, code=f'sh60000{j}', open=pre, close=c, preclose=pre,
                             high=max(c, pre)+.03, low=min(c, pre)-.03, lu=pre*1.1, ld=pre*.9,
                             volume=volume[i,j], amount=3e8, n=i+31, isST=0, boards=0,
                             first=False, ladder=False, breakout=False, pullback=(i,j)==dip))
    return signals.Panel(pd.DataFrame(rows), pd.DataFrame(columns=['date', 'code']))


def test_last_close_includes_three_day_dip_and_unselected_in_original_order(monkeypatch, tmp_path):
    monkeypatch.setattr(signals.r14, 'AUX', tmp_path)
    close = np.full((65, 4), 1000)
    close[:,0] += np.arange(65)*5
    close[:,1] += np.arange(65)
    close[63:,1] = [1094, 990]
    volume = np.full(close.shape, 300000.)
    volume[63,1] /= 2
    px = panel(close[:64], volume, (60, 1))
    with pytest.warns(UserWarning, match='2 条信号缺同业'):
        items, good = signals.build(px, 63, 64)
    assert [(s.i, s.j, s.key, s.keep, s.limit) for s in items] == [
        (63, 1, 'C2', False, 1061), (63, 0, 'E1', True, 1328)]
    assert not good
    with pytest.warns(UserWarning, match='缺同业'):
        assert signals.build(panel(close, volume, (60, 1)), 63, 64) == (items, good)
    assert signals.build(px, 64, 64) == ([], {})
    with pytest.raises(ValueError):
        signals.build(px, 63, 65)


def test_repair_excludes_kept_dip_and_filters_before_selecting_first(monkeypatch, tmp_path):
    monkeypatch.setattr(signals.r14, 'AUX', tmp_path)
    close = np.full((25, 4), 1000)
    close[:19,1] = 1100
    close[22,0] = 1005
    close[22,2] = 1005
    close[23] = 990
    close[24] = 1020
    volume = np.full(close.shape, 300000.)
    volume[24] *= [5, 4, 2, 3]
    px = panel(close, volume, (22, 0))
    with pytest.warns(UserWarning, match='缺同业'):
        items, good = signals.build(px, 24, 25)
    assert [(s.key, s.j, s.keep) for s in items] == [('C2', 0, True)]
    assert [(s.j, s.keep) for s in good[24]] == [(3, False), (2, False)]
    plans = r20.schedules(px, r20.m.schedule(items), {24: good[24][0]})
    assert [s.j for s in plans['修复站稳'][24]] == [0, 3]


def test_only_earlier_membership_can_supply_relative_strength(monkeypatch, tmp_path):
    monkeypatch.setattr(signals.r14, 'AUX', tmp_path)
    close = np.full((22, 2), 1000)
    close[20] = 1005
    close[21,0] = 1010
    px = panel(close, np.full(close.shape, 300000.), (20, 0))
    px.high[21,0] = 1016  # 收在振幅上半段但未到上三分之一，quality 取决于同业。
    (tmp_path/'sector.csv').write_text(
        'signal,code,asof,relative\n'
        f'{px.days[21]},sh600000,{px.days[20]},2\n'
        f'{px.days[21]},sh600001,{px.days[21]},5\n', encoding='utf8')
    assert signals.peer_strength(px, 21, 22) == {(px.days[21], 'sh600000'): 2}
    assert signals.peer_strength(px, 0, 21) == {}
    items, _ = signals.build(px, 21, 22)
    assert items[0].quality and items[0].weak
    monkeypatch.setattr(signals.r14, 'AUX', tmp_path/'missing')
    with pytest.warns(UserWarning, match='缺同业'):
        missing, _ = signals.build(px, 21, 22)
    assert missing[0].keep and not missing[0].quality
    assert 21 not in r20.schedules(px, r20.m.schedule(missing), {})['低吸确认']
