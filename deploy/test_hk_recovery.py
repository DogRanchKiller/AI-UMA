"""仅用临时收盘档验证香港晚间接续。"""
from datetime import datetime
import importlib.util
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import pandas as pd
import pytest

import ashare
from ashare import bars, day_status, fund_repair, paths, web_stock
from deploy import hk_probe, hk_recovery as recovery, observer


DAY = '2026-12-23'


def clock(hm):
    return datetime.fromisoformat(f'{DAY}T{hm}+08:00')


@pytest.fixture
def home(tmp_path,monkeypatch):
    state = tmp_path/'state'
    data = state/'data'
    for name, path in dict(HOME=state,DATA=data,DAILY=data/'daily',BARS=data/'bars.csv.gz',
                           REPORTS=state/'复盘',LOG=data/'run.log').items():
        monkeypatch.setattr(paths,name,path)
    state.mkdir()
    monkeypatch.setattr(paths,'PUSH_ENABLED',True)
    monkeypatch.setattr(sys,'path',sys.path.copy())
    busy = set()
    def flock(file,flags):
        assert flags == 3
        if Path(file.name).stem in busy:
            raise BlockingIOError
    monkeypatch.setitem(sys.modules,'fcntl',SimpleNamespace(flock=flock,LOCK_EX=1,LOCK_NB=2))
    return busy


@pytest.fixture
def evening(home,monkeypatch):
    folder = paths.DATA/'automation'/DAY
    folder.mkdir(parents=True)
    (folder/'2215-report.json').write_text('{"code":1}')
    monkeypatch.setattr(recovery,'datetime',SimpleNamespace(now=lambda tz:clock('22:32')))
    monkeypatch.setattr(fund_repair,'datetime',recovery.datetime)
    monkeypatch.setattr(recovery.automation,'_ready',lambda day:True)
    monkeypatch.setattr(recovery.automation,'_note_plan',lambda *args:(None,'旧稿',None))
    calls = []
    missing = {'fund','wealth'}
    def inspect(day):
        return {key:(key not in missing,'') for key in
                ('bars','flow','paper','ai','feed','fund','trend','model','decision','site','wealth')}
    def command(argv,**kwargs):
        if argv[-1] == 'market':
            assert Path(argv[-2]).name == 'hk_wealth.py'
            missing.discard('wealth')
            calls.append('market')
        else:
            calls.append(' '.join(argv[3:]))
    def report(day,repair):
        assert not repair
        calls.append('report')
        return ['D1结算']
    monkeypatch.setattr(recovery,'inspect_day',inspect)
    monkeypatch.setattr(recovery.automation,'_audit',report)
    monkeypatch.setattr(recovery.subprocess,'run',command)
    return folder,calls,missing


def test_busy_audit_then_report_recovers_market_once(home,evening,monkeypatch):
    folder,calls,missing = evening
    feed = paths.DATA/'decision'/f'{DAY}.json'
    feed.parent.mkdir()
    feed.write_text(json.dumps(dict(day=DAY,updated=DAY+'T20:47',reports={},quotes={},news={},
                                    funds={'sh510300':{DAY:[4,None,10,'腾讯',None]}})))
    monkeypatch.setattr(fund_repair.feed.allocation,'build',lambda day:dict(funds=[dict(code='sh510300')]))
    def nav(code,start,day,dates,attempt):
        assert code == 'sh510300' and start == day == DAY and dates == {DAY}
        calls.append('nav')
        missing.remove('fund')
        return {DAY:4.01},{}
    monkeypatch.setattr(fund_repair.feed,'_nav',nav)
    home.add('audit')
    recovery.run(clock('22:05'))
    home.clear()
    home.add('report')
    recovery.run(clock('22:20'))
    home.clear()
    assert not calls
    assert json.loads((folder/'2205-recover.json').read_bytes())['busy'] == 'audit'
    assert json.loads((folder/'2220-recover.json').read_bytes())['busy'] == 'report'
    recovery.run(clock('22:31'))
    recovery.run(clock('22:31'))
    assert calls == ['nav','ashare.decision_feed offline','ashare live','market','report']
    updated = json.loads(feed.read_bytes())
    assert updated['updated'] == DAY+'T20:47' and updated['funds']['sh510300'][DAY][1] == 4.01
    record = json.loads((folder/'2231-recover.json').read_bytes())
    assert record['before']['fund'][0] is False and record['after']['fund'][0] is True
    assert record['pending'] == ['report'] and record['report_pending'] == ['D1结算']
    assert (folder/'2215-report.json').read_text() == '{"code":1}'


def test_interrupted_offline_refresh_resumes_without_repeating_feed(evening):
    folder,calls,missing = evening
    missing.add('decision')
    (folder/'2205-recover.json').write_text(json.dumps(dict(steps={'nav':'执行完成','decision':'执行中'})))
    recovery.run(clock('22:20'))
    assert calls == ['ashare.decision_feed offline','ashare live','market','report']


def test_core_recheck_requires_current_business_proof(evening, monkeypatch):
    folder, calls, missing = evening
    (paths.HOME/'core_only_enabled').touch()
    monkeypatch.setattr(day_status, 'repair', lambda now, attempt: None)
    monkeypatch.setattr(recovery.backup, 'sync_mainline', lambda log: None)
    monkeypatch.setattr(recovery, 'inspect_day', lambda day: {'bars': (True, '')})
    missing.clear()
    missing.add('封存')
    monkeypatch.setattr(day_status, 'inspect', lambda day: dict(
        day=day, status='部分缺失' if missing else '正常', missing=sorted(missing)))
    due = clock('22:15')
    original = folder/'2215-report.json'
    original.write_text(json.dumps(dict(job='report', code=0, start=due.isoformat(), end=due.isoformat())))
    day_status.run('report', due)
    first = paths.DATA/'mainline'/DAY/'status.json'
    saved = [p.read_bytes() for p in (original, first)]
    plan = {'05':due.isoformat()}
    path = paths.HOME/'observer.json'

    def check(hm):
        now = clock(hm)
        records = hk_probe.collect(plan, paths.DATA, paths.HOME, paths.HOME)
        records['00'] = [now.isoformat()]*2
        return observer.record(path, now, observer.assess(now, plan, records), core=True)

    recovery.run(clock('22:20'))
    partial = json.loads((folder/'2220-recover.json').read_bytes())
    assert partial['report_pending'] == ['封存'] and partial['pending'] == ['report']
    assert check('22:25') == ['首报 日终巡检及业务完整性']
    missing.clear()
    assert check('22:30') == []
    recovery.run(clock('22:31'))
    done = json.loads((folder/'2231-recover.json').read_bytes())
    assert done['report_pending'] == done['pending'] == []
    assert check('22:35') == ['恢复 日终巡检及业务完整性']
    assert check('22:40') == []
    assert [p.read_bytes() for p in (original, first)] == saved and not calls


def test_core_report_error_remains_pending(evening, monkeypatch):
    folder, _, _ = evening
    (paths.HOME/'core_only_enabled').touch()
    monkeypatch.setattr(recovery, 'inspect_day', lambda day: {'bars': (True, '')})
    monkeypatch.setattr(day_status, 'repair', lambda now, attempt: None)
    def fail(job, now):
        raise OSError('fixture')
    monkeypatch.setattr(day_status, 'run', fail)
    recovery.run(clock('22:20'))
    receipt = json.loads((folder/'2220-recover.json').read_bytes())
    assert receipt['pending'] == ['report'] and receipt['steps']['report'] == 'OSError'


def test_recovery_stops_when_last_step_crosses_midnight(evening, monkeypatch):
    folder, calls, missing = evening
    missing.clear()
    times = iter([clock('23:59'), clock('00:01').replace(day=24)])
    monkeypatch.setattr(recovery, 'datetime', SimpleNamespace(now=lambda tz: next(times)))
    with pytest.raises(ValueError, match='跨日停止恢复'):
        recovery.run(clock('22:05'))
    receipt = json.loads((folder/'2205-recover.json').read_bytes())
    assert receipt['stopped'] == '跨日停止恢复' and 'end' not in receipt
    assert not calls and not (folder.parent/'2026-12-24').exists()


def test_later_brief_only_refreshes_market(evening,monkeypatch):
    folder,calls,missing = evening
    def nav(day):
        calls.append('nav')
        return False
    monkeypatch.setattr(fund_repair,'fill_nav',nav)
    recovery.run(clock('22:05'))
    missing.add('wealth')
    recovery.run(clock('22:20'))
    recovery.run(clock('22:31'))
    assert calls == ['nav','market','market','report']
    assert json.loads((folder/'2205-recover.json').read_bytes())['steps']['nav'] == '未补入'
    assert not (folder/'2231-recover.json').exists()


@pytest.mark.parametrize('feed_ok',[True,False])
def test_sealed_scan_never_replaced(evening,feed_ok):
    folder,calls,missing = evening
    if not feed_ok:
        missing.add('feed')
    scan = paths.DATA/'scout'/DAY/'saved/scan.json'
    scan.parent.mkdir(parents=True)
    scan.write_text('{}')
    recovery.run(clock('22:05'))
    assert calls == ['market']
    assert 'fund' in json.loads((folder/'2205-recover.json').read_bytes())['pending']
    assert scan.read_text() == '{}'


@pytest.fixture
def wealth(home,monkeypatch):
    spec = importlib.util.spec_from_file_location('ashare.brief',Path(__file__).parent/'wealth/ashare/brief.py')
    brief = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(brief)
    monkeypatch.setattr(ashare,'brief',brief)
    spec = importlib.util.spec_from_file_location('hk_wealth',Path(__file__).with_name('hk_wealth.py'))
    wealth = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(wealth)
    return wealth


def test_wealth_busy_retry_skips_without_claiming_success(wealth,home,monkeypatch,capsys):
    monkeypatch.setattr(ashare,'finance_watch',SimpleNamespace(STAGES={'close':('1626','1638')}),raising=False)
    monkeypatch.setattr(ashare,'wealth_feed',SimpleNamespace(),raising=False)
    def failed(*args):
        raise BlockingIOError('封存写入异常')
    monkeypatch.setattr(wealth,'archive',failed)
    home.add('wealth')
    dest = paths.DATA/'archives'
    wealth.live(clock('16:31'),paths.DATA,dest,paths.HOME)
    assert '本次跳过' in capsys.readouterr().out and not (dest/DAY/'close.done').exists()
    home.clear()
    with pytest.raises(BlockingIOError,match='封存写入异常'):
        wealth.live(clock('16:38'),paths.DATA,dest,paths.HOME)
    assert 'ALERT' in capsys.readouterr().out and not (dest/DAY/'close.done').exists()


def test_unified_recovery_rechecks_wealth_and_keeps_original_gaps(home,monkeypatch):
    for name in ('formal','private_jobs','core_only','independent','unified'):
        (paths.HOME/f'{name}_enabled').touch()
    monkeypatch.setattr(recovery,'datetime',SimpleNamespace(now=lambda tz:clock('16:56')))
    monkeypatch.setattr(day_status,'repair',lambda now,attempt:None)
    monkeypatch.setattr(day_status,'close_check',lambda day:(True,'已核'))
    monkeypatch.setattr(day_status,'books',lambda day:{key:(True,'') for key in ('A1','A2','D1')})
    calls = []
    monkeypatch.setattr(recovery,'unified_status',lambda day,now:(False,'封存有缺口：资金' if calls else '缺简报'))
    monkeypatch.setattr(recovery,'sync_close',lambda now:calls.append(now))
    recovery.run(clock('16:55'))
    receipt = json.loads((paths.DATA/'automation'/DAY/'1655-recover.json').read_bytes())
    assert calls==[clock('16:56')] and receipt['steps']=={'wealth':'执行完成'}
    assert receipt['before']['wealth']==[False,'缺简报'] and receipt['after']['wealth']==[False,'封存有缺口：资金']
    assert 'wealth' in receipt['pending']


def test_wealth_probe_requires_seal_receipt_and_clean_business_result(home):
    import gzip
    from hashlib import sha256
    (paths.HOME/'unified_enabled').touch()
    dest = paths.DATA/'acceptance/wealth/W02/hongkong'
    folder = dest/DAY
    folder.mkdir(parents=True)
    raw = b'{}'
    revision = sha256(raw).hexdigest()
    (folder/(revision+'.json')).write_bytes(raw)
    seal = json.dumps(dict(day=DAY,stage='close',receipt=revision,mode='live',issues=['LATE'])).encode()
    digest = sha256(seal).hexdigest()
    (folder/f'close-{digest}.json.gz').write_bytes(gzip.compress(seal))
    plan = {'13':clock('16:26').isoformat()}
    assert hk_probe.collect(plan,paths.DATA,dest,None)['13'][1] is None
    (folder/'close.done').write_text(f'{DAY} close {digest[:12]}')
    assert hk_probe.success('13',clock('16:26'),paths.DATA,dest,None) is None
    (folder/(revision+'.json')).write_bytes(b'changed')
    with pytest.raises(ValueError,match='封存'):
        hk_probe.success('13',clock('16:26'),paths.DATA,dest,None)


def test_market_without_brief_reads_numeric_split_flows(wealth):
    folder = paths.day_dir(DAY)
    office = paths.HOME.parent/'office'
    dest = paths.DATA/'acceptance/wealth/W02/hongkong'
    for path in (folder,paths.REPORTS,office):
        path.mkdir(parents=True)
    (folder/'summary.json').write_text(json.dumps(dict(day=DAY,zt=1)))
    (folder/'picks.csv').write_text('list,code,name,industry,boards,close,net_am,net_pm\n'
                                    'first,sh600000,样本,示例,1,10,4.25,-1.25\n','utf-8-sig')
    for name,label,amount,net in [('midday','midday_source',50,4.25),('market','source',100,3)]:
        (folder/f'{label}.txt').write_text('东财','utf8')
        (folder/f'{name}.csv').write_text('trade_date,code,name,pct,amount,net_main\n'
                                          f'{DAY},sh600000,样本,1,{amount},{net}\n','utf-8-sig')
    q = dict(name='样本',industry='示例',close=10,pct=1,ma20=9,volume=20,nets=[3],am=4.25,pm=-1.25)
    page = json.dumps(dict(day=DAY,stocks={'sh600000':q}))
    (paths.REPORTS/'个股分析.html').write_text('<script type="application/json" id="stock-data">'+page+'</script>','utf8')
    bars.save(pd.DataFrame([[DAY,'sh600000',9,11,9,10,9,20,100,1]],columns=bars.COLS),paths.BARS)
    assert wealth.market(paths.DATA,office,DAY,dest)==1
    assert json.loads((office/'market.json').read_bytes())['groups']['short']==['sh600000']
    assert not (paths.DATA/'brief'/f'{DAY}.json').exists()


def test_final_market_uses_latest_batch_and_preserves_archive(wealth):
    data = paths.DATA
    dest = data/'acceptance/wealth/W02/hongkong'
    office = paths.HOME.parent/'office'
    folder = paths.day_dir(DAY)
    for path in (folder,data/'decision',data/'brief',paths.REPORTS,office,dest/DAY):
        path.mkdir(parents=True)
    done = dest/DAY/'final.done'
    done.write_text('original')
    (folder/'summary.json').write_text(json.dumps(dict(day=DAY)))
    (folder/'picks.csv').write_text('code\nsh600000\n')
    feed = data/'decision'/f'{DAY}.json'
    decision = dict(day=DAY,updated=DAY+'T20:47',news={})
    feed.write_text(json.dumps(decision))
    src = data/'brief'/f'{DAY}.json'
    src.write_text(json.dumps(dict(day=DAY,groups={'short':['sh600000']})))
    q = dict(name='样本',industry='示例',close=10,pct=1,ma20=9,volume=20,nets=[3])
    payload = dict(day=DAY,stocks={'sh600000':q},updated='20:47',disclosureVersion=web_stock.disclosure_version(decision))
    page = paths.REPORTS/'个股分析.html'
    page.write_text('<script type="application/json" id="stock-data">'+json.dumps(payload)+'</script>','utf8')
    bars.save(pd.DataFrame([[DAY,'sh600000',9,11,9,10,9,20,100,1]],columns=bars.COLS),paths.BARS)
    market = office/'market.json'
    quotes = office/'quotes.js'
    wealth.market(data,office,DAY,dest,final_batch=True)
    assert recovery.wealth_status(DAY)[0]
    old = json.loads(market.read_bytes())
    os.utime(quotes,(1,1))
    assert not recovery.wealth_status(DAY)[0]
    src.write_text(json.dumps(dict(day=DAY,groups={'trend':['sh600000']})))
    wealth.market(data,office,DAY,dest,final_batch=True)
    current = json.loads(market.read_bytes())
    assert current['quoteVersion'] != old['quoteVersion'] and current['groups'] == {'trend':['sh600000']}
    assert recovery.wealth_status(DAY)[0]
    feed.write_text(json.dumps(dict(decision,updated=DAY+'T21:40')))
    assert not recovery.wealth_status(DAY)[0]
    with pytest.raises(ValueError,match='不同批'):
        wealth.market(data,office,DAY,dest,final_batch=True)
    assert json.loads(market.read_bytes()) == current and done.read_text() == 'original'
