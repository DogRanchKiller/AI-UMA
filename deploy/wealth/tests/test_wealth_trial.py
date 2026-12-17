import pytest

from ashare.wealth_trial import inbox, prerequisites


def test_dates_and_observation_are_independent():
    a = dict(mode='live', day='2026-12-17', receipt='checked', forward_eligible=False)
    assert prerequisites(a, a['day'], book_checked=True) == ['观察批次不计前向成绩']
    assert '缺当日实采' in prerequisites(dict(a, forward_eligible=True), '2026-12-18')
    assert '行情时点或回执待核' in prerequisites(dict(a, issues=['future']), a['day'])


def test_outage_retraction_quiet_and_privacy():
    t = '2026-12-17T'
    def row(kind, at, **extra):
        return dict(kind=kind, at=t+at, id=at, until=t+'15:00', version=1, quantity=99887,
                    name='私人样例', body='不可外发', **extra)
    a = row('普通波动', '10:00')
    risk = row('风险变化', '10:01')
    events = [a,a,risk,risk,row('撤销','10:02',replaces='10:01'),row('例行','11:35'),row('主线变化','14:00')]
    failed = inbox(events,t+'12:00',failed=True)
    assert not failed['previews'] and len(failed['rows']) == 3
    assert failed['rows'][0]['merged'] == 1 and failed['rows'][-1]['status'] == '已撤销'
    assert all(word not in str(failed) for word in ('99887','私人样例','不可外发'))
    assert inbox(events,t+'12:00',quiet=True)['previews'] == ['撤销 · 请到消息中心核对。']
    assert not inbox(events,t+'15:00')['previews']
    assert not inbox([row('例行','11:35',ready=False)],t+'11:36')['previews']
    with pytest.raises(ValueError):
        inbox([row('外部自由文本','10:00')],t+'10:01')


def test_recovery_keeps_history_and_only_retries_valid_new_changes():
    t = '2026-12-17T'
    def event(at, kind, until='18:00', **fields):
        return dict(at=t+at, id=at, kind=kind, version=3, until=t+until, **fields)
    events = [event('11:35','例行'),event('11:36','风险变化')]
    quiet = inbox(events,t+'11:36',quiet=True)
    assert quiet['previews'] == ['风险变化 · 请到消息中心核对。']
    events += [event('11:37','持续故障','11:40'),event('11:38','主线变化'),event('11:39','计划失效')]
    down = inbox(events,t+'11:39',previous=quiet['rows'],failed=True)
    assert down['previews'] == []
    events.append(event('11:40','撤销',replaces='11:39'))
    up = inbox(events*2,t+'11:40',previous=down['rows'])
    assert up['previews'] == ['主线变化 · 请到消息中心核对。','撤销 · 请到消息中心核对。']
    assert [r['status'] for r in up['rows']] == ['仅预览','已撤销','仅预览','已过期','已预览','静默']
    assert up['rows'][2]['failed_at']==t+'11:39'
    assert not inbox(events,t+'11:41',previous=up['rows'])['previews']


def test_same_times_on_different_days_and_data_ready():
    events = [dict(id='close',at=f'2026-12-{d}T16:30',kind='例行',until=f'2026-12-{d}T18:00',
                   version=10,ready=d==17) for d in (17,18)]
    events.append(dict(events[1],kind='日终修订',id='update',at='2026-12-18T16:45',ready=True,replaces='close'))
    first = inbox(events,'2026-12-18T16:31')
    assert not first['previews']
    events[1]['ready'] = True
    updated = inbox(events,'2026-12-18T16:46',previous=first['rows'])
    assert updated['previews'] == ['日终修订 · 请到消息中心核对。']
    assert [r['status'] for r in updated['rows']] == ['仅预览','已替代','已过期']
