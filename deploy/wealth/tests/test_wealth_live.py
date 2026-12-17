import gzip
from hashlib import sha256
import json
import threading

import pytest

from ashare import wealth_assistant, wealth_feed, wealth_tasks
from scripts import release


def test_focus_and_rotation_gaps_are_distinct_points(tmp_path):
    report = dict(issues=[],summary=dict(slots=dict(expected=2,valid=1),radar=dict(expected=1,valid=0)),
                  gaps=[dict(channel='slots',minute='10:15',code='甲',issues=['未来报价']),
                        dict(channel='radar',minute='10:15',code='乙',issues=['停牌','过期报价'])])
    data = dict(batch='a',unanswered=0,**wealth_feed.gap_review(report))
    assert data['gaps']==2
    desk = wealth_tasks.Office(tmp_path/'tasks.json',data)
    assert desk.step() and '重点 1，轮巡 1' in desk.tasks['gap']['note']
    assert '未来报价' in desk.tasks['gap']['note']
    report['gaps'].pop()
    with pytest.raises(ValueError,match='分母'):
        wealth_feed.gap_review(report)
    report['summary']['radar']['valid']=1
    desk.event(dict(batch='b',unanswered=0,**wealth_feed.gap_review(report)))
    assert desk.step() and desk.tasks['gap']['state']=='等新档'
    report['summary']['slots']['valid']=2
    report['gaps'].clear()
    desk.event(dict(batch='c',unanswered=0,**wealth_feed.gap_review(report)))
    assert desk.step() and desk.tasks['gap']['state']=='已完成'


def test_public_projection_and_fallback(monkeypatch):
    calls = []
    data = dict(marketDay='2026-12-16', summary={'sh603926':['铁流股份','汽车',10,None]},
                memories=['私人偏好'], cards=[{'available':400000}])
    request = dict(objects=['sh603926'], topic='净额差异', question='我的余额', account='真实账户')

    def model(instruction, packet, timeout):
        calls.append(packet)
        assert '我的余额' not in instruction and '真实账户' not in instruction
        return {'观察':'甲收涨。','局限':'缺少净额。'}

    monkeypatch.setattr(wealth_assistant.ai_relay,'ask',model)
    result = wealth_assistant.interpret(data,request)
    assert calls==[{'甲':{'涨跌幅百分比':10,'净额万元':None}}]
    assert '缺少净额' in result['text'] and '净额 待核' in result['text']
    with pytest.raises(ValueError):
        wealth_assistant.interpret(data,dict(request,topic='我的余额'))
    assert len(calls)==1
    for bad in ({'观察':'买入','局限':'无'}, {'观察':'乙更强','局限':'待核'}, None):
        monkeypatch.setattr(wealth_assistant.ai_relay,'ask',lambda *a,**kw:bad)
        fallback = wealth_assistant.interpret(data,request)
        assert '暂不可用' in fallback['source'] and '铁流股份' in fallback['text']
        assert '买入' not in fallback['text']


def test_repeat_reopen_and_resume_new_batch(tmp_path):
    data = dict(gaps=2, unanswered=0, batch='a', summary={'a':['甲','汽车',1,0]}, marketDay='12-16')
    path = tmp_path/'local.json'
    desk = wealth_tasks.Office(path,data)
    desk.dispatch(dict(op='ask',question='跟踪汽车'))
    desk.dispatch(dict(op='暂停',key='watch-汽车'))
    assert desk.step()
    changed = dict(data,gaps=0,batch='b',marketDay='12-17')
    desk = wealth_tasks.Office(path, changed)
    assert desk.step() and not desk.step()
    assert desk.tasks['gap']['state']=='已完成'
    desk.dispatch(dict(op='恢复',key='watch-汽车'))
    assert desk.step() and '12-17' in desk.tasks['watch-汽车']['note']
    desk.event(dict(changed,batch='c',gaps=1))
    assert desk.step() and desk.tasks['gap']['state']=='等新档'
    desk.dispatch(dict(op='取消',key='watch-汽车'))
    desk.event(dict(changed,batch='d'))
    assert desk.step() and not desk.step() and desk.tasks['watch-汽车']['state']=='已取消'


def test_new_batch_during_work(tmp_path,monkeypatch):
    data = dict(gaps=2, unanswered=0, batch='a')
    desk = wealth_tasks.Office(tmp_path/'state.json',data)
    entered, finish = threading.Event(), threading.Event()
    original = wealth_tasks.evaluate

    def slow(task,batch):
        entered.set()
        assert finish.wait(3)
        return original(task,batch)

    monkeypatch.setattr(wealth_tasks,'evaluate',slow)
    thread = threading.Thread(target=desk.step)
    thread.start()
    assert entered.wait(3)
    desk.event(dict(data,batch='b',gaps=0))
    finish.set()
    thread.join(3)
    assert desk.tasks['gap']['state']=='排队'
    assert desk.step() and desk.tasks['gap']['state']=='已完成'


def test_review_runs_once_in_due_minute(tmp_path, monkeypatch):
    from datetime import datetime, timedelta
    from types import SimpleNamespace

    now = datetime.fromisoformat('2026-12-17T14:29:58')
    due = '2026-12-17T14:30:04'
    def advance(seconds):
        nonlocal now
        now += timedelta(seconds=seconds)

    monkeypatch.setattr(wealth_tasks,'stamp',lambda:now.isoformat(timespec='milliseconds'))
    monkeypatch.setattr(wealth_feed,'time',SimpleNamespace(sleep=advance))
    monkeypatch.setattr(wealth_tasks,'recalculate',lambda data,index:data['cards'][index])
    data = dict(batch='a',gaps=0,unanswered=0,cards=[dict(at=due,version=9,reason='样例',valuation={'risk':'待核'}),{}])
    release.write(tmp_path/'office.json',data)
    path = tmp_path/'trial-state.json'
    wealth_tasks.Office(path,data).dispatch(dict(op='ask',question='下午复评'))
    assert wealth_feed.run_once(tmp_path,None)['steps']==0
    advance(3)
    assert wealth_feed.run_once(tmp_path,None)['steps']==1
    assert release.read(path)['tasks']['review']['success']==due+'.000'
    advance(60)
    assert wealth_feed.run_once(tmp_path,None)['steps']==0


def test_blind_digest_upgrade_and_same_day_correction(tmp_path):
    path = tmp_path/'trial-state.json'
    legacy = '2026-12-16 缺答10 可评0'
    data = dict(batch='a',gaps=0,unanswered=10,scored=0,events={'model':legacy})
    assert wealth_tasks.Office(path,data).step()
    data.update(missingAnswers=30,events={'model':legacy+' ed410398372e'})
    assert not wealth_tasks.Office(path,data).step()
    assert release.read(path)['tasks']['model']['event']==data['events']['model']
    data.update(missingAnswers=31,events={'model':legacy+' abcd12345678'})
    desk = wealth_tasks.Office(path,data)
    assert desk.step() and '缺 31 份' in desk.tasks['model']['note']
    assert not wealth_tasks.Office(path,data).step()


def test_headless_overnight(tmp_path):
    folder = tmp_path/'office'
    folder.mkdir()
    release.write(folder/'office.json', dict(gaps=0,unanswered=0,batch='start',marketDay='2026-12-16'))
    archives = tmp_path/'acceptance/wealth/W02/candidate'

    def seal(day, stale):
        path = archives/day
        path.mkdir(parents=True)
        raw = json.dumps(dict(day=day,stage='am',mode='live',receipt='ok',issues=[],
                              summary={'radar':{'expected':100,'reasons':{'过期报价':stale}}})).encode()
        file = path/('am-'+sha256(raw).hexdigest()+'.json.gz')
        file.write_bytes(gzip.compress(raw))
        return file

    seal('2026-12-17',3)
    assert wealth_feed.run_once(folder, archives)['tasks']=={'gap':'等新档'}
    assert wealth_feed.run_once(folder, archives)['steps']==0
    last = seal('2026-12-18',0)
    assert wealth_feed.run_once(folder, archives)['tasks']=={'gap':'已完成'}
    last.write_bytes(gzip.compress(b'{}'))
    previous = (folder/'trial-state.json').read_bytes()
    with pytest.raises((ValueError,KeyError)):
        wealth_feed.run_once(folder, archives)
    assert (folder/'trial-state.json').read_bytes()==previous
