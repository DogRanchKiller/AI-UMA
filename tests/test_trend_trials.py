import gzip
import json
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pandas as pd
import pytest

from ashare import exchange_calendar, trend_trials as trials


def _fixture(root):
    start = date(2026, 6, 1)
    days = [str(d) for d in (start + timedelta(days=i) for i in range(85)) if exchange_calendar.is_session(d)]
    codes = [f'sh60000{i}' for i in range(9)]
    bars = []
    for i, day in enumerate(days):
        for j, code in enumerate(codes):
            price = 10.
            if i == 33 and j < 4:
                price = 10.6
            if i == 34:
                price = [10.1, 10.1, 10.1, 10.1, 10.2, 10.2, 9.8, 9.8, 9.8][j]
            if i == 39 and j == 0:
                price = 10.5
            bars.append([code, day, price, price, price if i != 34 else min(price, 9.99), price,
                         10.6 if i == 34 and j < 4 else 10., 100., 50000., 1.])
    frame = pd.DataFrame(bars, columns='code date open high low close preclose volume amount adj'.split())
    frame.to_csv(root / 'bars.csv.gz', index=False)
    folder = root / 'daily' / days[34]
    folder.mkdir(parents=True)
    market = frame.loc[frame.date.eq(days[34])].rename(columns={'date': 'trade_date'})
    market['name'] = ['测试', '测试', '测试', '*ST测试', '测试', '测试', '测试', '测试', '测试']
    market['pct'] = 0
    market['net_main'] = [150, -50, 100000, 22, 1, 2, 3, 4, 5]
    market.to_csv(folder / 'market.csv', index=False)
    (folder / 'source.txt').write_text('东财', encoding='utf-8')
    path = root / 'research/model-lab/sources/csrc'
    path.mkdir(parents=True)
    pd.DataFrame(dict(code=codes, industry=['01', '02', '01', '01', '01', '01', '01', '01', '01'])).to_csv(
        path / (days[33] + '.csv'), index=False)
    pd.DataFrame(dict(code=codes, industry=['55'] * len(codes))).to_csv(path / (days[35] + '.csv'), index=False)
    return days, codes


def _at(day, hour=17):
    return datetime.fromisoformat(day).replace(hour=hour, tzinfo=trials.BJ)


def test_seal_and_replay(tmp_path, monkeypatch):
    days, codes = _fixture(tmp_path)
    monkeypatch.setattr(trials, '_now', lambda: _at(days[34]))
    report = trials.build(tmp_path, days[34])
    assert '前向观察1日、3股次' in report['summary']
    root = tmp_path / 'trend_research/retests-v1'
    file = root / 'signals' / (days[34] + '.json')
    frozen = file.read_bytes()
    hits = json.loads(frozen)['hits']
    assert [h['code'] for h in hits] == codes[:3]
    assert hits[0]['sector'] == '01' and hits[0]['platform'] == 10
    assert len(hits[0]['peers']) == 6 and codes[0] not in hits[0]['peers']
    assert hits[1]['median'] is None
    assert hits[0]['flags']['东财'] and not hits[1]['flags']['东财']
    assert hits[2]['net'] == {}
    assert all(cell != 'nan' and isinstance(cell, str) for table in report['sections']
               for row in table['rows'] for cell in row)
    assert all(len(row) == len(s['columns']) for s in report['sections'] for row in s['rows'])
    (tmp_path / 'daily' / days[34] / 'source.txt').write_text('未核', encoding='utf-8')
    assert trials.build(tmp_path, days[-1]) == report
    monkeypatch.setattr(trials, '_now', lambda: _at(days[-1]))
    interim = trials.build(tmp_path, days[39])
    final = trials.build(tmp_path, days[-1])
    assert file.read_bytes() == frozen
    table = next(s for s in final['sections'] if s['title'].endswith('五日同日等权'))
    assert ['东财', '1/0', '+2.20%', '+4.70%', '+2.50'] in table['rows']
    ledger = next(s for s in final['sections'] if s['title'].endswith('逐笔核对'))
    assert ledger['rows'][0] == [days[34], '600000', '10.00', '非正', '卖出', days[35], '10.00', days[39], '10.50', '+4.70%']
    assert trials.build(tmp_path, days[34]) == report
    assert trials.build(tmp_path, days[39]) == interim
    assert trials.build(tmp_path, days[-1]) == final


def test_historical_identity_and_no_backdating(tmp_path, monkeypatch):
    days, codes = _fixture(tmp_path)
    (tmp_path / 'daily' / days[34] / 'market.csv').unlink()
    path = tmp_path / 'research/long-audit/identity'
    path.mkdir(parents=True)
    with gzip.open(path / 'identity.csv.gz', 'wt') as f:
        f.write(f'date,code,st\n{days[34]},{codes[0]},0\n{days[34]},{codes[1]},1\n')
    monkeypatch.setattr(trials, '_now', lambda: _at(days[35]))
    report = trials.build(tmp_path, days[34])
    assert '历史回放1日、1股次' in report['summary'] and '前向观察0日' in report['summary']
    assert not list((tmp_path / 'trend_research').glob('*/signals/*.json'))
    assert next(s for s in report['sections'] if s['title'].endswith('价格结构'))['rows'][0][1] == '0/1/0'


def test_no_fictitious_fills_and_split():
    hit = dict(code='sh600012', platform=10, close=10.5, adj=1.)
    bar = SimpleNamespace(open=5, close=5.1, preclose=5, adj=2., low=4.9, halt=False)
    down = SimpleNamespace(open=4.5, close=4.5, preclose=5, adj=2., low=4.5, halt=False)
    halt = SimpleNamespace(halt=True, close=float('nan'))
    up = SimpleNamespace(open=5.5, close=5.5, preclose=5, adj=2., low=5.5, halt=False)
    assert trials._outcome(hit, [bar]*4, {})['state'] == '未到期'
    assert trials._outcome(hit, [bar]*4+[down, halt], {})['state'] == '顺延中'
    sold = trials._outcome(hit, [bar]*4 + [down, halt, bar], {5: 5.1, 10: 5.5})
    assert sold['end'] == 7 and sold['net'] == pytest.approx(-.003)
    assert sold['price'][1][2] is False and sold['price'][5][2] is True
    assert sold['delayed'] == {5: pytest.approx(5/5.1-1-.003)}
    assert trials._outcome(hit, [up]+[bar]*4, {})['net'] == 0
    assert trials._outcome(hit, [halt], {})['state'] == '停牌留现'
    missing = trials._outcome(hit, [bar, None]+[bar]*3, {})
    assert 'net' not in missing and 5 not in missing['price'] and missing['state'] == '缺档'


def test_minute_integrity(tmp_path):
    day = '2026-12-17'
    slot = tmp_path / 'minute' / day / 'slots'
    slot.mkdir(parents=True)
    good = dict(ask=10.05, ask_volume=3, issues=[], quote_at='20261217093502',
                collected_at=day+'T09:35:03+08:00')
    records = dict(a=good, b=dict(good, issues=['过期报价']), c=dict(good, quote_at='20261217094000'),
                   d=dict(good, ask_volume=0), e=dict(good, collected_at=day+'T09:36:00+08:00'))
    (slot / '0935.json').write_text(json.dumps(dict(day=day, minute='09:35', source='腾讯', rows=records)))
    assert trials._minute(tmp_path, day, 5) == {'a': 10.05}
    assert trials._minute(tmp_path, day, 15) == {}


def test_independent_comparisons_and_holdout():
    win = dict(net=.05, end=6, age=10, delayed={})
    loss = dict(net=-.03, end=5, age=10, delayed={})
    rows = [({'同行': True}, win), ({'同行': False}, loss), ({'同行': None}, {'age': 10})]
    outcomes = [(i, str(i), rows) for i in range(236)]
    pairs, counts = trials._pairs(outcomes, '同行')
    assert counts['known'] == 472 and len(pairs) == 236
    independent = trials._independent(pairs)
    assert [r[0] for r in independent[:3]] == [0, 6, 12]
    assert trials._returns(independent)[0] == pytest.approx((.01, .05, .04))
    visible, review = trials._review(outcomes[:-3], 233)
    assert visible[-1][0] == 174 and review['rows'][3][1] == '封存中'
    assert trials._review(outcomes, 236)[1]['rows'][3][1] == '+4.00 个百分点'
    broken = [(0, '0', rows + [({'同行': False}, {'age': 6})])]
    assert trials._pairs(broken, '同行')[0] == []


def test_no_market(tmp_path):
    report = trials.build(tmp_path, '2026-12-10')
    assert '缺有效日线' in report['summary'] and report['sections'] == []
