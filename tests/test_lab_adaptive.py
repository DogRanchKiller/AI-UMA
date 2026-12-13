import json
from datetime import datetime

import numpy as np
import pandas as pd
import pytest

from ashare.lab import adaptive, promotion, shortlist, timing


def _tape():
    days = list(range(8))
    bars = pd.DataFrame(dict(date=days, code='a', close=10., preclose=10., open=10., low=9.7, high=10.4,
                             volume=100, amount=1000., adj=1.))
    return shortlist.Tape({'calendar': days, 'bars': bars})


def test_missing_bar_does_not_train_as_a_non_failure():
    tape = _tape()
    tape.index[2, 0] = -1
    rows = pd.DataFrame([dict(i=0, j=0, y3=1., high20=9., 突破=False)])
    flags, complete = adaptive._failures(rows, tape)
    assert not complete[0] and not flags.any()
    assert adaptive._summary([None, -4, 2])['mean_pct'] == pytest.approx(-2/3)


def test_limit_needs_trade_through_and_sale_waits_for_unlocked_open():
    tape = _tape()
    assert '回调3%' not in timing._trades(tape, 0, 0, -1)
    tape.low = tape.low.copy()
    tape.open = tape.open.copy()
    tape.low[1] = 9.69
    tape.open[2], tape.open[4], tape.open[5] = 10.2, 9., 10.67
    trial = timing._trades(tape, 0, 0, -1)
    assert trial['回调3%'] == pytest.approx(9.7)
    assert trial['隔日退出'] == pytest.approx(1.7)
    assert trial['开盘'] == pytest.approx(6.4)
    assert timing._trades(tape, 0, 0, 5)['开盘'] is None
    tape.open[1] = 11.
    assert '开盘' not in timing._trades(tape, 0, 0, -1)


def test_atr_limit_and_extended_exit_respect_last_available_open():
    tape = _tape()
    tape.high = np.full(8, 10.2)
    tape.close = np.full(8, 10.1)
    tape.open = tape.open.copy()
    tape.open[7] = 9.
    trade = timing._trades(tape, 0, 0, -1, .04)
    assert trade['半ATR'] == pytest.approx((10 / 9.8 - 1) * 100 - .3)
    assert '回调5%' not in trade and trade['趋势退出'] is None
    tape.open[7] = 10.5
    assert timing._trades(tape, 0, 0, -1)['趋势退出'] == pytest.approx(4.7)


def test_training_and_environment_ignore_unmatured_results():
    days = pd.bdate_range('2023-01-02', periods=96).strftime('%Y-%m-%d').tolist()
    rows = pd.DataFrame(0., index=range(96), columns=adaptive.BASE+adaptive.EXTRA)
    rows['突破'] = True
    rows['date'], rows['i'], rows['state'] = days, range(96), '分化'
    rows['end3'] = days[4:]+['']*4
    rows['y3'] = 1.
    flags = np.zeros((96, 5), dtype=bool)
    valid, market = np.ones(96, dtype=bool), np.zeros(96)
    result = adaptive._walk(rows, flags, valid, days, market)
    assert min(result) == 67 and result[93]['adaptive'] is None
    assert result[94]['adaptive'] == 94
    rows.loc[87:, 'y3'] = -100.
    flags[87:] = True
    market[87:] = 100.
    changed = adaptive._walk(rows, flags, valid, days, market)
    assert changed[94] == result[94]
    assert changed[95]['adaptive'] is None


def test_registration_locks_first_close_and_settles_original_selection(tmp_path):
    days = pd.bdate_range('2026-01-05', periods=9).strftime('%Y-%m-%d').tolist()
    rows = pd.DataFrame({'code': ['a', 'b']})
    ctx = dict(out=tmp_path, version='test', panel=pd.DataFrame(dict(code=['a','b'], date=days[1],
               end3=days[5], y3=[-1., 3.])))
    def run(i, pick, hour=16):
        ctx.update(calendar=days[:i+1], day=days[i])
        now = datetime.fromisoformat(days[i]).replace(hour=hour, tzinfo=promotion._CHINA)
        return promotion.evaluate(ctx, rows, {i: dict(base=0, adaptive=pick)}, [], 7, now=now)

    assert run(0, 1)['pending'] == run(1, 0, 14)['pending'] == 0
    assert run(1, 1)['pending'] == run(1, None)['pending'] == 1
    assert run(7, 0, 14)['forward']['batches'] == 0
    stats = run(8, 0, 14)['forward']
    assert (stats['net'], stats['market'], stats['base']) == (3., 1., -1.)
    file = tmp_path / 'versions' / 'three-day.json'
    original = json.loads(file.read_text(encoding='utf-8'))
    assert original['versions']['test']['settled'][days[1]]['lock']['model'] == 'b'
    assert run(1, 0)['verdict'] == '回放不评判。'
    assert original == json.loads(file.read_text(encoding='utf-8'))


def test_nonoverlap_cost_stress_and_cash():
    days = pd.bdate_range('2026-01-05', periods=17).strftime('%Y-%m-%d').tolist()
    pairs = [dict(date=days[i], end=days[i+7], model=v, market=-1, base=-1) for i,v in [(1,.2),(8,40.),(9,None)]]
    stats = promotion._stats(pairs)
    assert stats['batches'] == 2 and stats['trades'] == 1
    assert stats['net'] == .1 and stats['stressed'] == pytest.approx(-.05)
    assert not promotion._passed(stats)
