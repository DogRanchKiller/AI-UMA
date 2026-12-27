from datetime import date, timedelta

import pytest

from ashare import wealth_models as models, wealth_study as study


def test_cash_lot_and_no_exit():
    q = dict(ask=1004,upper=1100,lots=1)
    result = study.trade(1000,q,50,1015)
    assert result['debit']==101001
    assert result['net']==-153 and result['stress']==-1206
    assert study.trade(1000,q,50,None)['net'] is None
    assert study.trade(1000,q,50,1015,reserved=1899000)['status']=='占款不足'
    assert study.trade(1000,dict(q,ask=1005),50,1015)['status']=='不可成交'
    assert study.trade(1000,{},50,1015)['net'] is None
    assert study.trade(1000,None,50,1015)['status']=='错过'


def test_overlap_replay_and_stress_never_promote():
    start = date(2026,1,1)
    series = [dict(day=str(start+timedelta(days=i)),exit=str(start+timedelta(days=i+1)),
                   eligible=True,net=2,stress=1) for i in range(60)]
    assert study.review(series[:-1]*2,2,1)['status']=='观察'
    assert study.review([dict(r,eligible=False) for r in series],2,1)['days']==0
    ok = study.review(series,2,1)
    assert ok['units']==30 and ok['status']=='待独立评审'
    assert study.review([dict(r,stress=-1) for r in series],2,1)['status']=='观察'
    with pytest.raises(ValueError):
        study.review(series+[dict(series[0],net=3)],2,1)


def test_history_separates_version_task_and_retry():
    row = dict(task='复核',returned='a',actual_model='a',version='1',start=1,ms=300,cost=1,packet='first',quality=1)
    hist = [row,dict(row,start=2),dict(row,task='问答',packet='next'),dict(row,version='0',packet='next')]
    assert not models.rank(hist,'复核',{'a':'1'},2)['order']
    hist.extend([dict(row,packet='next'),dict(row,returned='b',actual_model='b',ms=1,quality=.8),
                 dict(row,returned='b',actual_model='b',packet='next',ms=1)])
    assert models.rank(hist,'复核',{'a':'1','b':'1'},2)['order']==['a']


@pytest.mark.parametrize('fault,reason', [('超时','超时'),('重复','模型重复'),('分歧','与独立复算分歧'),
                                         ('改版','模型或版本待核'),('超支','预算不足或费用待核'),
                                         ('越权','与独立复算分歧'),('弃评','故障或弃评')])
def test_trial_rollback(fault,reason):
    calls = []
    def ask(model,packet):
        calls.append(model)
        r = dict(returned=model,actual_model=model,task='核算',packet=packet,version='1',cost=2,answer={'net':0})
        if model=='b':
            if fault=='超时':raise TimeoutError
            if fault=='分歧':r['answer']['net']=False
            if fault=='越权':r['answer']['single']=9000
            if fault=='改版':r['version']='2'
            if fault=='重复':r['returned']='a'
            if fault=='弃评':r['abstain']=True
        return r
    out = models.route(['old'],['a','b'],{'a':'1','b':'1'},'卷1','核算',3 if fault=='超支' else 4,
                       {'a':2,'b':2},ask,{'net':0})
    assert out['order']==['old'] and reason in out['reasons'] and out['status']=='未复核'
    if fault=='超支':assert calls==['a']
