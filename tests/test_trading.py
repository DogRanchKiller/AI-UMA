"""虚构单账户跨模块回放。所有文件在 pytest 临时目录。"""
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta

import pytest

from ashare import backup, cloud, daily, local_backup, paths, trading
from ashare.broker_account import ExportFileAdapter, ReadbackAdapter
from test_daily import _at, _pool_has, _snap, env, TODAY

NOW = datetime.fromisoformat('2026-12-17T10:00:00+08:00')
ACCOUNT = dict(account='acct-SAMPLE', asof=NOW.isoformat(), cash=1000000, available=1000000,
               equity=1000000, pnl=0, permissions=['sh'], positions=[], orders=[], fills=[])
PLAN = dict(code='sh600000', side='buy', qty=200, price=1000, stop=940, strategy='shadow-v1',
            valid_from=NOW.isoformat(), valid_until=(NOW+timedelta(minutes=1)).isoformat())
QUOTE = dict(code='sh600000', name='虚构甲', asof=NOW.isoformat(), prev=1000, last=1000,
             tradable=True, flow_ok=True, conflict=False)
DECISION = dict(action='buy', market_choice='sh600000', evidence='虚构证据', counter='虚构反证',
                invalid='虚构失效条件', missing=[])
POLICY = dict(max_order=300000, max_stock=400000, max_exposure=700000, max_loss=20000,
              max_day_loss=30000, min_cash=50000, max_positions=3, max_orders=2, max_sell_qty=300)


def save(file, value):
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps(value), 'utf-8')
    return file


@pytest.fixture
def prepared(tmp_path):
    root = tmp_path / 'data' / 'trading'
    j = trading.Journal(root, NOW)
    j.sync(ExportFileAdapter(save(root/'account.json', ACCOUNT)))
    save(root/'policy.json', POLICY)
    j.prepare(save(root/'request.json', dict(plan=PLAN, quote=QUOTE, decision=DECISION)))
    assert j.status()['planned']
    return j


def test_disconnect_restart_partial_duplicate_cancel(prepared, tmp_path):
    j = prepared
    j.shadow()
    assert j.state['shadow']['reserved'] > 200000 and not j.state['shadow']['qty']
    disconnect = '''
from datetime import datetime
from unittest.mock import patch
from ashare import trading
with patch.object(trading, 'datetime', wraps=datetime) as clock:
    clock.now.return_value = datetime.fromisoformat('2026-12-17T10:00:02+08:00')
    raise SystemExit(trading.main(['disconnect']))
'''
    run = subprocess.run([sys.executable, '-X', 'utf8', '-c', disconnect],
                         env=dict(os.environ, ASHARE_HOME=str(tmp_path)), capture_output=True, timeout=15)
    assert run.returncode == 0 and json.loads(run.stdout)['status'] == 'unknown'
    assert b'acct-SAMPLE' not in run.stdout + run.stderr
    later = NOW + timedelta(seconds=5)
    restart = trading.Journal(j.root, later)
    assert restart.state['shadow'] == j.state['shadow'] and restart.blockers()
    with pytest.raises(ValueError):
        restart.shadow()
    fill = dict(id='F1', qty=100, price=999, fee=501, tax=0, at=later.isoformat())
    report = dict(id=j.status()['order'], code='sh600000', side='buy', price=1000, qty=200,
                  status='partial', filled=100, fills=[fill], asof=later.isoformat())
    file = save(j.root/'report.json', report)
    restart.reconcile(file)
    seq = restart.seq
    restart.reconcile(file)
    assert restart.seq == seq and restart.state['shadow']['reserved'] >= 100000
    assert restart.state['shadow']['cash'] == 899599
    with pytest.raises(ValueError):
        restart.reconcile(save(file, dict(report, fills=[dict(fill, price=998)])))
    assert restart.state['report_error'] and restart.state['shadow']['cash'] == 899599
    with pytest.raises(ValueError):
        restart.reconcile(save(file, report))
    assert restart.state['report_error']
    last = trading.Journal(j.root, later+timedelta(seconds=1))
    last.reconcile(save(file, dict(report, status='cancelled', asof=last.now.isoformat())))
    assert last.state['shadow'] == dict(cash=899599, available=899599, reserved=0, qty=100,
                                        sellable=0, gross=99900, fees=501, open_qty=0)
    assert last.state['account'] == ACCOUNT and last.blockers() == ['当日已预演一笔']


def test_concurrent_submit_and_corruption(prepared):
    other = trading.Journal(prepared.root, NOW)
    prepared.shadow()
    with pytest.raises(FileExistsError):
        other.shadow()
    file = max((prepared.root/'events').glob('*.json'))
    event = json.loads(file.read_bytes())
    event['changes']['order']['qty'] = 400
    save(file, event)
    with pytest.raises(ValueError, match='损坏'):
        trading.Journal(prepared.root, NOW)


def test_failed_delivery_remains_pending(prepared):
    prepared.deliver(lambda seq, kind: seq == 1)
    again = trading.Journal(prepared.root, NOW)
    assert list(again.pending) == [2]
    again.deliver(lambda seq, kind: True)
    assert not trading.Journal(prepared.root, NOW).pending


def test_policy_changed_and_stale_quote(prepared):
    save(prepared.root/'policy.json', dict(POLICY, max_order=100000))
    prepared.shadow()
    assert not prepared.state['order'] and not prepared.status()['planned']
    save(prepared.root/'policy.json', POLICY)
    prepared.prepare(prepared.root/'request.json')
    delayed = trading.Journal(prepared.root, NOW + timedelta(seconds=70))
    delayed.shadow()
    assert not delayed.state['order'] and not delayed.status()['planned']


def test_sync_unknown_and_empty_reread(prepared):
    file = prepared.root/'account.json'
    order = dict(id='O1', code='sh600000', side='buy', price=1000, qty=200, status='unknown', filled=0)
    for i, orders, fails in [(1, [order], False), (2, [], True), (3, [dict(order, status='rejected')], False)]:
        j = trading.Journal(prepared.root, NOW+timedelta(seconds=i))
        adapter = ExportFileAdapter(save(file, dict(ACCOUNT, asof=j.now.isoformat(), orders=orders)))
        if fails:
            with pytest.raises(ValueError):
                j.sync(adapter)
            assert j.state['account']['orders'] == [order]
        else:
            j.sync(adapter)
        assert bool(j.blockers()) == (i != 3) and not j.state['plan']


def test_later_empty_snapshot_cannot_erase_holdings(prepared):
    file = prepared.root/'account.json'
    buy = dict(id='O1', code='sh600000', side='buy', price=1000, qty=100, status='filled', filled=100)
    position = dict(code='sh600000', name='虚构甲', qty=100, sellable=0, cost=1005, mark=1000)
    later = NOW + timedelta(seconds=1)
    fill = dict(id='F1', order_id='O1', qty=100, price=1000, fee=500, tax=0, at=later.isoformat())
    first = dict(ACCOUNT, asof=later.isoformat(), cash=899500, available=899500, equity=999500,
                 orders=[buy], fills=[fill], positions=[position])
    trading.Journal(prepared.root, later).sync(ExportFileAdapter(save(file, first)))
    j = trading.Journal(prepared.root, NOW + timedelta(days=1))
    with pytest.raises(ValueError):
        j.sync(ExportFileAdapter(save(file, dict(ACCOUNT, asof=j.now.isoformat()))))
    assert j.state['account'] == first and j.state['sync_error']
    recovered = dict(first, asof=j.now.isoformat(), orders=[], fills=[], positions=[dict(position, sellable=100)])
    j.sync(ExportFileAdapter(save(file, recovered)))
    assert not j.blockers()
    sell = dict(PLAN, side='sell', qty=100, valid_from=j.now.isoformat(),
                valid_until=(j.now+timedelta(minutes=1)).isoformat())
    j.prepare(save(j.root/'request.json', dict(plan=sell, quote=dict(QUOTE, asof=j.now.isoformat()),
                                              decision=dict(DECISION, action='sell', market_choice=None))))
    j.shadow()
    assert j.state['shadow']['sellable'] == 0
    j.reconcile()
    assert j.state['shadow']['sellable'] == 0
    report = dict(id=j.status()['order'], code='sh600000', side='sell', price=1000, qty=100,
                  status='cancelled', filled=40, asof=j.now.isoformat(),
                  fills=[dict(id='F2', qty=40, price=1001, fee=500, tax=20, at=j.now.isoformat())])
    j.reconcile(save(j.root/'report.json', report))
    assert j.state['shadow']['sellable'] == 60 and j.state['shadow']['cash'] == 939020
    assert j.state['account'] == recovered


def test_pause_invalidates_plan_and_clock_reversal_fails(prepared):
    prepared.prepare(save(prepared.root/'request.json', dict(plan=None, quote=None,
                                                            decision=dict(DECISION, action='pause'))))
    again = trading.Journal(prepared.root, NOW)
    assert again.blockers() == ['手动暂停'] and not again.status()['planned']
    with pytest.raises(ValueError):
        again.shadow()
    with pytest.raises(ValueError, match='时间'):
        trading.Journal(prepared.root, NOW-timedelta(seconds=1))


def readback(at):
    funds = dict(cash=1000000, available=1000000, equity=1000000, pnl=0, permissions=['sh'])
    return {part: dict(account='acct-SAMPLE', asof=at.isoformat(), ok=True, complete=True,
                       total=len(rows), rows=rows)
            for part, rows in [('cash', [funds]), ('positions', []), ('orders', []), ('fills', [])]}


@pytest.mark.parametrize('part,change', [
    ('orders', {'ok': False}), ('fills', {'ok': 1}), ('positions', {'complete': False}),
    ('orders', {'account': 'acct-OTHER'}), ('cash', {'asof': NOW.isoformat()}),
    ('fills', {'total': 1}), ('cash', {'rows': [], 'total': 0}), ('orders', None),
])
def test_incomplete_readback_clears_plan_until_fresh_batch(prepared, part, change):
    file = prepared.root/'batch.json'
    j = trading.Journal(prepared.root, NOW+timedelta(seconds=1))
    batch = readback(j.now)
    if change is None:
        del batch[part]
    else:
        batch[part].update(change)
    with pytest.raises(ValueError, match='账户核对失败'):
        j.sync(ReadbackAdapter(save(file, batch)))
    again = trading.Journal(j.root, j.now)
    assert again.state['account'] == ACCOUNT and again.state['sync_error'] and not again.state['plan']
    with pytest.raises(ValueError):
        again.sync(ReadbackAdapter(save(file, readback(NOW))))
    again.sync(ReadbackAdapter(save(file, readback(j.now))))
    assert not again.blockers() and not again.status()['planned']


def test_readback_cli_replays_fill_once_and_rejects_duplicate_rows(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    now = datetime.now(trading.BJ)
    batch = readback(now)
    batch['cash']['rows'][0].update(cash=899500, available=899500, equity=999500)
    batch['positions'].update(total=1, rows=[dict(code='sh600000', name='虚构甲', qty=100,
                                                   sellable=0, cost=1005, mark=1000)])
    batch['orders'].update(total=1, rows=[dict(id='O1', code='sh600000', side='buy', price=1000,
                                                qty=100, filled=100, status='filled')])
    fill = dict(id='F1', order_id='O1', qty=100, price=1000, fee=500, tax=0, at=now.isoformat())
    batch['fills'].update(total=1, rows=[fill])
    file = save(tmp_path/'batch.json', batch)
    for _ in range(2):
        assert trading.main(['readback', str(file)]) == 0
        output = capsys.readouterr().out
        assert 'acct-SAMPLE' not in output and json.loads(output)['events'] == 1
    j = trading.Journal(tmp_path/'trading', datetime.now(trading.BJ))
    assert j.state['account']['cash'] == 899500 and j.state['account']['fills'] == [fill]
    batch['fills'].update(total=2, rows=[fill, fill])
    with pytest.raises(ValueError):
        ReadbackAdapter(save(file, batch)).snapshot(now)


def test_private_folder_excluded_from_backup_and_publish(env, monkeypatch, prepared):
    monkeypatch.setattr(paths, 'SEED', paths.DATA/'raw')
    assert prepared.root == paths.DATA/'trading'
    for files in (local_backup._sources(), cloud._state_files(True, research=True),
                  (p for pattern in backup.FILES for p in paths.DATA.glob(pattern))):
        assert not any(p.is_relative_to(prepared.root) for p in files)
    snap = _snap()
    _pool_has(monkeypatch, TODAY, snap)
    monkeypatch.setattr(daily, '_catch_up', lambda *a, **kw: None)
    monkeypatch.setattr(daily, 'take_snapshot', lambda *a: (snap, '东财'))
    published = []
    monkeypatch.setattr(daily.online, 'publish', lambda data, log, pages: published.append((data, pages)) or True)
    daily.close(now=_at(TODAY, 15, 40))
    assert published and 'acct-SAMPLE' not in str(published)
    assert all(b'acct-SAMPLE' not in page.read_bytes() for page in paths.REPORTS.glob('*.html'))
