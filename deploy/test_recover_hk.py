import json
import shutil

import pytest

from ashare import decision_auto, paths
from deploy import recover_hk as recovery


DAY = '2026-12-17'
NEXT = '2026-12-18'


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding='utf-8')


@pytest.fixture
def settled(tmp_path):
    root = tmp_path/'decision/D1'
    order = dict(code='sh600000', action='建仓', qty=100, method='测试', reason='测试依据', low=1000, high=1050)
    plan = dict(day='2026-12-16', target=DAY, sealed='2026-12-16T20:00:00+08:00',
                version=2, rows=[order])
    fee = decision_auto.fees(100000)
    cash = decision_auto.CAPITAL - 100000 - fee
    trade = dict(code=order['code'], action=order['action'], qty=100, method=order['method'],
                 trigger=order['reason'], opening=1000, price=1000, fee=fee)
    account = dict(cash=cash, positions={'sh600000':dict(qty=100, mark=1010, cost=100000+fee)})
    book = dict(day=DAY, account=account, equity=cash+101000, realized=0, planned=True, trades=[trade])
    write(root/'plans'/f'{DAY}.json', plan)
    write(root/'plans'/f'{NEXT}.json', dict(plan, day=DAY, target=NEXT, sealed=DAY+'T20:00:00+08:00'))
    write(root/'book'/f'{DAY}.json', book)
    return tmp_path, book, plan


def test_d1_settlement_and_pending_are_read_only(settled):
    data, book, _ = settled
    before = {p:p.read_bytes() for p in data.rglob('*.json')}
    assert recovery.check_d1(data, DAY) == dict(through=DAY, days=1, positions=1,
                                                equity_cents=book['equity'], pending=[NEXT])
    assert before == {p:p.read_bytes() for p in data.rglob('*.json')}
    with pytest.raises(ValueError):
        recovery.check_d1(data, NEXT)
    assert recovery.check_d1(data, NEXT, retired=True)['through'] == DAY


@pytest.mark.parametrize('issue', ['day', 'equity', 'position', 'cash', 'missing_plan', 'changed_plan', 'sealed', 'range'])
def test_bad_settlement_evidence(settled, issue):
    data, book, plan = settled
    root = data/'decision/D1'
    if issue == 'missing_plan':
        (root/'plans'/f'{DAY}.json').unlink()
    elif issue == 'changed_plan':
        plan['rows'][0]['qty'] += 100
    elif issue == 'range':
        plan['rows'][0].update(low=1100, high=1200)
    elif issue == 'sealed':
        plan['sealed'] = DAY+'T09:30:00+08:00'
    elif issue == 'day':
        book['day'] = NEXT
    elif issue == 'cash':
        book['account']['cash'] += 1
    elif issue == 'position':
        book['account']['positions']['sh600000']['qty'] += 1
        book['equity'] += 1010
    else:
        book['equity'] += 1
    if issue != 'missing_plan':
        write(root/'plans'/f'{DAY}.json', plan)
    write(root/'book'/f'{DAY}.json', book)
    with pytest.raises(ValueError):
        recovery.check_d1(data, DAY)


def test_retired_evidence_only(tmp_path, monkeypatch, capsys):
    home = tmp_path/'previous'
    monkeypatch.setattr(paths, 'HOME', home)
    monkeypatch.setattr(paths, 'DATA', home/'data')
    monkeypatch.setattr(paths, 'DAILY', home/'data/daily')
    write(home/'data/minute'/NEXT/'receipt.json', {})
    recovery.check_home()
    report = json.loads(capsys.readouterr().out)
    assert report['day'] is None
    assert all(report[k]['through'] is None for k in ('A1', 'A2', 'D1'))
    assert recovery.check_d1(home/'data', DAY)['days'] == 0


def test_restore_paused_evidence_without_advancing_d1(settled):
    data, _, _ = settled
    root = data/'restore'
    for name in ('state', 'previous'):
        shutil.copytree(data/'decision', root/name/'data/decision')
    home = root/'state'
    write(root/'handover.reference.json', dict(last=DAY,paused_sessions=[NEXT]))
    plan = home/'data/decision/D1/plans'/f'{NEXT}.json'
    item = json.loads(plan.read_bytes())
    item['sealed'] = DAY+'T21:00:00+08:00'
    write(plan, item)
    result = recovery.restored_d1(home, '2026-12-23')
    assert result['through'] == DAY and result['pending'] == [NEXT] and result['paused_since'] == NEXT
    with pytest.raises(ValueError):
        recovery.check_d1(home/'data', '2026-12-23')
    item['rows'][0]['qty'] = 200
    write(plan, item)
    with pytest.raises(ValueError, match='暂停日委托'):
        recovery.restored_d1(home, '2026-12-23')
    write(home/'data/daily'/NEXT/'summary.json', {})
    with pytest.raises(ValueError, match='封存计划'):
        recovery.restored_d1(home, '2026-12-23')


@pytest.mark.parametrize('name', ['state/research_jobs_enabled', 'previous/data/backup_enabled',
                                  'preopen/state/new_feature_enabled', 'continuation/publish_enabled'])
def test_reject_any_authorization(tmp_path, name):
    flag = tmp_path/name
    flag.parent.mkdir(parents=True)
    flag.touch()
    with pytest.raises(ValueError, match='授权开关'):
        recovery.check_disabled(tmp_path)
