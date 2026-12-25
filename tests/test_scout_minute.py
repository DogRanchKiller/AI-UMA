import json
from datetime import date, datetime, timedelta

import pytest

from ashare import (daily, minute, paths, radar, scout_archive as store, scout_eligibility as gate,
                    scout_minute, scout_pipeline, trend_research)
from test_minute import quote
from test_scout_independent import A, B, C, DAY, TARGET, market
from test_scout_pipeline import sealed
from test_sources import qq


def _open(clock, codes, hm='09:34'):
    clock[0] = datetime.fromisoformat(f'{TARGET}T{hm}:15+08:00')
    daily._write_text('list,code,name\n'+''.join(f'first,{c},乙\n' for c in codes),
                      paths.day_dir(TARGET)/'auction_picks.csv')
    return paths.DATA/'minute'/TARGET


def _capture(clock, qq, hm):
    clock[0] = datetime.fromisoformat(f'{TARGET}T{hm}:15+08:00')
    qq[0].append((200, quote(A, hm, stamp=clock[0].strftime('%Y%m%d%H%M08'), preclose=10,
                             up=11, ask=10.01, ask_vol=3)))
    assert '已采集' in minute.capture(clock=lambda: clock[0])


def test_authorized_scan_to_live_notice_with_expiry(sealed, qq, monkeypatch):
    from ashare import ai_relay, decision_feed
    grant, calls, _, clock = sealed
    policy = dict(allow_cost=True, risk_review=True, models={'Birch':'甲模型', 'Maple':'乙模型'},
                  relay='example.com', group='测评')
    daily._write_text(json.dumps(policy), paths.HOME/'scout-approvals/market.json')
    (paths.HOME/'notify_enabled').touch()
    monkeypatch.setattr(ai_relay, 'settings', lambda *, reviewer, scout: dict(model=policy['models'][reviewer]))
    decision_feed._seal_scan(DAY, print, {})
    assert not calls and not (paths.HOME/'scout-approvals'/grant['version']/'grants.json').exists()
    clock[0] = clock[0].replace(hour=20, minute=47)
    decision_feed._seal_scan(DAY, print, {})
    decision_feed._seal_scan(DAY, print, {})
    assert [r for r, _ in calls] == ['Birch', 'Maple']
    folder = _open(clock, [B])
    _capture(clock, qq, '09:34')
    slot = clock[0].replace(second=0)
    notice = scout_minute.notice(slot)
    assert notice and A[2:] in notice['report'][2][0][0]
    assert '一手情景' in notice['report'][2][4][1]
    clock[0] += timedelta(minutes=1)
    assert scout_minute.notice(slot) is None
    clock[0] -= timedelta(minutes=1)
    path = folder/'slots/0934.json'
    doc = json.loads(path.read_bytes())
    doc['rows'][A]['ask'] = 10.02
    path.write_bytes(store._encode(doc))
    assert scout_minute.notice(slot) is None


def test_independent_capture_to_approved_plan_and_expiry(sealed, qq):
    grant, calls, _, clock = sealed
    version = grant['version']
    scout_pipeline.review(DAY, grants={A: grant})
    folder = _open(clock, [B])
    _capture(clock, qq, '09:34')
    plan = json.loads((folder/'plan.json').read_bytes())
    assert plan['codes'] == [B, A] and plan['extra'] == 0
    assert plan['scout'] == dict(day=DAY, version=version, existing=[], added=[A], skipped=[])
    assert '缺本机' in scout_minute.read(DAY, version)['reasons'][0]
    assert not list(gate._plan_dir(store.first_seal(DAY)).glob('*.json'))
    draft = scout_pipeline.plan(DAY)['drafts'][A]
    check = draft | dict(fee=530, stop=960, monitor=True, until=TARGET+'T09:36:20+08:00',
                         risk=dict(passed=True, reviewer='专人', basis='核对盘口和成本'))
    assert scout_pipeline.plan(DAY, checks={A: check})['digest']
    _open(clock, [C])
    _capture(clock, qq, '09:35')
    value = scout_minute.read(DAY, version)
    assert not value['reasons'] and value['plans'][A]['reasons'] == []
    assert value['prices'] == {A: 1000} and value['refresh'] == TARGET+'T09:37:00+08:00'
    assert not scout_minute.read(DAY, '0'*64)['plans']
    assert '已留档' in minute.capture(clock=lambda: clock[0])
    assert len(calls) == 2 and qq[1] == [[B, A], [B, A]]
    clock[0] += timedelta(seconds=65)
    assert scout_minute.read(DAY, version)['plans'][A]['reasons'] == ['市场计划已过期']
    clock[0] += timedelta(seconds=40)
    assert not scout_minute.read(DAY, version)['plans']


@pytest.mark.parametrize('count', [0, 59, 60, 61])
def test_no_extra_batch_and_no_rebuilt_candidates(market, qq, count):
    discovery, clock = market
    store.freeze(DAY, 'seal', discovery=discovery)
    fixed = [f'sh600{i:03d}' for i in range(100, 100+count)]
    folder = _open(clock, fixed)
    if not fixed:
        daily._write_text(f'code,name\n{B},乙\n', paths.day_dir(TARGET)/'auction.csv')
        daily._write_text(f'code,name\n{A},甲\n', paths.DATA/'info.csv')
    assert minute._plan(date.fromisoformat(TARGET))['codes'] == fixed
    if count:
        qq[0].extend([(200, '')] * (2 if count == 61 else 1))
        minute.capture(clock=lambda: clock[0])
        assert len(qq[1]) == (2 if count == 61 else 1)
    else:
        minute._plan(clock[0].date(), scheduled=clock[0])
    plan = json.loads((folder/'plan.json').read_bytes())
    assert plan['codes'] == fixed + ([A] if count in (59, 61) else [])
    assert plan['scout']['skipped'] == ([A] if count in (0, 60) else [])


def test_rotation_keeps_original_tail_and_research_follows_formal_jobs(market, qq, monkeypatch):
    discovery, clock = market
    store.freeze(DAY, 'seal', discovery=discovery)
    folder = _open(clock, [B], '09:30')
    others = [f'sh600{i:03d}' for i in range(100, 220)]
    daily._write_text('code,name\n'+''.join(f'{c},甲\n' for c in [A, *others]), paths.DATA/'info.csv')
    events = []
    monkeypatch.setattr(radar, '_history', lambda *_: ({}, DAY))
    monkeypatch.setattr(radar, 'update', lambda *_: events.append('轮巡'))
    monkeypatch.setattr(trend_research, 'intraday', lambda *_: events.append('趋势'))

    def failed(*args):
        events.append('资格')
        raise OSError('隔离验证')

    monkeypatch.setattr(scout_minute, 'publish', failed)
    for hm, groups in [('09:30', [[B, A], others[:60], others[60:119]]), ('09:31', [[B, A], others[119:]])]:
        for group in groups:
            qq[0].append((200, ''.join(quote(c, hm, stamp='20261224'+hm.replace(':', '')+'08') for c in group)))
    for _ in range(2):
        assert '已采集' in minute.capture(clock=lambda: clock[0])
        clock[0] += timedelta(minutes=1)
    assert events == ['轮巡', '趋势', '资格', '轮巡', '资格']
    assert qq[1] == [[B, A], others[:60], others[60:119], [B, A], others[119:]]
    assert (folder/'slots/0931.json').is_file() and '资格未更新' in (folder.parent/'error.log').read_text('utf8')


@pytest.mark.parametrize('case', ['replay', 'changed', 'name', 'duplicate', 'disabled'])
def test_first_capture_source_checks(market, qq, case):
    discovery, clock = market
    if case != 'replay':
        store.freeze(DAY, 'seal', discovery=discovery)
    folder = _open(clock, [B])
    if case == 'replay':
        store.freeze(DAY, 'replay')
    elif case == 'changed':
        daily._write_text('{}', paths.day_dir(DAY)/'summary.json')
    elif case == 'name':
        daily._write_text(f'code,name\n{A},ST甲\n', paths.day_dir(TARGET)/'auction.csv')
    elif case == 'duplicate':
        daily._write_text(A, folder.parent/'watch.txt')
    else:
        (paths.HOME/'research_jobs_enabled').unlink()
    _capture(clock, qq, '09:34')
    assert qq[1] == ([[A, B]] if case == 'duplicate' else [[B]])
    snapshot = folder/'scout-eligibility.json'
    if case == 'disabled':
        assert not snapshot.exists()
    else:
        assert not json.loads(snapshot.read_bytes())['eligibility']['plans']


def test_backfilled_risk_and_intermediate_quote_cannot_qualify(sealed, qq):
    grant, _, _, clock = sealed
    scout_pipeline.review(DAY, grants={A: grant})
    folder = _open(clock, [B])
    _capture(clock, qq, '09:34')
    draft = scout_pipeline.plan(DAY)['drafts'][A]
    risk = dict(passed=True, reviewer='复核人', basis='核对盘口')
    check = draft | dict(fee=530, stop=960, monitor=True, until=TARGET+'T09:45:00+08:00', risk=risk)
    approval = paths.HOME/'scout-approvals'/grant['version']/'20261224-0934.json'
    daily._write_text(json.dumps({A: check | {'backfilled': True}}), approval)
    scout_minute.publish(json.loads((folder/'plan.json').read_bytes()), clock[0].replace(second=0))
    assert '自动补写' in scout_minute.read(DAY, grant['version'])['reasons'][0]
    assert not list(gate._plan_dir(store.first_seal(DAY)).glob('*.json'))
    assert 'digest' not in scout_pipeline.plan(DAY, checks={A: check | {'risk': risk | {'source': '自动补写'}}})
    assert scout_pipeline.plan(DAY, checks={A: check})['digest']
    _capture(clock, qq, '09:35')
    file = folder/'slots/0935.json'
    file.write_bytes(store._encode(json.loads(file.read_bytes()) | {'backfilled': True}))
    _capture(clock, qq, '09:36')
    value = scout_minute.read(DAY, grant['version'])
    assert '自动补写' in value['plans'][A]['reasons'][0]
