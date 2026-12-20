from datetime import datetime, timedelta
import hashlib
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


def close_files(home, day='2026-12-17'):
    folder = home/'data/daily'/day
    folder.mkdir(parents=True)
    (home/'复盘').mkdir(exist_ok=True)
    for name,text in [('market.csv',f'trade_date,code,name,pct,amount,close\n{day},sh600000,A,1,100,10\n'),
                      ('picks.csv','code,list,name,close,boards\nsh600000,first,A,10,1\n'),('source.txt','东财'),
                      ('summary.json',json.dumps({'day':day})),('published.txt','已发布')]:
        (folder/name).write_text(text,encoding='utf8')
    uni = json.dumps(dict(day=day,lists={'first':['sh600000']}))
    (home/'复盘'/f'{day}.html').write_text('<script type="application/json" id="universe">'+uni+'</script>',encoding='utf8')
    stamp = datetime.fromisoformat(day)
    title = f"# {stamp.month}月{stamp.day}日（周{'一二三四五六日'[stamp.weekday()]}） 主板复盘"
    (home/'复盘'/f'{day}.md').write_text(title+'\n正文',encoding='utf8')


@pytest.fixture
def hk_instance(tmp_path,monkeypatch):
    monkeypatch.setattr(sys,'path',sys.path.copy())
    monkeypatch.setitem(sys.modules,'fcntl',SimpleNamespace())
    monkeypatch.setattr(os,'umask',lambda mask:None)
    monkeypatch.setattr(os,'environ',dict(os.environ))
    from deploy import hk_runtime as runtime
    old = tmp_path/'ashare-20261216-224020-810423/state'
    formal = tmp_path/'state'
    active = tmp_path/'continuation'
    for path in (old,formal,active):
        path.mkdir(parents=True)
    for name,value in [('ROOT',tmp_path),('ACTIVE',active),('FORMAL',formal),('PRE',tmp_path/'pre'),('NOW',NOW)]:
        monkeypatch.setattr(runtime,name,value)
    (old.parent/'manifest.json').write_bytes(b'{}')
    (old.parent/'trial-ended').write_text(hashlib.sha256(b'{}').hexdigest())
    (old/'private_jobs_enabled').touch()
    for home in (old,formal):
        close_files(home)
    config = tmp_path/'handover.json'
    config.write_text(json.dumps(dict(source=str(old),last='2026-12-17')))
    return runtime,old,config


def test_handover_uses_verified_instance_and_next_session(hk_instance):
    runtime,old,config = hk_instance
    formal = runtime.FORMAL
    assert runtime.handover()==(old.resolve(),NOW.date()-timedelta(days=1),NOW.date())
    (formal/'publish_enabled').touch()
    with pytest.raises(RuntimeError,match='接续目录'):
        runtime.prepare()
    with pytest.raises(RuntimeError,match='接续目录'):
        runtime.current_home()
    (formal/'formal_enabled').touch()
    (formal/'publish_enabled').unlink()
    runtime.prepare()
    folder = formal/'data/daily/2026-12-17'
    market = folder/'market.csv'
    saved = market.read_bytes()
    market.write_bytes(saved.replace(b'2026-12-17',b'2026-12-16'))
    with pytest.raises(ValueError,match='未补齐'):
        runtime.current_home()
    market.write_bytes(saved)
    assert runtime.current_home()==formal
    config.write_text(json.dumps(dict(source=str(old),last='2026-12-18')))
    assert str(runtime.handover()[2])=='2026-12-21'
    with pytest.raises(RuntimeError,match='未到接续交易日'):
        runtime.current_home()


def test_check_handover_without_configuration_is_read_only(hk_instance,capsys):
    runtime,old,config = hk_instance
    config.unlink()
    with pytest.raises(SystemExit) as stop:
        runtime.run('check-handover')
    missing = json.loads(capsys.readouterr().out)
    assert stop.value.code == 1 and 'handover.json' in missing['issue'] and not missing['configured']
    runtime.run('check-handover',['--source',str(old),'--last','2026-12-17'])
    result = json.loads(capsys.readouterr().out)
    assert result['baseline_ok'] and result['candidate'] and result['start']=='2026-12-18'
    assert not config.exists() and not list(runtime.ACTIVE.iterdir())
    (runtime.FORMAL/'formal_enabled').touch()
    with pytest.raises(ValueError,match='handover.json'):
        runtime.current_home()


def test_formal_start_checks_unpublished_sessions_before_today(hk_instance,monkeypatch):
    runtime,_,_ = hk_instance
    monkeypatch.setattr(runtime,'NOW',NOW.replace(day=21,hour=16))
    assert runtime.formal_status()['close_gaps'][0]['day']=='2026-12-18'
    (runtime.FORMAL/'formal_enabled').touch()
    with pytest.raises(ValueError,match='2026-12-18'):
        runtime.current_home()
    close_files(runtime.FORMAL,'2026-12-18')
    assert runtime.current_home()==runtime.FORMAL
    assert [g['day'] for g in runtime.formal_status()['close_gaps']]==['2026-12-21']


def test_formal_status_reports_gap_without_rewriting_history(hk_instance,monkeypatch,capsys):
    from ashare import decision_sim, paths
    runtime,_,_ = hk_instance
    monkeypatch.setattr(runtime,'NOW',NOW.replace(day=21,hour=8))
    data = runtime.FORMAL/'data'
    for flag in ('formal_enabled','private_jobs_enabled','research_jobs_enabled'):
        (runtime.FORMAL/flag).touch()
    for folder in ('paper','paper-a2'):
        (data/folder).mkdir()
        (data/folder/'ledger.json').write_text('{"last_settled":"2026-12-17"}')
    d1 = data/'decision/D1'
    (d1/'book').mkdir(parents=True)
    (d1/'plans').mkdir()
    (d1/'book/2026-12-17.json').write_text('{"day":"2026-12-17","account":{"positions":{}}}')
    (d1/'plans/2026-12-18.json').write_text(json.dumps(dict(day='2026-12-17',target='2026-12-18',
                                    sealed='2026-12-17T20:50:00+08:00',version=2,rows=[])))
    before = {p:p.read_bytes() for p in runtime.ROOT.rglob('*') if p.is_file()}
    runtime.run('check-formal')
    report = json.loads(capsys.readouterr().out)
    assert report['baseline']=='2026-12-17' and report['day']=='2026-12-21'
    assert report['books']==dict.fromkeys(('A1','A2','D1'),'2026-12-17')
    assert [r['day'] for r in report['close_gaps']]==report['pending_d1']==['2026-12-18']
    assert not report['today_plan_exists']
    monkeypatch.setattr(paths,'DATA',data)
    monkeypatch.setattr(paths,'DAILY',data/'daily')
    _,_,issue = decision_sim._ledger('2026-12-21',True,runtime.NOW.replace(hour=21))
    assert issue=='2026-12-18 待结算，暂停新预案'
    for mode in ('midday','close','feed'):
        with pytest.raises(ValueError,match='旧入口'):
            runtime.run(mode)
    assert before == {p:p.read_bytes() for p in runtime.ROOT.rglob('*') if p.is_file()}


@pytest.mark.parametrize('change',['missing','active','digest','source flag','source date','formal date'])
def test_handover_rechecks_source_after_formal_switch(hk_instance,change):
    runtime,old,_ = hk_instance
    if change == 'missing':
        (old.parent/'trial-ended').unlink()
    elif change == 'active':
        (old.parent/'trial-active').touch()
    elif change == 'digest':
        (old.parent/'trial-ended').write_text('other batch')
    elif change == 'source flag':
        (old/'publish_enabled').touch()
    elif change == 'source date':
        close_files(old,'2026-12-18')
    else:
        (runtime.ACTIVE/'data/daily/2026-12-18').mkdir(parents=True)
        (runtime.ACTIVE/'data/daily/2026-12-18/published.txt').write_text('已发布',encoding='utf8')
    (runtime.FORMAL/'formal_enabled').touch()
    with pytest.raises((RuntimeError,ValueError),match='退场|模式|收盘日'):
        runtime.current_home()


@pytest.mark.parametrize('path,replacement',[
    ('data/daily/2026-12-17/source.txt',None),('data/daily/2026-12-17/source.txt','  '),
    ('复盘/2026-12-17.html',None),('复盘/2026-12-17.md',None),('复盘/2026-12-17.md','其他日期'),
    ('复盘/2026-12-17.html','<script type="application/json" id="universe">{"day":"2026-12-17","lists":{}}</script>'),
    ('data/daily/2026-12-17/summary.json','{"day":"2026-12-17","partial_snapshot":true}'),
    ('data/daily/2026-12-17/rebuild_snapshot.pending','待核')])
def test_trial_cannot_replace_incomplete_formal_close(hk_instance,path,replacement):
    runtime,_,_ = hk_instance
    target = runtime.FORMAL/path
    if replacement is None:
        target.unlink()
    else:
        target.write_text(replacement,encoding='utf8')
    (runtime.FORMAL/'formal_enabled').touch()
    with pytest.raises(ValueError,match='未补齐'):
        runtime.current_home()


def test_prepare_keeps_target_permissions(hk_instance,monkeypatch):
    runtime,old,_ = hk_instance
    for name in ('bars.csv.gz','picks.csv','track.csv','info.csv','paper/account.json','paper-a2/account.json',
                 'decision/D1/plans/2026-12-18.json','backup_enabled','paper/notify_enabled'):
        path = old/'data'/name
        path.parent.mkdir(exist_ok=True,parents=True)
        path.write_bytes(b'sample')
    (old/'复盘/趋势研究.html').write_bytes(b'sample')
    with pytest.raises(RuntimeError,match='private_jobs_enabled'):
        runtime.prepare()
    flag = runtime.ACTIVE/'private_jobs_enabled'
    flag.write_bytes(b'target')
    jobs = MagicMock()
    monkeypatch.setattr(runtime.subprocess,'run',jobs)
    runtime.prepare()
    assert jobs.call_count == 2 and runtime.current_home()==runtime.ACTIVE
    assert list(runtime.ACTIVE.rglob('*_enabled'))==[flag] and flag.read_bytes()==b'target'
    (runtime.ACTIVE/'formal_enabled').touch()
    with pytest.raises(RuntimeError,match='额外授权'):
        runtime.current_home()
    (runtime.ACTIVE/'formal_enabled').unlink()
    flag.unlink()
    with pytest.raises(RuntimeError,match='未启用独立任务'):
        runtime.current_home()


def test_backup_keeps_stopped_continuation_and_source(tmp_path,monkeypatch):
    monkeypatch.setattr(type(tmp_path),'home',lambda:tmp_path)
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
    for key in ('ROOT','ACTIVE','FORMAL','PRE'):
        monkeypatch.setattr(hk_backup,key,getattr(runtime,key))
    for home in (old,active,runtime.FORMAL,runtime.PRE/'state'):
        (home/'data').mkdir(parents=True)
        (home/'data/picks.csv').write_bytes(b'record')
    (tmp_path/'handover.json').write_text(json.dumps(dict(source=str(old),last='2026-12-17',comment='local')))
    (old.parent/'manifest.json').write_bytes(b'{}')
    (old.parent/'trial-ended').write_text(hashlib.sha256(b'{}').hexdigest())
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
    assert files['previous-source/trial-ended'] == old.parent/'trial-ended'
    assert files['previous-source/manifest.json'] == old.parent/'manifest.json'
    assert json.loads(files['handover.reference.json'].read_bytes()) == dict(source=str(old.resolve()),last='2026-12-17')
    assert 'handover.json' not in files and not any(n.endswith('_enabled') for n in files)
    (old.parent/'manifest.json').write_bytes(b'{"batch":2}')
    with pytest.raises(ValueError, match='退场回执'):
        list(hk_backup.sources(work))


def test_failed_books_preserve_pending_archive_without_verified_receipt(hk_instance,monkeypatch,tmp_path):
    runtime,_,_ = hk_instance
    monkeypatch.setitem(sys.modules,'hk_runtime',runtime)
    from deploy import hk_backup
    folder = tmp_path/'private-backup'
    work = folder/'tmp'
    (work/'restored/state').mkdir(parents=True)
    previous = folder/'verified.json'
    previous.write_bytes(b'previous')
    target = folder/'hongkong-1.tar.gz'
    target.write_bytes(b'verified')
    archive = work/target.name
    archive.write_bytes(b'pending')
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    failure = hk_backup.subprocess.CalledProcessError(1,'books')
    monkeypatch.setattr(hk_backup.subprocess,'check_output',MagicMock(side_effect=failure))
    with pytest.raises(hk_backup.subprocess.CalledProcessError):
        hk_backup.verify_books(work/'restored',archive,digest,folder)
    assert (folder/'pending.tar.gz').read_bytes()==b'pending'
    assert (folder/'pending.tar.sha256').read_text().split()==[digest,'pending.tar.gz']
    assert previous.read_bytes()==b'previous' and target.read_bytes()==b'verified'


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


def test_runtime_unavailable_keeps_business_alerts(tmp_path):
    def stopped():
        raise RuntimeError('接续未就绪')
    plan = {'01': DUE}
    records = hk_probe.snapshot(plan, stopped)
    checks = observer.assess(hk_probe.stamp(records['00'][1]), plan, records)
    assert checks['00'] and checks['clock'] and not checks['runtime'] and '01' not in checks
    path = tmp_path/'watch.json'
    observer.record(path, NOW, {'01': False})
    checks.pop('calendar')
    assert observer.record(path, NOW, checks) == ['首报 香港运行目录或交接配置']
    assert '01' in json.loads(path.read_bytes())['open']


def test_cold_restore_proof_on_weekend(tmp_path):
    now = datetime.fromisoformat('2026-12-19T23:50:00+08:00')
    plan = observer.schedule(now, True)
    assert set(plan) == {'18'}
    folder = tmp_path/'private-backup'
    folder.mkdir()
    archive = folder/f'hongkong-{now.date().toordinal()%3}.tar.gz'
    archive.write_bytes(b'archive')
    sha = hashlib.sha256(archive.read_bytes()).hexdigest()
    archive.with_suffix('.sha256').write_text(f'{sha}  {archive.name}\n')
    proof = dict(day=str(now.date()), name=archive.name, files=12, bytes=7, mtime=archive.stat().st_mtime_ns,
                 sha256=sha, verified=now.isoformat())
    (folder/'verified.json').write_text(json.dumps(proof))
    data = tmp_path/'state/data'
    assert observer.assess(now, plan, sample(plan, data, now))['18']
    archive.write_bytes(b'truncated')
    assert not observer.assess(now, plan, sample(plan, data, now))['18']


def test_pages_requires_same_publication_and_complete_results(tmp_path):
    now = NOW.replace(hour=22)
    plan = {'19': observer.schedule(now, True)['19']}
    proof = dict(day='2026-12-18', commit='f'*40, files={'index.html':'a'*64, '.nojekyll':'b'*64})
    (tmp_path/'online_receipt.json').write_text(json.dumps(proof))
    result = dict(day=proof['day'], status='finished', ok=True, commit=proof['commit'],
                  checked_at='2026-12-18T13:50:00+00:00', files={'index.html':dict(ok=True,http=200,sha256='a'*64)})
    def passed():
        (tmp_path/'pages_readback.json').write_text(json.dumps(result))
        return observer.assess(now, plan, sample(plan, tmp_path, now))['19']
    assert passed()
    result['commit'] = '1'*40
    assert not passed()
    result.update(commit=proof['commit'], files={})
    assert not passed()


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
