"""仅用合成数据、临时回执和离线微信响应。"""
from datetime import datetime
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import requests


def load(name):
    spec = importlib.util.spec_from_file_location(name,Path(__file__).with_name(name+'.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def reply(body, http=200):
    return SimpleNamespace(status_code=http,json=lambda:body,raise_for_status=lambda:None)


@pytest.fixture
def channel(tmp_path,monkeypatch):
    monkeypatch.setattr(sys,'path',sys.path.copy())
    monkeypatch.setitem(sys.modules,'fcntl',SimpleNamespace())
    account = SimpleNamespace(API='https://invalid/',unlock=lambda:None,
                              authorize=lambda _:('mock-access','mock-owner','mock-template'))
    monkeypatch.setitem(sys.modules,'wechat_hk',account)
    session = MagicMock()
    monkeypatch.setattr(requests,'Session',session)
    post = session.return_value.__enter__.return_value.post
    post.return_value = reply(dict(errcode=0,msgid='mock-msgid'))
    pre = load('hk_preopen')
    pre.STATE,pre.WX,pre.ROOT = tmp_path/'state',tmp_path/'wx',tmp_path
    pre.DATA = pre.STATE/'data'
    pre.WX.mkdir()
    pre.STATE.mkdir()
    for flag in ('notify','formal','private_jobs'):
        (pre.STATE/f'{flag}_enabled').touch()
    pre.now = lambda:datetime(2026,12,21,8,45,tzinfo=pre.BJ)
    monkeypatch.setitem(sys.modules,'hk_preopen',pre)
    monkeypatch.setitem(sys.modules,'hk_runtime',SimpleNamespace(PRE=tmp_path,current_home=lambda **kw:pre.STATE))
    wealth = load('hk_wealth')
    wealth.ROOT = tmp_path
    return pre,wealth,post


def test_missing_d1_delivers_encrypted_research_once(channel):
    pytest.importorskip('cryptography')
    import base64
    import gzip
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from ashare import forward_brief
    pre,_,post = channel
    root = pre.DATA/'research/evo-r21'
    (root/'forward').mkdir(parents=True)
    pre.dump(root/'lock.json',{})
    row = dict(day='2026-12-18',next_day='2026-12-21',at='2026-12-18T20:00:00+08:00',timely=True,
               previous=forward_brief._digest({}),breadth=.51,breadth5=.48,eligible=900,candidates=[],
               accounts={'mock-private':12345})
    pre.dump(root/'forward/2026-12-18.json',dict(row,digest=forward_brief._digest(row)))
    (pre.ROOT/'reports').mkdir()
    material = (1000).to_bytes(4,'big')+bytes(range(48))
    (pre.ROOT/'reader.bin').write_bytes(material)
    pre.main('morning')
    pre.main('morning')
    assert post.call_count==1
    payload = post.call_args.kwargs['json']
    assert payload['data']['notice']['value']=='12/21盘前研究·点开看全文'
    blob = base64.urlsafe_b64decode(payload['url'].split('#')[1]+'==')
    plain = AESGCM(material[20:]).decrypt(blob[20:32],blob[32:],blob[:20])
    report = json.loads(gzip.decompress(plain))
    assert report==pre.read(pre.ROOT/'reports/2026-12-21-morning.json')
    assert report[:2]==['2026-12-21','2026-12-18'] and 'mock-private' not in str(report)
    assert report[2][0][0]=='盘前研究' and report[2][-1][0]=='观察范围'


def test_existing_plan_uses_d1_and_never_falls_back_on_missing_input(channel,monkeypatch):
    from ashare import forward_brief
    pre,_,post = channel
    plan = pre.DATA/'decision/D1/plans/2026-12-21.json'
    plan.parent.mkdir(parents=True)
    pre.dump(plan,dict(day='2026-12-18',target='2026-12-21',sealed='2026-12-18T18:00:00+08:00'))
    monkeypatch.setattr(forward_brief,'render',lambda *_:pytest.fail('unexpected fallback'))
    with pytest.raises(FileNotFoundError):
        pre.main('preview')
    (pre.ROOT/'reports').mkdir()
    (pre.ROOT/'reader.bin').write_bytes(b'synthetic')
    pre.inputs = lambda day:dict(day=str(day),source='2026-12-18')
    pre.analyse = lambda packet:[packet['day'],packet['source'],[['今日判断','示例']]]
    pre.link = lambda report,material:pre.URL+'A'*100
    pre.main('morning')
    assert post.call_args.kwargs['json']['data']['notice']['value']=='12/21盘前·点开看全文'


def test_formal_preopen_without_plan_reviews_previous_close(channel,monkeypatch):
    pre,wealth,post = channel
    (pre.STATE/'relay_enabled').touch()
    (pre.ROOT/'reports').mkdir()
    (pre.ROOT/'reader.bin').write_bytes(b'fixture')
    folder = pre.DATA/'ai-runs/2026-12-18'
    folder.mkdir(parents=True)
    record = dict(prospective=True,packet=dict(date='2026-12-18',facts='上涨900家'),
                  answer=dict(date='2026-12-18',summary='观察',counter='局限',verify='核对'))
    pre.dump(folder/'close-1.json',record)
    pre.dump(folder/'close-2.json',dict(record,prospective=False))
    ask = MagicMock(return_value=dict(code='',summary='观察',why='依据',confirm='核对',cancel='反证',risk='局限'))
    monkeypatch.setattr(pre.ai_relay,'ask',ask)
    pre.link = lambda report,material:pre.URL+'A'*100
    pre.main('morning')
    assert ask.call_count==post.call_count==1
    assert ask.call_args.args[1]==dict(day='2026-12-21',source='2026-12-18',market='上涨900家',screened=None,candidates=[])
    assert wealth.ai_brief(pre,pre.now().date(),'0830')[1]=='2026-12-18'
    with pytest.raises(ValueError,match='missing_close_analysis'):
        wealth.ai_brief(pre,pre.now().date(),'1630')


def test_missing_evidence_and_old_receipt(channel):
    pre,_,post = channel
    pre.main('morning')
    payload = post.call_args.kwargs['json']
    assert 'url' not in payload and '待核' in payload['data']['notice']['value']
    receipt = pre.WX/'analysis-20261221-preopen.json'
    before = receipt.read_bytes()
    pre.main('morning')
    assert post.call_count==1 and receipt.read_bytes()==before


def test_self_test_once_is_separate_and_redacted(channel,capsys):
    pre,_,post = channel
    (pre.STATE/'notify_enabled').unlink()
    pre.self_test_once()
    pre.self_test_once()
    assert post.call_count==1
    payload = post.call_args.kwargs['json']
    assert payload['touser']=='mock-owner' and 'url' not in payload
    assert payload['data']=={'notice':{'value':'本人测试·请核对锁屏提醒'}}
    path, = pre.WX.iterdir()
    assert path.name=='self-test-once.json' and pre.read(path)['status']=='accepted'
    assert 'mock-' not in path.read_text()+capsys.readouterr().out


@pytest.mark.parametrize('response,status',[
    (reply(dict(errcode=-1),503),'unknown'),(reply(dict(errcode=-1,msgid=42)),'unknown'),
    (reply(dict(errcode=0,msgid=True)),'unknown'),(reply(dict(errcode=False,msgid=1)),'unknown'),
    (reply(dict(errcode=42001)),'rejected'),(requests.Timeout('mock-access'),'unknown'),
])
def test_no_replay_on_uncertain_result_or_test_rejection(channel,response,status):
    pre,_,post = channel
    post.side_effect = [response]
    call = pre.self_test_once if status=='rejected' else lambda:pre.send(pre.now().date(),'盘前','')
    for _ in range(2):
        with pytest.raises(RuntimeError):
            call()
    path, = pre.WX.iterdir()
    assert post.call_count==1 and pre.read(path)['status']==status
    assert 'mock-access' not in path.read_text()


def test_only_confirmed_preopen_rejection_gets_one_retry(channel):
    pre,_,post = channel
    post.side_effect = [reply(dict(errcode=42001)),reply(dict(errcode=0,msgid=42))]
    url = 'https://dogranchkiller.github.io/ashare-live/b20261221.html?v=123456789a'
    pre.send(pre.now().date(),'盘前',url)
    pre.send(pre.now().date(),'盘前',url)
    a,b = post.call_args_list
    assert a.kwargs['json']==b.kwargs['json'] and a.kwargs['json']['url']==url
    receipt = pre.read(pre.WX/'analysis-20261221-preopen.json')
    assert receipt['status']=='accepted' and receipt['previous']['status']=='rejected'
    assert url not in json.dumps(receipt)


def test_expired_after_authorization_stays_unsent(channel):
    pre,_,post = channel
    def expire(_):
        pre.now = lambda:datetime(2026,12,21,9,25,tzinfo=pre.BJ)
        return ('a','b','c')
    pre.wx.authorize = expire
    with pytest.raises(RuntimeError):
        pre.send(pre.now().date(),'盘前','')
    assert pre.read(pre.WX/'analysis-20261221-preopen.json')['status']=='blocked'
    post.assert_not_called()


def test_wealth_slots_and_preopen_are_distinct(channel):
    pre,wealth,post = channel
    office = pre.ROOT/'office'
    reports = office/'close-research'
    reports.mkdir(parents=True)
    archives = pre.STATE/'data/acceptance/wealth/W02/hongkong'
    for day in ('2026-12-18','2026-12-21'):
        (archives/day).mkdir(parents=True)
    (archives/'2026-12-18/final.done').write_text('2026-12-18 final '+'a'*12)
    pre.dump(reports/'2026-12-18.json',dict(day='2026-12-18',mode='live',final='a'*64,issues=[],
                                         counts=dict(a=0,b=1,c=None,d=2,e=0),history='mock-private'))
    slots = pre.STATE/'data/minute/2026-12-21/slots'
    slots.mkdir(parents=True)
    pre.dump(slots/'1130.json',dict(day='2026-12-21',minute='11:30',rows={
        'mock-private':dict(issues=[],quote_at='20261221113013'),'stock':dict(issues=['缺报价'])}))
    pre.dump(slots/'1429.json',dict(day='2026-12-18',minute='14:29',rows={}))
    (archives/'2026-12-21/close.done').write_text('2026-12-21 close '+'b'*12)
    pre.dump(office/'market.json',dict(marketDay='2026-12-21'))
    for slot in ('0830','0845','1135','1430','1630'):
        pre.now = lambda:datetime(2026,12,21,int(slot[:2]),int(slot[2:]),tzinfo=pre.BJ)
        for _ in range(2):
            if slot=='0845':
                pre.send(pre.now().date(),'12/21盘前·点开看全文',pre.URL+'A'*100)
            else:
                wealth.notify(slot)
    messages = [c.kwargs['json'] for c in post.call_args_list]
    assert len(set(m['client_msg_id'] for m in messages))==5
    assert [m['data']['notice']['value'] for m in messages]==[
        '晨报·12/18研究可核4/5类','12/21盘前·点开看全文','午间·11:30报价部分缺失',
        '尾盘·行情待核','收盘·行情已封存，晚版研究待出']
    assert [m.get('url') for m in messages]==[None,pre.URL+'A'*100,None,None,None]
    assert len(list(pre.WX.glob('analysis-*.json')))==5


def test_intraday_brief_uses_matched_quotes_and_sends_once(channel,monkeypatch):
    pre,wealth,post = channel
    monkeypatch.setattr(os,'environ',dict(os.environ))
    (pre.STATE/'relay_enabled').touch()
    (pre.ROOT/'reports').mkdir()
    (pre.ROOT/'reader.bin').write_bytes(b'fixture')
    pre.now = lambda:datetime(2026,12,21,11,35,tzinfo=pre.BJ)
    slots = pre.DATA/'minute/2026-12-21/slots'
    slots.mkdir(parents=True)
    for hm,price in [('1100',10),('1130',11)]:
        pre.dump(slots/(hm+'.json'),dict(day='2026-12-21',minute=hm[:2]+':'+hm[2:],rows={
            'private-stock':dict(quote_at='20261221'+hm+'00',issues=[],price=price),
            'bad':dict(issues=['过期'])}))
    ask = MagicMock(return_value=dict(summary='样本走高',counter='覆盖有限',verify='复查回落'))
    monkeypatch.setattr(pre.ai_relay,'ask',ask)
    pre.link = lambda report,material: pre.URL+'A'*100
    wealth.notify('1135')
    wealth.notify('1135')
    assert ask.call_count==post.call_count==1
    packet = ask.call_args.args[1]
    assert '上涨1只' in packet['facts'] and 'private-stock' not in str(packet)
    assert post.call_args.kwargs['json']['url'].startswith(pre.URL)
    assert pre.read(pre.ROOT/'reports/2026-12-21-wealth-1135.json')[2][1][1]=='样本走高'


def test_wealth_requires_own_minute_switch_and_legacy_off(channel):
    pre,wealth,post = channel
    with pytest.raises(ValueError,match='outside_window'):
        wealth.notify('0830')
    pre.now = lambda:datetime(2026,12,21,8,30,tzinfo=pre.BJ)
    assert wealth.wealth_notice(pre.now().date(),'0830')=='晨报·上日研究待核'
    (pre.WX/'trial-1217').mkdir()
    for flag in (pre.WX/'trial-1217/confirmed',pre.STATE/'notify_enabled'):
        if flag.exists():
            flag.unlink()
        else:
            flag.touch()
        with pytest.raises(ValueError,match='disabled'):
            wealth.notify('0830')
        (pre.WX/'trial-1217/confirmed').unlink(missing_ok=True)
    post.assert_not_called()


def test_template_rejects_oversize_notice_or_wrong_link(channel):
    pre,_,post = channel
    for text,url in [('文'*21,''),('盘前','https://invalid/'),('盘前',pre.URL+'A'*2000)]:
        with pytest.raises(ValueError):
            pre.send(pre.now().date(),text,url)
    post.assert_not_called()


def test_pinned_single_recipient_only(channel,monkeypatch):
    pytest.importorskip('cryptography')
    pre,_,post = channel
    wx = load('wechat_hk')
    wx.require_private = lambda _:None
    wx.TARGET = pre.WX/'test.sha256'
    target = json.dumps(dict(appid='fake',template='sample',recipientHash=sha256(b'owner').hexdigest()))
    wx.TARGET.write_text(sha256(target.encode()).hexdigest())
    account = dict(target=target,secret='mock-secret')
    post.return_value = reply(dict(access_token='mock-access'))
    get = requests.Session.return_value.__enter__.return_value.get
    for users in ([],['other'],['owner','other']):
        get.return_value = reply(dict(total=len(users),data=dict(openid=users)))
        with pytest.raises(SystemExit,match='recipient_mismatch'):
            wx.authorize(account)
    get.return_value = reply(dict(total=1,data=dict(openid=['owner'])))
    assert wx.authorize(account)[1]=='owner'
    assert all('stable_token' in c.args[0] for c in post.call_args_list)


def test_readiness_only_checks_metadata(channel,monkeypatch):
    pytest.importorskip('cryptography')
    pre,_,post = channel
    monkeypatch.setattr(Path,'home',lambda:pre.ROOT)
    wx = load('wechat_hk')
    def deny(*args,**kwargs):
        pytest.fail('unexpected file content read')
    monkeypatch.setattr(Path,'open',deny)
    flags = wx.readiness()
    assert not flags['box'] and not flags['target'] and all(type(v) is bool for v in flags.values())
    post.assert_not_called()
