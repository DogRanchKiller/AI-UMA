from datetime import datetime
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from ashare import evo_r21 as study


def test_no_auction_or_unfinished_close_used():
    before = datetime.fromisoformat('2026-12-21T09:14:59+08:00')
    assert study.session_window('2026-12-18', before) == ('2026-12-21', True)
    assert study.session_window('2026-12-18', before.replace(minute=15)) == ('2026-12-21', False)
    with pytest.raises(ValueError, match='收盘'):
        study.session_window('2026-12-21', before)


def test_suspension_is_not_a_missing_row():
    now = datetime.fromisoformat('2026-12-22T17:00:00+08:00')
    days = ['2026-12-18', '2026-12-21', '2026-12-22']
    frame = pd.DataFrame({'date': days, 'code': 'sh600000'})
    halts = frame.assign(code='sh600001')
    listing = dict.fromkeys(['sh.600000', 'sh.600001'], ('2000-01-01', '9999-12-31'))
    study.market_check(frame, halts, listing, now)
    with pytest.raises(ValueError, match='名册'):
        study.market_check(frame, halts.iloc[1:], listing, now)
    with pytest.raises(ValueError, match='交易日'):
        study.market_check(frame.drop(1), halts, listing, now)


def test_sealed_decisions_survive_appended_days_but_reject_revisions(tmp_path):
    frame = pd.DataFrame({'date': ['2026-12-17', '2026-12-18', '2026-12-21'], 'code': 'sh600000',
                          'close': [1050, 1010, 1030]})
    halts = frame.iloc[:0, :2]
    day = study.START
    row = dict(day=day, previous='version', history=dict(study.history_hashes(frame[:2], halts))[day])
    target = tmp_path / f'{day}.json'
    study.r.base.save(target, dict(row, digest=study._digest(row)))
    current = dict(study.history_hashes(frame, halts))
    assert study.prior_records(tmp_path, current, 'version')[0] == [row]
    frame.loc[0, 'close'] = 1049
    with pytest.raises(ValueError, match='变化'):
        study.prior_records(tmp_path, dict(study.history_hashes(frame, halts)), 'version')
    target.write_text(target.read_text('utf8').replace('version', 'other'), encoding='utf8')
    with pytest.raises(ValueError, match='变化'):
        study.prior_records(tmp_path, current, 'version')


def test_filtered_candidate_is_tracked_with_ex_dividend_and_missing_status():
    px = SimpleNamespace(days=['2026-12-18', '2026-12-21', '2026-12-22'], index={'sh600000': 0},
                         close=np.array([[1000], [1100], [450]]), preclose=np.array([[990], [1000], [500]]),
                         halt=np.zeros((3, 1), bool))
    rows = [dict(day=study.START, timely=True, candidates=[dict(code='sh600000', key='C2', accepted=[])])]
    first, result = study.track(px, rows)
    assert first['horizon'] == 1 and first['change'] == pytest.approx(10)
    assert result['horizon'] == 2 and result['change'] == pytest.approx(-1)
    rows.append(dict(day=px.days[1], timely=False, candidates=rows[0]['candidates']))
    assert study.track(px, rows) == [result]
    px.halt[1, 0] = True
    assert study.track(px, rows)[0]['change'] is None


def test_replay_uses_sealed_code_and_skips_unsealed_opportunity():
    price = np.full((3, 2), 1000)
    px = SimpleNamespace(days=['2026-12-18', '2026-12-21', '2026-12-22'], codes=['a', 'b'],
                         halt=price == 0, st=price == 0, close=price.copy(), preclose=price.copy(),
                         open=price.copy(), lu=price + 100, ld=price - 100, low=price - 5)
    signal = study.r.v.Signal(0, 0, 'E1', 1010, True, 500, False, True, False, 199)
    plan = study.pack(px, signal)
    record = dict(day=study.START, timely=True, choices={n: [plan] for n in study.MODES})
    px.codes = ['b', 'a']
    px.index = {'b': 0, 'a': 1}
    px.open[1, 0] = 1080
    days = px.days
    px.days = days[:1]
    record['accounts'] = study.accounts(px, [record])
    assert record['accounts']['低吸确认']['issue'] == '在途'
    px.days = days
    late = dict(day=days[-1], timely=False, choices=record['choices'])
    for state in study.accounts(px, [record, late]).values():
        order, = state['orders']
        assert order['code'] == 'a' and order['entry'] == 1000 and order['day'] == days[1]
        assert state['issue'] == '未结' and len(state['decisions']) == 1
    record['accounts']['低吸确认']['ledger']['cash'] -= 1
    with pytest.raises(ValueError, match='旧账'):
        study.accounts(px, [record, late])
