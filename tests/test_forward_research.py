import json
from datetime import datetime

import pandas as pd
import pytest

from ashare import (automation, daily, decision_feed, duel, factors, focus_forward, income_forward as income,
                    lot_study as lots, paired_study as paired, paths)


def test_highest_is_disjoint_and_only_blocked_cash_is_zero():
    row = dict(date='2026-12-01',code='sh600000',list='ladder',buy=1,exit='收盘卖',rule=.02,d2=.03,d3=-.02)
    rows = [row,dict(row,list='top'),dict(row,code='sh600001',rule=-.03),dict(row,code='sh600002',d3=None),
            dict(row,code='sh600003',buy=0,exit='开盘涨停，买不进'),dict(row,code='sh600004',buy=0,exit='次日停牌，买不进')]
    x = paired.sample(paired.split(pd.DataFrame(rows)))
    assert list(x['list'])==['top','other','other']
    _,p = paired.compare(x)
    rule = p[p.method=='rule'].set_index('scope')
    assert rule.loc['含封板现金','diff']==pytest.approx(.035)
    assert rule.loc['含封板现金','other2']==pytest.approx(-.0165)
    assert rule.loc['仅成交','diff']==pytest.approx(.05)
    with pytest.raises(ValueError,match='未包含'):
        paired.split(pd.DataFrame(rows[1:]))


def test_gap_filter_keeps_empty_day_and_never_reallocates_cash():
    x = pd.DataFrame([dict(date='2026-12-01',gap=.05,rule=-.08),dict(date='2026-12-02',gap=.049,rule=.04),
                      dict(date='2026-12-02',gap=.06,rule=.1)]).assign(list='first',filled=1)
    r = paired.filter_check(x.assign(loss7=x.rule.le(-.07))).iloc[0]
    assert r.days==2 and r.changed==2 and r.after==pytest.approx(.01)
    assert r.double==pytest.approx(.00925) and r.loss_after==0 and r.loss7==.5
    assert r.matched==pytest.approx(.0175) and r.relative==pytest.approx(-.0075)


@pytest.fixture
def local(tmp_path,monkeypatch):
    for attr,folder in [('DATA',tmp_path),('DAILY',tmp_path/'daily'),('REPORTS',tmp_path/'reports')]:
        monkeypatch.setattr(paths,attr,folder)
    return tmp_path


def test_first_seal_window_keys_version_and_missing_day(local,monkeypatch):
    version = factors._version()
    folder = local/'factors'/version[:16]
    folder.mkdir(parents=True)
    day = '2026-12-14'
    at = datetime.fromisoformat(day+'T21:40+08:00')
    reg = dict(version=version,through='2026-12-11',at='2026-12-14T07:32:06+08:00',definitions=factors.definitions(),
               cost=.003,windows=list(factors.WINDOWS))
    duel._freeze(folder/'registration.json',reg)
    duel._freeze(folder/'history.json',{})
    daily._write_text('list,code,name\nfirst,sh600000,浦发银行\nbreakout,sh600000,浦发银行\n',paths.day_dir(day)/'picks.csv')
    duel._freeze(paths.day_dir(day)/'summary.json',dict(day=day))
    assert '窗内缺封存' in automation._forward_check(day,at)[1]
    assert '禁止事后补录' in automation._forward_check(day,datetime.fromisoformat('2026-12-15T09:15+08:00'))[1]
    row = dict(date=day,code='sh600000',list='first',mood='一般',first_seal='09:35')
    track = pd.DataFrame([dict(row,buy=None,exit='待定',day1=None,d2=None,d3=None)])
    forward = factors.forward(folder,reg,[reg['through'],day],factors.flags(track),track,at,[])
    payload = dict(version=version[:8],through=reg['through'],at=reg['at'],forward=forward,errors=[])
    daily._write_text(f'<script id="factor-data">{json.dumps(payload)}</script>',paths.REPORTS/'因子研究.html')
    assert automation._forward_check(day,at)[0]
    assert '缺当日复盘' in automation._forward_check('2026-12-15',at)[1]
    later = datetime.fromisoformat('2026-12-15T21:40+08:00')
    monkeypatch.setattr(paths,'HOME',local/'state')
    (local/'handover.json').write_text(json.dumps(dict(paused_sessions=['2026-12-15'])),encoding='utf8')
    good,detail = automation._forward_check('2026-12-15',later)
    assert good and '已封存 1 日' in detail and '停采 1 日' in detail
    # 登记了停采但当天有收盘原件，就不能跳过。
    paths.day_dir('2026-12-15').mkdir(parents=True,exist_ok=True)
    (paths.day_dir('2026-12-15')/'market.csv').touch()
    assert '缺当日复盘' in automation._forward_check('2026-12-15',later)[1]
    monkeypatch.setattr(paths,'HOME',paths.ROOT)
    file = folder/f'{day}.json'
    original = duel._read(file)
    for bad in [dict(original,version='old'),dict(original,at=day+'T14:59+08:00'),
                dict(original,rows=[dict(original['rows'][0],date='2026-12-11')]),dict(original,rows=original['rows']*2)]:
        file.write_text(json.dumps(bad),encoding='utf8')
        assert not automation._forward_check(day,at)[0]


def test_fund_opens_are_separate_and_never_inferred_from_close(local,monkeypatch):
    day = income.FIRST
    opens,prices = {},{}
    for c in income.FUNDS:
        def response(url,*args,**kw):
            if 'ifzq' in url:
                return {'data':{c:{'day':[[day,'3.12','3.15']]}}}
            raise ValueError('净值暂缺')
        def attempt(label,fn):
            try:
                return fn()
            except ValueError:
                return None
        monkeypatch.setattr(decision_feed.net,'get_json',response)
        prices[c] = decision_feed._fund(dict(code=c,benchmark='000300'),day,day,attempt,opens)
        assert prices[c][day]==[3.15,None,None,'腾讯',None]
    income.root().mkdir()
    income.save_funds(day,opens,prices)
    daily._write_text(json.dumps(dict(day=day,funds=prices)),local/'decision'/f'{day}.json')
    assert income.fund_quotes(day)[c]['open']==3.12
    opens[c]['open'] = 3.11
    with pytest.raises(ValueError,match='首次存档'):
        income.save_funds(day,opens,prices)
    assert income.fund_quotes(day)[c]['open']==3.12


def test_future_book_keeps_all_starts_and_costs():
    days = pd.date_range('2026-12-31',periods=38,freq='ME').strftime('%Y-%m-%d').tolist()
    codes = [f'sh60000{i}' for i in range(5)]
    plans = [dict(day=d,shift=int(d[5:7])%3,targets=codes) for d in days]
    prices = {d:{c:lots.Quote(10,10,10) for c in [*codes,*income.FUNDS]} for d in days}
    prices[days[1]][codes[0]] = lots.Quote(11,11,10)
    rows = income.replay(plans,days,prices)
    assert len(rows)==37*6 and sum(r['mature'] for r in rows)==12
    assert {r['shift'] for r in rows}=={0,1,2}
    assert rows[0]['first']==days[1] and rows[0]['last']==days[36]
    assert rows[0]['unfilled']==1 and rows[0]['fees']>0 and rows[1]['fees']>rows[0]['fees']
    assert {r['method'] for r in rows[:6]}=={'沪深300ETF','上证红利ETF','红利加低波'}
    assert all(r['net']<0 for r in rows)


def test_calendar_and_late_month_end_do_not_backfill(local,monkeypatch):
    from ashare import exchange_calendar
    monkeypatch.setattr(exchange_calendar, 'HOLIDAYS', {2026: exchange_calendar.HOLIDAYS[2026]})
    assert income.month_ends('2026-12-30')==[]
    assert income.month_ends('2026-12-31')==['2026-12-31']
    income.root().mkdir()
    duel._freeze(income.root()/'registration.json',dict(spec=income.SPEC,version=income.version(),at='2026-12-14T08:00+08:00'))
    assert income.check(income.BASE)[0]
    assert income.check(income.FIRST)==(False,'缺双基准开收盘 2026-12-14')
    with pytest.warns(RuntimeWarning,match='2027'):
        assert not income.check('2027-01-04')[0]


def test_focus_missing_past_day_keeps_calendar_age_and_requires_today(local):
    first, gap, today = '2026-12-14','2026-12-15','2026-12-16'
    rows = [dict(code='sh600000',list='first',industry='甲',buy=1,d2=.03,d3=.11,exit='收盘卖'),
            dict(code='sh600001',list='first',industry='乙',buy=1,d2=.01,d3=.02,exit='收盘卖')]
    pd.DataFrame([dict(r,date=d) for d in (first,gap,today) for r in rows]).to_csv(local/'track.csv',index=False)
    for day in (first,today):
        folder = paths.day_dir(day)
        folder.mkdir(parents=True)
        duel._freeze(folder/'summary.json',dict(day=day,zt=2,hot=[dict(industry='甲')]))
        pd.DataFrame(rows).to_csv(folder/'picks.csv',index=False)
        now = datetime.fromisoformat(day+'T21:40+08:00')
        assert not focus_forward.check(day,now=now)[0]
        assert focus_forward.check(day,update=True,now=now)[0]
    ok, detail = focus_forward.check(today,now=now)
    assert ok and gap in detail and not (local/'focus-forward'/f'{gap}.json').exists()
    paired = duel._read(local/'focus-forward'/'paired.json')
    assert [(r['day'],r['horizon']) for r in paired['rows']] == [(first,2)]
    assert not focus_forward.check(gap,update=True,now=now)[0]
    assert not (local/'focus-forward'/f'{gap}.json').exists()


def test_focus_freezes_first_snapshot_and_settles_by_list_and_age(local):
    days = ['2026-12-14','2026-12-15','2026-12-16']
    rows = [dict(code='sh600000',list='first',industry='甲',buy=1,d2=.03,d3=.11,exit='收盘卖'),
            dict(code='sh600001',list='first',industry='乙',buy=0,d2=None,d3=None,exit='开盘涨停，买不进'),
            dict(code='sh600002',list='first',industry='',buy=1,d2=-.5,d3=-.3,exit='收盘卖'),
            dict(code='sh600003',list='ladder',industry='乙',buy=1,d2=-.5,d3=-.3,exit='收盘卖')]
    pd.DataFrame([dict(r,date=d) for r in rows for d in days]).to_csv(local/'track.csv',index=False)
    for day in days:
        now = datetime.fromisoformat(day+'T21:40+08:00')
        folder = paths.day_dir(day)
        folder.mkdir(parents=True)
        duel._freeze(folder/'summary.json',dict(day=day,zt=2,hot=[dict(industry='甲')]))
        pd.DataFrame(rows).to_csv(folder/'picks.csv',index=False)
        assert focus_forward.check(day,update=True,now=now)[0]
        assert focus_forward.check(day,now=now)[0]
    assert duel._read(local/'focus-forward'/'paired.json')['rows']==[
        dict(day=days[0],horizon=2,focus=.03,other=0.,diff=.03)]
    file = local/'focus-forward'/f'{day}.json'
    before = file.read_bytes()
    pd.DataFrame(rows[:1]).to_csv(folder/'picks.csv',index=False)
    assert not focus_forward.check(day,update=True,now=now)[0] and file.read_bytes()==before
