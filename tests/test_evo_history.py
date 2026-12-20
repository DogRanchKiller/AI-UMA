import gzip
import json

import pandas as pd
import pytest

from ashare import evo_history as study


def prices():
    days = ['2026-12-07', '2026-12-08', '2026-12-09', '2026-12-10', '2026-12-11', '2026-12-14']
    rows = []
    for i, day in enumerate(days):
        for code in ['sh600000', 'sz000001']:
            if i == 3 and code == 'sh600000':
                continue
            op, close, pre = 10., 10., 10.
            if code == 'sh600000':
                if i == 2:
                    op, close, pre = 5., 4.5, 5.
                if i == 4:
                    op, close, pre = 4.6, 4.8, 4.5
            elif i == 1:
                op = close = 11.
            rows.append(dict(date=day, code=code, open=op, close=close, preclose=pre, lu=pre*1.1,
                             ld=pre*.9, n=50, isST=0, first=True, ladder=False, pullback=False, breakout=False))
    return pd.DataFrame(rows), pd.DataFrame([dict(date=days[3], code='sh600000')])


def test_split_halt_delay_and_cash():
    p = study.Prices(*prices())
    t = p.trial(0, ['sh600000', 'sz000001'], 1, 6)
    assert t['end'] == '2026-12-11' and t['cash_codes'] == ['sz000001']
    assert t['nav'] == pytest.approx([.9975, .9475, .9475, .9575])
    assert t['stress'] == pytest.approx(.9555)
    assert t['market'] == pytest.approx(.9775)
    assert p.trial(0, ['sh600000'], 1, 4) is None
    assert p.trial(2, ['sh600000'], 1, 6)['net'] == 1


def test_missing_is_not_a_halt_and_blocks_reuse():
    frame, halted = prices()
    p = study.Prices(frame, halted.iloc[:0])
    stats, trades = study.replay(p, {0: (['sh600000'], []), 3: (['sz000001'], [])}, 1, 0, 6)
    assert trades == [] and stats['net'] is None
    assert stats['unresolved'][0]['day'] == '2026-12-07' and stats['overlap'] == 1


def test_st_after_entry_delays_until_tradable():
    frame, halted = prices()
    frame['date'] = frame.date.str.replace('2026', '2025')
    halted['date'] = halted.date.str.replace('2026', '2025')
    frame.loc[frame.code.eq('sh600000') & frame.date.ge('2025-12-09'), 'isST'] = 1
    frame.loc[frame.code.eq('sh600000') & frame.date.eq('2025-12-09'), 'close'] = 4.75
    frame.loc[frame.code.eq('sh600000') & frame.date.eq('2025-12-11'), 'preclose'] = 4.75
    p = study.Prices(frame, halted)
    t = p.trial(0, ['sh600000'], 1, 6)
    assert t['end'] == '2025-12-11' and t['net'] == pytest.approx(.915)
    assert p.trial(1, ['sh600000'], 1, 6)['filled'] == 0


def test_incomplete_and_duplicate_pages(tmp_path):
    folder = tmp_path / 'ft'
    folder.mkdir()
    day = '2026-12-18'
    item = dict(code='600000', market='1', trade_date=day)
    for n in (1, 2):
        with gzip.open(folder / f'{day}-eastmoney-stock-flow-{n}.json.gz', 'wt') as stream:
            json.dump(dict(data=dict(total=501, pageSize=500, pageNum=n, pages=2, records=[item])), stream)
        if n == 1:
            assert study.read_ft(tmp_path, day) == ({}, {})
    with pytest.raises(ValueError, match='代码重复'):
        study.read_ft(tmp_path, day)
