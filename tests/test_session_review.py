from datetime import datetime
import json

import pytest

from ashare import session_review as sr, million_jobs
from deploy import hk_schedule


DAY = '2026-12-28'
A,B,C,D = 'sz002212','sz002439','sh603232','sh600000'


def at(hm):
    return datetime.fromisoformat(DAY+'T'+hm+':40+08:00')


def write(path, **data):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(data))


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(sr.paths,'DATA',tmp_path)
    stocks = {c:dict(name=n,industry='金融' if c==D else '软件',close=10,pct=2,net=100)
              for c,n in zip((A,B,C,D),('天融信','启明星辰','格尔软件','浦发银行'))}
    write(tmp_path/'automation/2026-12-25/2015-scout-local.json',day='2026-12-25',universe=stocks,
          at='2026-12-25T20:15:00+08:00')
    write(tmp_path/'ai_million/account.json',positions={D:dict(qty=789)})
    return tmp_path


def quote(root,hm,prices,stale=None):
    rows = {c:dict(price=p,name='测试',volume=5,amount=5000,issues=[],preclose=10,stale=c==stale,
                   quote_at=at(hm).strftime('%Y%m%d%H%M01'),collected_at=at(hm).isoformat()) for c,p in prices.items()}
    write(root/'minute'/DAY/'slots'/(hm.replace(':','')+'.json'),day=DAY,minute=hm,source='腾讯',rows=rows)


def test_independent_when_missing_and_auction(root,monkeypatch):
    base = sr._base(root,at('08:05'))
    assert base['plan']=='缺事前预案'
    news = dict(indices={'道指':dict(pct=-1)},notices={})
    def ask(role,prompt,packet,receipt):
        assert '789' not in str(packet) and 'held' not in packet and packet['overnight']==news
        return dict(reason='隔夜偏弱，观察承接',ranked=[dict(code=A,reason='量能',against='回落',invalidation='跌破',low=990,high=1050)])
    study = sr._morning(base,news,[A,B],at('08:05'),ask)
    assert study['status']=='独立研究'
    inputs = root/'session-review'/DAY/'inputs'
    write(inputs/'0805.json',day=DAY,at=at('08:06').isoformat(),study=study)
    assert sr.run(at('08:05'))['research']=='待核'
    first = sr.run(at('08:06'))
    assert first['first']==A and first['indices']==news['indices']
    for i in range(15,26):
        hm=f'09:{i}'
        write(inputs/f'09{i}.json',day=DAY,at=at(hm).isoformat(),books={A:dict(time=hm+':05',bid=[[10.2 if i<20 else 10,10]],ask=[[10,10]],imbalance=0)})
        row = sr.run(at(hm))
        assert len(row['watch'][A]['auction'])==i-14
        if i==19:
            assert row['first']==A and row['phase']=='可撤竞价'
        if i==20:
            assert row['first'] is None and row['change']['reason']=='竞价买一回落'
    assert not (root/'ai_million/research').exists()
    assert sr.latest(root,at('08:06'))==first
    assert sr.run(at('09:25'))==row
    from ashare import minute
    monkeypatch.setattr(sr.paths,'HOME',root)
    monkeypatch.setattr(sr.paths,'DAILY',root/'daily')
    for flag in ('private_jobs','research_jobs','unified','core_only'):
        (root/(flag+'_enabled')).touch()
    daily = root/'daily'/DAY
    daily.mkdir(parents=True)
    (daily/'auction.csv').write_text('code,name\n'+A+',天融信\n'+D+',浦发银行\n',encoding='utf8')
    roster = minute._plan(at('09:30').date(),scheduled=at('09:30'))
    assert set(roster['codes'])=={A,D}
    assert not (root/'ai_million/research').exists()


def test_replacement_and_suspend_stale_plan(root):
    plans = [dict(code=c,plan=dict(code=c,action='买入',low=980,high=1030,message_id=c,
             reviewed_at='2026-12-25T21:00:00+08:00',until=at('14:50').isoformat())) for c in (A,B)]
    file = root/'ai_million/research'/f'{DAY}.json'
    write(file,day='2026-12-25',target=DAY,status='已有预案',reports=plans,packet={'stocks':{}},at='2026-12-25T21:00:00+08:00')
    original = file.read_bytes()
    inputs = root/'session-review'/DAY/'inputs'
    for hm,n in [('10:10',200),('10:11',-50)]:
        quote(root,hm,{A:10.1,B:10.1,C:10.1,D:10.1})
        write(inputs/(hm.replace(':','')+'.json'),day=DAY,at=at(hm).isoformat(),
              flow={A:[10.1,5000,n],B:[10.1,5000,130],C:[10.1,5000,300],D:[10.1,5000,-200]})
        row = sr.run(at(hm))
        assert row['first']==(A if n>0 else B)
    assert row['change']==dict(at='10:11',previous=A,current=B,reason='资金由正转负')
    assert row['holdings'][D]['action']=='复核保护条件'
    write(inputs/'1012.json',day=DAY,at=at('10:12').isoformat(),notices={B:[dict(day=DAY,title='突发',url='公告')]})
    quote(root,'10:12',{A:10.1,B:10.1,C:10.1,D:10.1})
    event = sr.run(at('10:12'))
    assert event['first']==C and event['ranked'][0]['origin']=='轮巡待研究'
    assert '新公告待核原文' in event['blocked'][B]
    monitor = million_jobs.monitor(None,at('10:12'),session=event)
    assert monitor['results']['10:12'][B]['decision']=='需重评'
    assert monitor['session_versions']['10:12']==event['id']
    for hm,price,issue in [('10:18',10.5,'已错过'),('10:19',10.2,'二次复核'),('10:20',10.2,'报价过期')]:
        quote(root,hm,{A:price},A if hm=='10:20' else None)
        assert issue in str(sr.run(at(hm))['blocked'][A])
    for hm,phase in [('11:30','午间'),('14:30','尾盘')]:
        quote(root,hm,{A:10.1,D:10.1})
        write(inputs/(hm.replace(':','')+'.json'),day=DAY,at=at(hm).isoformat(),flow={A:[10.1,5000,250],D:[10.1,5000,-500]})
        row = sr.run(at(hm))
        assert row['phase']==phase and row['flow_count']==2 and row['sectors'][0]['industry']=='金融'
        assert A in row['watch'] and D in row['holdings']
    assert file.read_bytes()==original


def test_status_and_schedule(root):
    base = sr._base(root,at('08:05'))
    for status in ('无合适机会','缺资料','调用失败'):
        result = sr._morning(base,{},[A],at('08:05'),lambda *args,**kw:dict(reason='观察',ranked=[],empty=status))
        assert result['status']==status
    assert sr._morning(base,{},[A],at('08:05'),None)['status']=='未执行'
    events = hk_schedule.coverage(at('08:05').date(),unified=True)['events']
    slots = [e['at'] for e in events if e['job']=='session-review']
    assert slots[:12]==['08:05']+[f'09:{i}' for i in range(15,26)]
    assert {'09:27','11:36','14:25'}<=set(slots)
    assert 'session-review' not in hk_schedule.coverage(at('08:05').date(),independent=True)['counts']


def test_morning_collection(root,monkeypatch):
    from ashare import ai_relay
    monkeypatch.setattr(sr.paths,'HOME',root)
    (root/'million_relay_enabled').touch()
    class Clock(datetime):
        @classmethod
        def now(cls,tz):
            return at('08:06')
    monkeypatch.setattr(sr,'datetime',Clock)
    monkeypatch.setattr(sr,'_background',lambda *args:dict(indices={},notices={},gaps=['隔夜待核']))
    calls = []
    def ask(role,prompt,packet,receipt):
        calls.append(packet)
        return dict(reason='缺少公告原文',ranked=[],empty='缺资料')
    monkeypatch.setattr(ai_relay,'ask_decision',ask)
    for _ in range(2):
        sr.collect(at('08:05'))
    assert len(calls)==1 and sr.latest(root,at('08:30'))['research']=='缺资料'
