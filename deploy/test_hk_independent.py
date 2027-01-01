"""香港独立调度验收。只用合成开关、业务原件、cron 和发送回执。"""
from collections import Counter
from datetime import date, datetime, timedelta
import json
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from ashare import automation, backup, day_seal, day_status, duty, paths, scorecard
from deploy import hk_probe, hk_recovery, hk_runtime, hk_schedule, observer
from deploy.test_hk_schedule import expand
from deploy.test_wechat_hk import channel


def at(hm, day='2027-01-04'):
    return datetime.fromisoformat(f'{day}T{hm}+08:00')


@pytest.fixture
def state(tmp_path, monkeypatch):
    home = tmp_path/'state'
    home.mkdir()
    (tmp_path/'handover.json').write_bytes(b'{}')
    for name in ('formal','private_jobs','core_only','independent','notify'):
        (home/f'{name}_enabled').touch()
    for key,value in dict(HOME=home,DATA=home/'data',DAILY=home/'data/daily',LOG=home/'run.log',PUSH_ENABLED=False).items():
        monkeypatch.setattr(paths,key,value)
    monkeypatch.setattr(hk_runtime,'FORMAL',home)
    monkeypatch.setattr(hk_runtime,'current_home',lambda **kw:home)
    monkeypatch.setattr(sys,'path',sys.path.copy())
    monkeypatch.delenv('UMA_SCHEDULE',raising=False)
    monkeypatch.setenv('ASHARE_HOME',str(home))
    monkeypatch.setenv('PATH',hk_runtime.os.environ['PATH'])
    monkeypatch.setitem(sys.modules,'fcntl',SimpleNamespace(flock=lambda *a:None,LOCK_EX=1,LOCK_NB=2))
    return home


def test_install_switches_and_restore(state,monkeypatch):
    foreign = b'# other\r\n0 0 * * * echo test\n'
    core = hk_schedule.merged_cron(foreign,core=True)
    cron = hk_schedule.merged_cron(core,independent=True)
    assert hk_schedule.merged_cron(cron,independent=True) == cron
    assert hk_schedule.merged_cron(cron,remove=True) == foreign
    assert hk_schedule.installation(state,cron)['ok']
    assert not hk_runtime.independent_schedule('tick') and paths.core_only() and not paths.research_jobs()
    rows = cron[len(foreign):].splitlines(keepends=True)
    assert foreign+b''.join(row for row in rows if b'independent_enabled' not in row) == core
    addon = [row for row in rows if b'independent_enabled' in row]
    assert all(all(f'state/{flag}_enabled'.encode() in row for flag in ('formal','private_jobs','core_only','independent'))
               and b'export UMA_SCHEDULE=independent' in row for row in addon)
    for actual,ok in [(cron,True),(core,False),(hk_schedule.merged_cron(foreign),False),
                      (cron+rows[0],False),(cron.replace(rows[-1],rows[0]),False)]:
        monkeypatch.setattr(hk_probe.subprocess,'check_output',lambda *a,**kw:actual)
        assert hk_probe.snapshot({},lambda:state)['runtime'] is ok
    with pytest.raises(RuntimeError,match='开关'):
        hk_runtime.run('preopen')
    monkeypatch.setenv('UMA_SCHEDULE','independent')
    for name in ('formal','private_jobs','core_only'):
        flag = state/f'{name}_enabled'
        flag.unlink()
        assert not hk_schedule.installation(state,cron)['ok']
        with pytest.raises(RuntimeError,match='开关'):
            hk_runtime.run('preopen')
        flag.touch()
    (state/'independent_enabled').unlink()
    with pytest.raises(RuntimeError,match='开关'):
        hk_runtime.run('preopen')
    monkeypatch.delenv('UMA_SCHEDULE')
    off = hk_schedule.installation(state,cron)
    assert off['ok'] and off['mode']=='core' and off['installed']=='independent'
    assert not hk_schedule.installation(state,cron.replace(addon[0],b''))['ok']
    assert duty.due(at('21:25')) == ['scorecard']
    (state/'independent_enabled').touch()
    assert hk_schedule.installation(state,cron)['ok']
    (state/'independent_enabled').unlink()
    assert hk_schedule.merged_cron(cron,core=True) == core and hk_schedule.installation(state,core)['ok']
    (state/'core_only_enabled').unlink()
    full = hk_schedule.merged_cron(foreign)
    assert hk_schedule.merged_cron(cron) == full and hk_schedule.installation(state,full)['ok']
    assert hk_schedule.merged_cron(full,independent=True)==cron
    with pytest.raises(ValueError):
        hk_schedule.template(core=True,independent=True)


@pytest.mark.parametrize('day',[date(2026,12,28)+timedelta(days=n) for n in range(8)])
def test_printed_slots_match_real_duty_across_new_year(state,day):
    slots = Counter()
    for row in hk_schedule.merged_cron(b'',independent=True).decode().splitlines():
        minutes,hour,_,_,dow,command = row.split(maxsplit=5)
        if day.isoweekday()%7 not in expand(dow,7):
            continue
        if 'hk_runtime.py ' in command:
            mode = command.partition('hk_runtime.py ')[2].split()[0]
        else:
            mode = 'backup' if 'hk_backup.py save' in command else 'pages'
        for minute in expand(minutes,60):
            slots[int(hour)*60+minute,mode] += 1
    assert set(slots.values()) == {1}
    plan = hk_schedule.coverage(day,independent=True)
    actual = []
    for minute in range(1440):
        clock = at('00:00',str(day))+timedelta(minutes=minute)
        for mode in ('tick','guard'):
            for job in duty.due(clock,guard=mode=='guard'):
                assert slots[minute,mode] == 1
                actual.append(dict(at=clock.strftime('%H:%M'),mode=mode,job=job))
    assert actual == [r for r in plan['events'] if r['mode'] in ('tick','guard')]
    counts = plan['counts']
    assert counts['million'] == 1 and slots[990,'million'] == 1
    assert counts['resources'] == 288 and counts['backup'] == 1
    assert not {'wealth','notify','regime','research','brief'} & {mode for _,mode in slots}
    if day in (date(2027,1,1),date(2027,1,2),date(2027,1,3)):
        assert set(counts) == ({'resources','backup','inspect','cold','million'} if day.day == 1 else {'resources','backup','inspect','million'})
        return
    assert counts['capture'] == 242 and counts['guard'] == 244 and counts['recover'] == 5
    assert counts['preopen'] == counts['pages'] == counts['scorecard'] == counts['audit'] == counts['report'] == 1
    assert slots[525,'preopen'] == slots[1215,'scout-local'] == slots[1405,'pages'] == 1
    assert not slots[1366,'inspect'] and slots[1430,'inspect']==1
    assert [(r['at'],r['job']) for r in actual if r['at'] >= '21:00'] == [
        ('21:25','scorecard'),('21:40','audit'),('22:15','report')]


def test_unified_stages_and_notices_are_additive_and_gated(state):
    original = hk_schedule.merged_cron(b'', independent=True)
    cron = hk_schedule.merged_cron(original, unified=True)
    assert hk_schedule.merged_cron(cron, independent=True) == original
    assert b''.join(row for row in cron.splitlines(True) if b'unified_enabled' not in row) == original
    rows = [row for row in cron.splitlines() if b'unified_enabled' in row]
    assert all(b'independent_enabled' in row and b'core_only_enabled' in row for row in rows)
    assert all(b'notify_enabled' in row for row in rows if b'hk_wealth.py notify' in row)
    assert hk_schedule.installation(state, cron)['mode'] == 'independent'
    (state/'unified_enabled').touch()
    check = hk_schedule.installation(state, cron)
    assert check['ok'] and check['mode'] == check['installed'] == 'unified'
    assert set(observer.independent_plan(at('19:55'), state)) == {'11','12','13','26'}
    (state/'relay_enabled').touch()
    assert set(observer.independent_plan(at('19:56'), state)) == {'11','12','13','14','20','21','22','23','26','30'}
    (state/'preopen_notify_enabled').touch()
    assert set(observer.independent_plan(at('22:02'),state)) == {'11','12','13','14','20','21','22','23','26','30','31'}
    assert not hk_schedule.installation(state, original)['ok']
    assert not hk_schedule.installation(state, cron + rows[0] + b'\n')['ok']
    (state/'independent_enabled').unlink()
    assert not hk_schedule.installation(state, cron)['ok']
    events = hk_schedule.coverage(date(2026,12,28), unified=True)['events']
    by_job = {name:[e['at'] for e in events if e['job']==name] for name in
              ('wealth.am','wealth.noon','wealth.close','wealth.final','notify','million','scout-local')}
    assert by_job == {'wealth.am':['09:46','09:51','09:58'], 'wealth.noon':['12:36','12:41','12:48'],
                      'wealth.close':['16:26','16:31','16:38'], 'wealth.final':['19:36','19:41','19:48'],
                      'notify':['08:30','09:29','11:35','14:30','16:30','22:00'], 'million':['16:30'], 'scout-local':['20:15']}
    holiday = hk_schedule.coverage(date(2027,1,1), unified=True)['counts']
    assert holiday['million'] == 1 and not any(k.startswith('wealth.') or k=='notify' for k in holiday)


def test_session_brief_keeps_missing_plan_and_version(channel):
    from ashare import evo_store
    pre, wealth, post = channel
    clock = at('08:30')
    row = dict(at=at('08:12').isoformat(),day=str(clock.date()),prior='2026-12-31',plan='缺事前预案',
               sectors=[],ranked=[],holdings={},gaps=['隔夜待核'],universe=3000,phase='盘前',reason='缺少公告原文')
    row['id'] = evo_store.digest(row)
    evo_store.seal(pre.DATA/'session-review'/row['day']/'0812.json',row)
    day,stamp,rows = wealth.ai_brief(pre,clock.date(),'0830')
    assert hk_probe.complete_report(clock,'0830',stamp,rows)
    assert '缺事前预案' in rows[0][1] and row['id'][:10] in rows[0][1] and rows[1][1]=='缺少公告原文'
    assert not post.called


def test_unified_six_full_notices_have_distinct_receipts(channel, monkeypatch):
    from ashare import evo_store
    pre, wealth, post = channel
    monkeypatch.setenv('ASHARE_HOME', str(pre.STATE))
    pre.ROOT = pre.WX.parent/'ashare-preopen'
    (pre.ROOT/'reports').mkdir(parents=True)
    (pre.ROOT/'reader.bin').write_bytes(b'fixture')
    for flag in ('core_only','independent','unified','relay','preopen_notify'):
        (pre.STATE/f'{flag}_enabled').touch()
    for day in ('2026-12-31','2027-01-04'):
        folder = pre.DATA/'ai-runs'/day
        folder.mkdir(parents=True)
        pre.dump(folder/'close-1.json',dict(prospective=True,packet=dict(date=day,facts='收盘样例'),
                 answer=dict(date=day,summary='观察',counter='局限',verify='核对')))
    for hm in ('08:12','09:27','11:30','14:26','15:00'):
        row = dict(day='2027-01-04',prior='2026-12-31',at=at(hm).isoformat(),ranked=[],plan='缺事前预案',
                   reason='样本不足',gaps=[],holdings={},sectors=[],covered=1,universe=2)
        row['id'] = evo_store.digest(row)
        evo_store.seal(pre.DATA/'session-review'/row['day']/(hm.replace(':','')+'.json'),row)
    evo_store.seal(pre.DATA/'automation/2027-01-04/2045-scout-local.json',
                   dict(day='2027-01-04',at=at('20:53').isoformat(),finance_version='c'*64))
    evo_store.seal(pre.DATA/'ai_million/research/2027-01-05.json',dict(day='2027-01-04',target='2027-01-05',study=dict(version='c'*64),
        packet=dict(decision=dict(id='b'*64)),reviewed_at=at('21:44').isoformat(),finished_at=at('21:45').isoformat(),
        model='decision',reason='缺原件',status='缺资料',reports=[]))
    pre.link = lambda *_: pre.URL+'A'*100
    for key,hm in [('20','08:30'),('30','09:29'),('21','11:35'),('22','14:30'),('23','16:30'),('31','22:00')]:
        pre.now = lambda:at(hm)
        for _ in range(2):
            wealth.notify(hm.replace(':',''))
        assert hk_probe.success(key,at(hm),pre.DATA,None,pre.WX) == at(hm)
        path = pre.ROOT/'reports'/f"2027-01-04-wealth-{hm.replace(':','')}.json"
        day,source,rows = pre.read(path)
        if hm=='08:30':
            pre.now = lambda:at('08:45')
            pre.independent_morning(pre.now(),deliver=pre.send)
            assert hk_probe.success('26',pre.now(),pre.DATA,None,pre.WX)==pre.now() and post.call_count==1
        if hm=='14:30':
            assert source=='2027-01-04 14:26'
            pre.dump(path,[day,source,[rows[0],['AI 观察','被替换的内容'],*rows[2:]]])
            assert hk_probe.success(key,at(hm),pre.DATA,None,pre.WX) is None
        if hm=='16:30':
            assert '模拟日结待核' in rows[0][1]
        if hm=='22:00':
            assert '2027-01-05 · 缺资料' in rows[0][1] and 'bbbbbbbbbb' in rows[0][1]
        for bad_source,bad_rows in [(source,rows[:-1]), ('2026-12-30',rows),
                                    (source,rows[:-1]+[['待核对','   ']])]:
            pre.dump(path,[day,bad_source,bad_rows])
            assert hk_probe.success(key,at(hm),pre.DATA,None,pre.WX) is None
    assert post.call_count == 6
    assert len({r.kwargs['json']['client_msg_id'] for r in post.call_args_list}) == 6


def test_risk_collapses_same_minute_and_only_sends_deterioration(channel):
    from ashare import evo_store, wechat_brief
    pre,_,post = channel
    (pre.ROOT/'reports').mkdir()
    (pre.ROOT/'reader.bin').write_bytes((1000).to_bytes(4,'big')+bytes(range(48)))
    for flag in ('independent','unified','research_jobs'):
        (pre.STATE/f'{flag}_enabled').touch()
    codes = ['sh600000','sh600036']
    for hm in ('10:01','10:02'):
        pre.now = lambda:at(hm)
        row = dict(day='2027-01-04',at=at(hm).isoformat(),holdings={codes[0]:{}},blocked={codes[1]:[]},
                   watch={c:dict(issues=['低于观察区间']) for c in codes})
        row['id'] = evo_store.digest(row)
        evo_store.seal(pre.DATA/'session-review'/row['day']/(hm.replace(':','')+'.json'),row)
        for _ in range(2):
            wechat_brief.risk(pre,pre.DATA,row)
    assert post.call_count==1
    payload = post.call_args.kwargs['json']
    assert payload['url'].startswith(pre.URL) and not any(c in str(payload) for c in codes)
    entry, = (pre.DATA/'session-review/2027-01-04/notices').glob('*.json')
    report = pre.read(entry)
    assert all(c in str(report['report']) for c in codes) and report['receipt']['status']=='accepted'


@pytest.mark.parametrize('fault',['unknown','rejected','blocked'])
def test_morning_fault_never_becomes_second_submission(channel,fault):
    from deploy.test_wechat_hk import reply
    import requests
    pre,wealth,post = channel
    for name in ('core_only','unified','independent','preopen_notify'):
        (pre.STATE/f'{name}_enabled').touch()
    pre.now = lambda:at('08:30')
    if fault=='unknown':
        post.side_effect=requests.Timeout()
    elif fault=='rejected':
        post.return_value=reply(dict(errcode=40001))
    else:
        pre.wx.authorize=MagicMock(side_effect=ValueError())
    for _ in range(2):
        with pytest.raises(RuntimeError):
            wealth.notify('0830')
    assert pre.read(pre.WX/'analysis-20270104-wealth-0830.json')['status']==fault
    pre.close_record=lambda *a,**kw:dict(packet=dict(date='2026-12-31',facts='事实'),answer=dict(summary='摘要',counter='局限',verify='核对'))
    pre.now = lambda:at('08:45')
    pre.independent_morning(pre.now(),deliver=pre.send)
    assert post.call_count==int(fault!='blocked') and not (pre.WX/'analysis-20270104-preopen.json').exists()


@pytest.mark.parametrize('notify',[False,True])
def test_preopen_checks_previous_session_and_separate_notice(channel,monkeypatch,notify):
    pre,_,post = channel
    monkeypatch.setenv('UMA_SCHEDULE','independent')
    for name in ('core_only','independent','relay'):
        (pre.STATE/f'{name}_enabled').touch()
    pre.ROOT = pre.WX.parent/'ashare-preopen'
    (pre.ROOT/'reports').mkdir(parents=True)
    (pre.ROOT/'reader.bin').write_bytes(b'fixture')
    folder = pre.DATA/'ai-runs/2026-12-31'
    folder.mkdir(parents=True)
    pre.dump(folder/'close-1.json',dict(prospective=True,packet=dict(date=folder.name,facts='昨日市场'),
                                        answer=dict(date=folder.name,summary='观察',counter='局限',verify='待核')))
    plan = pre.DATA/'decision/D1/plans/2027-01-04.json'
    plan.parent.mkdir(parents=True)
    plan.write_bytes(b'{}')
    pre.now = lambda:at('08:45')
    pre.link = lambda *_:pre.URL+'A'*100
    ask = MagicMock(side_effect=AssertionError('不应调用外部模型'))
    monkeypatch.setattr(pre.ai_relay,'ask',ask)
    pre.independent_morning(at('08:45','2027-01-01'),deliver=pre.send)
    pre.independent_morning(at('08:46'),deliver=pre.send)
    assert not (pre.DATA/'automation').exists()
    if notify:
        (pre.STATE/'preopen_notify_enabled').touch()
    for _ in range(2):
        pre.independent_morning(pre.now(),deliver=pre.send)
    receipt = pre.DATA/'automation/2027-01-04/0845-preopen.json'
    assert pre.read(receipt)['source'] == '2026-12-31' and not ask.called and post.call_count == int(notify)
    assert hk_probe.success('26',pre.now(),pre.DATA,None,pre.WX) == pre.now()
    if notify:
        assert hk_probe.success('24',pre.now(),pre.DATA,None,pre.WX) == pre.now()
        report = pre.ROOT/'reports/2027-01-04-morning.json'
        day,source,rows = pre.read(report)
        pre.dump(report,[day,source,rows[:-1]])
        assert hk_probe.success('24',pre.now(),pre.DATA,None,pre.WX) is None
    with pytest.raises(ValueError,match='待核'):
        pre.independent_morning(at('08:45','2027-01-05'),deliver=pre.send)
    assert post.call_count == int(notify)


def test_local_scan_does_not_enable_legacy_research(state,monkeypatch):
    from ashare import ai_relay, scout, scout_archive, scout_pipeline
    monkeypatch.setenv('UMA_SCHEDULE','independent')
    monkeypatch.setattr(hk_runtime,'NOW',at('20:15'))
    for flag in ('research_jobs','relay'):
        (state/f'{flag}_enabled').touch()
    (state/'scout-approvals').mkdir()
    (state/'scout-approvals/market.json').write_bytes(b'{}')
    assert not paths.research_jobs()
    with pytest.raises(RuntimeError,match='本地初筛'):
        hk_runtime.run('scout-local')
    (state/'scout_local_enabled').touch()
    for obj, name in ((scout_archive,'freeze'),(scout_pipeline,'review'),(ai_relay,'ask'),(scout,'_industry_snapshot')):
        monkeypatch.setattr(obj,name,lambda *a,**kw:pytest.fail('触发额外研究或请求'))
    folder = paths.day_dir('2027-01-04')
    folder.mkdir(parents=True)
    (folder/'summary.json').write_bytes(b'{"day":"2027-01-04","zt":1}')
    (folder/'source.txt').write_text('东财',encoding='utf8')
    (folder/'market.csv').write_text('code,name,trade_date,close,pct,volume,amount,net_main\n'
                                     'sz000001,甲,2027-01-04,10,10,100,10000,500\n',encoding='utf8')
    (folder/'picks.csv').write_bytes(b'code,list,close\nsz000001,first,10\n')
    (folder/'zt.csv').write_bytes(b'code\nsz000001\n')
    for _ in range(2):
        hk_runtime.run('scout-local')
    result = json.loads((paths.DATA/'automation/2027-01-04/2015-scout-local.json').read_bytes())
    assert result['ready'] and [r['code'] for r in result['candidates']] == ['sz000001']
    assert hk_probe.success('27',at('20:15'),paths.DATA,None,None) == at('20:15')
    assert not (paths.DATA/'scout').exists() and not paths.research_jobs()
    (state/'research_jobs_enabled').unlink()
    with pytest.raises(RuntimeError,match='本地初筛'):
        hk_runtime.run('scout-local')


def test_unified_collects_after_seal_once_and_continues_on_timeout(state,monkeypatch):
    from ashare import scout
    for flag in ('research_jobs','scout_local','unified'):
        (state/f'{flag}_enabled').touch()
    monkeypatch.setenv('UMA_SCHEDULE','independent')
    monkeypatch.setattr(hk_runtime,'NOW',at('20:15'))
    day = '2027-01-04'
    folder = paths.DATA/'automation'/day
    monkeypatch.setattr(scout,'build',lambda *a,**kw:dict(day=day,market_sha256='a'*64,universe={'sh600000':{}}))
    steps = []
    def run(cmd, **kwargs):
        assert (folder/'2015-scout-local.json').exists() and cmd[-2] == day
        steps.append(cmd[-1])
        if cmd[-1]=='links':
            raise hk_runtime.subprocess.TimeoutExpired(cmd,kwargs['timeout'])
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(hk_runtime.subprocess,'run',run)
    for _ in range(2):
        hk_runtime.run('scout-local')
    assert steps == ['industry','links','commodities','context','notice']
    result = json.loads((folder/'2015-finance.json').read_bytes())
    assert result['steps']['links']==124 and result['steps']['notice']==0


def test_s3_local_resume_sealed_input(state,monkeypatch):
    from ashare import million_jobs, scout
    monkeypatch.setenv('UMA_SCHEDULE','independent')
    monkeypatch.setattr(hk_runtime,'NOW',at('20:15'))
    for flag in ('research_jobs','scout_local','million_writer','million_relay'):
        (state/f'{flag}_enabled').touch()
    scan=dict(day='2027-01-04',coverage='样本',gaps=[],candidates=[],research={'candidates':[]},
              universe={'sh600000':dict(close=10)},flow_source='归档')
    monkeypatch.setattr(scout,'build',lambda *a,**kw:scan)
    calls=[]
    def research(packet,now):
        calls.append(packet['universe']['sh600000']['close'])
        if len(calls)==1:
            raise ValueError('研究失败')
        return dict(status='主动空仓')
    monkeypatch.setattr(million_jobs,'research',research)
    with pytest.raises(ValueError,match='研究失败'):
        hk_runtime.run('scout-local')
    scan['universe']['sh600000']['close']=15
    hk_runtime.run('scout-local')
    assert calls==[10,10]


@pytest.mark.parametrize('sealed', [False, True])
def test_unified_research_uses_completed_feed_and_keeps_early_scan(state, monkeypatch, sealed):
    from ashare import finance_packet, million_jobs, scout, session_review, wechat_brief
    for flag in ('research_jobs','scout_local','million_writer','million_relay','unified'):
        (state/f'{flag}_enabled').touch()
    day = '2027-01-04'
    monkeypatch.setenv('UMA_SCHEDULE','independent')
    monkeypatch.setattr(hk_runtime,'NOW',at('20:15'))
    monkeypatch.setattr(scout,'build',lambda *a,**kw:dict(day=day,universe={'sh600000':dict(close=10)}))
    research = MagicMock(return_value=dict(status='缺资料'))
    monkeypatch.setattr(million_jobs,'research',research)
    hk_runtime.run('scout-local')
    early = paths.DATA/'automation'/day/'2015-scout-local.json'
    original = early.read_bytes()
    assert not research.called
    assert '29' not in observer.independent_plan(at('20:30'),state)
    monkeypatch.delenv('UMA_SCHEDULE')
    monkeypatch.setattr(hk_runtime,'NOW',at('20:45'))
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return at('20:51')
    monkeypatch.setattr(hk_runtime,'datetime',Clock)
    launch = MagicMock(return_value=1)
    monkeypatch.setattr(duty,'launch',launch)
    with pytest.raises(SystemExit):
        hk_runtime.run('tick')
    launch.assert_called_once_with('feed',at('20:45'))
    launch.return_value = 0
    feed = paths.DATA/'decision'/f'{day}.json'
    feed.parent.mkdir(exist_ok=True)
    batch = dict(day=day,updated=day+'T16:48',collected_at=at('16:48').isoformat(),
                 reports={},quotes={'sh600000':dict(pe=18)},news={},funds={})
    feed.write_text(json.dumps(batch))
    with pytest.raises(ValueError,match='末次决策补数'):
        hk_runtime.run('tick')
    final = early.with_name('2045-scout-local.json')
    assert not research.called and not final.exists()
    fresh = dict(batch,updated=day+'T20:50',collected_at=at('20:50').isoformat(),quotes={'sh600000':dict(pe=23)})
    if sealed:
        folder = feed.parent/'supplements'/day
        folder.mkdir(parents=True)
        (folder/'20270104T205000000000.json').write_text(json.dumps(fresh))
        (folder/'20270104T205500000000.json').write_text(json.dumps(dict(batch,collected_at=at('20:55').isoformat())))
    else:
        feed.write_text(json.dumps(fresh))
    hk_runtime.run('tick')
    scan = json.loads(final.read_bytes())
    assert early.read_bytes()==original and json.loads(feed.read_bytes())==(batch if sealed else fresh)
    assert finance_packet.scan_at(paths.DATA,day,at('20:50'))==json.loads(original)
    research.assert_called_once_with(scan,at('20:51'))
    assert finance_packet.read(scan,at('20:51'))['stocks']['sh600000']['valuation']['value']=={'pe':23}
    assert observer.independent_plan(at('21:45'),state)['29']==at('20:45').isoformat()
    path = paths.DATA/'ai_million/research/2027-01-05.json'
    path.parent.mkdir(parents=True,exist_ok=True)
    result = dict(day=day,target='2027-01-05',model='decision',reason='观察',reports=[],status='主动空仓',packet={},
                  reviewed_at=at('21:02').isoformat(),finished_at=at('21:04').isoformat())
    path.write_text(json.dumps(result))
    assert session_review._base(paths.DATA,at('08:05','2027-01-05'))['plan']=='缺事前预案'
    for version, expected in [(json.loads(original)['finance_version'],None),(scan['finance_version'],at('21:04'))]:
        path.write_text(json.dumps(dict(result,study=dict(version=version))))
        assert hk_probe.success('29',at('20:45'),paths.DATA,None,None)==expected
        base = session_review._base(paths.DATA,at('08:05','2027-01-05'))
        if expected is None:
            with pytest.raises(ValueError,match='末次补数版本'):
                wechat_brief.scheduled(paths.DATA,at('22:00'))
            assert base['plan']=='缺事前预案'
        else:
            summary = wechat_brief.scheduled(paths.DATA,at('22:00'))[1][2][0][1]
            assert '研究待核' in summary and '主动空仓' not in summary
            assert base['plan']=='缺资料' and base['version']==version and base['audit']


@pytest.mark.parametrize('status',['请求结果待核','研究失败','缺答降级','缺资料'])
def test_failure_before_plan_keeps_actual_status_in_report_and_evidence(state,status):
    from ashare import evo_store, million_jobs, wechat_brief
    (state/'unified_enabled').touch()
    day, target, version = '2027-01-04','2027-01-05','a'*64
    evo_store.seal(paths.DATA/'automation'/day/'2045-scout-local.json',
                   dict(day=day,at=at('20:49').isoformat(),finance_version=version))
    evo_store.seal(paths.DATA/'ai_million/studies'/day/(version+'.json'),
                   dict(model='decision',status=status,version=version,at=at('20:50').isoformat()))
    _, report = wechat_brief.scheduled(paths.DATA,at('22:00'))
    assert status in report[2][0][1] and '模拟成交' in report[2][1][1]
    assert not hk_probe.complete_report(at('22:00'),'2200',report[1],report[2])
    proof = million_jobs.evidence(target)
    assert proof['research']==status and '事前研究'+status in proof['issues']
    assert not (paths.DATA/'ai_million/research'/f'{target}.json').exists()


def test_unverified_empty_plan_is_not_a_qualified_day(state):
    from ashare import evo_store, million_jobs, wechat_brief
    (state/'unified_enabled').touch()
    day, target, version = '2027-01-04','2027-01-05','a'*64
    evo_store.seal(paths.DATA/'automation'/day/'2045-scout-local.json',
                   dict(day=day,at=at('20:49').isoformat(),finance_version=version))
    evo_store.seal(paths.DATA/'ai_million/research'/f'{target}.json',dict(day=day,target=target,status='主动空仓',
        model='decision',study=dict(version=version),packet=dict(decision=dict(id='d'*64,verified=False)),
        reviewed_at=at('21:00').isoformat(),finished_at=at('21:01').isoformat(),reports=[],reason='观察'))
    evo_store.seal(paths.DATA/'ai_million/account.json',dict(days=[dict(day=target,equity=100000000,pnl=0)]))
    proof = million_jobs.evidence(target)
    assert proof['research']=='缺资料' and proof['issues']==['三模型身份及独立性待核']
    version,report = wechat_brief.scheduled(paths.DATA,at('22:00'))
    assert version=='d'*64 and '独立性待核' in report[2][0][1] and '不据此模拟成交' in report[2][2][1]


def test_inspect_million_requires_close_and_finished_research(state):
    for name in ('million_writer','million_relay','scout_local','research_jobs'):
        (state/f'{name}_enabled').touch()
    assert '28' not in observer.independent_plan(at('16:39'),state)
    assert '29' not in observer.independent_plan(at('20:26'),state)
    plan = observer.independent_plan(at('22:35'),state)
    assert {'27','28','29'} <= plan.keys()
    folder = paths.DATA/'automation/2027-01-04'
    folder.mkdir(parents=True)
    (folder/'2015-scout-local.json').write_text(json.dumps(dict(day=folder.name,ready=True,at=at('20:15').isoformat())))
    def observed():
        return {key for key,(_,end) in hk_probe.collect(plan,paths.DATA,None,state/'wx').items() if end}
    assert observed() == {'27'}
    close = folder/'1630-million.json'
    def settle(issues):
        close.write_text(json.dumps(dict(day=folder.name,issues=issues,reason='无合适机会',accepted=0,executed=0)))
        hk_runtime.os.utime(close,(at('16:32').timestamp(),)*2)
    settle(['缺事前研究'])
    study = paths.DATA/'ai_million/research/2027-01-05.json'
    study.parent.mkdir(parents=True)
    record = dict(day=folder.name,target=study.stem,status='请求结果待核',reports=[],model='research',
                  reason='主动空仓',reviewed_at=at('20:16').isoformat(),finished_at=at('20:17').isoformat())
    study.write_text(json.dumps(record))
    assert observed() == {'27'}
    settle([])
    record['status'] = '主动空仓'
    study.write_text(json.dumps(record))
    assert observed() == {'27','28','29'}
    for change in [dict(model='隔离验证'),dict(target='2027-01-06'),dict(status='已有预案'),dict(finished_at=None)]:
        study.write_text(json.dumps({**record,**change}))
        assert observed() == {'27','28'}


def test_inspect_independent_receipts_and_switches(state,monkeypatch):
    from deploy import hk_recovery
    now = at('23:50')
    monkeypatch.setattr(hk_runtime,'NOW',now)
    monkeypatch.setattr(hk_recovery,'inspect_day',lambda day:{})
    monkeypatch.setattr(hk_runtime.subprocess,'run',MagicMock())
    def snapshot(plan,home):
        records = hk_probe.collect(plan,home()/'data',None,state/'wx')
        return dict(records,runtime=True,**{'00':[now.isoformat()]*2})
    monkeypatch.setattr(hk_probe,'snapshot',snapshot)
    assert set(observer.independent_plan(now,state)) == {'26'}
    for name in ('preopen_notify','publish','scout_local','research_jobs'):
        (state/f'{name}_enabled').touch()
    assert observer.independent_plan(at('23:50','2027-01-01'),state) == {}
    assert set(observer.independent_plan(at('09:35'),state)) == {'24','26'}
    folder = paths.DATA/'automation/2027-01-04'
    folder.mkdir(parents=True)
    (folder/'0845-preopen.json').write_text(json.dumps(dict(day=folder.name,at=at('08:45').isoformat(),
                                                           source='2026-12-30',ready=True)))
    (folder/'2015-scout-local.json').write_text(json.dumps(dict(day=folder.name,at=at('20:15').isoformat(),ready=False)))
    hk_runtime.run('inspect')
    result = json.loads((folder/'2350-inspect.json').read_bytes())
    assert result['plan']['19'] == at('23:25').isoformat()
    assert {'19','24','26','27','05','18'} <= json.loads((folder/'incidents.json').read_bytes())['open'].keys()
    (state/'independent_enabled').unlink()
    hk_runtime.run('inspect')
    opened = json.loads((folder/'incidents.json').read_bytes())['open']
    assert {'05','18'} <= opened.keys() <= observer.CORE_KEYS


def test_unified_status_requires_first_and_latest_consistent_checks(state):
    (state/'unified_enabled').touch()
    day, due = '2027-01-04', at('22:15')
    folder = paths.DATA/'mainline'/day
    folder.mkdir(parents=True)
    job = paths.DATA/'automation'/day/'2215-report.json'
    job.parent.mkdir(parents=True)
    job.write_text(json.dumps(dict(job='report',start=due.isoformat(),end=at('22:16').isoformat(),code=0)))
    first, latest = folder/'status.json',folder/'status-222000000000.json'
    checks = {k:dict(ok=True) for k in hk_probe.UNIFIED_CHECKS}
    report = dict(day=day,status='正常',missing=[],at=due.isoformat(),checks=checks)
    def result():
        return hk_probe.success('05',due,paths.DATA,None,None)
    first.write_text(json.dumps(report))
    assert result() == at('22:16')
    checks['次日独立审核']['ok'] = False
    first.write_text(json.dumps(report))
    assert result() is None and day_status._streak(day,checks) == 0
    first.write_text(json.dumps(dict(report,status='部分缺失',missing=['次日独立审核'])))
    fixed = dict(report,at=at('22:20').isoformat())
    checks['次日独立审核']['ok'] = True
    for key in hk_probe.UNIFIED_CHECKS:
        latest.write_text(json.dumps(dict(fixed,checks={k:v for k,v in checks.items() if k!=key})))
        assert result() is None
    latest.write_text(json.dumps({k:v for k,v in fixed.items() if k!='checks'}))
    assert result() is None
    latest.write_text(json.dumps(fixed))
    assert result() == at('22:20')
    first.unlink()
    assert result() is None


@pytest.mark.parametrize('flag',hk_probe.UNIFIED_SWITCHES)
def test_unified_health_keeps_denominator_when_switch_missing(state,monkeypatch,flag):
    now = at('23:50')
    for name in ('unified',*hk_probe.UNIFIED_SWITCHES):
        (state/f'{name}_enabled').touch()
    (state/f'{flag}_enabled').unlink()
    folder = paths.DATA/'automation'/str(now.date())
    folder.mkdir(parents=True)
    monkeypatch.setattr(hk_runtime,'NOW',now)
    monkeypatch.setattr(hk_runtime.subprocess,'run',MagicMock())
    monkeypatch.setattr(hk_recovery,'inspect_day',lambda day:{})
    monkeypatch.setattr(hk_probe,'snapshot',lambda plan,home:dict({k:[v,v] for k,v in plan.items()},
                        runtime=True,**{'00':[now.isoformat()]*2}))
    hk_runtime.run('inspect')
    record = json.loads((folder/'2350-inspect.json').read_bytes())
    assert set(record['plan']) >= {'20','21','22','23','26','27','28','29','30','31'}
    assert flag in record['details']['switches'] and not record['checks']['统一版必要开关']
    health = record['health']
    assert '统一版必要开关' in health['missing'] and health['products']['29']['ok']
    assert {'次日独立审核','百万模拟','策略进化'} <= set(health['missing'])
    assert health['expected']['capture']==len(health['gaps']['报价时点或原件'])==242
    assert health['originals']['固定报价']==health['originals']['轮巡报价']==0
    assert health['expected']['session-review']==len(health['gaps']['研究输入'])==24
    assert {'health','switches'} <= json.loads((folder/'incidents.json').read_bytes())['open'].keys()


@pytest.mark.parametrize('active',[False,True])
def test_runtime_recovery_and_latest_05(state,monkeypatch,active):
    if not active:
        (state/'independent_enabled').unlink()
    day = '2027-01-04'
    folder = paths.DATA/'automation'/day
    status = paths.DATA/'mainline'/day
    cards,notices = [],[]
    monkeypatch.setattr(day_status,'close_check',lambda day:(True,''))
    monkeypatch.setattr(day_status,'books',lambda day:{key:(True,'') for key in ('A1','A2','D1')})
    monkeypatch.setattr(day_status,'next_plan',lambda day:(True,''))
    monkeypatch.setattr(day_status,'card_check',lambda *a,**kw:(len(cards)>1,''))
    monkeypatch.setattr(day_seal,'save',lambda *a,**kw:None)
    monkeypatch.setattr(backup,'sync_mainline',lambda *a:None)
    monkeypatch.setattr(hk_recovery,'datetime',SimpleNamespace(now=lambda tz:hk_runtime.NOW))
    monkeypatch.setattr(duty,'datetime',SimpleNamespace(now=lambda:hk_runtime.NOW))
    monkeypatch.setattr(day_status,'inspect',lambda d:dict(day=d,status='正常' if len(cards)>1 else '部分缺失',
                                                             missing=[] if len(cards)>1 else ['成绩单'],checks={}))
    monkeypatch.setattr(day_status,'_send',lambda s,window=None:notices.append((s['status'],window)))
    def generate():
        cards.append(hk_runtime.NOW.strftime('%H:%M'))
        if len(cards)==1:
            raise OSError('模拟首轮成绩单故障')
        return 0
    monkeypatch.setattr(scorecard,'run',generate)
    def process(argv,**kwargs):
        assert argv[-1] in ('audit','report')
        automation.run(argv[-1],hk_runtime.NOW)
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(duty.subprocess,'run',process)
    due = at('22:15')
    plan = observer.schedule(at('23:50'),formal=True,core=paths.core_only())
    assert plan['05'] == due.isoformat()
    for hm in ('21:40','22:15','22:15'):
        monkeypatch.setattr(hk_runtime,'NOW',at(hm))
        hk_runtime.run('tick')
    assert hk_probe.success('05',due,paths.DATA,None,None) is None
    first = (status/'status.json').read_bytes()
    for hm in ('22:20','22:20','22:31'):
        monkeypatch.setattr(hk_runtime,'NOW',at(hm))
        hk_runtime.run('recover')
    assert cards == ['21:40','22:20'] and (status/'status.json').read_bytes() == first
    assert notices == [('部分缺失',None),('正常','22:20'),('正常','22:31')]
    assert hk_probe.success('05',due,paths.DATA,None,None) == at('22:20')
    assert json.loads((folder/'2220-recover.json').read_bytes())['steps']['scorecard'] == 0
    if active:
        latest = max(status.glob('status-*.json'))
        latest.write_text(json.dumps(dict(day=day,status='正常',missing=[],at=at('22:20','2026-12-31').isoformat())))
        assert hk_probe.success('05',due,paths.DATA,None,None) is None
