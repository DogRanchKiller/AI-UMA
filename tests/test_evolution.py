from argparse import Namespace
from datetime import datetime, timedelta
import json

import pytest

from ashare import (ai_relay, daily, evo_governance, evo_research, evo_store, evo_trials,
                    evolution, online, paths, web_evolution)


NOW = datetime(2026, 12, 17, 18, tzinfo=evo_store.BJ)
DAY = str(NOW.date())


@pytest.fixture
def book(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(paths, 'DAILY', tmp_path/'daily')
    monkeypatch.setattr(paths, 'REPORTS', tmp_path/'reports')
    monkeypatch.setattr(paths, 'private_jobs', lambda: True)
    evo_trials.refresh()
    b = evo_store.Book()
    task = b.observe(dict(area=3, title='遗漏回看', priority=2, detail='同条件比较', source='daily'), DAY)
    b.reports[DAY] = dict(day=DAY, close=DAY, tags=['普涨'], summary=['市场观察'], scores={},
                          gaps=[], models=[], tasks=[task], blocked=True, selected=[])
    b.save(NOW, '收盘', ['生成日报'])
    return b


def _register(book):
    key = evolution._register(book, evo_trials.templates([])[0], book.reports[DAY], '作者', NOW, [])
    evolution._advance(book, book.reports[DAY], NOW, [])
    return book.versions[key]


def test_replay_disallows_rewrites_and_corruption(book):
    assert not book.save(NOW, '收盘', [])
    other = evo_store.Book()
    book.save(NOW, '晚间', ['顺序封存'])
    with pytest.raises(FileExistsError):
        other.save(NOW, '晚间', ['重复批次'])
    with pytest.raises(ValueError, match='过去'):
        book.save(NOW-timedelta(seconds=1), '晚间', ['回填'])
    assert evo_store.Book().head == book.head
    path = book.folder/'00000001.json'
    path.write_text(path.read_text('utf8').replace('生成日报', '改写日报'), 'utf8')
    with pytest.raises(ValueError, match='损坏'):
        evo_store.Book()


def test_reports_only_refuses_writes_and_account_missing_blocks(book):
    token = daily.reports_only.set(True)
    try:
        with pytest.raises(ValueError, match='研究写入'), evo_store.writer():
            pytest.fail('纯刷新不应写账')
    finally:
        daily.reports_only.reset(token)
    assert evolution._account(NOW)[1:]==(True, [])
    folder = paths.DATA/'trading/events'
    folder.mkdir(parents=True)
    (folder/'000000001.json').write_text('{', 'utf8')
    _, blocked, issues = evolution._account(NOW)
    assert blocked and issues[0]['priority'] == 0


def test_reopen_only_for_changed_evidence(book):
    task = book.queue()[0]
    finding = {k:task[k] for k in ('title','area','priority','source','detail')}
    assert book.conclude(task['id'], NOW, False, '未通过对照', '原档')
    book.observe(finding, DAY)
    assert not book.queue()
    book.observe(dict(finding, detail='追加独立样本'), '2026-12-18')
    assert book.queue()[0]['days'] == 2 and book.queue()[0]['status'] == '待复查'
    assert book.queue()[0]['history'][0]['note'] == '未通过对照'


def test_research_once_and_independent_review(book, monkeypatch):
    calls = []
    def reply(instruction, request):
        calls.append(request)
        return dict(topic=request['topics'][0]['id'], counter='对照不通过则否定', spec=evo_trials.templates([])[0])
    monkeypatch.setattr(ai_relay, 'settings', lambda: {'model':'review-A'})
    monkeypatch.setattr(ai_relay, 'ask', reply)
    evo_research.automatic(book, NOW)
    b = evo_store.Book()
    evo_research.automatic(b, NOW)
    assert len(calls) == 1 and b.queue()[0]['status'] == '验证中'
    key = next(iter(b.versions))
    with pytest.raises(ValueError, match='独立模型'):
        evo_research.research(b, NOW, Namespace(action='review', version=key))
    packet = evo_research.packet(b, key)
    outcome = dict(passed=True, reason='外部意见')
    evo_research._receive(b, NOW, packet, outcome, '其他', False, [])
    assert not b.versions[key]['review'] and b.versions[key]['opinion']['passed']
    with pytest.raises(ValueError, match='授权不足'):
        evo_research.control(b, NOW, 'limit', key, '不满足')
    with pytest.raises(ValueError, match='变化'):
        evo_research._receive(b, NOW, calls[0], outcome, '其他', False, [])


def test_failed_model_rolls_back_and_records_attempt(book, monkeypatch):
    monkeypatch.setattr(ai_relay, 'settings', lambda: {'model':'A'})
    monkeypatch.setattr(ai_relay, 'ask', lambda *args: {'action':'修改预算'})
    with pytest.raises(ValueError, match='格式'):
        evo_research.automatic(book, NOW)
    b = evo_store.Book()
    evo_research.automatic(b, NOW)
    assert not b.versions and len(b.log) == 2 and b.log[-1]['phase'] == '研究失败'
    assert b.queue()[0]['status'] == '待研究'


def _samples(offset, count):
    return [dict(n=1, start=str(NOW.date()+timedelta(days=i)), end=str(NOW.date()+timedelta(days=i)),
                 net=1, base=.1, market=.2, drawdown=0, stress=.5, nav=[1.01]) for i in range(offset, offset+count)]


def test_previously_seen_holdout_never_advances_and_controls_require_two_steps(book):
    v = _register(book)
    key = v['version']
    future = NOW + timedelta(days=50)
    day = str(future.date())
    v.update(training=_samples(-60, 60), holdout=dict(n=20, net=100))
    assert evo_governance.assess(v, day)['level'] == 2
    v['independent'] = _samples(0, 20)
    assert evo_governance.assess(v, day)['level'] == 2
    v.update(independent=_samples(1, 20), forward=_samples(20, 20))
    assert evo_governance.assess(v, day)['level'] == 3
    v['forward'] = _samples(21, 20)
    assert evo_governance.assess(v, day)['level'] == 4
    book.reports[day] = dict(book.reports[DAY], day=day)
    v['review'] = dict(version=key, passed=True, at=day, reviewer='另一模型', reason='已核对', trusted=True,
                       samples=evo_governance.evidence(v))
    v['forward'][-1]['stress'] = .4
    assert not evo_governance.assess(v, day)['reviewed']
    v['forward'][-1]['stress'] = .5
    with pytest.raises(ValueError):
        evo_research.control(book, future, 'activate', key, '跳过限定')
    for cmd, level in [('limit',5), ('activate',6), ('pause',7), ('resume',4), ('retire',8)]:
        evo_research.control(book, future, cmd, key, '有据可查')
        assert v['level'] == level
    with pytest.raises(ValueError, match='已淘汰'):
        evo_research.control(book, future, 'resume', key, '无效操作')


def test_net_path_and_outlier():
    rows = _samples(1, 20)
    rows[0].update(net=80, nav=[1.8])
    rows[1].update(net=-5, nav=[.95])
    rows[2].update(net=-6, nav=[.94])
    rows[3].update(net=-9, nav=[.91])
    summary = evo_governance._summary(rows)
    assert summary['loss_streak'] == 3 and summary['drawdown'] == pytest.approx(18.737)
    assert summary['net'] > 0 > summary['trimmed']


def test_losing_settlement_disables_formal_candidate(book, monkeypatch):
    v = _register(book)
    pending = dict(day='2026-12-14', stage='forward', label='前向影子', codes=['sh600001'])
    v.update(registered='2026-10-01', training=_samples(-140, 60), independent=_samples(-70, 20),
             forward=_samples(-40, 20), pending=pending, active=True, limited=True, level=6)
    v['review'] = dict(version=v['version'], passed=True, at='2026-12-01', reviewer='复核', trusted=True,
                       reason='验证通过', samples=evo_governance.evidence(v))
    assert evo_governance.assess(v, DAY)['level'] == 6
    loss = dict(_samples(-3, 1)[0], end=DAY, nav=[1, .96], net=-4, stress=-5, drawdown=4)
    monkeypatch.setattr(evo_trials, 'settle', lambda *args: loss)
    report = dict(book.reports[DAY], blocked=False, selected=[v['version']])
    actions = []
    evolution._advance(book, report, NOW, actions)
    assert v['level'] == 7 and not v['active'] and not v['limited'] and not report['selected']
    assert v['review'] is None and not v['pending'] and '最新' in v['reason']
    assert 'L6 → L7' in actions[-1] and any(c['kind'] == '失败' for c in book.cases.values())


def test_completed_failed_independent_stage_retires_version(book):
    v = _register(book)
    v.update(registered='2026-10-01', training=_samples(-140, 60), independent=_samples(-70, 20))
    for row in v['independent']:
        row.update(net=-.1, nav=[.999])
    evolution._advance(book, book.reports[DAY], NOW, [])
    assert v['level'] == 8 and v['retired'] and '独立验证' in v['reason']
    with pytest.raises(ValueError, match='已淘汰'):
        evo_research.control(book, NOW, 'resume', v['version'], '不能恢复')


def test_new_sample_locked_once_never_reselected(book, monkeypatch):
    v = _register(book)
    tomorrow = NOW + timedelta(days=1)
    report = dict(book.reports[DAY], day='2026-12-18', close='2026-12-18')
    monkeypatch.setattr(evo_trials, 'evaluate', lambda *args: {'signals':['sh600001']})
    monkeypatch.setattr(evo_trials, 'groups', lambda *args: ['半导体'])
    evolution._advance(book, report, tomorrow, [])
    assert v['pending']['stage'] == 'training' and '相关产业链·算力' in v['groups']
    monkeypatch.setattr(evo_trials, 'evaluate', lambda *args: pytest.fail('不得重选'))
    evolution._advance(book, report, tomorrow, [])
    assert v['pending']['codes'] == ['sh600001'] and not report['selected']
    monkeypatch.setattr(evo_trials, 'settle', lambda *args: None)
    evolution._advance(book, dict(report, day='2026-12-21', close='2026-12-21'), NOW+timedelta(days=4), [])
    assert v['pending']['day'] == '2026-12-18' and not v['forward']


def test_local_answer_and_html_exclude_unprojected_data(book):
    _register(book)
    book.reports[DAY]['scores']['测试项'] = '</script><script>invalid()</script>'
    book.reports[DAY]['private'] = 'hidden-fixture'
    book.log[-1]['request'] = {'body':'hidden-fixture'}
    page = web_evolution.page(book)
    assert 'hidden-fixture' not in page and '<script>invalid()' not in page
    assert 'AI进化中心' not in online.RESEARCH_CHANNELS
    assert 'hidden-fixture' not in json.dumps(evo_research.packet(book))
    assert '无法判断' in web_evolution.answer(book, '收益有没有提高')
    assert '样本不足' in web_evolution.answer(book, 'S001-A')
    book.reports.clear()
    assert '尚无研究日报' in web_evolution.page(book)


def test_week_month_and_intraday(book):
    assert evolution.phase_at(NOW.replace(hour=9,minute=15)) == '盘前'
    assert evolution.phase_at(NOW.replace(hour=10)) == '盘中'
    assert evolution.phase_at(NOW.replace(hour=15)) == '收盘'
    actions = []
    periods = dict(evolution._periods(book, '2027-01-01', actions))
    assert '月检' in periods and any('上期 1 个记录日' in a for a in actions)
