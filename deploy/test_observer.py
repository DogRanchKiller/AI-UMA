from datetime import datetime, timedelta
import json
import os
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from deploy import hk_probe, observer, recover_hk


NOW = datetime(2026, 12, 18, 9, 34, tzinfo=hk_probe.BJ)
DUE = '2026-12-18T09:26:00+08:00'


@pytest.mark.parametrize('reply,status', [({'errcode':0,'msgid':'private-id'},'accepted'),
                                          ({'errcode':45009},'rejected'),({'errcode':0},'unknown')])
def test_sender_receipt_read_by_probe(tmp_path, monkeypatch, reply, status):
    monkeypatch.setattr(sys,'path',sys.path.copy())
    monkeypatch.setitem(sys.modules,'fcntl',SimpleNamespace())
    monkeypatch.setitem(sys.modules,'wechat_hk',SimpleNamespace(API='https://invalid/',unlock=lambda:None,
                                                              authorize=lambda _:('test','recipient','template')))
    from deploy import hk_preopen as sender
    clock = NOW.replace(hour=8,minute=50)
    monkeypatch.setattr(sender,'WX',tmp_path)
    monkeypatch.setattr(sender,'STATE',tmp_path)
    with pytest.raises(ValueError,match='未启用通知'):
        sender.send(clock.date(),'sample','')
    (tmp_path/'notify_enabled').touch()
    monkeypatch.setattr(sender,'now',lambda:clock)
    session = MagicMock()
    session.return_value.__enter__.return_value.post.return_value = SimpleNamespace(ok=True,status_code=200,json=lambda:reply)
    monkeypatch.setattr(sender.requests,'Session',session)
    if status == 'accepted':
        sender.send(clock.date(),'sample','')
    else:
        with pytest.raises(RuntimeError,match=status):
            sender.send(clock.date(),'sample','')
    raw = (tmp_path/'analysis-20261218-preopen.json').read_bytes()
    assert json.loads(raw)['status']==status and b'private-id' not in raw and b'recipient' not in raw
    assert hk_probe.success('09',clock,tmp_path,tmp_path,tmp_path)==(clock if status=='accepted' else None)


def test_report_requires_current_checks(tmp_path):
    due = NOW.replace(hour=22,minute=15)
    folder = tmp_path/'automation/2026-12-18'
    folder.mkdir(parents=True)
    (folder/'2215-report.json').write_text(json.dumps(dict(job='report',start=due.isoformat(),end=due.isoformat(),code=0)))
    for day,ok,expected in [('2026-12-17',True,None),('2026-12-18',False,None),('2026-12-18',True,due)]:
        (folder.parent/'latest.json').write_text(json.dumps(dict(day=day,checks={'close':{'ok':ok}})))
        assert hk_probe.success('05',due,tmp_path,tmp_path,tmp_path)==expected


def test_handover_uses_verified_instance_and_next_session(tmp_path,monkeypatch):
    monkeypatch.setitem(sys.modules,'fcntl',SimpleNamespace())
    monkeypatch.setattr(os,'umask',lambda mask:None)
    monkeypatch.setattr(os,'environ',dict(os.environ))
    from deploy import hk_runtime as runtime
    old = tmp_path/'retired/state'
    formal = tmp_path/'state'
    active = tmp_path/'continuation'
    for path in (old,formal,active):
        path.mkdir(parents=True)
    for name,value in [('ROOT',tmp_path),('ACTIVE',active),('FORMAL',formal),('NOW',NOW)]:
        monkeypatch.setattr(runtime,name,value)
    config = tmp_path/'handover.json'
    config.write_text(json.dumps(dict(source=str(old),last='2026-12-17')))
    assert runtime.handover()==(old.resolve(),NOW.date()-timedelta(days=1),NOW.date())
    (formal/'publish_enabled').touch()
    with pytest.raises(RuntimeError,match='退场'):
        runtime.prepare()
    with pytest.raises(RuntimeError,match='接续目录'):
        runtime.current_home()
    (formal/'formal_enabled').touch()
    (formal/'publish_enabled').unlink()
    runtime.prepare()
    with pytest.raises(RuntimeError,match='未补齐'):
        runtime.current_home()
    folder = formal/'data/daily/2026-12-17'
    folder.mkdir(parents=True)
    for name,text in [('market.csv','trade_date,code\n2026-12-16,sh600000\n'),('picks.csv','code'),('summary.json','{"day":"2026-12-17"}'),('published.txt','已发布')]:
        (folder/name).write_text(text,encoding='utf8')
    with pytest.raises(RuntimeError,match='未补齐'):
        runtime.current_home()
    (folder/'market.csv').write_text('trade_date,code\n2026-12-17,sh600000\n')
    assert runtime.current_home()==formal
    config.write_text(json.dumps(dict(source=str(old),last='2026-12-18')))
    assert str(runtime.handover()[2])=='2026-12-21'
    with pytest.raises(RuntimeError,match='未到接续交易日'):
        runtime.current_home()


def test_backup_keeps_stopped_continuation_and_source(tmp_path,monkeypatch):
    monkeypatch.setattr(sys,'path',sys.path.copy())
    monkeypatch.setitem(sys.modules,'fcntl',SimpleNamespace())
    monkeypatch.setattr(os,'umask',lambda mask:None)
    monkeypatch.setattr(os,'environ',dict(os.environ))
    from deploy import hk_runtime as runtime
    old = tmp_path/'retired/state'
    active = tmp_path/'continuation'
    for name,value in [('ROOT',tmp_path),('ACTIVE',active),('FORMAL',tmp_path/'state'),('PRE',tmp_path/'preopen')]:
        monkeypatch.setattr(runtime,name,value)
    monkeypatch.setitem(sys.modules,'hk_runtime',runtime)
    from deploy import hk_backup
    for home in (old,active,runtime.FORMAL,runtime.PRE/'state'):
        (home/'data').mkdir(parents=True)
        (home/'data/picks.csv').write_bytes(b'record')
    (tmp_path/'handover.json').write_text(json.dumps(dict(source=str(old),last='2026-12-17',comment='local')))
    (active/'prepared').write_text(f'{old}\n2026-12-17\n2026-12-18')
    catalog = runtime.FORMAL/'data/wt/finance-1217/data/db-test/catalog'
    catalog.mkdir(parents=True)
    (catalog/'current.json').write_text('{"slot":"test","batches":[]}')
    monkeypatch.setattr(hk_backup.subprocess,'check_output',lambda *a,**kw:b'["data/picks.csv"]')
    work = tmp_path/'work'
    work.mkdir()
    files = {name:path for path,name in hk_backup.sources(work)}
    assert files.get('continuation/data/picks.csv') == active/'data/picks.csv'
    assert files.get('previous/data/picks.csv') == old/'data/picks.csv'
    assert json.loads(files['handover.reference.json'].read_bytes()) == dict(source=str(old.resolve()),last='2026-12-17')
    assert 'handover.json' not in files and not any(n.endswith('_enabled') for n in files)


def sample(plan, root, clock=NOW):
    records = hk_probe.collect(plan, root, root, root)
    records['00'] = [clock.isoformat()] * 2
    return records


def test_outage_restart_duplicate_and_clock(tmp_path):
    plan = {'01': DUE}
    path = tmp_path/'alerts.json'
    proof = tmp_path/'automation/2026-12-18/0926-auction.json'
    proof.parent.mkdir(parents=True)

    def check(records):
        checks = observer.assess(NOW, plan, records)
        checks.pop('calendar')
        return observer.record(path, NOW, checks)

    assert check(sample(plan, tmp_path)) == ['首报 竞价任务']
    proof.write_text(json.dumps(dict(job='auction', code=0, start=DUE.replace('18T', '17T'), end=DUE)))
    assert not check(sample(plan, tmp_path))
    proof.write_text(json.dumps(dict(job='auction', code=0, start=DUE, end=DUE)))
    assert check(None) == ['首报 香港连接']
    assert not check(None)
    late = sample(plan, tmp_path, NOW - timedelta(minutes=4))
    assert check(late) == ['恢复 香港连接', '首报 两端时钟偏差超过两分钟']
    assert not check(late)
    assert check(sample(plan, tmp_path)) == ['恢复 两端时钟偏差超过两分钟', '恢复 竞价任务']
    assert not check(sample(plan, tmp_path))
    assert len(json.loads(path.read_bytes())['events']) == 6


def test_failed_transport_then_reconnect(tmp_path, monkeypatch):
    monkeypatch.setattr(observer.exchange_calendar, 'coverage_warning', lambda day: '')
    path = tmp_path/'watch.json'
    offline = [sys.executable, '-c', 'raise SystemExit(255)']
    assert observer.run(offline, path) == ['首报 香港连接']
    assert observer.run(offline, path) == []
    assert observer.record(path, NOW, observer.assess(NOW, {}, sample({}, tmp_path))) == ['恢复 香港连接']


@pytest.mark.parametrize('bad', ['2026-12-17T09:27:30+08:00', '2026-12-18T09:50:00+08:00', None, '无日期'])
def test_stale_and_future_proofs(tmp_path, bad):
    plan = {'01': DUE}
    records = sample(plan, tmp_path)
    records['01'] = [DUE, bad]
    assert not observer.assess(NOW, plan, records)['01']
    records['01'] = [DUE.replace('18T', '17T'), DUE]
    assert not observer.assess(NOW, plan, records)['01']


def test_quote_and_wechat(tmp_path):
    plan = observer.schedule(NOW)
    folder = tmp_path/'minute/2026-12-18/slots'
    folder.mkdir(parents=True)
    wx = tmp_path/'analysis-20261218-preopen.json'
    receipt = dict(status='accepted', has_msgid=True, errcode=0, time='2026-12-18T01:45:00+08:00', finish=DUE)
    wx.write_text(json.dumps(receipt))
    slot = dict(day='2026-12-18', minute='09:32', rows={'x': {'quote_at': '20261217093201'}})
    (folder/'0932.json').write_text(json.dumps(slot))
    result = sample(plan, tmp_path)
    assert result['08'][1] is None and result['09'][1] is None
    receipt['time'] = receipt['finish'] = '2026-12-18T08:46:00+08:00'
    wx.write_text(json.dumps(receipt))
    slot['rows']['x']['quote_at'] = '20261218093210'
    (folder/'0932.json').write_text(json.dumps(slot))
    result = sample(plan, tmp_path)
    assert result['08'][1] == '2026-12-18T09:32:10+08:00' and result['09'][1] == receipt['finish']


def test_market_and_wealth(tmp_path):
    now = NOW.replace(hour=22, minute=50)
    assert '10' not in observer.schedule(now) and '10' in observer.schedule(now, True)
    plan = {k:v for k,v in observer.schedule(now).items() if k in ('07', '14')}
    folder = tmp_path/'daily/2026-12-18'
    folder.mkdir(parents=True)
    marker = folder/'published.txt'
    marker.write_text('已发布', encoding='utf8')
    done = tmp_path/'2026-12-18/final.done'
    done.parent.mkdir()
    done.write_text('2026-12-17 final old')
    (folder/'market.csv').write_text('trade_date\n2026-12-18\n2026-12-17\n')
    result = sample(plan, tmp_path, now)
    assert result['07'][1] is None and result['14'][1] is None
    (folder/'market.csv').write_text('trade_date\n2026-12-18\n')
    done.write_text('2026-12-18 final ok')
    for p in (done, marker):
        os.utime(p, (now.timestamp(),)*2)
    checks = observer.assess(now, plan, sample(plan, tmp_path, now))
    assert checks['07'] and checks['14']


def test_recovered_equity(tmp_path):
    ledger = dict(days=['2026-12-17'], last_settled='2026-12-17', account=dict(id='A1', capital=20000),
                  blocked=None, code_changed=False, agent=dict(equity=[20001]),
                  verdict=dict(account=dict(equity=20001, n=1, vs_capital=1)))
    (tmp_path/'ledger.json').write_text(json.dumps(ledger))
    (tmp_path/'settled.csv').write_text('day,equity\n2026-12-17,20000\n')
    with pytest.raises(ValueError, match='逐日权益'):
        recover_hk.check_book(tmp_path, 'A1', '2026-12-17')
    (tmp_path/'corrections.csv').write_text('day,now\n2026-12-17,20001\n')
    assert recover_hk.check_book(tmp_path, 'A1', '2026-12-17')['days'] == 1
    with pytest.raises(ValueError, match='结算日'):
        recover_hk.check_book(tmp_path, 'A1', '2026-12-18')
