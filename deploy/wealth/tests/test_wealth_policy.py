from copy import deepcopy

import pytest

from ashare.wealth_policy import SampleApplications, assess, close_protection


DAY = '2026-12-17'
AT = DAY+'T10:13:05'
ACCOUNT = 'sample-policy'
PLAN = dict(account=ACCOUNT, id='p1', day=DAY, code='甲', action='首选', low=9900, high=10000,
            stop=9500, target=300, start=DAY+'T10:00:00', until=DAY+'T10:16:00', check='10:16')
ASSETS = {'甲': dict(lot=100, loss=500, sector='机械'), '乙': dict(lot=100, loss=500, sector='设备')}
QUOTE = dict(issues=[], collected_at=AT+'+08:00', quote_at='20261217101301', price=10, amount=100, volume=10)
INPUT = dict(plan=PLAN, at=AT, quotes={s:QUOTE for s in ASSETS}, assets=ASSETS,
             market='有利', holdings='有利', validation='有利', groups={'机械':'制造', '设备':'制造'})


def event(kind, hm, **fields):
    return dict(id=kind+hm, account=ACCOUNT, at=DAY+'T'+hm+':00', kind=kind,
                source='manual', confirmed=True, **fields)


CASH = event('open', '09:25', cash=2000000)
HELD = dict(CASH, cash=1800000, lots=[dict(code='乙', qty=200, cost=200000, sellable=200)], prices={'乙':10000})
DIP = event('mark', '10:00', prices={'乙':3000})


def test_budget_factors_missing_and_correlated_sectors():
    rows = dict(INPUT, events=[HELD])
    good = assess(**rows)
    assert [good['basis'][k]['bp'] for k in ('first_loss','cumulative','portfolio','sector')] == [150,300,500,5000]
    assert good['regular']['after']['sectors'] == {'制造':500000}
    weak = assess(**dict(rows, market='偏弱'))
    assert weak['basis']['first_loss']['bp'] == 50 and weak['basis']['cumulative']['bp'] == 300
    for key in ('market','holdings','validation','groups'):
        missing = assess(**dict(rows, **{key:None}))
        assert missing['gaps'] and missing['basis']['sector']['bp'] == 2000
        assert missing['regular']['qty'] == 100


def test_pause_request_review_confirmation_and_binding():
    app = SampleApplications()
    data = dict(INPUT, events=[HELD, DIP], exception={'pause':True})
    saved = deepcopy(data)
    pending = app.request(**data)
    token = pending['token']
    assert pending['regular']['qty'] == 0 and pending['regular']['risk_state']['paused']
    case = pending['exception']
    assert (case['qty'], case['net'], case['loss'], case['after']['locked']) == (100,100500,6150,57000)
    with pytest.raises(ValueError, match='本人'):
        app.confirm(token, **data)
    for update in [dict(plan=dict(PLAN, id='p2')), dict(at=DAY+'T10:13:06'),
                   dict(plan=dict(PLAN, target=200)), dict(exception={'pause':True,'first_loss':100}),
                   dict(events=[dict(HELD, cash=1800100), DIP]),
                   dict(plan=dict(PLAN,account='sample-other'),events=[dict(e,account='sample-other') for e in data['events']])]:
        with pytest.raises(ValueError):
            app.confirm(token, **dict(data, **update), confirmed=True)
    receipt = app.confirm(token, **data, confirmed=True)
    assert receipt['regular']['risk_state']['exposure_cap'] == 0
    assert receipt['receipt']['digest'] == case['digest']
    assert app.request(**data)['exception'] is None
    with pytest.raises(ValueError, match='已使用'):
        app.confirm(token, **data, confirmed=True)
    assert data == saved


def test_explicit_scope_and_budget_exception():
    data = dict(INPUT, events=[CASH], validation='偏弱')
    regular = assess(**data)['regular']
    assert regular['qty'] == 100
    case = assess(**data, exception={'first_loss':100})['exception']
    assert case['qty'] == 300 and case['scope'] == {'first_loss':100}
    assert assess(**data, exception={'sector':10000})['exception'] is None
    for scope in [{'single':10000}, {'first_loss':151}, {'pause':1}, {'sector':10001}]:
        with pytest.raises(ValueError):
            assess(**data, exception=scope)


def test_sector_only_approval_cannot_relax_budget_or_pause():
    # 现有敞口与目标共振，四成以上仓位的申请仍需通过各层损失与跳空检查。
    lot = dict(HELD['lots'][0], qty=360, cost=360000, sellable=360)
    opening = dict(HELD, cash=1640000, lots=[lot])
    data = dict(INPUT, events=[opening], market='偏弱')
    case = assess(**data, exception={'sector':10000})
    assert case['regular']['qty'] == 0 and case['exception']['qty'] == 100
    assert case['exception']['after']['sectors'] == {'制造':460000}
    assert assess(**dict(data, events=[HELD,DIP]), exception={'sector':10000})['exception'] is None


@pytest.mark.parametrize('update', [dict(quotes={}), dict(assets=dict(ASSETS, 甲=dict(ASSETS['甲'], halt=True))),
    dict(assets=dict(ASSETS, 甲=dict(ASSETS['甲'], limit='up'))), dict(plan=dict(PLAN, high=9950)),
    dict(plan=dict(PLAN, until=AT)), dict(plan=dict(PLAN, target=99)), dict(change='公告待核'),
    dict(defer='10:15'), dict(holdings=None), dict(plan=dict(PLAN, id='')),
    dict(events=[HELD, DIP, event('order','10:05', code='甲', side='buy', qty=100, price=10000, fee=500)])])
def test_pause_does_not_override_other_checks(update):
    data = dict(INPUT, events=[HELD, DIP], exception={'pause':True})
    assert 'token' not in SampleApplications().request(**dict(data, **update))


def test_pressure_room_blocks_pause_request_at_and_near_target():
    data = dict(INPUT, events=[HELD], exception={'pause':True})
    for price, expected in [(3,100),(1.2,0)]:
        result = assess(**dict(data, quotes={'甲':QUOTE, '乙':dict(QUOTE, price=price)}))
        assert result['regular']['risk_state']['paused']
        assert (result['exception'] or {}).get('qty', 0) == expected
        if not expected:
            assert '压力' in result['reason']
    lot = dict(HELD['lots'][0], qty=1000, sellable=1000, cost=1000000)
    at_target = assess(**dict(data, events=[dict(HELD,cash=1000000,lots=[lot])],
                              quotes={'甲':QUOTE, '乙':dict(QUOTE,price=8)}))
    assert at_target['regular']['risk_state']['target_hit'] and at_target['exception'] is None


def test_missing_book_and_incomplete_target_basket():
    for update in [dict(events=[]), dict(assets=dict(ASSETS, 甲=dict(ASSETS['甲'], weights={'丙':10000})))]:
        data = dict(INPUT, events=[CASH]) | update
        result = assess(**data)
        assert result['regular']['qty'] == 0 and result['gaps'] and result['exception'] is None


def test_close_protection_separates_flow_and_earnings():
    at = DAY+'T16:30:00'
    close = event('mark','15:00', observation='收盘', prices={'乙':20000})
    data = dict(account=ACCOUNT, at=at, events=[HELD,close])
    assumptions = dict(gain_gate_bp=1000, proposed_drawdown_bp=1200, risk_checked=True, strategy_checked=True)
    assert close_protection(**data)['proposal'] is None
    for missing in ['risk_checked','strategy_checked']:
        assert close_protection(**data,**dict(assumptions,**{missing:False}))['proposal'] is None
    report = close_protection(**data, **assumptions)
    assert report['active_drawdown_bp'] == 1000 and report['profit'] == 200000 and report['gain_bp'] == 1000
    assert report['proposal'] == dict(floor=1936000, room=264000, extra_room=44000, profit_at_floor=-64000)
    assert close_protection(**data, **dict(assumptions,gain_gate_bp=None))['proposal']==report['proposal']
    deposit = event('flow','14:59', amount=200000, prices={'乙':10000})
    report = close_protection(ACCOUNT, at, [HELD,deposit,dict(close, prices={'乙':10000})], **assumptions)
    assert report['equity'] == 2200000 and report['gain_bp'] == 0 and report['proposal'] is None
    for ts, rows in [(at, []), (DAY+'T14:59:00', [HELD]), ('2026-12-19T16:30:00', [HELD,close]),
                     (at, [HELD,dict(close, observation='盘中')]), (at,[HELD,dict(close, prices={})]),
                     ('2026-12-18T16:30:00',[HELD,close])]:
        assert close_protection(ACCOUNT, ts, rows, **assumptions)['proposal'] is None
