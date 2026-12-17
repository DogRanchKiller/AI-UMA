import pytest

from ashare import execution_stress as stress


CODE = 'sh600000'


def session(day, orders, code=CODE, **kwargs):
    quote = dict(name='样例', prev=1000, op=1000, close=1000, depth=500, standard=True)
    quote.update(kwargs)
    return dict(day=f'2026-12-{day}', quotes={code:quote}, orders=[dict(code=code, qty=abs(n),
                action='建仓' if n > 0 else '减仓') for n in orders])


def test_shared_volume_cash_sellable_and_day_expiry():
    r = stress.replay([session(14, [200, 200, -100], depth=350), session(15, [100, -400])], capital=500000)
    assert [(x['filled'], x['cancelled'], x['available'], x['fee'], x['cash']) for x in r['ledger']] == [
        (200, 0, 0, 502, 299498), (100, 100, 0, 501, 198997), (0, 100, 0, 0, 198997),
        (100, 0, 300, 501, 98496), (300, 100, 0, 653, 397843)]
    assert r['curve'][-1]['equity'] == 497843 and r['fees'] == 2157
    assert stress.replay([session(14, [200])], capital=100500)['ledger'][0]['filled'] == 0


def test_actions_halt_limits_and_unverified():
    split = session(15, [-150], prev=660, op=660, close=660)
    split['actions'] = {CODE:dict(eligible=100, net_per_share=10, split=(3, 2))}
    r = stress.replay([session(14, [100]), split], capital=200000)
    assert r['ledger'][1]['available'] == 150 and r['ledger'][1]['cash'] == 100499
    assert r['curve'][-1]['positions'] == {} and r['curve'][-1]['cash'] == 198948
    split['actions'][CODE]['eligible'] = 99
    with pytest.raises(ValueError, match='权益登记'):
        stress.replay([session(14, [100]), split])
    r = stress.replay([session(14, [100]), session(15, [-100], halted=True), session(16, [-100], op=900),
                       session(17, [100], op=1100), session(18, [100], depth=None)])
    assert [t['reason'] for t in r['ledger']] == ['', '停牌', '开盘跌停', '开盘涨停', '缺盘口，未验证']
    assert r['curve'][1]['equity'] is None and r['unverified'] == 1


def test_product_date_and_quotation_units():
    for code in ('sh510300', 'sh510880', 'sh518880'):
        a, b = stress.replay([session(14, [100, -100], code, op=1001)])['ledger']
        assert a['gross'] == 10010 and a['fee'] == 500
        assert b['filled'] == (100 if code == 'sh518880' else 0)
    for day, code, name in [('2026-12-13', CODE, '样例'), ('2024-12-16', CODE, '样例'),
                            ('2026-12-14', 'sh688001', '样例'), ('2026-12-14', CODE, 'ST样例')]:
        with pytest.raises(ValueError):
            stress.product(day, code, name)
