from dataclasses import replace
import pytest

from ashare.wealth_plan import PersonalTrial, Recovery, Trial, review


day = '2026-12-17'
account = 'sample-trial'
plan = dict(day=day, code='甲', account=account, action='首选', target=300, low=9900, high=10000,
            stop=9500, start=day+'T10:00:00', until=day+'T10:16:00', check='10:16')
assets = {'甲': dict(lot=100, sector='机械', loss=500), '乙': dict(lot=100, sector='机械', loss=500),
          '基': dict(lot=100, weights={'甲': 5000, '乙': 5000}, loss=500)}


def event(kind, hm, **fields):
    return dict(at=day+'T'+hm+':00', account=account, kind=kind, id=kind, confirmed=True, source='manual', **fields)


opening = event('open', '09:20', cash=2000000)
order = event('order', '10:01', code='甲', side='buy', price=10000, qty=300, fee=500)
fill = event('fill', '10:02', order='order', deal='one', qty=100, fee=500, price=10000)


def check(hm='10:13', ledger=None, rule=plan, stocks=assets, cfg=Trial(), price=10, **opts):
    at = day+'T'+hm+':05'
    q = dict(issues=[], collected_at=at+'+08:00', quote_at='20261217'+hm.replace(':','')+'01',
             price=price, amount=100, volume=10)
    return review(rule, at, ledger or [opening], {s:q for s in stocks} if price else {}, stocks, cfg, **opts)


def holding(code, n, cash, sellable=None):
    lot = dict(code=code, qty=n, cost=n*1000, sellable=n if sellable is None else sellable)
    return [dict(opening, cash=cash, lots=[lot], prices={code:10000})]


def test_opening_rechecks_and_identity():
    for hm in ['10:00','10:05','10:10','10:15']:
        c = check(hm)
        assert (c['qty'], c['net'], c['loss'], c['after']['locked']) == (300,300500,16450,57000)
    for c in (check('10:16'), check('10:22'), check(price=10.01), check(price=9.89), check(price=None),
              check(defer='10:20'), check(change='公告待核'), check(ledger=[dict(opening,cash=100499)]),
              check(cfg=None), check(stocks=dict(assets, 甲=dict(assets['甲'], limit='up')))):
        assert c['qty'] == 0 and c['reason']
    with pytest.raises(ValueError, match='账户'):
        check(rule=dict(plan,account='sample-other'))
    with pytest.raises(ValueError, match='未来'):
        check('10:00', [opening,order])
    with pytest.raises(ValueError, match='顺序'):
        check(previous=dict(check(), account='sample-other'))


def test_pending_and_cancel():
    e = [opening, order, fill]
    c = check(ledger=e,price=10.3)
    assert '价格越界' in c['reason'] and c['qty'] == 0
    assert (c['positions'], c['reserved'], c['available'], c['before']['names']) == ({'甲':100},200000,1699500,{'甲':303000})
    assert '已有委托' in check(ledger=e)['reason']
    e.append(event('cancel','10:14',order='order'))
    c = check('10:15',e,previous=c)
    assert c['supersedes'] == 1 and (c['reserved'], c['available'], c['qty']) == (0,1899500,0)
    assert check('10:15',e,dict(plan,action='退出'))['qty'] == 0
    assert check('10:15',e,dict(plan,action='加仓',evidence='新依据'))['qty'] == 200


def test_overlap_limits():
    e = holding('基',600,1400000)
    c = check(ledger=e)
    assert c['before']['names']['甲'] == 300000 and c['qty'] == 0 and '单股' in c['reason']
    assert '行业' in check(ledger=e,cfg=replace(Trial(),single=4000))['reason']
    assert '未披露' in check(ledger=e,stocks=dict(assets, 基=dict(assets['基'],weights={'甲':4000})))['reason']
    assert check(cfg=replace(Trial(),portfolio=40))['qty'] == 100
    assert check(rule=dict(plan,action='分批建仓',target=100))['qty'] == 100


def test_personal_shared_customer_chain_etf_and_single_company_budget():
    shares = dict(assets, 甲=dict(assets['甲'], sector='上游', customers=['客户','客户'], chains=['汽车']),
                  乙=dict(assets['乙'], sector='下游', customers=['客户'], chains=['汽车']))
    shares['基'] = dict(assets['基'], loss=900)
    opening = dict(holding('基',600,3400000)[0],account='personal')
    order = dict(plan,account='personal',target=500)
    cfg = replace(personal,first_loss=150,portfolio=500)
    result = check(ledger=[opening], rule=order, stocks=shares, cfg=cfg)
    assert result['before']['events']=={'共同客户·客户':600000,'产业链·汽车':600000}
    assert result['before']['event_losses']['产业链·汽车']==60000
    assert result['after']['names']=={'甲':800000,'乙':300000}
    assert result['after']['weights_bp']['names']['甲']==2000
    assert result['risk_review']['losses']['单股累计风险']==54450
    assert result['risk_review']['losses']['组合风险']==82150
    strict = check(ledger=[opening],rule=order,stocks=shares,cfg=replace(cfg,sector=2500))
    assert strict['qty']==300 and strict['reason']=='共同事件穿透上限'
    shares['基'] = dict(shares['基'],weights={'甲':5000,'乙':2000})
    gap = check(ledger=[opening],rule=order,stocks=shares,cfg=cfg)
    assert gap['qty']==0 and gap['before']['unknown']==180000
    assert gap['before']['event_losses']['共同客户·客户']==60000


def test_personal_jump_limit_and_earmarks_after_pending_orders():
    base = dict(opening,account='personal')
    rule = dict(plan,account='personal',stop=9800,target=900)
    cfg = replace(personal,first_loss=150,cumulative=300)
    card = check(ledger=[base],rule=rule,cfg=cfg)
    assert card['qty']==300 and card['reason']=='新增跳空压力超过组合预算'
    reserved = dict(event('reserve','10:00',amount=1500000,purpose='等公告',review_at=day+'T10:10:00'),account='personal')
    pending = dict(order,account='personal',code='乙')
    frozen = check(ledger=[base,reserved,pending],rule=rule,cfg=cfg)
    assert (frozen['available'],frozen['spendable'],frozen['reserved'])==(1699500,199500,300500)
    assert frozen['qty']==100 and frozen['reason']=='计划预留待释放'
    assert frozen['risk_review']['adjustments'][0]['action'].startswith('先核在途买单')


def test_breach_cannot_revive_or_replace_with_missing_quote():
    alert = check('10:00')
    breached = check('10:05', price=10.01, previous=alert)
    gap = check('10:10', price=None, previous=breached)
    recovered = check('10:13', previous=gap)
    assert gap['price'] is None and not gap['qty']
    assert recovered['qty']==0 and '失效' in recovered['reason']
    assert check('10:15', rule=dict(plan,id='replacement'), previous=recovered)['qty']==300


@pytest.mark.parametrize('code', ['sh510300', 'sh510880', 'sz159915', 'sh513100', 'sh518880', 'sh511010', 'sz123001'])
def test_personal_sale_fee_and_planned_loss_by_instrument(code):
    def sale(symbol, owner):
        ledger = [dict(holding(symbol, 200, 1800000)[0], account=owner)]
        return check(ledger=ledger, stocks={symbol:assets['甲']}, cfg=personal if owner=='personal' else Trial(),
                     rule=dict(plan, action='减仓', code=symbol, account=owner, low=10000, target=100))

    exempt = sale(code, 'personal')
    assert (exempt['fee'], exempt['net']) == (500, 99500)
    assert (exempt['before']['planned'], exempt['after']['planned']) == (10700, 5600)
    for card in (sale('sh600001', 'personal'), sale(code, account)):
        assert (card['fee'], card['net']) == (550, 99450)
        assert (card['before']['planned'], card['after']['planned']) == (10800, 5650)


def test_sellable_as_of_review_and_outstanding_orders():
    prior = [dict(e, at=e['at'].replace(day,'2026-12-16')) for e in [opening,order,fill]]
    rule = dict(plan, action='退出')
    assert '跨日余单' in check(ledger=prior,rule=rule)['reason']
    prior.append(dict(event('cancel','10:14',order='order'), at='2026-12-16T10:14:00'))
    c = check(ledger=prior,rule=rule)
    assert c['sellable']=={'甲':100} and c['qty']==100 and c['available']==1899500
    prior.append(dict(order, id='sell', qty=100, side='sell'))
    c = check(ledger=prior,rule=rule)
    assert c['qty']==c['sellable']['甲']==0 and '已有委托' in c['reason']


def test_drawdown_and_exits():
    e = holding('乙',1000,1000000)
    for p,dd in [(8.002,.0999),(8,.1),(7.998,.1001)]:
        c = check(ledger=e,price=p,rule=dict(plan,low=7900,high=8100,stop=7700),
                  cfg=replace(Trial(),single=6000,sector=9000,portfolio=1000))
        assert c['drawdown'] == dd and not c['qty']
        assert ('压力' if p>8 else '停止新增') in c['reason']
    for action in ('减仓','止盈','退出','持有'):
        rule = dict(plan,action=action, target=100)
        c = check(ledger=holding('甲',250,1750000),rule=rule)
        assert c['qty'] == {'持有':0,'退出':250}.get(action,100)
        assert c['after']['gap'] <= c['before']['gap']
    for field in (dict(limit='down'),dict(halt=True)):
        assert check(ledger=holding('甲',100,1900000),rule=dict(plan,action='退出'),
                     stocks=dict(assets,甲=dict(assets['甲'],**field)))['qty'] == 0


personal = PersonalTrial(first_loss=100, cumulative=150, portfolio=200, sector=6000)


@pytest.mark.parametrize('field,bad', [('first_loss',49), ('first_loss',151), ('cumulative',149),
                                      ('cumulative',301), ('portfolio',199), ('portfolio',501),
                                      ('sector',10001), ('single',True)])
def test_personal_budget_ranges(field, bad):
    with pytest.raises(ValueError, match='试算范围'):
        replace(personal, **{field:bad})


def test_personal_limits_charge_fees_and_pending_orders():
    c = check(cfg=replace(personal,first_loss=50))
    assert c['risk_state']['budgets'] == {'本次计划损失':10000, '单股累计风险':30000, '组合风险':40000}
    assert c['requested_risk']['excess'] == {'本次计划损失':6450}
    assert (c['qty'], c['loss']) == (100,6150)
    add = dict(plan,action='加仓',evidence='样例确认')
    c = check(cfg=personal,ledger=holding('甲',400,1600000),rule=add)
    assert c['requested_risk']['excess'] == {'单股累计风险':7550} and c['qty']==100
    c = check(cfg=personal,ledger=[opening,dict(order,code='乙',qty=500)])
    assert c['requested_risk']['excess'] == {'组合风险':3200} and c['qty']==200
    c = check(cfg=personal,ledger=holding('甲',600,1400000),rule=add)
    assert c['requested_risk']['excess'] == {'单股累计风险':17850,'组合风险':7850}
    assert c['qty']==0


def test_personal_current_equity_exact_budget_and_one_cent_short():
    # 100 股含费用风险 61.50 元，净资产 6150 元时恰好用完 1%。
    for cash, expected in [(615000,100),(614999,0)]:
        c = check(cfg=personal,ledger=[dict(opening,cash=cash)],rule=dict(plan,target=100))
        assert c['qty']==expected
    assert check(cfg=replace(personal,first_loss=150,cumulative=300,portfolio=500),
                 rule=dict(plan,target=500))['qty']==500


def test_personal_pause_survives_rebound_and_deposit_but_allows_exit():
    base = holding('乙',200,1800000)
    for price, paused in [(3010,False),(3000,True),(2990,True)]:
        dip = event('mark','10:01',prices={'乙':price})
        c = check(cfg=personal,ledger=base+[dip])
        assert c['risk_state']['paused'] is paused and c['qty']==(0 if paused else 300)
    events = base+[dip,event('flow','10:02',amount=500000,prices={'乙':2990})]
    c = check(cfg=personal,ledger=events,rule=dict(plan,action='加仓',code='乙',evidence='新依据'))
    assert c['qty']==0 and '7%' in c['reason'] and c['equity']==2500000
    assert check(cfg=personal,ledger=events,rule=dict(plan,code='乙',action='退出'))['qty']==200
    assert check(cfg=personal,ledger=events,rule=dict(plan,code='乙',action='持有'))['action']=='持有'


def test_recovery_bound_to_account_breach_and_stage():
    base = holding('乙',200,1800000)
    dip = event('mark','10:01',prices={'乙':3000})
    steps = ((day+'T10:10:00',1600),(day+'T10:15:00',3000))
    proposal = Recovery(account,dip['at'],day+'T10:09:00',steps)
    approved = replace(proposal,confirmed=True)
    def run(hm, decision, extra=()):
        return check(hm,cfg=replace(personal,recovery=decision),ledger=base+[dip,*extra])
    assert run('10:13',proposal)['qty']==0
    assert run('10:13',replace(approved,account='sample-other'))['qty']==0
    assert run('10:05',approved)['qty']==0
    assert run('10:13',approved)['qty']==100
    assert run('10:15',approved)['qty']==100
    with pytest.raises(ValueError, match='单独确认'):
        replace(approved,upgrades=(day+'T10:14:59',))
    assert run('10:15',replace(approved,upgrades=(day+'T10:15:06',)))['qty']==100
    upgraded = replace(approved,upgrades=(day+'T10:15:04',))
    assert run('10:15',upgraded)['qty']==300
    repeat = dict(dip,id='repeat',at=day+'T10:14:00')
    assert run('10:15',approved,[repeat])['qty']==0
    assert run('10:15',upgraded,[repeat])['qty']==0
    with pytest.raises(ValueError,match='分阶段'):
        replace(approved,stages=steps[:1])


def test_personal_pause_persists_across_missing_quote_and_missing_mark():
    base = holding('乙',200,1800000)
    first = check('10:00',ledger=base,price=3,rule=dict(plan,low=2900,high=3100,stop=2700),cfg=personal)
    gap = check('10:05',ledger=base,price=None,previous=first,cfg=personal)
    assert first['risk_state']['paused'] and not gap['qty']
    assert '未并入' in check(ledger=base,previous=gap,cfg=personal)['reason']
    assert '7%' in check(ledger=base+[first['mark']],previous=gap,cfg=personal)['reason']


def test_rebound_cannot_hide_missing_or_rewritten_breach():
    base = holding('乙',200,1800000)
    dip = event('mark','10:01',prices={'乙':3000})
    rebound = check('10:05',ledger=base+[dip],cfg=personal)
    assert rebound['risk_state']['paused']
    for lost in ([], [dict(dip,prices={'乙':10000})]):
        result = check(ledger=base+lost+[rebound['mark']],previous=rebound,cfg=personal)
        assert result['qty']==0 and result['risk_state']['history_gap']
        restored = check('10:14',ledger=base+[dip,rebound['mark']],previous=result,cfg=personal)
        assert restored['qty']==0 and restored['risk_state']['breach_at']==dip['at']
        assert '7%' in restored['valuation']['risk']
