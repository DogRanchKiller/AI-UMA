"""统一版健康中心：用真实时段表生成隔离的回执和行情，不发送消息。"""
from datetime import datetime
import json

from ashare import day_health, day_status, evo_store, paths, review_receipts
from deploy import hk_probe, hk_schedule, observer


DAY = '2027-01-05'


def at(hm):
    return datetime.fromisoformat(DAY+'T'+hm+':30+08:00')


def test_complete_machine_check_and_recovery(tmp_path,monkeypatch):
    home = tmp_path/'state'
    data = home/'data'
    folder = data/'automation'/DAY
    session = data/'session-review'/DAY
    monkeypatch.setattr(paths,'DATA',data)
    monkeypatch.setattr(paths,'HOME',home)
    folder.mkdir(parents=True)
    for name in ('unified',*hk_probe.UNIFIED_SWITCHES):
        (home/f'{name}_enabled').touch()
    now = at('23:50')
    plan = observer.schedule(now,formal=True,core=True) | observer.independent_plan(now,home,required=True)
    records = {key:[s,s] for key,s in plan.items()}
    checks = {key:True for key in [*plan,'switches','runtime','quality','calendar']}
    model = review_receipts.RESEARCH_MODELS['Cedar']
    call = dict(reviewer='Cedar',reasoning_effort='high',model=model,actual_model=model,returned=model,
                response_id='sample',context_id='sample',version='sample',cost_fen=0)
    prior = '2027-01-04'
    evo_store.seal(data/'automation'/prior/'2045-scout-local.json',dict(day=prior,at=prior+'T20:45:00+08:00',
                   finance_version='v1',universe={'sh600000':{},'sz000001':{}}))
    refs, previous = {}, None
    empty = dict(expected=0,quoted=0,comparable=0,zero=0,quote_conflicts=0,flow_issues=0)
    check = {k:[True,'正常'] for k in ('bars','paper','d1','feed','wealth')}
    for event in hk_schedule.coverage(now.date(),unified=True)['events']:
        hm, job = event['at'], event['job']
        key, stamp = hm.replace(':',''), at(hm).isoformat()
        file = folder/f'{key}-{job}.json'
        if event['mode'] in ('tick','guard'):
            evo_store.seal(file,dict(start=stamp,end=stamp,job=job,code=0))
        if job == 'recover':
            evo_store.seal(file,dict(day=DAY,start=stamp,end=stamp,steps={'report':'执行完成'},pending=[],
                                     before=check,after=check,report_pending=[]))
        if job == 'inspect' and hm < '23:50':
            missing = ['财富收盘'] if hm=='22:35' else []
            evo_store.seal(file,dict(at=stamp,checks={'统一版必要开关':True},health=dict(missing=missing)))
        if job == 'session-review':
            row = dict(day=DAY,at=at(hm).replace(second=31).isoformat(),slot=hm)
            if hm=='08:05':
                row.update(study=dict(status='无合适机会',packet=dict(day=DAY),receipt=call))
            evo_store.seal(session/'inputs'/f'{key}.json',row)
            refs[key] = evo_store.digest(row)
        if job == 'capture':
            q = dict(name='测试',quote_at='20270105'+key+'12',price=10,preclose=10,volume=100,
                     amount=1000,collected_at=stamp,issues=[])
            for tier,code in [('slots','sh600000'),('radar','sz000001')]:
                evo_store.seal(data/'minute'/DAY/tier/f'{key}.json',dict(day=DAY,minute=hm,source='腾讯',rows={code:q}))
            tier = dict(empty,quoted=1,expected=1)
            row = dict(at=stamp,day=DAY,prior=prior,version='v1',universe=2,covered=2,flow_count=0,refs=refs,
                       flow_status='未收到',flow_at=None,source=None,flow_rows=0,flow_zero=0,previous=previous,
                       focus=[],holdings={},layers=dict(slots=tier,radar=tier,focus=empty,held=empty))
            previous = evo_store.digest(row)
            evo_store.seal(session/f'{key}.json',dict(row,id=previous))
    # 只替代外部账务与模型的日终结果；日期、回执、报价和复评由真实核验程序读取。
    state = dict(day=DAY,status='正常',missing=[],minute='已采',streak=90,
                 checks={k:dict(ok=True) for k in hk_probe.UNIFIED_CHECKS},extras={'当日实验已核':True})
    monkeypatch.setattr(day_status,'inspect',lambda day,now:state)
    result = day_health.inspect(now,plan,records,checks)
    assert not result['missing'] and result['recovered']==['财富收盘'] and '正式资格待核' in result['status']
    assert result['tasks']['guard']['ok']==244 and result['originals']['轮巡报价']==242
    assert 'streak' not in result and 'accepted' not in result
    state['extras']['当日实验已核'] = False
    state['checks']['百万模拟']['ok'] = False
    (folder/'0930-capture.json').unlink()
    for key,change in [('0930',{'price':0}),('0931',{'collected_at':at('09:31').replace(second=31).isoformat()})]:
        file = data/'minute'/DAY/'slots'/f'{key}.json'
        raw = json.loads(file.read_bytes())
        raw['rows']['sh600000'].update(change)
        file.write_text(json.dumps(raw))
    (data/'minute'/DAY/'radar/0932.json').unlink()
    bad = folder/'2231-recover.json'
    recovery = json.loads(bad.read_bytes())
    recovery['after']['wealth'][0] = False
    bad.write_text(json.dumps(recovery))
    failed = day_health.inspect(now,plan,records,checks)
    assert '22:31 恢复回执' in failed['missing']
    assert {'策略进化','百万模拟','capture 任务回执','日终核对缺项或矛盾'} <= set(failed['missing'])
    assert failed['gaps']['固定报价']==['09:30','09:31'] and failed['gaps']['轮巡报价']==['09:32']
    assert failed['originals']['盘中复评']==239


def test_minute_replays_visible_inputs_and_real_zero(tmp_path,monkeypatch):
    monkeypatch.setattr(paths,'DATA',tmp_path)
    folder = tmp_path/'session-review'/DAY
    prior, code = '2027-01-04','sh600000'
    evo_store.seal(tmp_path/'automation'/prior/'2045-scout-local.json',dict(day=prior,at=prior+'T20:45:00+08:00',
                   finance_version='v',universe={code:{}}))
    refs = {}
    for hm in ('08:05','09:40'):
        data = dict(day=DAY,at=at(hm).isoformat(),slot=hm)
        if hm=='09:40':
            data.update(flow={code:[10,1000,0]},flow_source='新浪')
        key = hm.replace(':','')
        evo_store.seal(folder/'inputs'/f'{key}.json',data)
        refs[key] = evo_store.digest(data)
    quote = dict(name='甲',quote_at='20270105094112',price=10,preclose=10,volume=100,
                 amount=1000,collected_at=at('09:41').isoformat(),issues=[])
    evo_store.seal(tmp_path/'minute'/DAY/'slots/0941.json',dict(day=DAY,minute='09:41',source='腾讯',rows={code:quote}))
    empty = dict(expected=0,quoted=0,comparable=0,zero=0,quote_conflicts=0,flow_issues=0)
    fixed = dict(empty,expected=1,quoted=1,comparable=1,zero=1)
    row = dict(at=at('09:41').isoformat(),day=DAY,prior=prior,version='v',universe=1,covered=1,flow_count=1,
               flow_status='当档快照',flow_at=data['at'],source='新浪',flow_rows=1,flow_zero=1,refs=refs,
               focus=[],holdings={},layers=dict(slots=fixed,radar=empty,focus=empty,held=empty))
    slots = {'capture':['09:41'],'session-review':['08:05','09:40']}
    for change in [{},dict(flow_count=10000),dict(covered=10000),dict(refs={'0805':refs['0805']}),
                   dict(flow_zero=0),dict(flow_at=at('09:42').isoformat()),dict(source='东财'),
                   dict(layers=dict(row['layers'],slots=dict(fixed,comparable=0)))]:
        record = dict(row,**change)
        (folder/'0941.json').write_text(json.dumps(dict(record,id=evo_store.digest(record))))
        counts,_ = day_health._session(DAY,slots,at('23:50'))
        assert counts['盘中复评']==counts['可比资金档']==(0 if change else 1), change
