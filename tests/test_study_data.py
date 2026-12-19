import gzip
from hashlib import sha256
import json

import pytest

from ashare import paths, sources, study_data


DAY = '2026-12-17'


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(paths, 'DAILY', tmp_path / 'daily')
    root = paths.day_dir(DAY)
    root.mkdir(parents=True)
    (root / 'source.txt').write_text(sources.SINA_SOURCE, encoding='utf8')
    (root / 'midday_source.txt').write_text(sources.SINA_SOURCE, encoding='utf8')
    (root / 'summary.json').write_text(json.dumps(dict(day=DAY, flow_source='新浪', flow_total=4, flow_count=3)))
    (root / 'market.csv').write_text(
        'code,name,pct,trade_date,amount,net_main\n'
        'sh600000,浦发银行,1,2026-12-17,100,10\n'
        'sh600376,首开股份,2,2026-12-17,200,55.25\n'
        'sz000001,平安银行,1,2026-12-17,80,-90\n'
        'sz000002,万科Ａ,1,2026-12-17,80,\n', encoding='utf8')
    mid = root / 'midday.csv'
    mid.write_text('code,name,pct,amount,net_main\n'
                   'sh600376,首开股份,1,90,60.50\n'
                   'sh600000,浦发银行,1,99,-10\n'
                   'sz000001,平安银行,1,70,10\n', encoding='utf8')
    (root / 'midday.sha256').write_text(f'{DAY} {sha256(mid.read_bytes()).hexdigest()}')
    return root


def test_amount_isolation_and_real_model_coverage(folder):
    report = study_data.build(DAY)
    json.dumps(report, allow_nan=False)
    day = report['history'][0]
    assert (day['close']['collected'], day['close']['verified'], day['close']['rejected']) == (3, 2, 1)
    assert day['split'] == day['reversed'] == 1 and day['board_total'] is None
    assert report['example'] == dict(code='sh600376', am=60.5, pm=-5.25, total=55.25)
    assert report['isolated'] == {'sh600000': '午后净额绝对值超过午后成交额',
                                  'sz000001': '累计净额与成交额不符', 'sz000002': '缺午间记录'}
    rows = [r for r in report['rows'] if '分段隔离' in r['title']]
    assert len(rows) == len(report['isolated'])
    for row in rows:
        assert row['code'][2:] in row['title'] and report['isolated'][row['code']] in row['detail']
    assert report['model_inputs'] == []
    assert not any('AI 仅收到' in row['detail'] for row in report['rows'])


@pytest.mark.parametrize('name,content,issue', [
    ('midday_source.txt', '东财', '异源'), ('midday.sha256', '错误日期', '日期'),
    ('rebuild_snapshot.pending', 'pending', '重算'),
    ('summary.json', '{"day":"2026-12-18"}', '摘要日期'),
])
def test_unverified_split_is_unknown(folder, name, content, issue):
    (folder / name).write_text(content, encoding='utf8')
    report = study_data.build(DAY)
    assert report['example'] is None and report['history'][0]['split'] is None
    assert issue in report['history'][0]['issue']


def test_missing_close_does_not_borrow_prior_data(folder):
    report = study_data.build('2026-12-18')
    assert [s['day'] for s in report['history']] == [f'2026-12-{n}' for n in (18, 17, 16, 15, 14)]
    assert report['history'][0]['close']['verified'] is None
    assert report['history'][1]['split'] == 1
    assert '缺收盘档' in report['summary'] and not report['example']
    assert not study_data.build('2026-12-19')['history']


def test_same_date_independent_flow_and_no_backfill(folder):
    root = paths.DATA / 'research' / 'flow_257' / 'ftshare'
    root.mkdir(parents=True)
    file = root / f'{DAY}-1530.json.gz'
    data = dict(query=dict(date='20261217', time='1530'), total=4, ts_nanos=1797492600000000000,
                rows={'600376.SH': [-9, -5, -4], '600000.SH': [10, 4, 6],
                      '000001.SZ': [22, 22, 0], '000002.SZ': [11, 10, 1]})
    file.write_bytes(gzip.compress(json.dumps(data).encode()))
    report = study_data.build(DAY)
    assert report['cross_check'] == dict(source='FT全档', paired=2, same=1, opposite=1, zero=0)
    assert report['history'][0]['close']['verified'] == 2
    data['query']['time'] = '1130'
    file.write_bytes(gzip.compress(json.dumps(data).encode()))
    assert study_data.build(DAY)['cross_check'] is None


def test_model_input_requires_dated_answer_and_separates_retrospective(folder):
    root = paths.DATA / 'ai-runs' / DAY
    root.mkdir(parents=True)
    facts = '收盘上涨 1 家，下跌 2 家，涨停 1 家，炸板 0 家，跌停 0 家。主板主力合计未核实。'
    raw = dict(packet=dict(date=DAY, facts=facts), answer=dict(date=DAY, summary='回答不外传', counter='局限', verify='待核'),
               config=dict(model='不公开配置'), prospective=True, at='2026-12-17T08:02:00Z')
    for i, record in enumerate([raw, dict(raw, at='2026-12-18T10:30:00+08:00', prospective=False),
                                dict(raw, answer={}), dict(raw, at='2026-12-17T16:02:00Z'),
                                dict(raw, packet=dict(date=DAY, facts=facts, extra='未确认资料'))]):
        (root / f'close-{i}.json').write_text(json.dumps(record))
    result = study_data.build(DAY)
    assert [r['prospective'] for r in result['model_inputs']] == [True, False]
    assert result['model_inputs'][0]['facts'] == facts
    assert '仅回顾' in str(result['rows']) and '仅收到主板汇总' in result['summary']
    assert all(t not in str(result) for t in ('不公开配置', '回答不外传', '未确认资料'))


def test_live_receipt_depends_on_previous_market_version(folder):
    root = paths.DATA / 'wt' / 'finance-1217' / 'data' / 'watch-test' / 'live' / DAY
    root.mkdir(parents=True)
    previous = paths.day_dir('2026-12-16') / 'market.csv'
    previous.parent.mkdir()
    previous.write_bytes(b'prior')
    hashes = {f'{DAY}/{f.name}': sha256(f.read_bytes()).hexdigest() for f in folder.iterdir()}
    receipt = dict(day=DAY, mode='live', stage='noon', checked_at='2026-12-17T13:00:00+08:00',
                   previous='2026-12-16', previous_market=sha256(b'prior').hexdigest(),
                   daily=dict(files=hashes), issues=['LATE'])
    data = json.dumps(receipt).encode()
    (root / f'noon-{sha256(data).hexdigest()}.json').write_bytes(data)
    assert study_data.build(DAY)['receipts']['noon']['issues'] == ['LATE']
    previous.write_bytes(b'changed')
    result = study_data.build(DAY)
    assert not result['receipts'] and '前收衔接待核' in str(result['gaps'])


def _snapshot(folder, time, pm, mode='seal'):
    hashes = {f'daily/{DAY}/{p.name}': sha256(p.read_bytes()).hexdigest() for p in folder.iterdir()}
    universe = {'sh600376': dict(name='首开股份', net=55.25, pm=pm),
                'sh600000': dict(name='浦发银行', net=10, pm=None)}
    item = dict(schema=1, day=DAY, target='2026-12-18', at=time, mode=mode, sources=hashes,
                scan=dict(day=DAY, flow_source='新浪', universe=universe),
                companies={'sh600376': dict(why=['同源下午 +0.01 亿'])})
    raw = json.dumps(item).encode()
    directory = paths.DATA / 'scout' / DAY / sha256(raw).hexdigest()
    directory.mkdir(parents=True)
    (directory / 'scan.json').write_bytes(raw)
    return directory / 'scan.json'


def test_two_seals_replay_morning_correction_without_changing_either(folder):
    mid = folder / 'midday.csv'
    latest = mid.read_bytes()
    mid.write_bytes(latest.replace(b'60.50', b'40.50'))
    stamp = folder / 'midday.sha256'
    stamp.write_text(f'{DAY} {sha256(mid.read_bytes()).hexdigest()}')
    first = _snapshot(folder, DAY + 'T16:00:00+08:00', 14.75)
    initial = study_data.build(DAY)
    assert not initial['revisions'] and initial['example']['pm'] == 14.75
    mid.write_bytes(latest)
    stamp.write_text(f'{DAY} {sha256(latest).hexdigest()}')
    last = _snapshot(folder, DAY + 'T19:00:00+08:00', -5.25)
    original = {p: p.read_bytes() for p in [first, last, *folder.iterdir()]}
    result = study_data.build(DAY)
    assert result['example']['pm'] == -5.25
    change, = result['revisions']
    assert change['original'] == dict(am=40.5, pm=14.75, total=55.25)
    assert change['revised'] == dict(am=60.5, pm=-5.25, total=55.25)
    assert change['code'] == 'sh600376' and change['plan_cited']
    row, = [r for r in result['rows'] if '资金修订' in r['title']]
    assert all(s in row['detail'] for s in ('16:00', '19:00', '净流入转为净流出', '预案', '+14.75', '-5.25'))
    assert all(p.read_bytes() == v for p, v in original.items())


def test_replay_and_bad_digest_cannot_rewrite_history(folder):
    _snapshot(folder, '2026-12-18T16:00:00+08:00', 14.75, mode='replay')
    bad = _snapshot(folder, DAY + 'T16:00:00+08:00', 14.75)
    bad.write_bytes(bad.read_bytes() + b' ')
    result = study_data.build(DAY)
    assert not result['revisions'] and '缺同日逐股旧版' in str(result['gaps'])


def test_changed_source_is_not_a_direction_flip(folder):
    _snapshot(folder, DAY + 'T16:00:00+08:00', 14.75)
    (folder / 'midday_source.txt').write_text('东财', encoding='utf8')
    result = study_data.build(DAY)
    assert not result['revisions'] and '暂停跨版本方向对照' in str(result['gaps'])
    assert not result['example']


def test_same_day_hash_change_keeps_both_counts_without_old_amounts(folder):
    previous = paths.day_dir('2026-12-16') / 'market.csv'
    previous.parent.mkdir()
    previous.write_bytes(b'prior')
    root = paths.DATA / 'wt' / 'finance-1217' / 'data' / 'watch-test' / 'live' / DAY
    root.mkdir(parents=True)
    for stage, time, split in [('close', '16:26', 2), ('final', '19:36', 1)]:
        inputs = {f'{DAY}/{p.name}': sha256(p.read_bytes()).hexdigest() for p in folder.iterdir()}
        if stage == 'close':
            inputs[f'{DAY}/midday.csv'] = sha256(b'previous midday').hexdigest()
        receipt = dict(day=DAY, mode='live', stage=stage, checked_at=f'{DAY}T{time}:00+08:00',
                       previous='2026-12-16', previous_market=sha256(b'prior').hexdigest(),
                       daily=dict(files=inputs, splits=dict(new_valid=split)), issues=[])
        raw = json.dumps(receipt).encode()
        (root / f'{stage}-{sha256(raw).hexdigest()}.json').write_bytes(raw)
    report = study_data.build(DAY)
    assert set(report['receipts']) == {'final'} and not report['revisions']
    assert report['versions']['close']['changed'] == ['midday.csv']
    assert '2 只 → 1 只' in str(report['rows']) and '缺同日逐股旧版' in str(report['gaps'])
