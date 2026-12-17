import json
from datetime import datetime

import numpy as np

from ashare import trend_research as tr


def test_pullback_not_a_new_cross():
    c = np.array([10.] * 15 + [10.8] * 10 + [11.] * 5 + [10.5])
    assert tr.signals(c) == ('线下，均线走低', '多头', '10 日在上', [10.9, 10.87, 10.675, 10.45])
    values = np.column_stack([c, c, c, c, np.ones_like(c)])
    values[-1, 2] = np.nan
    assert tr.picture(values, list(range(31)), {}, 10.5)['stage'] == '待核'


def test_session_snapshot_and_replay(tmp_path, monkeypatch):
    day = '2026-12-17'
    folder = tmp_path/'daily'/day
    folder.mkdir(parents=True)
    (folder/'market.csv').write_text('code,name,close,trade_date\nsz001229,魅视科技,20.15,2026-12-17\n', encoding='utf8')
    dates = [str(d.date()) for d in tr.pd.date_range('2026-10-20', day) if tr.exchange_calendar.is_session(d.date())]
    rows = [f'{d},sz001229,19,20,18,19,19,100,1,1900' for d in dates[:-2]]
    rows += ['2026-12-16,sz001229,19,21,19,20.6,19,100,1,2000',
             '2026-12-17,sz001229,20,20.5,19.9,20.15,20.6,100,1,2000']
    import gzip
    with gzip.open(tmp_path/'bars.csv.gz', 'wt') as f:
        f.write('date,code,open,high,low,close,preclose,volume,adj,amount\n' + '\n'.join(rows))
    plans = tmp_path/'decision/D1/plans'
    plans.mkdir(parents=True)
    plan = dict(day=day, target='2026-12-18', sealed='2026-12-18T08:00:00+08:00',
                rows=[dict(code='sz001229', reason='模拟仓位限制')])
    (plans/'2026-12-18.json').write_text(json.dumps(plan))
    replay = tr.build(tmp_path, day, archive=False)
    assert not replay['candidates'] and not (tmp_path/'trend_research').exists()
    q = replay['stocks']['sz001229']
    assert (q['stage'], q['level'], q['week'][0]) == ('回踩守住', 20, '2026-12-11')

    class Morning(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 18, 9, 26, tzinfo=tz)

    monkeypatch.setattr(tr, 'datetime', Morning)
    report = tr.build(tmp_path, '2026-12-18')
    assert report['candidates'] == ['sz001229'] and report['anchors'][0]['track']['rows'] == []
    first = tr._archive(tmp_path/'trend_research/snapshots', day, {'anchors': []})
    assert first['anchors'][0]['level'] == 20
    monkeypatch.setattr(tr.paths, 'REPORTS', tmp_path)
    monkeypatch.setattr(tr.paths, 'DATA', tmp_path)
    page = tmp_path/'趋势研究.html'
    page.write_text(tr.page(report), encoding='utf8')
    auction = tmp_path/'daily/2026-12-18/auction.csv'
    auction.parent.mkdir()
    auction.write_text('code,close,amount,pct\nsz001229,19.9,1000,-1.24\n')
    tr.intraday('2026-12-18')
    updated = json.loads(page.read_text(encoding='utf8').split('id="research">')[1].split('</script>')[0])
    assert updated['anchors'][0]['track']['rows'][0][6].startswith('待收盘')
    assert updated['stocks'] == report['stocks']
