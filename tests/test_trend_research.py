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
    plan = dict(day=day, target='2026-12-18', sealed='2026-12-18T08:00:00+08:00', version=2,
                rows=[dict(code='sz001229', reason='模拟仓位限制', action='等待', method='短线',
                           why=[], against=[], caution=[], missing=[])])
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
    late = tr.build(tmp_path, '2026-12-18', archive=False)
    assert not late['candidates'] and '校验未通过' in late['issues'][0]
    plan['sealed'] = '2026-12-17T20:46:00+08:00'
    (plans/'2026-12-18.json').write_text(json.dumps(plan))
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

    class Closing(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 18, 15, 0, 10, tzinfo=tz)

    monkeypatch.setattr(tr, 'datetime', Closing)
    page.write_text('损坏的报告', encoding='utf8')
    tr.intraday('2026-12-18')
    restored = json.loads(page.read_text(encoding='utf8').split('id="research">')[1].split('</script>')[0])
    assert '等待收盘快照' in restored['status'] and restored['anchors'][0]['track']['rows'][0][6] == '待收盘'
    assert restored['stocks'] == report['stocks']
    assert json.loads((tmp_path/'trend_research/snapshots'/f'{day}.json').read_bytes()) == first


def test_partial_and_corrupt_markets_dont_displace_verified_day(tmp_path):
    for day in ['2026-12-15', '2026-12-16', '2026-12-17']:
        folder = tmp_path/'daily'/day
        folder.mkdir(parents=True)
        (folder/'market.csv').write_text('code,name,close,pct,trade_date\n'
            f'sz001229,魅视科技,20.15,0,{day}\nsh600000,浦发银行,bad,bad,{day}\n', encoding='utf8')
    (folder/'summary.json').write_text('{"partial_snapshot":true}')
    (tmp_path/'daily/2026-12-16/rebuild_snapshot.pending').touch()
    issues = []
    markets = tr._markets(tmp_path, '2026-12-17', issues)
    assert list(markets) == ['2026-12-15'] and len(issues) == 2
    stocks = markets['2026-12-15']
    assert stocks['sz001229']['pct'] == 0 and np.isnan(stocks['sh600000']['close'])
