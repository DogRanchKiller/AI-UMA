import pytest

from ashare import wealth_assistant as assistant, wealth_models as models


@pytest.mark.parametrize('fault', ['正常','复核失败','重复模型','费用未知','缺答','错引','冲突','改版','超限','预算不足'])
def test_separate_submission_then_review(fault):
    versions = dict.fromkeys('ABC','v1')
    rows = [dict(returned=m,version='v1',ms=ms,task='核算',start=1,cost=1,quality=1,packet='旧题')
            for m,ms in zip('AB',[200,100])]
    calls = []

    def submit(model,task,digest,evidence):
        calls.append(model)
        result = dict(returned=model,version='v1',task=task,packet=digest,cost=2)
        if model=='C':
            assert calls==['B','A','C'] and task=='反方复核'
            assert evidence['evidence']=={'a':10} and len(evidence['answers'])==2
            assert all(set(a)=={'net','refs'} for a in evidence['answers'])
            if fault=='复核失败':
                raise TimeoutError
            return dict(result,answer={'after_fee':-53})
        assert evidence=={'a':10}
        evidence.clear()
        result['answer'] = dict(net=0,refs=['a'])
        if model=='A':
            if fault=='重复模型':result.update(returned='B')
            if fault=='缺答':return None
            if fault=='费用未知':result.update(cost=None)
            if fault=='超限':result.update(cost=5)
            if fault=='冲突':result['answer'].update(net=100)
            if fault=='错引':result['answer'].update(refs=['b'])
            if fault=='改版':result.update(version='v2')
        return result

    trial = models.panel(rows,['old'],versions,1,'核算',{'a':10},dict(net=0,refs=['a']),
                         5 if fault=='预算不足' else 6,dict.fromkeys('ABC',2),submit,'C',{'after_fee':-53})
    assert trial['order']==(['B','A'] if fault=='正常' else ['old'])
    assert ('C' in calls)==(fault in ('正常','复核失败','冲突','错引'))
    assert trial['committed']==(7 if fault=='超限' else 2*len(calls))
    if fault=='冲突':
        assert trial['receipts'][1]['mismatched']==['net']
    if fault=='错引':
        assert trial['receipts'][1]['mismatched']==['refs']


def test_invalid_receipt_cannot_promote():
    bad = models.score({'result':1,'limit':123},{'result':1})
    row = dict(task='t',returned='a',version='v1',packet='p',start=0,ms=1,cost=0,**bad)
    for item in (row,dict(row,exact=True,cost=-1),dict(row,exact=True,cost=False)):
        assert not models.rank([item],'t',{'a':'v1'},1)['order']


def test_exit_scope_and_cutoff():
    day = '2026-12-16'
    point = dict(stock=.03,benchmark=.01,excess=.02,day=day)
    rows = [dict(name='样本甲',code='sh600001',end='2026-12-09',forward={'5':p})
            for p in (point,dict(point,day='2026-12-17'),dict(point,excess=.99),dict(point,benchmark=None))]
    data = dict(summary={'sh600001':['样本甲'],'sh600002':['样本乙']},marketDay=day,exits=rows)
    def ask(q):
        return assistant.answer(data,dict(question=q,page='对话'),[])['text']
    assert '+2.00%' in ask('样本甲退出后五日跑赢了吗') and '待核 3 笔' in ask('退出后5天')
    assert '没有可核对' in ask('600002卖出后5天怎么样')
    assert '指定' in ask('未知公司退出后5天')
    assert '指定一个' in ask('退出后15天')
    assert '指定一个' in ask('退出后5天还是20天')


def test_contradicted_observation_stays_local(monkeypatch):
    data = dict(summary={'sh600001':['样本甲','行业',-2,None]},marketDay='2026-12-16')
    monkeypatch.setattr(assistant.ai_relay,'ask',lambda *a,**k:{'观察':'甲收涨。','局限':'缺少净额。'})
    out = assistant.interpret(data,dict(objects=['sh600001']))
    assert '暂不可用' in out['source'] and '-2.00%' in out['text'] and '收涨' not in out['text']
