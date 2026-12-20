from datetime import datetime, timedelta
from hashlib import sha256
import json

import pytest

from ashare import ai_relay, evo_research, evo_store, evolution, paths, research_followup, scout_archive
from ashare.duel import _digest


DAY = '2026-12-18'
NEXT = '2026-12-21'
NOW = datetime(2026, 12, 21, 9, tzinfo=evo_store.BJ)


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(paths, 'DAILY', tmp_path / 'daily')
    monkeypatch.setattr(paths, 'REPORTS', tmp_path / 'reports')
    monkeypatch.setattr(scout_archive, '_now', lambda: NOW)
    monkeypatch.setattr(ai_relay, 'settings', lambda: pytest.fail('不应读取模型配置'))
    monkeypatch.setattr(ai_relay, 'ask', lambda *a: pytest.fail('不应调用模型'))


def test_preopen_separates_missing_and_expired():
    good = dict(code='600001', name='样本', missing=[], trend='横盘', evidence=['观察'], close=11, low=10, high=12)
    packet = dict(day=NEXT, source=DAY, market='样本', candidates=[good, dict(good, code='000001', missing=['公告'])])
    check = research_followup.check_preopen
    result = check(packet, NOW)
    assert result['codes'] == ['600001'] and result['missing'] == ['000001']
    assert not check(packet, NOW.replace(minute=25))['codes']
    assert not check(dict(packet, source='2026-12-17'), NOW)['codes']
    assert not check(dict(packet, candidates=[good, dict(good, name='ST 风险')]), NOW)['codes']
    assert check(dict(packet, candidates=[]), NOW)['status'] == '程序未选出候选'


def test_scout_counts_bound_study_and_independent_review_only():
    code = 'sh600001'
    stock = dict(groups=['趋势'], industry='制造', bar_ok=True, current_industry=True, net=0, pm=0)
    scan = dict(day=DAY, universe={code: stock, 'sh600002': dict(stock, groups=[])}, lists_ok=True,
                industries=[], candidates=[dict(code=code, group='趋势', reason='横盘', risk='转弱')],
                gaps=[], flow_source='样本')
    data = dict(schema=1, day=DAY, target=NEXT, mode='seal', at=DAY+'T16:00:00+08:00', sources={}, scan=scan,
                companies={code: dict(missing=[])}, company_issue='')
    raw = scout_archive._encode(data)
    version = sha256(raw).hexdigest()
    folder = paths.DATA / 'scout' / DAY / version
    folder.mkdir(parents=True)
    (folder / 'scan.json').write_bytes(raw)
    data = scout_archive.load(DAY, version)
    payload = scout_archive.packet(data, code)
    def add(role, model, status='已返回'):
        answer = dict(code=code, day=DAY, version=version, finding='可核', counter='待查', verify='复核',
                      quote='转弱', verdict='继续研究')
        scout_archive._append(data, dict(code=code, day=DAY, version=version, role=role, model=model,
            started=DAY+'T17:00:00+08:00', ended=DAY+'T17:00:01+08:00', status=status, answer=answer,
            packet=payload, instruction=scout_archive.ROLES[role] + scout_archive.FORMAT))
    def read():
        return research_followup.snapshot(NOW)['scout']
    assert (read()['scanned'], read()['candidates'], read()['studied']) == (2, 1, 0)
    add('study', 'A', '模型调用失败')
    assert read()['failed'] == 1 and not read()['studied']
    add('study', 'A')
    add('review', 'a')
    add('review', ' Ａ ')
    assert read()['studied'] == 1 and not read()['independent'] and not read()['ready']
    add('review', 'B')
    assert read()['independent'] == read()['ready'] == 1
    (folder / 'event-bad.json').write_bytes(b'{}')
    assert read() is None


@pytest.fixture
def records(monkeypatch):
    from ashare import forward_daily
    root = paths.DATA / 'research/evo-r21'
    (root / 'forward').mkdir(parents=True)
    registration = json.dumps(dict(at=DAY+'T15:00:00+08:00')).encode()
    (root / 'registration.json').write_bytes(registration)
    lock = {r'data\research\evo-r21\registration.json': sha256(registration).hexdigest()}
    (root / 'lock.json').write_text(json.dumps(lock), 'utf8')
    original = dict(code='sh600001', key='E1', accepted=[], reason='宽度不足', peer_missing=True)
    picks = [original, dict(original, code='sh600002', accepted=['甲'], reason='条件满足'),
             dict(original, code='sh600003'), dict(original, code='sh600004')]
    decision = dict(signal=DAY, code='sh600002', key='E1', action='放弃', reason='持仓占用')
    first = dict(day=DAY, next_day=NEXT, at=DAY+'T16:00:00+08:00', previous=_digest(lock), observed=0,
                 timely=True, skipped=[], candidates=picks, accounts={'甲': dict(decisions=[decision])}, tracked=[])
    tracked = [dict(signal=DAY, day=NEXT, code=c['code'], key='E1', accepted=c['accepted'], horizon=1,
                    change=v, status='可核' if v is not None else '停牌') for c, v in zip(picks, [3, -2, -1, None])]
    second = dict(first, day=NEXT, next_day='2026-12-22', at=NEXT+'T16:00:00+08:00', observed=1,
                  candidates=[], tracked=tracked, previous=_digest(first))
    monkeypatch.setattr(forward_daily, 'VERSION', _digest(lock))
    monkeypatch.setattr(forward_daily, 'FIRST', _digest(first))
    for row in (first, second):
        (root / 'forward' / (row['day']+'.json')).write_text(json.dumps(dict(row, digest=_digest(row))), 'utf8')
    return root


def test_forward_points_keep_original_reason_and_counterexamples(records):
    before = research_followup.snapshot(NOW)
    assert before['forward']['checked'] == 0 and before['forward']['omitted'] == 3
    assert before['forward']['declined'] == 1 and before['forward']['peer_missing'] == 4
    assert all(c['kind'] == '策略' for c in before['cases'])
    after = research_followup.snapshot(NOW.replace(hour=17))
    f = after['forward']
    assert (f['checked'], f['missing'], f['missed'], f['lost'], f['counter']) == (3, 1, 1, 1, 1)
    assert sum('持仓占用' in c['detail'] for c in after['cases']) == 1
    assert any('宽度不足' in c['detail'] and '+3.00%' in c['detail'] for c in after['cases'] if c['kind'] == '遗漏')
    assert not any('sh600004' in c['title'] and c['kind'] == '遗漏' for c in after['cases'])
    file = records / 'forward' / (DAY+'.json')
    file.write_bytes(file.read_bytes().replace(b'sh600001', b'sh600005'))
    bad = research_followup.snapshot(NOW.replace(hour=17))
    assert bad['forward'] is None and not bad['cases'] and any('封存链' in gap for gap in bad['gaps'])


def test_daily_refresh_and_local_task_never_schedule_paid_work(records):
    book = evo_store.Book()
    report = evolution.refresh(book, NOW, '盘前')
    evolution.refresh(book, NOW+timedelta(minutes=1), '盘前')
    book = evo_store.Book()
    assert report['followup']['forward']['omitted'] == 3
    assert len([c for c in book.cases.values() if 'R21' in c['title']]) == 4
    assert len([k for k in report['tasks'] if book.tasks[k].get('local_only')]) == 1
    assert not book.versions and not report['selected']
    report = book.reports[NEXT]
    report['close'] = NEXT
    assert not evo_research.packet(book)['topics']
    evo_research.automatic(book, NOW.replace(hour=18))
    assert not evo_research.activity(book, NOW.replace(hour=18))['attempted']
    for i in range(6):
        book.remember(dict(kind='环境', title=str(i), detail='模拟市场观察'*16, source='daily'), NEXT)
    for kind in ('失败', '遗漏'):
        book.remember(dict(kind=kind, title=kind, detail='名单次日反例', source='data/daily/'+NEXT+'/market.csv'), NEXT)
    packet = evo_research.packet(book)
    assert len(packet['cases']) <= 6 and {c['kind'] for c in packet['cases']} >= {'失败', '遗漏', '策略'}
    assert '持仓占用' not in str(packet) and 'R21 程序观察' in str(packet)


def test_activity_separates_imports_automatic_failure_and_model_results():
    book = evo_store.Book()
    book.save(NOW, '外部导入', ['导入'], via='外部导入', result={'passed': True})
    book.save(NOW, '研究失败', ['调用未完成'], via='已配置中转', automatic=True)
    book.save(NOW, '独立复核', ['否决'], via='已配置中转', result={'passed': False})
    book.save(NOW + timedelta(hours=1), '策略研发', ['尚未发生'], via='已配置中转', result={'topic': 'X'})
    activity = evo_research.activity(evo_store.Book(), NOW)
    assert activity['attempted'] and activity['failed'] == activity['imported'] == activity['reviewed'] == 1
    assert not activity['proposed']


def test_automatic_prefers_independent_review_before_proposal(monkeypatch):
    book = evo_store.Book()
    book.reports[NEXT] = dict(day=NEXT, close=NEXT, tags=[], summary=[])
    book.observe(dict(title='已有课题', area=3, priority=2, detail='研究', source='daily'), NEXT)
    for owner in (' Ａ ', 'B'):
        book.versions[owner] = dict(level=4, owner=owner, origin='已配置中转', version=owner, review=None)
    calls = []
    monkeypatch.setattr(ai_relay, 'settings', lambda: dict(model='a'))
    monkeypatch.setattr(evo_research, 'research', lambda b, n, args, automatic: calls.append((args, automatic)))
    evo_research.automatic(book, NOW)
    assert not calls
    evo_research.automatic(book, NOW.replace(hour=18))
    assert len(calls) == 1 and calls[0][1]
    assert calls[0][0].action == 'review' and calls[0][0].version == 'B'
