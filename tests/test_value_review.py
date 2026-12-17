from datetime import date, datetime
import json
import os

import pandas as pd

from ashare import brief, daily, paths, web_stock


def test_changes_preserve_versions_and_skip_gaps(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(paths, 'DAILY', tmp_path/'daily')
    a, b, c = 'sh600001', 'sh600002', 'sz001230'
    def quote(yoy, pe=None, label='净利润'):
        earnings = dict(period='2026-09-30', published='2026-10-20', label=label, profit=100, yoy=yoy, source='存档')
        return dict(name='甲', close=12, earnings=earnings, valuation=dict(pe=pe, peSource='腾讯', rollingPe=15))

    def make(day, rows):
        page = '<script type="application/json" id="stock-data">' + json.dumps(dict(day=day, stocks=rows)) + '</script>'
        return brief.build(day, [], {}, page), page

    day = '2026-12-16'
    rows = {a:quote(2, 10), b:quote(-1), c:quote(2)}
    for value in (2, 3, 3):
        rows[c] = quote(value)
        batch, page = make(day, rows)
        brief.seal_value(batch, page, daily._write_text, date.fromisoformat(day))
    folder = tmp_path/'brief'/'value'/day
    assert len(list(folder.glob('*.json'))) == 2
    new = {a:quote(2), b:quote(4, 12, '归母净利润'), c:quote(2)}
    got = make('2026-12-17', new)[0]
    v = got['valueReview']
    assert (v['added'], v['removed'], v['flips'], v['extra'], v['quoted']) == (1, 1, 1, 2, 1)
    assert [x['state'] for x in v['changes']] == ['未列', '新列', '财报复核']
    assert '今日缺' in v['changes'][0]['reason'] and '净利润 → 归母净利润' in v['changes'][1]['reason']
    assert got['groups']['value'][0]['rows'][0]['code'] == b
    assert make('2026-12-18', new)[0]['valueReview']['previous'] is None
    (folder/'latest.txt').write_text('bad')
    assert make('2026-12-17', new)[0]['valueReview']['changes'] == []


def test_earnings_ttm_cutoff_and_conflicts(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    path = tmp_path/'research/factor-study/quality/visible.csv.gz'
    path.parent.mkdir(parents=True)
    rows = [dict(code=f'sh60000{i}', published='2026-10-20', period='2026-09-30', net_profit=17, eps_ttm=eps)
            for i, eps in enumerate([1.5, 0, -2, None, 4])]
    pd.DataFrame(rows).to_csv(path, index=False)
    stamp = datetime(2026, 10, 20).timestamp()
    os.utime(path, (stamp, stamp))
    assert 'epsTtm' not in web_stock._earnings('2026-10-20', {})['sh600000']
    actual = web_stock._earnings('2026-10-21', {'sh600004':dict(period='2026-09-30', published='2026-10-21',
                                                              source='新浪', profit=19)})
    assert {c:x['epsTtm'] for c,x in actual.items() if 'epsTtm' in x} == {'sh600000':1.5, 'sh600002':-2}
    os.utime(path, (stamp+172800, stamp+172800))
    assert 'epsTtm' not in web_stock._earnings('2026-10-21', {})['sh600000']
