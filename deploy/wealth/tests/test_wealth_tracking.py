from datetime import date

import pytest

from ashare import wealth_admission, wealth_tracking as tracking


def test_cash_vs_unavailable_and_future_quote():
    code = 'sh600000'
    slots = {}
    for hm in ('10:59','11:00','11:05','11:10','11:15'):
        slots[hm] = {code:dict(price=10,amount=10000,volume=10,name='浦发银行',issues=[],
                              quote_at='20261214'+hm.replace(':','')+'01',collected_at=f'2026-12-14T{hm}:02+08:00',
                              ask=10.04,ask_volume=2,limit_up=11)}
    slots['11:05'][code]['ask']=10.05
    slots['11:10'][code].update(ask=0,ask_volume=0,price=11)
    slots['11:15'][code]['quote_at']='20261214111503'
    after = {code:dict(open='10.15',name='浦发银行',volume='1',preclose='10.01')}
    result = tracking.simulate('2026-12-14',[code],slots,{code:dict(close='10.01')},after)
    now,late,locked,future,miss = result['cases']
    assert now['tight']['net']==-153 and now['tight']['stress']==-1206
    assert late['tight']['net']==0 and late['base']['net']==-253
    assert locked['issue']=='涨停无卖一' and locked['tight']['net'] is None
    assert future['issue'] and future['base']['net'] is None
    assert miss['base']['net']==0 and result['daily']['miss']['pairs']==1
    assert result['daily']['5']['base']['vs_cash']==-253 and result['daily']['5']['net']==253
    assert result['daily']['10']['pairs']==0 and result['daily']['10']['net'] is None


@pytest.mark.parametrize('change,reason', [({'preclose':'9.5'},'除权'),({'open':'9.01'},'跌停'),
                                         ({'volume':'0'},'流动性'),({'name':'ST甲'},'身份')])
def test_cannot_assume_next_open(change,reason):
    sale = dict(open='10.5',name='样例',volume='100',preclose='10')
    opening, why = tracking._opening({'close':'10.00'},dict(sale,**change))
    assert opening is None and reason in why


def test_nonoverlap_holiday_and_missing_benchmark():
    def item(code,day,end,excess):
        point = dict(day=end,stock=excess,benchmark=0,excess=excess)
        return dict(start='2026-09-01',end=day,code=code,forward={'1':point})
    rows = [item('a','2026-09-30','2026-10-08',.1),item('b','2026-09-30','2026-10-08',.2),
            item('a','2026-10-08','2026-10-09',-.4),item('b','2026-10-09','2026-10-12',.05)]
    result = tracking.horizons(rows,'2026-10-12')
    assert result['1']['days']==3 and len(result['1']['units'])==2
    assert result['1']['independent']==pytest.approx(.1)
    assert result['3']['status']=={'缺配对':2,'未到期':2}
    assert result['60']['mean'] is None
    with pytest.raises(ValueError,match='重复'):
        tracking.horizons(rows+rows[:1],'2026-10-12')
    rows[0]['forward']['1']['day']='2026-10-09'
    with pytest.raises(ValueError,match='日期'):
        tracking.horizons(rows,'2026-10-12')


def test_expiry_keeps_risk_and_disallows_later_approval():
    rule = next(r for r in wealth_admission.catalog() if r['protocol']=='short')
    assert rule['attempts']==2
    response = wealth_admission.assess(rule,'2026-12-18T09:30', card={'positions':{'a':100}})
    assert '试验已到期，后续仅跟踪' in response['reasons']
    assert response['qty']==0 and response['risk']['positions']=={'a':100}
