from datetime import date, timedelta

import pytest

from ashare import wealth_admission as gate, wealth_gold


@pytest.fixture
def approved_gold():
    gold = next(r for r in gate.catalog() if r['asset']=='黄金ETF')
    at = '2026-12-17T10:00:00'
    key = [gold['method'],gold['version'],'sample','sh518880']
    batch = dict(day=at[:10], mode='live', forward_eligible=True, receipt='sample', issues=[])
    grant = dict(id='A', key=key, confirmed=True, start=at, until='2026-12-18', parameters='P',
                 environments=gold['environments'], minutes=0, budget=100000, new_asset=True)
    checks = dict(key=key, at=at, ledger=2, parameters='P', environment=gold['environments'][0], minutes=0,
                  protocol=gold['protocol'], receipt='sample', fees=True, registered=True, history=True,
                  independent=True, simulation=True, stable=True, scope=True, risk=True, forward=True)
    card = dict(day=at[:10], account='sample', code='sh518880', at=at, until='2026-12-17T10:01:00',
                ledger=2, reconciliation='已核对', net=100000, positions={'other':100}, action='首选',
                qty=100, valuation={'maximum':.0999})
    return gold, at, dict(checks=checks, grant=grant, batch=batch, card=card)


def test_one_approval_only_and_sticky_stop(approved_gold):
    gold, at, args = approved_gold
    approved = gate.assess(gold, at, **args)
    assert approved['qty']==100 and approved['status']=='限定使用'
    for field, change in [('grant',dict(new_asset=False)), ('grant',dict(budget=99999)),
                          ('grant',dict(until=at)), ('grant',dict(parameters='new')),
                          ('batch',dict(issues=['过期'])), ('batch',dict(mode='replay')),
                          ('checks',dict(stable=False)), ('checks',dict(minutes=1)),
                          ('card',dict(valuation={'maximum':.10})), ('card',dict(reconciliation='待对账'))]:
        stopped = gate.assess(gold,at,history=[approved],**{**args,field:{**args[field],**change}})
        assert stopped['status']=='停用' and stopped['risk']['positions']=={'other':100}
        assert gate.assess(gold,at,history=[approved,stopped],**args)['qty']==0
    for field in ('account','code'):
        assert gate.assess(gold,at,**{**args,'card':dict(args['card'],**{field:'other'})})['qty']==0
    assert gate.assess(dict(gold,version='new'),at,**args)['qty']==0
    assert gate.assess(gold,at,history=[stopped],**{**args,'grant':dict(args['grant'],id='B')})['qty']==100


def test_personal_scope_is_separate_from_method_grant(approved_gold):
    gold, at, args = approved_gold

    def review(asset, code, name, **extra):
        rule = dict(gold, asset=asset, codes=[code])
        key = [rule['method'], rule['version'], 'personal', code]
        return gate.assess(rule, at, grant=dict(args['grant'], key=key), batch=args['batch'],
            checks=dict(args['checks'], key=key, name=name, verified=True),
            card=dict(args['card'], account='personal', code=code, valuation={'maximum':.10}, **extra))

    assert review('主板非ST', 'sh600001', '样例银行')['qty'] == 100
    assert review('主板非ST', 'sh600001', '样例银行', risk_state={'paused':True})['qty'] == 0
    for name in ('＊ＳＴ样例', 'ST样例', '退市样例', ''):
        assert review('主板非ST', 'sh600001', name)['reasons'] == ['主板身份不符']
    for code in ('sh510300', 'sz159915', 'sh518880', 'sh513100', 'sh511010', 'sz123001'):
        result = review('国内股票型ETF', code, '样例')
        assert result['qty'] == 0 and result['reasons'] == ['个人参与品种未核准']
    assert review('黄金ETF', 'sh518880', '黄金')['qty'] == 0


def test_forward_excludes_future_and_other_versions():
    rule = next(r for r in gate.catalog() if r['protocol']=='short')
    sample = dict(method=rule['method'],version=rule['version'],day='2026-12-14',exit='2026-12-15',
                  eligible=True,net=10,stress=8)
    result = gate.assess(rule,'2026-12-17T11:00:00',samples=[sample,dict(sample,version='other',net=20),
                         dict(sample,day='2026-12-16',exit='2026-12-17')])
    assert result['forward']['units']==1 and not result['qty']


def test_only_eligible_personal_securities_and_bound_strategy_receipts():
    assert gate.personal_eligible('sz003001',dict(name='样例银行'))
    for code in ('sh688001','bj920015','sz300001','sz301200','sh６００００１','sh510880','sz123001'):
        assert not gate.personal_eligible(code,dict(name='样例',verified=True))
    assert not gate.personal_eligible('sh600001',dict(name='样例',type='黄金ETF',weights={'sz000001':10000}))
    at='2026-12-17T10:00:00'
    entry=dict(key=['方法','v1','personal','sh600001'],status='限定使用',reasons=[],approval='a',
               action='加仓',ledger=1,at='2026-12-17T01:59:00+00:00',expires='2026-12-17T10:01:00+08:00',
               grade='中性',budget=100000,qty=100)
    assert gate.strategy_grade(entry,'sh600001','加仓',at,1)=='中性'
    for patch in (dict(key=['方法','v1','sample','sh600001']),dict(approval=None),dict(ledger=2),
                  dict(expires=at),dict(at='2026-12-16T14:00:00'),dict(action='减仓'),dict(qty=0),
                  dict(status='观察'),dict(reasons=['待核'])):
        assert gate.strategy_grade(entry|patch,'sh600001','加仓',at,1) is None


def test_confirmed_sale_attribution():
    base = dict(account='sample-sale',source='manual',confirmed=True)
    events = [dict(base,id='a',kind='open',at='2026-12-16T15:00',cash=1000,prices={'x':10000},
                   lots=[dict(code='x',qty=100,sellable=100,cost=100000)]),
              dict(base,id='b',kind='order',side='sell',code='x',qty=100,price=9900,fee=500,at='2026-12-17T10:05'),
              dict(base,id='c',kind='fill',order='b',deal='sale',qty=100,price=9950,fee=500,at='2026-12-17T10:06')]
    plan = dict(id='p',account='sample-sale',side='sell',code='x',at='2026-12-17T10:00',order='b',
                anchor=10000,prior_high=10500,later_high=10100)
    summary = gate.execution('sample-sale',events,[plan,dict(plan,id='q',order=None)])
    assert summary['skipped']==['q'] and summary['unmatched']==[]
    row = summary['rows'][0]
    assert (row['seconds'],row['fee'],row['slip'],row['early'],row['giveback'])==(300,500,50,150,550)


def test_same_stock_units_and_bidirectional_costs():
    days = [(date(2025,1,1)+timedelta(days=i)).isoformat() for i in range(61)]
    index = dict.fromkeys(days,100)
    index[days[-1]] = 90
    prices = dict.fromkeys(days,3.99)
    prices[days[-1]] = 4.19
    result = wealth_gold.compare(index,prices,dict.fromkeys(days,4))
    assert result['qty']==1000 and result['cash']['net']==pytest.approx(-.06)
    assert result['gold']['net']==pytest.approx((-1200+188)/20000)
    assert result['double']['net']==pytest.approx((-1200+178)/20000)
    assert result['gold']['worst60']['start']==days[0] and result['premium']['pnl']==pytest.approx(200)
    with pytest.raises(ValueError):
        wealth_gold.compare(index,prices,{})
