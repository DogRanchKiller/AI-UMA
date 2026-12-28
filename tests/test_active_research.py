import json
from datetime import datetime

import pytest

from ashare import active_research as active, finance_packet, million_jobs, paths


DAY = '2026-12-25'
NOW = datetime.fromisoformat(DAY+'T20:15:00+08:00')
A, B = 'sh600000', 'sz000837'


@pytest.fixture
def sample(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(paths, 'DAILY', tmp_path/'daily')
    root = tmp_path/'ai_million'
    root.mkdir()
    book = dict(cash=100000000, positions={}, pending=[], days=[dict(day=DAY,equity=100000000)], trades=[])
    (root/'account.json').write_text(json.dumps(book))
    q = dict(name='公开股票', close=10, pct=0, volume=1200, collected_at=NOW.isoformat(), quote_source='腾讯',
             available_at=DAY+'T15:00:10+08:00', industry='过期行业', current_industry=False, net=98765432,
             origin='旧名单', research_themes=['未核方向'])
    scan = dict(universe={A:q, B:q.copy()}, day=DAY, flow_source='东财', gaps=[], at=NOW.isoformat(),
                research=dict(candidates=[dict(code=A, themes=[], evidence={})]))
    return finance_packet.bind(scan, NOW)


def pick(code):
    return dict(code=code, reason='观察收盘价', against='缺资金', low=990, high=1010,
                invalidation='放量跌破区间', refs=['profile','quote'])


@pytest.mark.parametrize('scenario', ['缺答','分歧','重叠','否决'])
def test_joint_same_public_packet(sample, scenario):
    from ashare import joint_research
    requests = []
    def respond(name, prompt, data, receipt):
        requests.append(data)
        if name=='Birch' and scenario=='缺答':
            raise OSError('超时')
        if name=='Maple':
            return dict(checks={code:dict(verdict='否决' if scenario=='否决' else '保留观察',
                        against='资金尚未更新', invalidation='跌破前低', refs=['quote']) for code in (A,B)})
        low = 990 if name=='Cedar' else 1011 if scenario=='分歧' else 995
        return dict(reason='有价格',ranked=[dict(pick(B),low=low,high=low+20)],excluded={A:'缺资金'})

    def review(prompt, data):
        panel, answer = joint_research.consult(data, {}, lambda:None, respond)
        assert not panel['verified'] and len(requests)==3 and all(x==data for x in requests)
        assert set(data)=={'day','stage','cutoff','version','stocks'}
        if scenario=='缺答':
            assert panel['status']=='缺答降级' and list(panel['decisions'][B]['opinions'])==['Cedar']
        return answer
    study = active.discover(sample,finance_packet.read(sample,NOW),review)
    if scenario=='重叠':
        assert [(r['code'],r['low'],r['high']) for r in study['ranked']]==[(B,995,1010)]
    else:
        assert not study['ranked'] and B in study['excluded']


def test_open_nomination_and_account_scope(sample):
    calls = []
    def ask(prompt, packet):
        calls.append(packet)
        if packet.get('stage') == '深研':
            assert set(packet['stocks']) == {A,B} and 'cash' not in packet and 'positions' not in packet
            assert not any(k in str(packet) for k in ('旧名单','过期行业','98765432','未核方向'))
            return dict(reason='有可比价格', ranked=[pick(B)], excluded={A:'缺乏经营支持'})
        assert list(packet['stocks']) == [B] and packet['research'][0]['refs'] == ['quote']
        assert packet['stocks'][B]['net'] is None and packet['stocks'][B]['industry'] is None
        return dict(reason='次日复核', plans=[dict(pick(B), action='买入', period='短期', qty=100,
                    check='10:30',stop=900, objective=1200, until='11:00')])
    result = million_jobs.research(sample, NOW, ask)
    assert result['reports'][0]['code'] == B and result['ranking']['choices'][0]['code'] == B
    saved = json.loads(next((paths.DATA/'ai_million/studies').rglob('*.json')).read_bytes())['study']
    assert saved['screen'] == dict(chosen=[A], added=[B], removed={A:'缺乏经营支持'}, moved={})
    assert saved['rule'] is None and len(calls) == 2
    assert million_jobs.research(sample, NOW, lambda *_:pytest.fail('不得重复请求')) == result


@pytest.mark.parametrize('empty', ['无合适机会','缺资料'])
def test_empty_requires_explicit_classification(sample, empty):
    result = million_jobs.research(sample, NOW, lambda *_:dict(reason='等待', ranked=[], empty=empty,
                                    excluded={A:'盈利待核',B:'估值待核'}))
    assert result['status'] == empty and result['ranking']['status'] == empty
    assert not result['reports'] and result['model'] == '隔离验证'


def test_no_prices_or_conflict_never_calls_model(sample):
    sample['universe'][A]['conflict'] = True
    sample['universe'][B].pop('collected_at')
    scan = finance_packet.bind(sample, NOW)
    result = million_jobs.research(scan, NOW, lambda *_:pytest.fail('没有可见行情'))
    assert result['status'] == '缺资料' and result['coverage']['submitted'] == 0
    assert result['ranking']['excluded'] == {A:'行情冲突待核', B:'缺可见收盘参考价'}


@pytest.mark.parametrize('bad', [dict(refs=['profile']),dict(refs=['flow']),dict(low=1100),dict(code='sh600001')])
def test_reject_invalid_decision_and_preserve_failure(sample, bad):
    with pytest.raises(ValueError, match='引用'):
        million_jobs.research(sample, NOW, lambda *_:dict(reason='样例',ranked=[dict(pick(B),**bad)],excluded={A:'待核'}))
    saved = json.loads(next((paths.DATA/'ai_million/studies').rglob('*.json')).read_bytes())
    assert saved['status']=='研究失败' and not list((paths.DATA/'ai_million/research').glob('*.json'))


def test_evidence_ties_bounded_and_resumed(sample):
    sample['universe'] = {f'sh60{i:04}':sample['universe'][A] for i in range(1237)}
    scan = finance_packet.bind(sample, NOW)
    submitted, reviews = [], []
    def ask(prompt, packet):
        if packet['stage']=='发现':
            assert len(packet['rows']) <= 192
            submitted.extend(r[0] for r in packet['rows'])
            return dict(reason='同类中保留一只', codes=[packet['rows'][-1][0]])
        reviews.append(packet['digest'] if 'digest' in packet else packet['version'])
        if len(reviews)==1:
            raise ValueError('明确失败')
        return dict(reason='无显著差异', ranked=[], empty='无合适机会', excluded=dict.fromkeys(packet['stocks'],'等待'))
    with pytest.raises(ValueError, match='明确失败'):
        million_jobs.research(scan, NOW, ask)
    result = million_jobs.research(scan, NOW, ask)
    assert submitted==sorted(scan['universe']) and len(reviews)==2 and reviews[0]==reviews[1]
    assert len(result['ranking']['excluded']) == 1237
