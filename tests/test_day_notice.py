"""日终报告到微信回执的离线闭环，仅替换进程、授权和 HTTP 边界。"""
from datetime import datetime
import importlib.util
import json
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from ashare import backup, day_status, paths
from deploy import hk_recovery, observer


DAY = '2026-12-25'
OK = {'errcode':0, 'msgid':1}


def at(hm):
    return datetime.fromisoformat(f'{DAY}T{hm}+08:00')


@pytest.fixture
def wx(tmp_path, monkeypatch):
    monkeypatch.setattr(sys,'path',sys.path.copy())
    monkeypatch.setitem(sys.modules,'fcntl',SimpleNamespace(flock=lambda *args:None,LOCK_EX=1,LOCK_NB=2))
    monkeypatch.setitem(sys.modules,'wechat_hk',SimpleNamespace())
    spec = importlib.util.spec_from_file_location('day_sender', importlib.util.find_spec('deploy.hk_preopen').origin)
    pre = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pre)
    for name in ('formal','private_jobs','notify','core_only'):
        (tmp_path/f'{name}_enabled').touch()
    (tmp_path/'reader.bin').write_bytes(b'fixture')
    for key,value in dict(HOME=tmp_path,DATA=tmp_path/'data',LOG=tmp_path/'run.log').items():
        monkeypatch.setattr(paths,key,value)
    for key in ('WX','STATE','ROOT'):
        monkeypatch.setattr(pre,key,tmp_path)
    ctx = SimpleNamespace(clock=at('22:15'), pre=pre, receipt=tmp_path/'mainline-20261225-ok.json',
                          status='正常', auth=MagicMock(return_value=('x','y','z')), posts=[], replies=[OK],
                          sync=MagicMock(), seal=MagicMock())
    monkeypatch.setattr(pre,'wx',SimpleNamespace(API='https://invalid/',unlock=lambda:None,authorize=ctx.auth))
    monkeypatch.setattr(pre,'now',lambda:ctx.clock)
    monkeypatch.setattr(pre,'link',lambda report,_:'fixture-url')
    monkeypatch.setattr(backup,'sync_mainline',ctx.sync)
    monkeypatch.setattr(day_status,'inspect',lambda day:dict(day=day,status=ctx.status,missing=[],checks={}))
    monkeypatch.setattr(hk_recovery,'inspect_day',lambda day:{})
    monkeypatch.setattr(hk_recovery,'datetime',SimpleNamespace(now=lambda tz:ctx.clock))
    monkeypatch.setattr(day_status,'repair',lambda now,attempt:attempt('seal',ctx.seal))

    def post(url, **kw):
        key = kw['json']['client_msg_id']
        ctx.posts.append(key)
        assert pre.read(tmp_path/f'{key}.json')['status']=='attempt'
        reply = ctx.replies.pop(0)
        return SimpleNamespace(status_code=200,json=lambda:reply)

    session = MagicMock()
    session.return_value.__enter__.return_value.post = post
    monkeypatch.setattr(pre.requests,'Session',session)

    def send(argv, *, input, check, timeout):
        assert argv[-1]=='day-notice' and check and timeout==100
        observer.send_day(pre,ctx.clock,json.loads(input))

    monkeypatch.setattr(day_status.subprocess,'run',send)
    return ctx


def test_blocked_then_recovered_with_late_start(wx):
    wx.auth.side_effect = [OSError(),('x','y','z')]
    with pytest.raises(RuntimeError,match='未提交'):
        day_status.run('report',wx.clock)
    old = wx.pre.read(wx.receipt)
    assert old['status']=='blocked'
    status = paths.DATA/'mainline'/DAY/'status.json'
    raw = status.read_bytes()
    for slot in ('22:20','22:20','22:31'):
        wx.clock = at('22:23' if slot=='22:20' else '22:33')
        hk_recovery.run(at(slot))
    result = wx.pre.read(wx.receipt)
    assert result['status']=='accepted' and result['previous']==old and result['window']=='22:20'
    assert wx.posts==[wx.receipt.stem] and wx.auth.call_count==2
    assert status.read_bytes()==raw and list(status.parent.glob('status*.json'))==[status]
    assert wx.sync.call_count==3 and wx.seal.call_count==2


@pytest.mark.parametrize('code',[-1,40001,40014,42001])
def test_rejection_waits_for_each_window_and_stops(wx,code):
    wx.replies = [{'errcode':code}]*3
    with pytest.raises(RuntimeError,match='rejected'):
        day_status.run('report',wx.clock)
    assert wx.posts==[wx.receipt.stem]
    original = wx.pre.read(wx.receipt)
    for hm in ('22:16','22:20','22:20','22:30','22:31','22:31','22:45'):
        wx.clock = at(hm)
        assert day_status.run('report',wx.clock)['status']=='正常'
    latest = wx.pre.read(wx.receipt)
    assert latest['window']=='22:31' and latest['previous']['window']=='22:20'
    assert latest['previous']['previous']==original
    assert wx.posts==[wx.receipt.stem]*3 and wx.auth.call_count==3 and wx.sync.call_count==8
    assert '待核' in paths.LOG.read_text('utf8')


@pytest.mark.parametrize('reply,status',[({'errcode':45009},'rejected'),({'errcode':0},'unknown'),(OK,'accepted')])
def test_final_receipt_is_not_replayed(wx,reply,status):
    wx.replies = [reply]
    if status=='accepted':
        day_status.run('report',wx.clock)
    else:
        with pytest.raises(RuntimeError,match=status):
            day_status.run('report',wx.clock)
    raw = wx.receipt.read_bytes()
    for hm in ('22:20','22:31'):
        wx.clock = at(hm)
        day_status.run('report',wx.clock)
    assert wx.receipt.read_bytes()==raw and wx.auth.call_count==1 and wx.posts==[wx.receipt.stem]
    if status=='unknown':
        assert '待核' in paths.LOG.read_text('utf8')


@pytest.mark.parametrize('phase',['authorizing','attempt'])
def test_interrupted_receipt(wx,phase):
    old = {'status':phase,'time':wx.clock.isoformat()}
    wx.pre.dump(wx.receipt,old)
    raw = wx.receipt.read_bytes()
    wx.clock = at('22:20')
    report = [DAY,DAY,[['总状态','正常']]]
    if phase=='attempt':
        with pytest.raises(RuntimeError,match='待核 attempt'):
            observer.send_day(wx.pre,wx.clock,report)
        assert wx.receipt.read_bytes()==raw and not wx.posts and not wx.auth.called
    else:
        observer.send_day(wx.pre,wx.clock,report)
        assert wx.posts==[wx.receipt.stem] and wx.pre.read(wx.receipt)['previous']==old


def test_status_change_has_own_receipt(wx):
    wx.replies = [OK,OK]
    day_status.run('report',wx.clock)
    wx.status = '部分缺失'
    for hm in ('22:20','22:31'):
        wx.clock = at(hm)
        day_status.run('report',wx.clock)
    assert wx.posts==[wx.receipt.stem,'mainline-20261225-partial']


@pytest.mark.parametrize('raw',[b'{',b'',b'[]',b'{}',b'\xff',b'{"status":"blocked","window":null}'])
def test_damaged_receipt_is_unknown_and_does_not_block_report(wx,raw,capsys):
    wx.receipt.write_bytes(raw)
    state = day_status.run('report',wx.clock)
    for hm in ('22:20','22:31'):
        wx.clock = at(hm)
        hk_recovery.run(wx.clock)
    assert wx.receipt.read_bytes()==raw and not wx.auth.called and not wx.posts
    assert wx.sync.call_count==3 and wx.seal.call_count==2
    assert day_status._latest(paths.DATA/'mainline'/DAY)==state
    assert '提交结果未知，保留原件待核，禁止重发' in capsys.readouterr().out


@pytest.mark.parametrize('first',[True,False])
def test_legacy_truncated_state_gets_separate_recheck(wx,first):
    folder = paths.DATA/'mainline'/DAY
    folder.mkdir(parents=True)
    if not first:
        day_status.run('report',wx.clock)
    damaged = folder/('status.json' if first else 'status-222000000000.json')
    damaged.write_bytes(b'{')
    wx.clock = at('22:20')
    result = day_status.run('report',wx.clock)
    assert damaged.read_bytes()==b'{' and day_status._latest(folder)==result
    assert result['status']==('失败' if first else '正常')
    assert ('日终时限' in result['missing'])==first
    assert '损坏待核' in paths.LOG.read_text('utf8')
    assert len(wx.posts)==1 and wx.sync.call_count==(1 if first else 2)


def test_other_notifications_keep_immediate_retry_and_stop_on_existing_failure(wx):
    wx.replies = [{'errcode':40014},OK]
    receipt = paths.HOME/'other.json'
    wx.pre.deliver_notice(receipt,'other','其他通知','',lambda clock:True,retry_rejection=True)
    assert wx.posts==['other','other'] and wx.pre.read(receipt)['previous']['status']=='rejected'
    blocked = paths.HOME/'blocked.json'
    wx.pre.dump(blocked,{'status':'blocked'})
    with pytest.raises(RuntimeError,match='待核'):
        wx.pre.deliver_notice(blocked,'other','其他通知','',lambda clock:True,retry_rejection=True)
    assert wx.auth.call_count==2


@pytest.mark.parametrize('hm,day,flag',[
    ('22:14',25,None),('22:20',26,None),('22:45',25,None),('22:31',25,None),
    *(('22:20',25,k) for k in ('formal','private_jobs','notify','core_only'))])
def test_retry_requires_same_day_window_and_flags(wx,hm,day,flag):
    wx.clock = at(hm).replace(day=day)
    if flag:
        (paths.HOME/f'{flag}_enabled').unlink()
    wx.pre.dump(wx.receipt,{'status':'blocked'})
    report = dict(window='22:20',report=[DAY,DAY,[['总状态','正常']]])
    with pytest.raises(ValueError,match='时窗'):
        observer.send_day(wx.pre,wx.clock,report)
    assert not wx.auth.called and not wx.posts
