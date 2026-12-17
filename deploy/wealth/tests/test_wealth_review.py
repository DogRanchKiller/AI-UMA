from datetime import date
import json

import pytest

from ashare.exchange_calendar import next_session
from ashare.wealth_book import confirm
from ashare.wealth_review import review, xirr
from ashare.wealth_statement import ACCOUNT, Ledger


STOCK = 'sh600007'
FUND = 'sh510300'


def event(i,day,kind,**kw):
    return dict(id=str(i),at=day+'T15:00:00',account=ACCOUNT,kind=kind,source='manual',confirmed=True,**kw)


def quote(day,**kw):
    return dict(day=day,visible=day+'T15:00:00',**kw)


def test_cash_return_and_equal_amount_benchmark():
    events = [event(0,'2025-01-02','open',cash=100000),event(1,'2025-06-03','flow',amount=50000),
              event(2,'2026-01-05','flow',amount=-20000),event(3,'2026-01-05','mark')]
    market = dict(benchmark=[quote('2025-01-02',total=100),quote('2025-06-03',total=125),quote('2026-01-05',total=150)])
    f = review(events,market,events[-1]['at'])['funding']
    assert f['invested']==130000 and f['profit']==f['gain']==0 and f['annual']==pytest.approx(0,abs=1e-10)
    assert f['benchmark']==60000
    del market['benchmark'][1]
    assert review(events,market,events[-1]['at'])['funding']['benchmark'] is None
    year = [event(0,'2025-01-05','open',cash=100000),event(1,'2025-07-02','dividend',amount=10000,code=STOCK),
            event(2,'2026-01-05','mark')]
    f = review(year,{},year[-1]['at'])['funding']
    assert f['annual']==pytest.approx(.10) and f['gain']==pytest.approx(.10)
    assert xirr([('2024-01-02',-10000),('2025-01-01',23000),('2026-01-01',-13200)])==(None,'多解')
    assert xirr([('2025-02-01',-100),('2026-02-01',-50)])==(None,'无解或超出范围')


def test_fill_costs_dividends_split_unfilled_and_no_future_candles():
    def fill(i,day,side,qty,price):
        return event(i,day,'fill',code=STOCK,side=side,qty=qty,price=price,fee=500,order=str(i),deal=str(i))

    events = [event(0,'2026-03-02','open',cash=1000000),fill(1,'2026-03-03','buy',100,10000),
              fill(2,'2026-03-04','buy',100,11000),fill(3,'2026-03-05','sell',100,12000),
              event(4,'2026-03-06','dividend',code=STOCK,amount=1000,bonus=100,available=False),
              fill(5,'2026-03-09','sell',200,6000),
              event(6,'2026-03-09','order',code=STOCK,side='buy',qty=100,price=8000,fee=500),
              event(7,'2026-03-09','reject',order='6'),event(8,'2026-03-10','fee',deal='2',fee=700),
              event(9,'2026-06-10','mark')]
    events[8]['day']='2026-03-04'
    bars = [quote('2026-03-02',ohlc=[10,11,9,10]),dict(day='2026-03-02',visible='2026-03-04T18:00',ohlc=[30,31,29,30]),
            quote('2026-03-03',ohlc=[10,11,9,10],total=10),quote('2026-03-04',ohlc=[10,11,9,11],total=11),
            quote('2026-03-05',ohlc=[11,12,10,12],total=12),quote('2026-03-06',ohlc=[6,7,5,6],total=12.10)]
    market = dict(bars={STOCK:bars})
    r = review(events,market,events[-1]['at'])
    assert [t['label'] for t in r['trades']]==['首买','加仓','减仓','分红及送转','清仓','未成交 · 拒绝']
    assert r['trades'][4]['closed']==r['funding']['profit']==28800
    assert r['trades'][5]['cash'] is None and 'price' not in r['trades'][5]
    first,add,reduce = r['trades'][:3]
    assert first['bars']==[['2026-03-02',10,11,9,10]]
    assert first['forward'][1]['difference']==9500 and first['forward'][3]['stock']==pytest.approx(.21)
    assert add['forward'][1]['difference']==9300 and reduce['forward'][1]['difference']==-1500
    assert [first['forward'][n]['day'] for n in (1,3,5,20,60)]==['2026-03-04','2026-03-06','2026-03-10','2026-03-31','2026-06-01']
    assert first['forward'][5]['stock'] is None
    before = review(events,market,'2026-03-09T18:00')
    assert before['trades'][4]['closed']==29000 and before['funding']['profit'] is None
    assert before['trades'][0]['forward'][60]['day'] is None


def test_visibility_and_unknown_by_position_date(tmp_path):
    events = [event(0,'2026-03-02','open',cash=700000,prices={STOCK:10000,FUND:2000},lots=[
        dict(code=STOCK,qty=100,sellable=100,cost=100000),dict(code=FUND,qty=1000,sellable=1000,cost=200000)]),
        event(1,'2026-03-03','mark',prices={STOCK:10000,FUND:2000}),event(2,'2026-03-04','mark',prices={})]
    holdings = [dict(day='2026-02-26',visible='2026-03-03T10:00',weights={STOCK:.05,'sh600000':.55}),
                dict(day='2026-02-27',visible='2026-03-05T11:00',weights={STOCK:1}),
                dict(day='2026-03-04',visible='2026-03-02T10:00',weights={STOCK:1})]
    (tmp_path/'review-market.json').write_text(json.dumps(dict(holdings={FUND:holdings})))
    ledger = Ledger(tmp_path)
    for e in events:
        confirm(tmp_path,ACCOUNT,e)
    head = ledger.dispatch(b'{"op":"read"}')['head']
    def read(at):
        return ledger.dispatch(json.dumps(dict(op='review',at=at,account=ACCOUNT,head=head)))
    assert read(events[0]['at'])['exposure']['unknown']==pytest.approx(.20)
    x = read(events[1]['at'])['exposure']
    assert x['unknown']==pytest.approx(.08)
    name = next(n for n in x['names'] if n['code']==STOCK)
    assert name['weight']==pytest.approx(.11) and name['risk'] is None
    assert read(events[2]['at'])['exposure'] is None
    assert read(events[2]['at'])['funding']['annual'] is None
    with pytest.raises(ValueError,match='刷新'):
        ledger.dispatch(b'{"op":"review","head":"wrong"}')


def test_etf_quality_costs_risk_and_stale_prices():
    days = [date(2026,3,2)]
    for _ in range(60):
        days.append(next_session(days[-1]))
    days = [d.isoformat() for d in days]
    funds = {c:[quote(d,price=2,nav=2,nav_day=d,source='样例',price_at=d+'T15:00:00',
                   quote_at=d+'T15:00:00',target=100,bid=1.999,ask=2.001,ask_qty=100,iopv=2.001,
                   comparable=True,volume=100000) for d in days] for c in [FUND,'sh510880','sh518880']}
    start,end = days[0],days[-1]
    events = [event(0,end,'open',cash=100000,prices={STOCK:10000},lots=[dict(code=STOCK,qty=100,sellable=100,cost=100000)])]
    market = dict(benchmark=[quote(d,total=100) for d in days],funds=funds,
                  bars={STOCK:[quote(d,total=100+i%2) for i,d in enumerate(days)]})
    r = review(events,market,events[0]['at'])
    assert r['exposure']['names'][0]['risk']==pytest.approx(1)
    for a in r['funds']:
        assert a['first']==start and a['qty']==1900 and a['lot']==205.10
        assert a['spread']==pytest.approx(.001) and a['tracking']==a['premium']==0
        assert a['cost']==pytest.approx(13.80) and a['cash']==0 and a['net']==pytest.approx(-13.8/20000)
    funds[FUND][-1]['nav_day']=start
    funds['sh510880'][7]['comparable']=False
    funds['sh518880'][1]['price_at']=start+'T14:30'
    assert all('net' not in v for v in review(events,market,events[0]['at'])['funds'])
