from ashare.wealth_research import coverage, changes, follow_exit, review_close, basket


def test_mixed_sources_not_evidence_of_reversal():
    stocks = {'甲':dict(nets=[1,1,1,-1,2],r5=1)}
    picks = [dict(list='pullback',code='甲')]
    clean = ['新浪']*5
    first = review_close('d0', stocks, picks, clean, {})
    mixed = review_close('d1', stocks, picks, clean[:4]+['东财'], first['history'])
    again = review_close('d2', stocks, picks, clean, mixed['history'])
    for kind in ('回调资金回流','资金活跃横盘'):
        assert mixed['counts'][kind] is None
        assert [x['state'] for x in again['history'][kind]['甲']]==['首见','资料待核','继续观察']


def test_pcf_reconciliation_requires_every_price():
    raw = '''<SSEPortfolioCompositionFile><FundInstrumentID>510300</FundInstrumentID>
      <TradingDay>20261217</TradingDay><RecordNumber>1</RecordNumber><CreationRedemptionUnit>100</CreationRedemptionUnit>
      <NAVperCU>105</NAVperCU><EstimatedCashComponent>5</EstimatedCashComponent><ComponentList><Component>
      <UnderlyingSecurityID>101</UnderlyingSecurityID><InstrumentID>600000</InstrumentID><Quantity>10</Quantity>
      <SubstitutionFlag>1</SubstitutionFlag></Component></ComponentList></SSEPortfolioCompositionFile>'''
    args = raw,'510300','2026-12-17'
    assert basket(*args,{})['missing']==['sh600000']
    assert basket(*args,{'sh600000':11})['components']['sh600000']['weight'] is None
    assert basket(*args,{'sh600000':10})['components']['sh600000']['weight']==100/105


def test_independent_pool_revisions_and_zero_eps():
    day='2026-12-16'
    codes=['sh600000','sh600001','sh600002','sh600003']
    market=[dict(trade_date=day,code=c,name='样例',close=10,volume=100,industry='甲') for c in codes]
    first=dict(period='2026-09-30',published='2026-10-20',eps_ttm=2)
    r=coverage(day,market,{},[dict(first,code=codes[0]),dict(first,code=codes[0],observed_on=day,eps_ttm=1),
                dict(first,code=codes[1],published=day),dict(first,code=codes[2],eps_ttm=0),
                dict(first,code=codes[3],eps_ttm=-1)],'2026-12-14')
    assert [r['rows'][c]['pe'] for c in codes]==[5,None,None,-10]
    assert r['sectors']['甲']['coverage']==.5


def test_missing_session_not_replaced_and_reentry_preserved():
    a=changes('d0',{'研究':{'甲':[2]}},{},{'甲':{}})
    b=changes('d1',{'研究':{}},a,{'甲':{}})
    c=changes('d2',{'研究':{'甲':[3]}},b,{'甲':{}})
    assert [x['state'] for x in c['研究']['甲']]==['首见','条件未再满足','再次出现']
    r=follow_exit('d0',['d0','d1','d2','d3'],{'d0':8,'d2':9,'d3':10},{'d0':100,'d1':98,'d3':100})
    assert r[1]['stock'] is None and r[3]['excess']==.25 and r[5]['day'] is None
