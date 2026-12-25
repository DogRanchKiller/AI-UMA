import json
from datetime import datetime

import pandas as pd
import pytest

from ashare import evo_screen as screen, evo_store, paths


def sample():
    rows = []
    for day in pd.bdate_range('2024-01-01', periods=330).strftime('%Y-%m-%d'):
        for i, price in enumerate((10.3, 10.2, 10.01, 10.8)):
            rows.append(dict(date=day, code=f'sh60000{i}', n=50, isST=int(i == 3), open=10., close=price,
                             preclose=10., low=9.9, high=price, lu=11., ld=9., amount=(i+1)*1e9, boards=1,
                             first=True, ladder=False, breakout=False, pullback=False))
    frame = pd.DataFrame(rows)
    return frame, frame.iloc[:0][['date','code']]


def test_environment_uses_all_eligible_stocks_and_no_future(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    frame, _ = sample()
    frame = frame.head(8).copy()
    frame.loc[2, ['first', 'close']] = [False, 9.9]
    frame.loc[1, 'close'] = 9.9
    specs = screen.proposals(evo_store.Book(), ['普跌'])
    assert len(specs) == 76
    days = sorted(frame.date.unique())
    picked = screen.selections(frame, days, specs)
    assert {specs[k]['name'].split('·')[0] for k in picked if 0 in picked[k]} == {'普跌'}
    assert all(set(row[0]) == {'sh600000', 'sh600001'} for items in picked.values()
               for i, row in items.items() if i == 0 and row[0])
    frame.loc[4:, 'close'] = 9.7
    changed = screen.selections(frame, days, specs)
    assert {k: v[0] for k,v in changed.items() if 0 in v} == {k: v[0] for k,v in picked.items() if 0 in v}


def test_pullbacks_fix_liquidity_and_apply_intraday_filters(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    specs = screen.proposals(evo_store.Book(), ['普涨'])
    rules = {k: s for k, s in specs.items() if 450 <= int(s['id'][1:]) < 482}
    assert len(rules) == 32
    frame, _ = sample()
    rows = frame.head(3).copy().assign(pullback=True, first=False)
    rows.loc[0, 'low'] = 9.79
    rows.loc[1, 'open'] = 10.25
    rows.loc[1, 'low'] = 10.15
    rows.loc[2, 'low'] = 9.8
    rows.loc[2, 'amount'] = 5e8
    selected = screen.selections(rows, [rows.date.iat[0]], rules)
    for key, spec in rules.items():
        ranges = spec['rule']['ranges']
        assert ranges['amount'][0] == 5e8
        if 'dip' in ranges and 'recovery' in ranges:
            assert selected[key][0] == (['sh600002'], [])
        elif spec['rule']['top'] == 5 and len(ranges) == 2:
            assert set(selected[key][0][0]) == {'sh600000','sh600001','sh600002'}


def test_screen_history_cannot_supply_independent_or_forward_observations(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(paths, 'DAILY', tmp_path/'daily')
    monkeypatch.setattr(paths, 'private_jobs', lambda: True)
    monkeypatch.setattr(screen.history, 'ROOT', tmp_path)
    for source in ('daily_bs','meta'):
        (tmp_path/f'{source}.receipt.json').write_text('{"digest":"fixture"}')
    monkeypatch.setattr(screen.history, 'load_bars', lambda root: sample())
    now = datetime(2026, 12, 17, 18, tzinfo=evo_store.BJ)
    with evo_store.writer() as book:
        book.reports['2026-12-17'] = dict(close='2026-12-17', tags=['普跌'])
        book.save(now, '晚间', [])
    assert screen.run()['new'] == 76
    book = evo_store.Book()
    assert book.versions
    for v in book.versions.values():
        assert v['level'] == 2 and not v['independent'] and not v['forward'] and not v['active']
        assert v['training'][-1]['end'] < v['holdout']['start'] < v['registered']
        assert len(v['training']) >= 60 and v['holdout']['n'] >= 20
        assert v['spec']['rule']['rank'] == 'recovery'
    file, = (evo_store.root()/'screen').glob('*/*.json')
    batch = json.loads(file.read_bytes())
    assert any(not r['passed'] for r in batch['rows'].values())
    monkeypatch.setattr(screen.history, 'load_bars', lambda root: pytest.fail('重复计算'))
    assert screen.run()['new'] == 0 and evo_store.Book().head == book.head
    file.write_text('{}')
    with pytest.raises(ValueError, match='摘要'):
        screen.run()
