from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

import pytest

from ashare import wealth_exception, wealth_plan
from ashare.wealth_tasks import Office


@pytest.fixture
def office(tmp_path, monkeypatch):
    monkeypatch.setattr(wealth_exception, 'stamp', lambda:'2026-12-20T13:00:00.000')
    account, name = 'sample-office', '样例甲'
    plan = dict(day='2026-12-17', account=account, code=name, low=9900, high=10000, stop=9500,
                target=300, action='首选', start='2026-12-17T10:00:00', until='2026-12-17T10:16:00')
    ledger = [dict(account=account,id='open',at='2026-12-17T09:20:00',kind='open',cash=2000000,
                   confirmed=True,source='manual')]
    cards, inputs = [], []
    assets = {name:dict(lot=100,loss=500,sector='机械')}
    for hm, price in [('09:25',10),('10:00',10),('10:13',10.3),('10:16',10)]:
        at = '2026-12-17T'+hm
        quote = dict(issues=[],price=price,amount=10000,volume=1000,quote_at='20261217'+hm.replace(':','')+'01',
                     collected_at=at+':02+08:00')
        inputs.append(dict(at=at+':04',quote=quote,extra={},check='10:16'))
        row = wealth_plan.review(dict(plan,check='10:16'),at+':04',ledger,{name:quote},assets,
                                 wealth_plan.Trial(),previous=cards[-1] if cards else None)
        ledger.append(row.pop('mark'))
        cards.append(row)
    replay = dict(plan=plan,assets=assets,inputs=inputs,ledger=ledger,trial={})
    app = Office(tmp_path/'state.json',dict(cards=cards,replay=replay,gaps=0,unanswered=0),history=True)
    select(app,1)
    return app


def send(app, **body):
    return wealth_exception.handle(app.path.parent,body,office=app)


def select(app, index, suspended=False):
    return send(app,action='select',index=index,suspended=suspended)


def read(app):
    return send(app,action='read',scene='current')


def act(app, action, view=None, **extra):
    payload = dict(action=action,scene='current',ticket=(view or read(app))['ticket'],confirmed=True)
    return send(app,**(payload|extra))


def reminder(app, expected, pending=False):
    result = app.dispatch({'op':'state'})
    assert len(result['tasks'])==1 and result['tasks'][0]['state']==expected
    assert result['tasks'][0]['readonly']
    assert len(result['notices'])==int(pending)
    if pending:
        assert expected in result['notices'][0] and '3005' not in result['notices'][0]


def test_bound_restart_atomic_use_and_no_account_or_memory_writes(office):
    before = deepcopy(office.data)
    pending = act(office,'request')
    assert pending['case']['qty']==300 and pending['qty']==100 and pending['stress']==57500
    assert pending['case']['net']==300500 and pending['case']['scope']=={'first_loss':100}
    reminder(office,'待本人批准',True)
    restarted = Office(office.path,office.data,history=True)
    assert send(restarted,action='resume')['index']==1
    approved = act(restarted,'approve',pending)
    reminder(restarted,'已批准',True)

    def use(app):
        try:
            return act(app,'use',approved)['status']
        except ValueError:
            return 'rejected'

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(use,[office,restarted]))==['rejected','used']
    select(office,2)
    select(office,1)
    again = Office(office.path,office.data,history=True)
    reminder(again,'已完成')
    assert read(again)['actions']==[] and again.data==before
    assert not again.path.exists() and not again.history.exists()


@pytest.mark.parametrize('change',['next','skip','price','card','deadline','jump'])
def test_pending_invalidated_even_if_old_values_return(office,monkeypatch,change):
    act(office,'request')
    old = act(office,'approve')
    saved = deepcopy(office.data)
    if change=='next':
        select(office,2)
    elif change=='skip':
        select(office,1,True)
    elif change=='price':
        office.data['replay']['inputs'][1]['quote']['price']=9.99
        office.event(office.data)
    elif change=='card':
        office.data['cards'][1]['qty']=200
        office.event(office.data)
    elif change=='jump':
        select(office,3)
    else:
        monkeypatch.setattr(wealth_exception,'stamp',lambda:'2026-12-20T13:15:56.000')
    with pytest.raises(ValueError):
        act(office,'use',old)
    app = Office(office.path,saved)
    reminder(app,'已过期' if change in ('deadline','jump') else '已失效')
    select(app,1)
    with pytest.raises(ValueError):
        act(app,'use',old)
    assert 'use' not in read(app)['actions']


def test_cancel_and_no_client_supplied_plan_or_approval(office):
    for i in (0,2,3):
        select(office,i)
        assert not read(office)['actions']
    select(office,1)
    pending = act(office,'request')
    for extra in [dict(confirmed=1),dict(qty=200),dict(account='external'),dict(index=1),dict(scene='pause')]:
        with pytest.raises(ValueError):
            act(office,'approve',pending,**extra)
    for index in (-1,True,4):
        with pytest.raises(ValueError):
            select(office,index)
    act(office,'cancel')
    reminder(office,'已取消')
    act(office,'request')
    with pytest.raises(ValueError):
        act(office,'approve',pending)
    office.data['replay']['plan']['account']='external'
    with pytest.raises(ValueError):
        read(office)
