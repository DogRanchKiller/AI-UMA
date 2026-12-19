import hashlib
import json
from datetime import date

import pytest

from ashare import paths, scout_archive, study_trace, web_research


DAY, TARGET = '2026-12-16', '2026-12-17'
CODE, VERSION = 'sh600000', 'a' * 64


def _report(**item):
    out = study_trace.build(DAY, dict(target=TARGET, **item))
    assert set(out) == {'summary', 'rows', 'sources', 'gaps'}
    assert all(set(row) in ({'title', 'detail'}, {'title', 'detail', 'code'}) for row in out['rows'])
    text = json.dumps(out, ensure_ascii=False, allow_nan=False)
    assert 'PRIVATE' not in text and '模拟' not in text
    return out


def test_close_original_and_review_binding(tmp_path):
    file = tmp_path / 'close-20261216-160000-000000.json'
    original = dict(at=DAY + 'T16:00:00+08:00', prospective=True, config={'other': 'PRIVATE'},
                    packet=dict(date=DAY, facts='收盘上涨 644 家，下跌 2350 家。主板主力合计未核实。'),
                    answer=dict(date=DAY, summary='广度偏弱', counter='仍有局部强势', verify='看家数差',
                                invalidate=dict(op='>', value=0)))
    file.write_text(json.dumps(original), encoding='utf8')
    proof = dict(source=hashlib.sha256(file.read_bytes()).hexdigest(), target=TARGET,
                 at=TARGET + 'T21:40:04+08:00', up=1255, down=1651, spread=-396, invalidated=False)
    file.with_suffix('.review').write_text(json.dumps(proof), encoding='utf8')
    run = web_research._record(file, DAY, TARGET)
    later = dict(run, at=TARGET + ' 10:00:00', file='close-20261217-100000-000000.json',
                 prospective=False, summary='事后判断', status='仅回顾')
    report = _report(runs=[run, later], picks=[dict(name='PRIVATE')])
    assert all(s in report['summary'] for s in ('当日 AI 收盘回执 1 份', '主板汇总', original['packet']['facts'],
                                               '广度偏弱', '仍有局部强势'))
    assert '事后判断' not in report['summary']
    assert '事后判断' in str(report['rows'])
    review, = [r for r in report['rows'] if '事后复核' in r['title']]
    assert TARGET in review['title'] and '21:40:04' in review['detail']
    assert '差值 -396 家' in review['detail'] and '未触发' in review['detail']
    for name in (file.name, file.with_suffix('.review').name):
        assert f'data/ai-runs/{DAY}/{name}' in str(report['sources'])

    file.write_text(json.dumps(original, indent=2), encoding='utf8')
    stale = _report(runs=[web_research._record(file, DAY, TARGET)])
    assert '复核不符' in str(stale['rows']) and '-396' not in str(stale)
    assert '.review' not in str(stale['sources'])


def test_late_market_review_only_and_invalid_records():
    run = dict(at=TARGET + ' 10:27:59', file='close-20261217-102759-000000.json', prospective=False,
               facts='收盘下跌 1893 家', summary='偏弱', counter='有分化', verify='看广度', condition='< -500')
    report = _report(runs=[run, dict(run, prospective=True, summary='PRIVATE'),
                           dict(run, prospective=True, at=DAY + ' 21:38:00', summary='PRIVATE'),
                           dict(run, file='../PRIVATE.json'), dict(run, facts={'config': 'PRIVATE'})],
                     invalid=2, rejected=1, unverified=3)
    assert '当日 AI 收盘回执 0 份' in report['summary']
    assert '补做回顾（2026-12-17 10:27:59）' in report['summary']
    assert len(report['rows']) == 2 and '复核' not in str(report['rows'])
    assert all(gap in str(report['gaps']) for gap in ('收盘原件有 2', '初筛版本有 1', '个股回顾有 3'))


@pytest.fixture
def scan(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    folder = tmp_path / 'scout' / DAY / VERSION
    folder.mkdir(parents=True)
    candidate = dict(code=CODE, name='样本', group='突破', reason='放量', risk='午后流出')
    stock = dict(groups=['突破'], bar_ok=True, net=100, pm=-50, industry='银行', current_industry=True)
    base = dict(day=DAY, universe={CODE: stock}, lists_ok=True, flow_source='新浪', gaps=[], industries=[],
                candidates=[candidate, dict(candidate, group='趋势', reason='均线上行', risk='')])
    data = dict(day=DAY, target=TARGET, version=VERSION, mode='seal', at=DAY + 'T15:30:00+08:00',
                companies={}, company_issue='', scan=base, changed=[])
    identity = dict(day=DAY, code=CODE, version=VERSION)
    packet = scout_archive.packet(data, CODE)
    for role in ('study', 'review'):
        answer = dict(**identity, quote='突破 · 放量', finding='量能上升', counter='午后转弱',
                      verify='次日看成交', verdict='存疑' if role == 'review' else '继续研究')
        event = dict(**identity, role=role, packet=packet, model='PRIVATE-' + role,
                     instruction=scout_archive.ROLES[role] + scout_archive.FORMAT,
                     started=DAY + 'T16:00:00+08:00', ended=DAY + 'T16:00:10+08:00', status='已返回', answer=answer)
        scout_archive._append(data, event)
    results = scout_archive.results(data, date.fromisoformat(TARGET))
    assert not results['invalid']
    base.pop('universe')
    return dict(**base, **results, version=VERSION, mode='seal', at=data['at'], changed=[],
                tracking=dict(stocks={CODE: ['D+1 2026-12-17 开 10.00，收 11.00。模拟：PRIVATE',
                                             'D+2 2026-12-18 缺收盘档', 'D+3 2026-12-21 未到期',
                                             'D+1 2026-12-16 PRIVATE', None]}, notes=['PRIVATE']))


def test_sealed_history_and_evidence(scan):
    scan['missed'] = {CODE: TARGET + 'T08:30:00+08:00'}
    report = _report(scout=scan)
    assert '个股事前研究 1 只' in report['summary'] and '去重后有 1 只' in report['summary']
    assert f'data/scout/{DAY}/{VERSION}/scan.json' in str(report['sources'])
    row, = [r for r in report['rows'] if r.get('code') == CODE]
    assert '事前已有不同模型复核' in row['title']
    assert all(s in row['detail'] for s in ('突破 · 放量', '均线上行', '午后转弱', '次日看成交', '存疑',
                                           '登记错过', '收 11.00', '缺收盘档', '未到期'))
    state = scan['states'][CODE]
    state['independent'] = False
    assert '缺不同模型复核' in str(_report(scout=scan)['rows'])
    state['history'] = [e for e in state['history'] if e['role'] == 'study']
    assert '事前已研究，待复核' in str(_report(scout=scan)['rows'])


@pytest.mark.parametrize('change', [dict(changed=['PRIVATE']), dict(invalid=1)])
def test_invalidated_version(scan, change):
    report = _report(scout=scan | change)
    assert '个股事前研究 0 只' in report['summary'] and '不计入事前进度' in str(report['gaps'])
    assert '量能上升' not in str(report)


@pytest.mark.parametrize('change', [dict(ended=DAY + 'T21:38:00+08:00'), dict(day=TARGET),
                                    dict(started=DAY + 'T15:29:00+08:00'), dict(status='过时返回'),
                                    dict(status='回执字段或引用不符'), dict(packet={}), dict(version='b' * 64)])
def test_invalid_history_never_counts_even_with_progress_flags(scan, change):
    for event in scan['states'][CODE]['history']:
        event.update(change)
        event['answer']['finding'] = 'PRIVATE'
    report = _report(scout=scan)
    assert '个股事前研究 0 只' in report['summary']
    assert '无可核事前研究回执' in str(report['rows'])


def test_replay_preview_and_late_notes(scan):
    scan.update(mode='replay', at=TARGET + 'T09:00:00+08:00')
    for event in scan['states'][CODE]['history']:
        event.update(started=TARGET + 'T09:01:00+08:00', ended=TARGET + 'T09:02:00+08:00')
    note = dict(day=DAY, recorded=TARGET + 'T08:00:00+08:00', name='样本', code=CODE, facts=['PRIVATE'],
                finding='回顾结论', counter='现金流为负', verify='核对报表', analyst='PRIVATE')
    report = _report(scout=scan, older=[dict(scan, mode='preview')], reviews=[note, dict(note, day=TARGET),
                     dict(note, recorded=DAY + 'T18:00:00+08:00'), dict(note, code='PRIVATE')])
    assert all(s in report['summary'] for s in ('事后重演', '个股事前研究 0 只', '事后个股回顾 1 份', '去重后有 1 只'))
    assert '回顾结论' in str(report['rows']) and '现金流为负' in str(report['rows'])
    assert '量能上升' in str(report['rows']) and f'data/scout-reviews/{DAY}/' in str(report['sources'])


@pytest.mark.parametrize('day,item', [(None, {}), ('2026-02-30', {}), ('2026-12-19', {}), (DAY, None),
                                      (DAY, {'target': '2026-12-18'}), (DAY, {})])
def test_no_valid_input(day, item):
    report = study_trace.build(day, item)
    assert report['gaps'] and not report['rows'] and not report['sources']
    json.dumps(report, allow_nan=False)


def test_malformed_nested_values(scan):
    scan.update(states={CODE: None}, tracking={'stocks': []}, missed=True)
    scan['candidates'].extend([None, dict(scan['candidates'][0], code='PRIVATE')])
    report = _report(scout=scan, older=[{'mode': []}, 5], reviews=[True, None], invalid=float('nan'),
                     runs=[None, {'facts': ['PRIVATE']}])
    assert '个股事前研究 0 只' in report['summary'] and '缺后续行情记录' in str(report['rows'])
