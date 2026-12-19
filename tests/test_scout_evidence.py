import gzip
import json
import os
from datetime import date, datetime
from hashlib import sha256

from ashare import paths, scout_evidence


def test_wrong_stock_cannot_create_a_risk(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    day = '2026-12-16'
    folder = tmp_path / 'decision'
    folder.mkdir()
    wrong = dict(code='sh600111', title='诉讼公告', day=day)
    feed = dict(day=day, updated=day + 'T19:00:00', start='2026-12-10',
                news={'sh600000': dict(source='巨潮', rows=[wrong])})
    (folder / (day + '.json')).write_text(json.dumps(feed), encoding='utf8')
    scan = dict(day=day, mode='seal', at=day + 'T19:00:15+08:00')
    universe = {'sh600000': dict(name='甲', industry='', groups=['突破'])}
    item = scout_evidence.build(scan, universe, date.fromisoformat(day))['stocks']['sh600000']
    assert item['incomplete'] and not item['events'] and not item['risk']


def test_seal_seconds_and_ambiguous_minute(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    day = '2026-12-16'
    today = date.fromisoformat(day)
    scan = dict(day=day, mode='seal', at=day + 'T19:00:15+08:00')
    universe = {'sh600000': dict(name='甲', industry='', groups=['突破'])}

    def write(folder, stamp, rows):
        path = tmp_path / folder / (day + '.json')
        path.parent.mkdir(parents=True, exist_ok=True)
        feed = dict(day=day, updated=day + 'T' + stamp, start='2026-12-10',
                    news={'sh600000': dict(source='巨潮', rows=rows)})
        path.write_text(json.dumps(feed), encoding='utf8')

    pdf = f'https://static.cninfo.com.cn/finalpage/{day}/'
    original = dict(title='年报（修订稿）', day=day, url=pdf + '2.pdf')
    revised = dict(original, url=pdf + '3.pdf')
    write('decision', '19:00:15', [original])
    write('dialogue/events', '11:00:45Z', [original, revised])
    report = scout_evidence.build(scan, universe, today)
    item = report['stocks']['sh600000']
    assert [doc['url'] for doc in item['events']] == [original['url']]
    assert [doc['url'] for doc in item['later']] == [revised['url']]
    assert report['cutoff'] == report['last'] == day + ' 19:00'
    assert '19:00:45' not in item['later'][0]['detail']
    write('decision', '19:00+08:00', [original])
    item = scout_evidence.build(scan, universe, today)['stocks']['sh600000']
    assert not item['events'] and not item['covered'] and not item['risk']
    assert '时点待核' in str(item['need'])
    assert revised['url'] in [doc['url'] for doc in item['later']]
    replay = scout_evidence.build(dict(day=day, mode='replay'), universe, today)['stocks']['sh600000']
    assert len(replay['events']) == 2 and replay['covered'] and not replay['later']
    assert '时点待核' not in str(replay['need'])


def test_later_correction_and_late_backfill_do_not_rewrite_sealed_view(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    day = '2026-12-16'
    scan = dict(day=day, mode='seal', at=day+'T19:00:00+08:00')
    base = dict(industry='电子', current_industry=True, pct=8, net=10, groups=['突破'])
    universe = {'sh600000': base, 'sh600001': base | dict(pct=-1, net=None),
                'sh600002': base | dict(groups=[], pct=3, net=0)}

    def write(folder, stamp, rows):
        file = tmp_path / folder / f'{day}.json'
        file.parent.mkdir(parents=True, exist_ok=True)
        feed = dict(day=day, start='2026-12-10', updated=stamp,
                    news={'sh600000': dict(source='巨潮', rows=rows),
                          'sh600001': dict(source='未知', rows=[])})
        file.write_text(json.dumps(feed), encoding='utf8')

    old = dict(day=day, title='甲公司年度报告', url='https://static.cninfo.com.cn/finalpage/2026-12-16/1.PDF')
    write('dialogue/events', day+'T18:30', [old, old])
    write('decision', '2026-12-17T08:00', [old, dict(day=day, title='甲公司年度报告（修订版）', url='file:///bad')])
    initial = scout_evidence.build(scan, universe, date(2026, 12, 16))
    assert initial['later'] == 0 and initial['risks'] == 0
    report = scout_evidence.build(scan, universe, date(2026, 12, 17))
    assert report['covered'] == 1 and report['later'] == 1
    one = report['stocks']['sh600000']
    assert one['events'] == initial['stocks']['sh600000']['events']
    assert len(one['events']) == 1 and '修订' not in str(one['events'])
    assert '版本待核' in one['later'][0]['detail'] and not one['later'][0]['url']
    assert '相差 +7.00' in one['peers'] and '可核 1 只，其中净流入 0 只' in one['peers']
    assert not report['stocks']['sh600001']['covered']
    assert report['stocks']['sh600001']['incomplete'] and report['incomplete'] == 0
    early = scout_evidence.build(scan | dict(at=day+'T18:00:00+08:00'), universe, date(2026, 12, 16))
    assert early['covered'] == 0 and early['later'] == 1


def test_preview_matches_financial_snapshot_to_actual_release_not_appointment(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    quality = tmp_path / 'research/factor-study/quality/visible.csv.gz'
    quality.parent.mkdir(parents=True)
    release = tmp_path / 'research/model-lab/sources/cninfo/2025-09-30.json'
    release.parent.mkdir(parents=True)
    index = release.with_name('index.json')
    period = release.stem
    header = 'code,period,published,net_profit,roe,eps_ttm,gross_margin,net_margin,revenue,cfo_to_profit,debt_ratio\n'
    rows = [f'sh60000{i},{period},2025-10-29,12340000,0.05,,,,,,\n' for i in range(4)]
    rows += [rows[3], 'sh600004,2025-03-31,2025-04-15,3000000,0.01,,,,,,\n',
             'sh600005,2025-09-30,2025-12-17,8000000,0.03,,,,,,\n']
    quality.write_bytes(gzip.compress((header + ''.join(rows)).encode()))
    monkeypatch.setattr(scout_evidence, '_QUALITY_SHA', sha256(quality.read_bytes()).hexdigest())
    data = [dict(seccode=f'60000{i}', secname='甲' if i != 1 else '乙', f001d_0102=period,
                 f002d_0102='2025-10-29', f006d_0102='2025-10-29' if i != 2 else '2025-10-30') for i in range(4)]
    release.write_text(json.dumps(dict(prbookinfos=data, totalRows=4, hasNextPage=False)), encoding='utf8')
    meta = dict(sha256=sha256(release.read_bytes()).hexdigest(), rows=4)
    index.write_text(json.dumps(dict(url='https://www.cninfo.com.cn/new/information/getPrbookInfo',
                                     files={release.name: meta})), encoding='utf8')
    stamp = datetime.fromisoformat('2025-12-16T18:30+08:00').timestamp()
    for path in (quality, release, index):
        os.utime(path, (stamp, stamp))
    universe = {f'sh60000{i}': dict(name='甲', industry='', groups=['突破']) for i in range(6)}
    today = date(2025, 12, 16)
    report = scout_evidence.build(dict(mode='preview', day=str(today)), universe, today)
    assert report['covered'] == 0 and not report['risks']
    stock = report['stocks']['sh600000']
    assert len(stock['supplement']) == 1
    assert all(t in stock['supplement'][0] for t in ('巨潮', 'BaoStock', period, '2025-10-29', '1,234.00', '5.00%', '重述'))
    assert '当日缺公告' in str(stock['need']) and '当日 D1' in str(stock['need'])
    for i, reason in enumerate(('冲突', '冲突', '重复', '过期', '当日'), 1):
        bad = report['stocks'][f'sh60000{i}']
        assert bad['supplement'] == [] and reason in str(bad['need'])
    sealed = dict(mode='seal', day=str(today), at='2025-12-16T18:00+08:00')
    assert not scout_evidence.build(sealed, universe, today)['stocks']['sh600000']['supplement']
    release.write_bytes(release.read_bytes() + b' ')
    os.utime(release, (stamp, stamp))
    rejected = scout_evidence.build(dict(mode='preview', day=str(today)), universe, today)
    assert rejected['gaps'] and not rejected['stocks']['sh600000']['supplement']


def test_prior_trial_titles_are_time_bound_deduplicated_and_never_counted_as_coverage(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    day = '2025-12-12'
    market = tmp_path / 'daily' / day / 'market.csv'
    market.parent.mkdir(parents=True)
    market.write_text(f'code,name,trade_date\nsh600000,甲,{day}\nsh600001,旧名,{day}\n', encoding='utf8')
    base = tmp_path / 'decision' / (day + '.json')
    trial = base.parent / 'trials' / base.name
    trial.parent.mkdir(parents=True)
    base.write_text(json.dumps(dict(day=day, updated=day+'T19:00', news={})), encoding='utf8')
    title = dict(day='2025-12-08', title='诉讼进展', url='https://static.cninfo.com.cn/finalpage/2025-12-08/1.pdf')
    news = {'sh600000': dict(source='巨潮', rows=[title, title, title | dict(title='无效', url='file:///1.pdf')]),
            'sh600001': dict(source='巨潮', rows=[title])}
    feed = dict(day=day, start='2025-12-06', updated='2025-12-16T18:30', codes=list(news),
                srcHash=sha256(base.read_bytes()).hexdigest(), news=news, reports=news, quotes=news)
    trial.write_text(json.dumps(feed), encoding='utf8')
    universe = {c: dict(name='甲', industry='', groups=['突破']) for c in news}
    today = date(2025, 12, 16)
    scan = dict(day=str(today), mode='seal', at='2025-12-16T18:00+08:00',
                companies={'sh600000': dict(missing=['估值'])})
    assert not scout_evidence.build(scan, universe, today)['stocks']['sh600000']['supplement']
    scan['at'] = '2025-12-16T19:00+08:00'
    report = scout_evidence.build(scan, universe, today)
    assert report['covered'] == report['risks'] == 0
    one = report['stocks']['sh600000']
    assert not one['events'] and len(one['supplement']) == 1
    assert '已超近七日' in one['supplement'][0] and '诉讼进展' in one['supplement'][0]
    assert '当日缺公告' in str(one['need']) and '估值' in str(one['need'])
    assert not report['stocks']['sh600001']['supplement']
    base.write_bytes(base.read_bytes() + b' ')
    assert not scout_evidence.build(scan, universe, today)['stocks']['sh600000']['supplement']
