import json
from datetime import datetime
from pathlib import Path
import shutil
import sys
from types import SimpleNamespace

import pytest

from ashare import ai_million as ai, backup_store as store, cloud, decision_auto, paths
from deploy import recover_hk as recovery
from deploy.hk_book_proof import capture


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


@pytest.mark.parametrize('folder', ['paper', 'paper-a2', 'decision/D1'])
def test_reject_changed_locked_order_or_missing_pending_plan(tmp_path, monkeypatch, folder):
    home = tmp_path/'previous'
    data = home/'data'
    for key, value in dict(HOME=home, DATA=data, DAILY=data/'daily').items():
        monkeypatch.setattr(paths, key, value)
    path = data/folder/('plans' if folder=='decision/D1' else 'orders')/f'{NEXT}.json'
    write(path, dict(qty=100))
    proof = capture(data)
    write(home/'book-proof.json', proof)
    if folder=='decision/D1':
        path.unlink()
    else:
        write(path, dict(qty=200))
    with pytest.raises(ValueError, match='备份采集摘要'):
        recovery.check_home()
    write(home/'book-proof.json', capture(data))
    with pytest.raises(ValueError, match='独立停写摘要'):
        recovery.check_home(stopped_sha256=proof['accounts_sha256'])


def test_unproven_receipt_blocks_handover_but_preserves_history(tmp_path, monkeypatch, capsys):
    home = tmp_path/'previous'
    data = home/'data'
    for key, value in dict(HOME=home, DATA=data, DAILY=data/'daily').items():
        monkeypatch.setattr(paths, key, value)
    write(data/'paper/orders'/f'{DAY}.json', dict(order=dict(signal_day=DAY)))
    recovery.check_home()
    record = json.loads(capsys.readouterr().out)
    assert not record['stopped_verified'] and record['A1']['proof']['unproven']==[DAY]
    with pytest.raises(ValueError, match='回执未证'):
        recovery.check_home(stopped_sha256=record['accounts_sha256'])


def test_retired_evidence_only(tmp_path, monkeypatch, capsys):
    home = tmp_path/'previous'
    monkeypatch.setattr(paths, 'HOME', home)
    monkeypatch.setattr(paths, 'DATA', home/'data')
    monkeypatch.setattr(paths, 'DAILY', home/'data/daily')
    write(home/'data/minute'/NEXT/'receipt.json', {})
    recovery.check_home()
    report = json.loads(capsys.readouterr().out)
    assert report['day'] is None
    assert 'ai_million' not in report and 'tracking_days' not in report
    assert all(report[k]['through'] is None for k in ('A1', 'A2', 'D1'))
    assert recovery.check_d1(home/'data', DAY)['days'] == 0


@pytest.fixture
def million(tmp_path, monkeypatch):
    home = tmp_path/'previous'
    data = home/'data'
    for key, value in dict(HOME=home, DATA=data, DAILY=data/'daily', SEED=data/'seed', REPORTS=home/'复盘').items():
        monkeypatch.setattr(paths, key, value)
    opened = datetime.fromisoformat(DAY+'T09:00:00+08:00')
    ai.update(opened, init=True)
    order = dict(message_id='buy', code='sh600000', action='买入', qty=200)
    now = opened.replace(hour=10)
    def deliver(path, *args):
        write(path, dict(status='accepted', finish=now.isoformat(), errcode=0, http=200, has_msgid=True))
    pre = SimpleNamespace(deliver_notice=deliver, read=lambda p: json.loads(p.read_bytes()))
    ai.push_trade(pre, order, '', lambda _: True, lambda *_: 1000, clock=lambda: now)
    write(data/'ai_million/monitor'/f'{DAY}.json', {'results': {'10:00': {order['code']: dict(
        order, delivery_state='已受理', finished_at=now.isoformat(), booking_state='入账待核')}}})
    ai.update(now.replace(hour=17), settlement=dict(code=order['code'], day=DAY, close=1000, source='合成'))
    now = now.replace(day=18)
    ai.push_trade(pre, dict(order, message_id='sell', action='减仓', qty=100), '', lambda _: True,
                  lambda *_: 1100, clock=lambda: now)
    ai.update(now.replace(hour=17), settlement=dict(code=order['code'], day=NEXT, close=1100, source='合成'))
    return data/'ai_million'


def test_replay_million_read_only(million, capsys):
    before = {p:(p.stat().st_mtime_ns, p.read_bytes()) for p in paths.HOME.rglob('*') if p.is_file()}
    recovery.check_home()
    result = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert result['ai_million'] == dict(through=NEXT, cash_cents=99908942, positions=1, trades=2, receipts=2)
    assert before == {p:(p.stat().st_mtime_ns, p.read_bytes()) for p in paths.HOME.rglob('*') if p.is_file()}
    with pytest.raises(ValueError, match='晚于冷备日'):
        recovery.check_million(million.parent, DAY, DAY)


def test_million_partial_delivery_proof_and_unmatched_uncertainty(million):
    delivery = million/'delivery'/(ai.sha256(b'buy').hexdigest()+'.json')
    original = json.loads(delivery.read_bytes())
    write(delivery, {k:v for k,v in original.items() if k != 'has_msgid'})
    with pytest.raises(ValueError, match='渠道受理回执'):
        recovery.check_million(million.parent, NEXT)
    write(delivery, original)
    account = million/'account.json'
    write(account, dict(json.loads(account.read_bytes()), uncertain_delivery=['sh600000']))
    with pytest.raises(ValueError, match='待核渠道'):
        recovery.check_million(million.parent, NEXT)


@pytest.mark.parametrize('issue', ['account', 'opened', 'cash', 'positions', 'fee', 'days', 'trade', 'duplicate',
                                   'receipts', 'delivery', 'plans', 'accepted_only', 'monitor_only', 'receipt_price', 'channel_time',
                                   'channel_error', 'plan_qty', 'settlement'])
def test_reject_inconsistent_million(million, issue):
    account = million/'account.json'
    book = json.loads(account.read_bytes())
    name = ai.sha256(b'buy').hexdigest()+'.json'
    if issue in ('account', 'opened'):
        (million/f'{issue}.json').unlink()
    elif issue in ('receipts', 'delivery', 'plans'):
        (million/issue/name).unlink()
    elif issue in ('receipt_price', 'channel_time', 'channel_error', 'plan_qty', 'settlement'):
        file, changes = {'receipt_price': (million/'receipts'/name, dict(price_fen=1010)),
                         'channel_time': (million/'delivery'/name, dict(finish=DAY+'T11:00:00+08:00')),
                         'channel_error': (million/'delivery'/name, dict(errcode=1)),
                         'plan_qty': (million/'plans'/name, dict(planned_qty=300)),
                         'settlement': (million/'settlement'/f'{DAY}-sh600000.json', dict(close=999))}[issue]
        write(file, dict(json.loads(file.read_bytes()), **changes))
    else:
        if issue == 'cash':
            book['cash'] += 1
        elif issue == 'positions':
            book['positions']['sh600000']['cost'] += 1
        elif issue == 'fee':
            book['trades'][0]['fee'] += 1
        elif issue == 'days':
            book['days'][0]['cash'] += 1
        elif issue == 'duplicate':
            book['trades'][0] = book['trades'][1]
        else:
            book['trades'].pop(0)
            if issue in ('accepted_only', 'monitor_only'):
                (million/'receipts'/name).unlink()
                if issue == 'monitor_only':
                    (million/'delivery'/name).unlink()
                else:
                    (million/'monitor'/f'{DAY}.json').unlink()
        write(account, book)
    before = {p:p.read_bytes() for p in million.rglob('*.json')}
    with pytest.raises(ValueError):
        recovery.check_million(million.parent, NEXT)
    assert before == {p:p.read_bytes() for p in million.rglob('*.json')}


def test_restore_tracking_when_summary_present(tmp_path, monkeypatch):
    home = tmp_path/'previous'
    data = home/'data'
    monkeypatch.setattr(paths, 'DATA', data)
    monkeypatch.setattr(paths, 'DAILY', data/'daily')
    reports = home/'复盘'
    reports.mkdir(parents=True)
    assert recovery.check_tracking(home, DAY) is None
    write(paths.day_dir(DAY)/'summary.json', dict(day=DAY))
    (paths.day_dir(DAY)/'picks.csv').write_text('list,code\nfirst,sh600000\n')
    (data/'picks.csv').write_text(f'date,list,code\n{DAY},first,sh600000\n')
    row = f'{DAY},first,sh600000,,,,\n'
    (data/'track.csv').write_text('date,list,code,day1,d2,d3,exit\n'+row)
    for name in (f'{DAY}.html', f'{DAY}.md', '最新.md'):
        (reports/name).write_text('当前 1 个名单日', encoding='utf8')
    assert recovery.check_tracking(home, DAY) == 1
    for name in (f'{DAY}.html', f'{DAY}.md', '最新.md'):
        (reports/name).write_text('当前 0 个名单日', encoding='utf8')
        with pytest.raises(ValueError, match='跟踪汇总不符'):
            recovery.check_tracking(home, DAY)
        (reports/name).write_text('当前 1 个名单日', encoding='utf8')
    with (data/'track.csv').open('a') as stream:
        stream.write(row)
    with pytest.raises(ValueError, match='跟踪账与历次名单不符'):
        recovery.check_tracking(home, DAY)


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


def test_restored_formal_books_match_archive_day(settled, monkeypatch, capsys):
    root, _, _ = settled
    home = root/'state'
    data = home/'data'
    shutil.copytree(root/'decision', data/'decision')
    for key, value in dict(HOME=home, DATA=data, DAILY=data/'daily').items():
        monkeypatch.setattr(paths, key, value)
    monkeypatch.setattr(cloud, '_check_state', lambda: {'day': DAY})
    paths.day_dir(DAY).mkdir(parents=True)
    (paths.day_dir(DAY)/'market.csv').write_text(f'trade_date\n{DAY}\n')
    for account, name in [('A1','paper'), ('A2','paper-a2')]:
        write(data/name/'ledger.json', dict(days=[DAY], last_settled=DAY, account=dict(id=account, capital=20000),
              blocked=None, code_changed=False, agent=dict(equity=[20001]),
              verdict=dict(account=dict(equity=20001, n=1, vs_capital=1))))
        (data/name/'settled.csv').write_text(f'day,equity\n{DAY},20001\n')
    write(root/'manifest.json', {'day':'2026-12-19'})
    with pytest.raises(ValueError, match='正式收盘日'):
        recovery.check_home()
    write(root/'handover.reference.json', dict(last=DAY, paused_sessions=[NEXT]))
    recovery.check_home()
    report = json.loads(capsys.readouterr().out)
    assert report['archive_day'] == '2026-12-19'
    assert [report[key]['through'] for key in ('A1','A2','D1')] == [DAY]*3
    (data/'decision/D1').rename(data/'decision/missing')
    with pytest.raises(ValueError, match='缺正式 D1'):
        recovery.check_home()


@pytest.mark.parametrize('failure', [PermissionError, KeyboardInterrupt])
def test_same_slot_interruption_preserves_last_good(tmp_path, monkeypatch, failure):
    monkeypatch.setitem(sys.modules, 'hk_runtime', SimpleNamespace(
        ROOT=tmp_path, ACTIVE=None, FORMAL=None, PRE=None, handover=None))
    monkeypatch.setattr(sys, 'path', sys.path.copy())
    from deploy import hk_backup
    folder = tmp_path/'private-backup'
    work = folder/'stage'
    work.mkdir(parents=True)
    archive, target = folder/'checking.tmp', folder/'hongkong-0.json'

    def prepare(day):
        source = work/'sample'
        source.write_bytes(day.encode())
        key = store.digest(source)
        store.put(folder, source, key)
        write(archive, dict(format=store.FORMAT, day=day, version='fixture', files={
            'state/sample':[key, len(day), 0o600, source.stat().st_mtime_ns]}))
        return dict(name=target.name, day=day, sha256=store.digest(archive), mtime=archive.stat().st_mtime_ns)

    first = prepare(DAY)
    hk_backup.publish(archive, target, work/'verified.json', first)
    replace = Path.replace
    def stop(path, dst):
        if dst == folder/'verified.json':
            raise failure
        return replace(path, dst)
    monkeypatch.setattr(Path, 'replace', stop)
    with pytest.raises(failure):
        hk_backup.publish(archive, target, work/'verified.json', prepare('2026-12-20'))
    assert json.loads((folder/'verified.json').read_bytes()) == first
    if failure is PermissionError:
        assert target.with_suffix('.sha256').read_text().split() == [first['sha256'], target.name]
        assert target.stat().st_mtime_ns == first['mtime']
    else:
        target = folder/'last-good.json'
    store.restore(target, tmp_path/'restored', first['sha256'])
    assert (tmp_path/'restored/state/sample').read_text() == DAY
    recovery.check_disabled(tmp_path/'restored')
