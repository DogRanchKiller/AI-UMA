import json
from datetime import datetime
from hashlib import sha256
from types import SimpleNamespace

import pytest

from ashare import ai_million as ai, paths, sources
from ashare import investment, million_jobs as jobs


def at(day, hour=17):
    return datetime(2026, 12, day, hour, tzinfo=ai.BJ)


def push(mid, day=18, hour=10, action='买入', price=1000, code='sh600000', **size):
    return dict(message_id=mid, status='accepted', finish=at(day, hour).isoformat(),
                code=code, action=action, price_fen=price, **size)


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'HOME', tmp_path)
    monkeypatch.setattr(paths, 'DATA', tmp_path / 'data')
    monkeypatch.setattr(paths, 'DAILY', paths.DATA / 'daily')
    monkeypatch.setattr(paths, 'SEED', paths.DATA / 'seed')
    monkeypatch.setattr(paths, 'REPORTS', tmp_path / 'reports')
    book = ai.update(at(18, 9), init=True)
    assert book['cash'] == 100_000_000 and not book['positions'] and not book['days']


def close(day, price, preclose=None):
    folder = paths.DAILY / f'2026-12-{day}'
    folder.mkdir(parents=True)
    column, value = ('','') if preclose is None else (',preclose',f',{preclose}')
    (folder / 'market.csv').write_text(f'code,trade_date,close,volume{column}\nsh600000,2026-12-{day},{price},9999{value}\n')


def test_net_equity_partial_and_full_exit():
    close(18, 10.50)
    close(21, 11)
    ai.update(at(18), receipt=push('buy', qty=200))
    b = ai.update(at(21), receipt=push('reduce', 21, action='减仓', price=1100, sell_pct=50))
    assert b['positions']['sh600000']['cost'] == 100251
    assert b['realized'] == 9193 and b['days'][-1]['floating'] == 9749
    assert [d['pnl'] for d in b['days']] == [9498, 0, 0, 9444]
    assert b['days'][-1]['daily_return'] == pytest.approx(9444 / 100009498)
    b = ai.update(at(22), receipt=push('exit', 22, action='清仓', price=950))
    assert b['trades'][-1]['round_pnl'] == b['realized'] == 3393
    assert b['days'][-1]['total_return'] == pytest.approx(.00003393)
    assert b['cash'] == 100003393 and not b['positions']
    assert ai.update(at(22), init=True) == b
    assert {p.name for p in paths.DATA.iterdir()} == {'daily', 'ai_million'}
    assert '本轮净盈亏 33.93' in (paths.REPORTS / ai.REPORT).read_text(encoding='utf8')


def test_earliest_accepted_and_price_correction():
    close(18, 10)
    ai.update(at(18), receipt=push('a', hour=11, price=1030, qty=100))
    b = ai.update(at(18), receipt=push('a', price=None, qty=100))
    assert b['pending'] == ['sh600000'] and not b['positions']
    b = ai.update(at(18), receipt=push('a', hour=12, qty=100))
    assert b['pending'] and not b['positions']
    ai.update(at(18), receipt=push('b', hour=13, action='卖出', price=1100, qty=100))
    ai.update(at(19), receipt=push('a', qty=100))
    b = ai.update(at(19), receipt=push('a', price=1030, qty=100))
    assert len(b['trades']) == 2 and not b['pending']
    assert b['trades'][0]['price_fen'] == 1000 and b['trades'][1]['qty'] == 100
    assert b['realized'] == 8943 and b['days'][0]['pnl'] == 8943


@pytest.mark.parametrize('bad', [dict(status='rejected'), dict(action='观察'), dict(code='bad'),
                                dict(qty=-1), dict(finish=at(18, 8).isoformat()), dict(sell_pct=30)])
def test_invalid_receipt_not_saved(bad):
    with pytest.raises(ValueError):
        ai.update(at(18), receipt={**push('bad', qty=100), **bad})
    assert not list((paths.DATA / 'ai_million' / 'receipts').glob('*.json'))


def test_budget_and_absent_position():
    b = ai.update(at(18, 11), receipt=push('a', code='sz300750', buy_pct=100))
    assert b['positions']['sz300750']['qty'] == 99974 and 0 <= b['cash'] < 1000
    b = ai.update(at(18, 12), receipt=push('b', hour=11, action='卖出', qty=200))
    assert b['trades'][-1]['unfilled'] == 200
    assert b['trades'][-1]['reason'] == '无对应模拟持仓' and b['realized'] == 0


def test_missing_close_never_uses_monday_for_weekend():
    close(21, 11)
    ai.update(at(21), receipt=push('a', qty=100))
    b = ai.update(at(21))
    assert [d['equity'] for d in b['days']] == [None, None, None, 100009499]
    assert b['days'][-1]['pnl'] is None


def test_accepted_delivery_and_non_main_close(monkeypatch):
    def deliver(path, mid, text, url, allowed):
        assert mid == 'trade' and '买入' in text
        path.write_text(json.dumps(dict(status='accepted', finish=at(18, 10).isoformat())))

    def quote(code, stamp):
        assert code == 'sh688001' and stamp == at(18, 10)
        return 1000

    pre = SimpleNamespace(deliver_notice=deliver, read=lambda path: json.loads(path.read_bytes()))
    ai.push_trade(pre, dict(message_id='trade', code='sh688001', action='买入', qty=200), '', lambda _: True,
                  quote, clock=lambda: at(18, 10))
    monkeypatch.setattr(sources, '_qq', lambda codes, window: [
        dict(code=codes[0], trade_date='20261218', close='11.00', volume='200')])
    b = ai.update(at(18), online=True)
    assert b['days'][-1]['market_value'] == 220000 and b['days'][-1]['pnl'] == 19498


def test_legacy_only_defaults_and_new_sizing():
    for action in ('卖出', '买入', '加仓', '减仓'):
        with pytest.raises(ValueError, match='推送前'):
            ai.update(at(18), receipt=push('new', action=action))
    folder = paths.DATA / 'ai_million/receipts'
    for row in (push('old'), push('exit', hour=11, action='卖出')):
        (folder / (ai.sha256(row['message_id'].encode()).hexdigest() + '.json')).write_text(json.dumps(row))
    b = ai.update(at(18))
    assert [t['qty'] for t in b['trades']] == [100, 100]
    assert all('旧回执' in t['note'] for t in b['trades']) and not b['positions']


def test_same_second_replay_missing_price_and_fee_limited_fill():
    a = push('first', qty=90000, price=None)
    z = push('second', qty=50000, code='sz300750')
    for row in (a, z):
        ai.prepare(row, at(18, 9))
    ai.update(at(18, 11), receipt=z)
    interim = ai.update(at(18, 11), receipt=a)
    assert not interim['positions'] and interim['cash'] == ai.CAPITAL
    assert [t['sequence'] for t in interim['trades']] == [1, 2]
    assert all(t['provisional'] for t in interim['trades'])
    assert [t['booking_state'] for t in interim['trades']]==['暂估','暂估']
    b = ai.update(at(18, 11), receipt={**a, 'price_fen': 1000})
    assert [t['qty'] for t in b['trades']] == [90000, 9974]
    assert [t['booking_state'] for t in b['trades']]==['已入账','部分入账'] and b['trades'][1]['reason']
    assert b['trades'][1]['unfilled'] == 40026 and 0 <= b['cash'] < 1000
    assert any(r['reason'] == '原时刻补价' and r['changes']['qty']['delta'] == 9974
               for r in b['revisions'] if r['key'] == 'second')
    assert ai.update(at(18, 11)) == b


def test_frozen_budget_target_and_sell_fraction():
    code = 'sh600000'
    order = push('entry', buy_pct=20)
    p = ai.prepare(order, at(18, 9), {code: 1000})
    assert p['budget'] == 20000000 and p['planned_qty'] == 19994
    assert ai.prepare(order, at(18, 10), {code: 900}) == p
    b = ai.update(at(18, 11), receipt={**order, 'price_fen': 900})
    assert b['positions'][code]['qty'] == 19994
    target = push('target', hour=13, action='加仓', target_pct=30)
    p = ai.prepare(target, at(18, 12), {code: 1000})
    assert p['denominator'] == b['cash'] + 19994000 and p['held'] == 19994
    assert 10590 < p['planned_qty'] < 10610
    with pytest.raises(ValueError, match='重定量'):
        ai.prepare({**target, 'target_pct': 60}, at(18, 12), {code: 1000})
    sell = push('part', hour=14, action='减仓', sell_pct=50)
    assert ai.prepare(sell, at(18, 13))['planned_qty'] == 9997
    trade = ai.update(at(18), receipt=sell)['trades'][-1]
    assert trade['qty'] == 9997 and 'T+1 可卖不足' in trade['execution']['issues']


def test_unordered_receipts_cannot_compete_for_cash():
    ai.update(at(18, 11), receipt=push('one', qty=90000))
    book = ai.update(at(18, 11), receipt=push('two', code='sz300750', qty=90000))
    assert book['cash'] == ai.CAPITAL and not book['positions']
    assert all('顺序待核' in t['reason'] for t in book['trades'])


@pytest.mark.parametrize('planned', [True, False])
def test_subsecond_receipt_order_uses_presend_sequence(planned):
    first = dict(push('first',qty=90000),finish=at(18,10).replace(microsecond=800000).isoformat())
    second = push('second',code='sz300750',qty=50000)
    if planned:
        for row in (first,second):
            ai.prepare(row,at(18,9))
    ai.update(at(18,11),receipt=second)
    b = ai.update(at(18,11),receipt=first)
    if planned:
        assert [(t['message_id'],t['qty']) for t in b['trades']]==[('first',90000),('second',9974)]
        assert b['trades'][0]['finish']==first['finish']
    else:
        assert not b['positions'] and b['pending']==['sh600000','sz300750']
    assert ai.update(at(18,11))==b


def test_close_gap_never_reuses_last_profit_or_hides_changed_basis():
    close(18,10)
    close(22,5,5)
    b = ai.update(at(21),receipt=push('entry',qty=200))
    assert b['days'][-1]['equity'] is None and b['attribution']['lots']['entry']['net'] is None
    b = ai.update(at(22))
    assert b['pending']==['sh600000'] and '除权' in b['issues'][-1]
    assert b['attribution']['lots']['entry']['floating'] is None


def test_sell_plan_waits_for_trigger():
    now = at(18, 10)
    plan = dict(at=at(18,9).isoformat(), reviewed_at=at(18,9).isoformat(), until=at(18,11).isoformat(),
                code='sh600000', action='减仓', low=950, high=1050, stop=900, objective=1200, max_age=60)
    q = dict(code=plan['code'], quote_at=now.isoformat(), collected_at=now.isoformat(), price_fen=1100)
    assert investment.review(plan,[q],now,held=200,sellable=200)['status'] == '需重评'
    assert investment.review(plan,[dict(q,price_fen=990)],now,held=200,sellable=200)['status'] == '仍有效'


def test_quote_and_depth_do_not_change_simulation(monkeypatch):
    raw = [''] * 50
    raw[2:5] = ['600000', '10', '9.8']
    raw[6], raw[19], raw[20], raw[30], raw[47] = '100', '10.01', '3', '20261218100000', '10.78'
    monkeypatch.setattr(sources, 'qq_lines', lambda codes: [(codes[0], raw)])
    assert ai.quote_at_acceptance('sh600000', at(18, 11)) is None
    q = ai.quote_at_acceptance('sh600000', at(18, 10))
    t = ai.update(at(18), receipt=push('a', qty=200, market=q))['trades'][0]
    assert t['price_fen'] == 1000 and t['execution']['slippage_fen_per_share'] == 1
    assert t['execution']['status'] == '盘口可覆盖' and t['execution']['depth'] == 300
    with pytest.raises(ValueError, match='时刻'):
        ai.update(at(18), receipt=push('stale', qty=100, hour=11, market=q))


def test_rights_suspension_and_index():
    paths.SEED.mkdir()
    (paths.SEED / 'sh000300.csv').write_text('date,open,close\n2026-12-18,100,101\n2026-12-21,101,104\n')
    close(18, 10)
    close(21, 4.9)
    f = paths.DAILY / '2026-12-21/market.csv'
    f.write_text('code,trade_date,close,preclose,volume\nsh600000,2026-12-21,4.9,4.9,999\n')
    b = ai.update(at(21), receipt=push('a', qty=200))
    assert b['pending'] and '除权' in b['issues'][0]
    event = dict(code='sh600000', day='2026-12-21', ex_price=490, prior_close=1000, entitled_qty=200,
                 cash_fen=4000, bonus_qty=200, pay_day='2026-12-22', source='fixture')
    b = ai.update(at(21), settlement=event)
    assert b['days'][-1]['pnl'] == 0 and b['receivable'] == 4000 and not b['pending']
    assert b['days'][-1]['benchmark_return'] == pytest.approx(.04)
    assert b['days'][-1]['equity'] == 99999498 and b['positions']['sh600000']['qty'] == 400
    assert b['cash'] == 99799498 and b['fees'] == 502
    b = ai.update(at(22), settlement=dict(day='2026-12-22', code='sh600000', suspended=True, source='fixture'))
    assert b['days'][-1]['suspended'] == ['sh600000'] and b['days'][-1]['pnl'] == 0
    assert b['cash'] == 99803498 and b['receivable'] == 0 and b['realized'] == 4000
    assert ai.update(at(22), settlement=event) == b


def test_recovery_and_correction_of_missing_close():
    close(18, 11)
    close(22, 11.1)
    b = ai.update(at(22), receipt=push('a', qty=100))
    assert b['incomplete'] and b['days'][-1]['daily_return'] is None
    b = ai.update(at(22), settlement=dict(day='2026-12-21', code='sh600000', close=900, source='fixture'))
    assert not b['incomplete'] and b['max_drawdown'] == pytest.approx(20000 / 100009499)
    assert b['days'][-1]['pnl'] == 21000 and b['days'][-1]['invested_ratio'] > 0
    assert b['recovery_days'] == 2


def test_research_scope_does_not_grant_personal_or_simulated_etf_access():
    now = at(18, 10)
    scan = dict(day='2026-12-18', universe={'sh600000': {'name': '浦发银行'},
                                          'sz000001': {'name': 'ST样本'}, 'sz000002': {'name': '＊ＳＴ样例'}},
                research={'funds': {'sh510300': 4.0}})
    codes = ['sh600000', 'sz000001', 'sz000002', 'sz300750', 'sh688001', 'bj920001', 'sh510300']
    reports = [dict(code=c, day=scan['day'], reviewed_at=now.isoformat(), source='档案', price_fen=400,
                    asset='国内股票型ETF' if c == 'sh510300' else '股票', tradable=True,
                    evidence=[dict(kind='行情', source='档案', visible=now.isoformat(), fact='成交')],
                    against='量能减弱', invalidation='跌破前低') for c in codes]
    market = {r['code']: r for r in investment.rank(scan, reports, now)['choices']}
    assert set(market) == set(codes)
    assert not market['sh510300']['simulated'] and not market['sh510300']['personal']
    assert all(market[c]['simulated'] for c in ('sh600000', 'sz300750', 'sh688001', 'bj920001'))
    personal = investment.rank(scan, reports, now, personal=True)
    assert [r['code'] for r in personal['choices']] == ['sh600000']
    with pytest.raises(ValueError, match='A 股代码'):
        ai.update(now, receipt=push('etf', code='sh510300', qty=100))


@pytest.mark.parametrize('visibility', [{}, {'visible': None}, {'visible': ''}, {'visible': '2026-12-18'},
                                      {'visible': '时刻未核'}, {'visible': '2026-12-18T02:00:01Z'}])
def test_rank_uses_zero_and_only_visible_evidence(visibility):
    now = at(18, 10)
    scan = dict(day='2026-12-18', universe={'sh600000': {'name': '浦发银行'}})
    flow = dict(kind='资金', source='行情', fact=0, visible='2026-12-18T02:00:00Z')
    notice = dict(kind='公告', source='交易所', fact='已披露', **visibility)
    report = dict(code='sh600000', day=scan['day'], reviewed_at=now.isoformat(), tradable=True,
                  required=['资金'], evidence=[notice, flow], against='量能减弱', invalidation='跌破前低')
    result = investment.rank(scan, [report], now, personal=True)
    assert result['first'] == 'sh600000' and result['choices'][0]['evidence'] == [flow]
    report['required'].append('公告')
    pending = investment.rank(scan, [report], now, personal=True)
    assert pending['first'] is None and pending['excluded']['sh600000'] == ['必要证据待核 公告']
    notice['visible'] = now.isoformat()
    assert investment.rank(scan, [report], now, personal=True)['first'] == 'sh600000'


def test_review_compares_quote_instants_across_offsets():
    now = at(18, 10)
    plan = dict(at=at(18, 9).isoformat(), until=at(18, 11).isoformat(), reviewed_at=now.isoformat(),
                code='sh600000', action='买入', low=990, high=1050, stop=950, objective=1100, max_age=60)
    earlier = dict(code=plan['code'], quote_at='2026-12-18T09:59:55+08:00', collected_at=now.isoformat(), price_fen=1000)
    latest = dict(earlier, quote_at='2026-12-18T02:00:00Z', price_fen=1055)
    result = investment.review(plan, [latest, earlier], now)
    assert result['phases']['开盘后'] == [earlier, latest]
    assert result['price_fen'] == 1055 and result['issues'] == ['价格越界']
    missing = dict(latest, collected_at=None)
    assert investment.review(plan, [missing], now)['status'] == '资料不足'
    assert investment.review(plan, [missing, earlier], now)['status'] == '仍有效'
    assert investment.review(dict(plan, reviewed_at='2026-12-18'), [earlier], now)['status'] == '资料不足'
    other = dict(latest, quote_at=now.isoformat(), price_fen=1000, source='新浪')
    for rows in ([latest,other], [other,latest]):
        result = investment.review(plan, rows, now)
        assert result['status'] == '资料不足' and result['issues'] == ['同一时刻报价冲突']


def test_recheck_and_dispatch_once():
    now = at(18, 10)
    code = 'sz300750'
    plan = dict(at=at(18, 9).isoformat(), until=at(18, 11).isoformat(), reviewed_at=now.isoformat(),
                code=code, message_id='m1', action='买入', buy_pct=20, period='波段', reason='独立证据',
                invalidation='跌破依据', check='10:30', low=990, high=1050, stop=950, objective=1100, max_age=60)
    obs = dict(code=code, quote_at=now.isoformat(), collected_at=now.isoformat(), price_fen=1000)
    report = dict(day='2026-12-18', code=code, source='fixture', price_fen=1000, reviewed_at=now.isoformat(),
                  evidence=[dict(source='s', kind='行业', visible=plan['at'], fact='扩散')], against='逆风',
                  invalidation='行业下行', tradable=True, plan=plan)
    packet = dict(scan=dict(day='2026-12-18'), reports=[report], observations=[obs])
    sends = []
    def deliver(path, mid, text, url, allowed):
        assert allowed(now)
        sends.append(mid)
        path.write_text(json.dumps(dict(status='accepted', finish=now.isoformat())))
    pre = SimpleNamespace(deliver_notice=deliver, read=lambda p: json.loads(p.read_bytes()))
    for _ in range(2):
        result = investment.dispatch(pre, packet, now, '', lambda _: True, quote_at=lambda *_: 1000, clock=lambda: now)
    assert sends == ['m1']
    assert result['personal']['first'] is None
    assert ai.update(now)['positions'][code]['qty'] == 19994
    path = [dict(obs, quote_at=at(18, 9).replace(minute=28).isoformat(), price_fen=970), obs]
    r = investment.review(plan, path, now)
    assert r['status'] == '需重评' and list(r['phases']) == ['撮合','开盘后']
    assert investment.review(plan, path, at(18, 11))['status'] == '已错过'
    assert investment.review(dict(plan, new_evidence='新业务', last_exit=950), [obs], now)['status'] == '仍有效'
    assert investment.review(plan, [obs], now, pending=100)['status'] == '需重评'
    assert investment.review(plan, [obs], now, next_open=plan['until'])['status'] == '已错过'


def test_partial_sale_and_post_exit_attribution():
    close(18, 10)
    close(21, 11)
    close(22, 9)
    ai.update(at(18), receipt=push('buy', qty=200))
    b = ai.update(at(22), receipt=push('exit', 21, action='清仓', price=1100))
    assert b['attribution']['lots']['buy']['net'] == b['realized']
    assert b['attribution']['exits'][0]['avoided'] == 40000


def test_dispatch_sizes_from_latest_holdings_quote():
    now = at(18, 11)
    held = ai.update(now, receipt=push('entry', qty=1000))
    plan = dict(code='sh600001', action='买入', message_id='target', target_pct=10,
                at=at(18, 10).isoformat(), until=at(18, 14).isoformat(), reviewed_at=now.isoformat(),
                period='波段', reason='估值', invalidation='跌破', check='13:30',
                low=990, high=1050, stop=950, objective=1100, max_age=60)
    report = dict(day='2026-12-18', code=plan['code'], reviewed_at=now.isoformat(), plan=plan,
                  evidence=[dict(source='档案', kind='行情', visible=now.isoformat(), fact=1000)],
                  against='走弱', invalidation='跌破', tradable=True)
    quote = dict(code='sh600000', price_fen=1030, quote_at='2026-12-18T03:00:00Z', collected_at=now.isoformat())
    packet = dict(scan=dict(day=report['day'], universe={plan['code']:dict(name='样例')}), reports=[report],
                  observations=[dict(quote, code=plan['code'], price_fen=1000), quote,
                                dict(quote, quote_at='2026-12-18T10:59:50+08:00', price_fen=900),
                                dict(quote, collected_at=None, price_fen=1200)])
    def deliver(path, mid, text, url, allowed):
        ai._save(path, dict(status='accepted', finish=now.isoformat()))
    pre = SimpleNamespace(deliver_notice=deliver, read=lambda p:json.loads(p.read_bytes()))
    disputed = dict(packet, observations=packet['observations'] + [dict(quote, price_fen=1025, source='新浪')])
    blocked = investment.dispatch(pre, disputed, now, '', lambda _: True, clock=lambda:now, quote_at=lambda *_:1000)
    assert not blocked['receipts'] and '全部持仓现价' in str(blocked['reviews'][plan['code']]['issues'])
    result = investment.dispatch(pre, packet, now, '', lambda _: True, clock=lambda:now, quote_at=lambda *_:1000)
    assert len(result['receipts']) == 1
    assert ai.prepare(plan, now)['denominator'] == held['cash'] + 1030000


def test_overnight_to_monitor_and_daily_evidence():
    from ashare import million_jobs as jobs
    code = 'sh600000'
    ai.update(at(18))
    scan = dict(day='2026-12-18', universe={code:dict(industry='银行', name='样例', close=10,
                                                   available_at=at(18,15).isoformat(), quote_source='样例')},
                flow_source='样例', gaps=[], research=dict(candidates=[dict(code=code, evidence={'量价':1}, themes=['趋势'])]))
    order = dict(code=code, action='买入', qty=200, reason='同业比较', against='成交偏低', period='波段',
                 invalidation='失去支撑', check='11:00', low=950, high=1050, stop=900, objective=1200, until='11:00')
    rec = jobs.research(scan, at(18), lambda *_: dict(reason='持仓为空，等待区间', plans=[order]))
    assert rec['target'] == '2026-12-21' and rec['status'] == '已有预案'
    assert jobs.research(scan, at(18), lambda *_: pytest.fail('重复调用模型')) == rec
    now = at(21,10)
    slot = paths.DATA/'minute'/'2026-12-21'/'slots'/'1000.json'
    ai._save(slot, dict(day='2026-12-21', minute='10:00', source='腾讯', rows={code:dict(price=10, quote_at='20261221100000',
                                                                        collected_at=now.isoformat(), issues=[],
                                                                        suspended=False,ask=10.01,ask_volume=5,limit_up=11)}))
    def deliver(path, mid, text, url, allowed):
        assert allowed(now)
        ai._save(path, dict(status='accepted', finish=now.isoformat()))
    pre = SimpleNamespace(deliver_notice=deliver, read=lambda p:json.loads(p.read_bytes()))
    early = now.replace(hour=9, minute=59)
    ai._save(slot.with_name('0959.json'), dict(day='2026-12-21', minute='09:59', source='腾讯', rows={code:dict(
        price=10, quote_at='20261221095900', issues=[])}))
    state = jobs.monitor(pre, early, clock=lambda:early, quote_at=lambda *_:1000)
    assert state['gaps'] == [dict(at='09:59', code=code, issue='采集时刻待核')] and not state['samples']
    state = jobs.monitor(pre, now, clock=lambda:now, quote_at=lambda *_:1000)
    from hashlib import sha256
    sample, = state['samples']
    assert sample['source'] == '腾讯' and sample['revision'] == sha256(slot.read_bytes()).hexdigest()
    assert sample['visible'] == sample['collected_at'] == now.isoformat()
    close(21,11)
    ai.update(at(21))
    proof = jobs.evidence('2026-12-21')
    assert proof['accepted']==1 and proof['received'] is None and not proof['issues']
    assert proof['equity']==100019498 and not proof['strategy_qualified']
    next((paths.DATA/'ai_million/delivery').glob('*.json')).unlink()
    missing = jobs.evidence('2026-12-21')
    assert '渠道回执' in missing['issues'][0]
    assert missing['accepted']==0 and missing['executed']==1 and missing['delivery']=='渠道回执待核'


def _scan(*codes):
    return dict(day='2026-12-18', universe={c:dict(industry=c, name='样例', close=10,
                                                  available_at=at(18,15).isoformat(), quote_source='隔离') for c in codes},
                flow_source='隔离', gaps=[], research=dict(candidates=[
                    dict(code=c, evidence={'趋势':1}, themes=['趋势']) for c in codes]))


def _order(c, action='买入'):
    return dict(code=c, action=action, qty=100, reason='量价', against='缩量', period='短期', invalidation='破位',
                check='10:30', low=950, high=1050, stop=900, objective=1200, until='11:00')


def _review_day(*orders):
    ai.update(at(18))
    scan = _scan(*(p['code'] for p in orders))
    return jobs.research(scan, at(18), lambda *_:dict(reason='隔离研究', plans=list(orders)))


def _minute(minute, rows, send, **kwargs):
    now = at(21,10).replace(minute=minute)
    slot = paths.DATA/'minute'/'2026-12-21'/'slots'/f'{now:%H%M}.json'
    quotes = {c:dict(dict(quote_at=f'{now:%Y%m%d%H%M%S}', collected_at=now.isoformat(), price=10, issues=[],
                          suspended=False,bid=9.99,bid_volume=5,limit_down=9,ask=10.01,ask_volume=5,limit_up=11), **q)
              for c,q in rows.items()}
    ai._save(slot, dict(day='2026-12-21', minute=f'{now:%H:%M}', source='腾讯', rows=quotes))
    pre = SimpleNamespace(deliver_notice=send, read=lambda p:json.loads(p.read_bytes()))
    return jobs.monitor(pre, now, clock=lambda:now, quote_at=kwargs.pop('quote_at',lambda *_:1000), **kwargs)


def test_unified_monitor_sends_versioned_sized_detail_once(tmp_path):
    c = 'sh600000'
    now = at(21,10)
    rec = _review_day(_order(c))
    ai._save(paths.DATA/'ai_million/research/2026-12-21.json',dict(rec,model='decision'))
    slot = paths.DATA/'minute/2026-12-21/slots/1000.json'
    ai._save(slot,dict(day='2026-12-21',minute='10:00',source='腾讯',rows={c:dict(price=10,issues=[],
            quote_at='20261221100000',collected_at=now.isoformat(),suspended=False,ask=10.01,ask_volume=5,limit_up=11)}))
    sent = []
    def deliver(path,mid,text,url,allowed):
        assert allowed(now) and not allowed(now.replace(minute=2))
        assert c not in text and url=='private'
        sent.append(mid)
        ai._save(path,dict(status='accepted',finish=now.isoformat()))
    def link(report,material):
        assert all(word in str(report) for word in (c,'100 股','量价','破位','9.50','10.50','10:01:00','11:00','0123456789'))
        return 'private'
    (tmp_path/'reader.bin').write_bytes(b'fixture')
    pre = SimpleNamespace(ROOT=tmp_path,link=link,deliver_notice=deliver,read=lambda p:json.loads(p.read_bytes()))
    session = dict(day='2026-12-21',at=now.isoformat(),plan='已有预案',blocked={},id='0123456789abcdef')
    for _ in range(2):
        jobs.monitor(pre,now,clock=lambda:now,quote_at=lambda *_:1000,session=session)
    assert sent==[rec['reports'][0]['plan']['message_id']] and len(ai.update(now)['trades'])==1


@pytest.mark.parametrize('change',[{'qualified':False},{'net':None},{'tier':'radar'},
                                   {'quote_at':'20261221095959'},{'issues':['新公告待核原文']},{}])
def test_unified_entry_requires_matching_session_and_price(tmp_path,monkeypatch,change):
    from ashare import close_proof, evo_store
    c, now = 'sh600000', at(21,10)
    rec = _review_day(_order(c))
    rec.update(model='fixture',study=dict(version='isolated'))
    rec['packet']['decision'] = dict(id='isolated-decision')
    ai._save(paths.DATA/'ai_million/research/2026-12-21.json',rec)
    for flag in ('core_only','private_jobs','formal','independent','unified'):
        (paths.HOME/(flag+'_enabled')).touch()
    monkeypatch.setattr(close_proof,'audit',lambda *_:'')  # 单独测盘中执行，研究凭证由 test_active_research 覆盖。
    watch = dict(qualified=True,issues=[],net=0,flow_at=now.isoformat(),tier='slots',price=10,
                 quote_at='20261221100000',received=now.isoformat())
    session = dict(day='2026-12-21',at=now.isoformat(),plan='已有预案',version='isolated',
                   decision='isolated-decision',blocked={},watch={c:dict(watch,**change)})
    session['id'] = evo_store.digest(session)
    slot = paths.DATA/'minute/2026-12-21/slots/1000.json'
    ai._save(slot,dict(day=session['day'],minute='10:00',source='腾讯',rows={c:dict(price=10,issues=[],
        quote_at=watch['quote_at'],collected_at=now.isoformat(),suspended=False,ask=10.01,ask_volume=5,limit_up=11)}))
    (tmp_path/'reader.bin').write_bytes(b'fixture')
    def send(path,mid,*_):
        assert not change
        ai._save(path,dict(status='accepted',http=200,has_msgid=True,errcode=0,time=now.isoformat(),
                           finish=now.isoformat(),message_sha256=sha256(mid.encode()).hexdigest()))
    pre = SimpleNamespace(ROOT=tmp_path,link=lambda *_:'private',deliver_notice=send,read=lambda p:json.loads(p.read_bytes()))
    def quote(code,stamp):
        return dict(source='腾讯',code=code,quote_at=stamp.isoformat(),price_fen=1000,suspended=False,
                    ask=1001,ask_qty=500,limit_up=1100)
    row = jobs.monitor(pre,now,clock=lambda:now,quote_at=quote,session=session)['results']['10:00'][c]
    if change:
        assert row['delivery_state']=='未发送' and row['issues'] and not ai.update(now)['trades']
    else:
        assert row['booking_state']=='已入账' and row['qty']==100 and row['fee']==501
        close(21,10)
        ai.update(at(21))
        assert not jobs.evidence(session['day'])['issues']


def test_null_business_only_blocks_the_incomplete_order():
    held, candidate = 'sh600000', 'sh600001'
    close(18,10)
    ai.update(at(18),receipt=push('held',qty=100))
    rec = _review_day(dict(_order(candidate),order_based=True,business=None),_order(held,'卖出'))
    assert rec['ranking']['excluded']=={candidate:['经营链待核 合同、交付、单价、毛利、回款']}
    assert jobs.research(_scan(candidate,held),at(18,18),lambda *_:pytest.fail('重复请求'))==rec
    def send(path,mid,*_):
        ai._save(path,dict(status='accepted',finish=at(21,10).isoformat()))
    rows = _minute(0,{held:{},candidate:{}},send)['results']['10:00']
    assert rows[candidate]['delivery_state']=='未发送'
    assert rows[held]['booking_state']=='已入账' and not ai.update(at(21,11))['positions']


@pytest.mark.parametrize('action', ['买入', '清仓'])
def test_disputed_order_stays_blocked_from_research_to_monitor(action):
    c = 'sh600000'
    order = dict(_order(c,action), conflict=True, order_based=True,
                 business=dict.fromkeys(('合同','交付','单价','毛利','回款'),1))
    if action=='清仓':
        del order['qty']
        close(18,10)
        ai.update(at(18),receipt=push('entry',qty=200))
    rec = _review_day(order)
    rows = _minute(0,{c:{}},lambda *_:pytest.fail('分歧未核实仍发送'))['results']['10:00']
    assert rec['ranking']['excluded'][c]==['依据失效或分歧待核']
    assert '依据失效或分歧待核' in rows[c]['issues'] and rows[c]['delivery_state']=='未发送'
    assert ai.update(at(21,11))['positions'].get(c,{}).get('qty',0)==(200 if action=='清仓' else 0)


def test_scan_cutoff_applies_to_stock_summary_and_sources():
    ai.update(at(18))
    c = 'sh600000'
    scan = _scan(c)
    scan['at'] = at(18,16).isoformat()
    scan['universe'][c].update(net=999, collected_at=at(18,17).isoformat())
    scan['research']['candidates'][0]['sources'] = [
        dict(kind='行情',source='甲',visible=at(18,15).isoformat(),collected_at=at(18,17).isoformat(),fact=10,required=True),
        dict(kind='全天净额',source='乙',visible=at(18,17).isoformat(),fact=999)]
    with pytest.raises(ValueError,match='封存时刻'):
        jobs.research(dict(scan,at=at(18,18).isoformat()),at(18),lambda *_:pytest.fail('初筛尚未封存'))
    def check(task,packet):
        assert packet['stocks'][c]['net'] is None and packet['stocks'][c]['close'] is None
        assert not packet['facts'][0]['evidence'] and packet['scan_at']==scan['at']
        return dict(reason='待核',plans=[])
    jobs.research(scan,at(18),check)
    assert scan['universe'][c]['net']==999


def test_daily_research_retains_response_proof_even_when_answer_invalid(monkeypatch):
    ai.update(at(18))
    monkeypatch.setattr(jobs.ai_relay,'settings',lambda:dict(model='requested'))
    class Clock(datetime):
        @classmethod
        def now(cls,tz):
            return at(18,18)
    monkeypatch.setattr(jobs,'datetime',Clock)
    def ask(task,packet,*,timeout,receipt):
        jobs.review_receipts.record_response(receipt,dict(model='requested',actual_model='backend',modelVersion='v2',
            id='internal',usage=dict(cost_fen=5,total_tokens=110)))
        return dict(reason='  ',plans=[])
    monkeypatch.setattr(jobs.ai_relay,'_ask',ask)
    with pytest.raises(ValueError,match='答卷不完整'):
        jobs.research(_scan('sh600000'),at(18))
    record = json.loads((paths.DATA/'ai_million/research/2026-12-21.json').read_bytes())
    call = record['attempts'][0]['call']
    assert record['status']=='研究失败' and call['actual_model']=='backend' and call['version']=='v2'
    assert call['ms']>=0 and call['cost']==5 and call['total_tokens']==110 and len(call['response_id'])==64


def test_s3_research_resume_once_with_original_packet():
    ai.update(at(18))
    scan = _scan('sh600000')
    with pytest.raises(ValueError):
        jobs.research(scan, at(18), lambda *_:dict(reason='', plans=[]))
    with pytest.raises(ValueError, match='封存'):
        jobs.research(dict(scan, flow_source='变更'), at(18,18), lambda *_:pytest.fail('资料已变'))
    record = jobs.research(scan, at(18,18), lambda *_:dict(reason='主动等待', plans=[]))
    first, second = record['attempts']
    assert first['attempt']==1 and first['status']=='研究失败' and first['error']=='ValueError'
    assert second['attempt']==2 and second['status']=='主动空仓' and not second['error']
    assert second['started_at']==second['finished_at']==at(18,18).isoformat()
    assert jobs.research(scan, at(18,19), lambda *_:pytest.fail('重复调用')) == record


def test_s3_legacy_scan_needs_first_research_packet():
    ai.update(at(18))
    scan = _scan('sh600000')
    legacy = {k:v for k,v in scan.items() if k not in ('universe','flow_source')}
    with pytest.raises(ValueError,match='旧初筛'):
        jobs.research(legacy,at(18),lambda *_:pytest.fail('不能用未封存行情'))
    with pytest.raises(ValueError):
        jobs.research(scan,at(18),lambda *_:dict(reason='',plans=[]))
    scan['universe']['sh600000']['close']=15
    def resume(task,packet):
        assert packet['stocks']['sh600000']['close']==10
        return dict(reason='等待',plans=[])
    assert jobs.research(legacy,at(18,18),resume)['attempt']==2


@pytest.mark.parametrize('exc,tries', [(TimeoutError(),1), (ValueError('AI 中转连接失败或超时'),1), (ValueError(),2)])
def test_s3_research_unknown_and_limit(exc, tries):
    ai.update(at(18))
    calls = []
    def fail(*_):
        calls.append(1)
        raise exc
    for hour in (17,18,19):
        with pytest.raises((RuntimeError,ValueError,TimeoutError)):
            jobs.research(_scan('sh600000'), at(18,hour), fail)
    record = json.loads((paths.DATA/'ai_million/research/2026-12-21.json').read_bytes())
    assert len(calls)==len(record['attempts'])==tries
    assert record['status']==('请求结果待核' if tries==1 else '研究失败')


@pytest.mark.parametrize('status,label', [('unknown','结果未知'), ('rejected','明确拒绝'), ('blocked','发送前受阻')])
def test_s3_delivery_saved_before_error(status,label):
    c='sh600000'
    _review_day(_order(c))
    calls=[]
    def send(path,mid,*_):
        calls.append(mid)
        ai._save(path,dict(status=status,time=at(21,10).isoformat(),finish=at(21,10).isoformat(),errcode=45009))
        raise RuntimeError('通知失败')
    with pytest.raises(RuntimeError):
        _minute(0,{c:{}},send)
    state=json.loads((paths.DATA/'ai_million/monitor/2026-12-21.json').read_bytes())
    row=state['results']['10:00'][c]
    assert row['delivery_state']==label and row['errcode']==45009 and row['booking_state']=='未入账'
    assert row['received'] is row['read'] is None and (row['submitted_at'] is None)==(status=='blocked')
    _minute(0,{c:{}},send)
    _minute(1,{c:{}},send)
    assert len(calls)==1 and not ai.update(at(21,11))['trades']


@pytest.mark.parametrize('status,channel', [('accepted','已受理'),('unknown','结果未知'),
                                            ('blocked','发送前受阻'),('rejected','明确拒绝')])
def test_channel_without_research_is_not_an_empty_decision(status,channel):
    for flag in ('core_only','private_jobs','formal','independent','unified'):
        (paths.HOME/(flag+'_enabled')).touch()
    order = push('orphan',day=21,qty=200)
    ai.prepare(order,at(21,9))
    key = sha256(b'orphan').hexdigest()
    path = paths.DATA/'ai_million/delivery'/(key+'.json')
    raw = dict(time=at(21,10).isoformat(),finish=order['finish'],status=status,message_sha256=key,
               http=200,errcode=0 if status=='accepted' else 40003,has_msgid=status=='accepted')
    ai._save(path,raw)
    book = ai.update(at(21))
    assert book==ai.update(at(21)) and book['cash']==ai.CAPITAL and not book['positions']
    assert book['days'][0]['pnl']==0 and not book['days'][0]['uncertain_delivery']
    proof = jobs.evidence('2026-12-21')
    assert proof['research']=='缺事前研究' and proof['channels']=={channel:1} and proof['executed']==0
    assert proof['accepted']==int(status=='accepted') and proof['received'] is proof['read'] is None
    if status=='accepted':
        assert proof['bookings'][0]['reason']=='推送价待核'
        assert '推送价待核' in str(proof['issues']) and '定量或入账待核' not in str(proof['issues'])
    if status in ('accepted','unknown'):
        assert book['incomplete'] and book['days'][-1]['pnl'] is book['days'][-1]['daily_return'] is None
        assert proof['equity'] is None and '日结待核' in proof['issues']
        assert proof['delivery']==('渠道受理' if status=='accepted' else '渠道回执待核')
    else:
        assert proof['delivery']==channel and not book['incomplete'] and not book['trades']


@pytest.mark.parametrize('change',[{'has_msgid':False},{'errcode':False},{'http':502},
                                   {'message_sha256':'wrong'},{'time':at(18,11).isoformat()}])
def test_invalid_acceptance_cannot_create_booking(change):
    for flag in ('core_only','private_jobs','formal','independent','unified'):
        (paths.HOME/(flag+'_enabled')).touch()
    order = push('wrong',qty=100)
    ai.prepare(order,at(18,9))
    key = sha256(b'wrong').hexdigest()
    raw = dict(time=order['finish'],finish=order['finish'],status='accepted',message_sha256=key,
               http=200,errcode=0,has_msgid=True)
    ai._save(paths.DATA/'ai_million/delivery'/(key+'.json'),dict(raw,**change))
    with pytest.raises(ValueError,match='受理原件'):
        ai.update(at(18),receipt=order)
    book = ai.update(at(18))
    assert book['uncertain_delivery']==[order['code']] and not book['trades']
    assert jobs.evidence('2026-12-18')['accepted']==0


def test_partial_booking_checks_original_size_and_actual_cost():
    code = 'sh600000'
    _review_day(dict(_order(code),qty=31000,low=3100,high=3400,objective=3600))
    def deliver(path,mid,*_):
        ai._save(path,dict(status='accepted',finish=at(21,10).isoformat()))
    _minute(0,{code:dict(price=32.48,ask=32.48,limit_up=35)},deliver,quote_at=lambda *_:3248)
    close(21,32.48)
    book = ai.update(at(21))
    proof = jobs.evidence('2026-12-21')
    assert not proof['issues'] and proof['accepted']==proof['executed']==1
    t, = proof['bookings']
    assert (t['state'],t['planned_qty'],t['qty'],t['unfilled'],t['fee'],book['cash'])==(
        '部分入账',31000,30780,220,25993,567)
    for key in ('unfilled','fee','cash_after'):
        trade = book['trades'][0]
        ai._save(paths.DATA/'ai_million/account.json',dict(book,trades=[{**trade,key:trade[key]+1}]))
        assert '入账数量、费用或现金不符' in str(jobs.evidence('2026-12-21')['issues'])


def test_constrained_quantity_fee_and_same_day_lock():
    market = dict(quote_at=at(18,10).isoformat(),suspended=False,ask=1001,ask_qty=250,limit_up=1100)
    entry = ai.update(at(18,10),receipt=push('buy',qty=500,market=market))['trades'][0]
    assert (entry['qty'],entry['fee'])==(500,505)
    check = entry['execution']
    assert (check['executable_qty'],check['unfilled'],check['executable_fee'])==(200,300,502)
    bid = dict(quote_at=at(18,11).isoformat(),suspended=False,bid=999,bid_qty=500,limit_down=900)
    sale = ai.update(at(18,11),receipt=push('sell',hour=11,action='清仓',market=bid))['trades'][-1]
    assert sale['qty']==500 and 'T+1 可卖不足' in sale['execution']['issues']
    assert sale['execution']['executable_qty']==sale['execution']['executable_fee']==0


def test_execution_budget_includes_fees_at_ask():
    market = dict(quote_at=at(18,10).isoformat(),suspended=False,ask=1000,ask_qty=1000,limit_up=1100)
    order = push('budget',price=990,buy_pct=1,market=market)
    ai.prepare(order,at(18,9),{'sh600000':990})
    trade = ai.update(at(18,10),receipt=order)['trades'][0]
    assert trade['qty']==1009 and trade['execution']['executable_qty']==900
    assert trade['execution']['executable_fee']==509 and '对手价含费预算不足' in trade['execution']['issues']
    frozen = trade['plan']
    original = json.loads((paths.DATA/'ai_million/receipts'/(sha256(b'budget').hexdigest()+'.json')).read_bytes())
    assert not jobs._booking_issue(order,frozen,original,trade,True,0)
    for key in ('executable_qty','executable_fee','slippage_fen_per_share','unfilled','depth'):
        changed = dict(trade,execution={**trade['execution'],key:10000})
        assert jobs._booking_issue(order,frozen,original,changed,True,0),key


def test_s3_unknown_keeps_other_exits_blocks_buys_across_minutes():
    a,b,c='sh600000','sh600001','sh600002'
    close(18,10)
    with (paths.DAILY/'2026-12-18/market.csv').open('a') as f:
        f.write('sh600001,2026-12-18,10,100\n')
    ai.update(at(18),receipt=push('a',qty=200))
    ai.update(at(18),receipt=push('b',hour=11,code=b,qty=100))
    _review_day(_order(a,'卖出'),_order(b,'卖出'),_order(c))
    calls=[]
    def send(path,mid,text,*_):
        calls.append(text)
        if a in text:
            ai._save(path,dict(status='attempt',time=at(21,10).isoformat()))
            raise RuntimeError('中断')
        ai._save(path,dict(status='accepted',finish=at(21,10).isoformat(),errcode=0))
    with pytest.raises(RuntimeError):
        _minute(0,{a:{},b:{},c:{}},send)
    state=_minute(1,{a:{},b:{},c:{}},send)
    rows=state['results']['10:00']
    assert rows[a]['delivery_state']=='结果未知' and rows[b]['booking_state']=='已入账'
    assert rows[b]['execution']['status']=='待核' and rows[b]['qty']==100
    assert rows[c]['delivery_state']=='未发送' and '待核' in str(state['results']['10:01'][c]['issues'])
    assert len(calls)==2 and list(ai.update(at(21,11))['positions'])==[a]


def test_s3_interrupt_preserves_prior_acceptance():
    a,b='sh600000','sh600001'
    _review_day(_order(a),_order(b))
    calls=[]
    def send(path,mid,*_):
        calls.append(mid)
        if len(calls)==2:
            ai._save(path,dict(status='attempt',time=at(21,10).isoformat()))
            raise KeyboardInterrupt
        ai._save(path,dict(status='accepted',finish=at(21,10).isoformat()))
    with pytest.raises(KeyboardInterrupt):
        _minute(0,{a:{},b:{}},send)
    state=json.loads((paths.DATA/'ai_million/monitor/2026-12-21.json').read_bytes())
    assert state['results']['10:00'][a]['delivery_state']=='已受理'
    _minute(1,{a:{},b:{}},send)
    assert len(calls)==2 and len(ai.update(at(21,11))['trades'])==1


def test_s3_interrupt_after_acceptance_can_replay_and_correct_price():
    c='sh600000'
    plan=_review_day(_order(c))['reports'][0]['plan']
    def send(path,mid,*_):
        ai._save(path,dict(status='accepted',finish=at(21,10).isoformat()))
    def interrupt(*_):
        raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        _minute(0,{c:{}},send,quote_at=interrupt)
    state=json.loads((paths.DATA/'ai_million/monitor/2026-12-21.json').read_bytes())
    assert state['results']['10:00'][c]['delivery_state']=='已受理'
    assert not list((paths.DATA/'ai_million/receipts').glob('*.json'))
    interrupted = jobs.evidence('2026-12-21')
    assert interrupted['accepted']==1 and interrupted['executed']==0
    assert interrupted['delivery']=='渠道受理' and any('入账待核' in issue for issue in interrupted['issues'])
    assert ai.update(at(21,10))['pending']==[c]
    pre=SimpleNamespace(deliver_notice=lambda *_:pytest.fail('重复发送'),read=lambda p:json.loads(p.read_bytes()))
    book=ai.push_trade(pre,plan,'',lambda _:False,lambda _,stamp:1000 if stamp==at(21,10) else None,clock=lambda:at(21,11))
    assert book['trades'][0]['qty']==100 and book['cash']==99899499
    close(21,10)
    ai.update(at(21))
    assert not jobs.evidence('2026-12-21')['issues']


def test_s3_return_requires_explicit_isolated_review_and_complete_evidence():
    c='sh600000'
    _review_day(_order(c))
    def reject(*_):
        pytest.fail('禁止自动换版或发送')
    _minute(0,{c:{'price':9}},reject)
    first=_minute(1,{c:{}},reject)
    assert '越界后回归' in str(first['results']['10:01'][c]['issues']) and not first.get('revisions')
    second=_minute(2,{c:{}},reject,reassess=lambda *_:dict(cause='回落'))
    assert second['revisions'][c]['status']=='复评失败'
    _minute(3,{c:{}},reject,reassess=reject)
    assert jobs.latest_reports('2026-12-21')[0]['plan']['plan_version']==1


@pytest.mark.parametrize('previous', [None,'rejected','accepted','unknown','blocked'])
def test_s3_event_review_only_once(previous):
    c='sh600000'
    rec=_review_day(_order(c))
    old=rec['reports'][0]['plan']['message_id']
    assert old==ai.sha256(b'million:2026-12-21:sh600000').hexdigest()[:32]
    sent=[]
    def send(path,mid,*_):
        sent.append(mid)
        status=previous if mid==old else 'accepted'
        ai._save(path,dict(status=status,finish=at(21,10).replace(minute=0 if mid==old else 2).isoformat()))
        if status!='accepted':
            raise RuntimeError(status)
    if previous=='accepted':
        _minute(0,{c:{}},send)
    elif previous:
        with pytest.raises(RuntimeError):
            _minute(0,{c:{}},send)
    calls=[]
    def answer(task,packet):
        calls.append(packet)
        return dict(cause='板块下行',stabilized='重新站稳',sector_check='修复',flow_check='流出收窄',new_evidence='企稳')
    _minute(1,{c:{'price':9}},send,reassess=answer)
    state=_minute(2,{c:{}},send,reassess=answer)
    _minute(3,{c:{'price':9}},send,reassess=answer)
    _minute(4,{c:{}},send,reassess=answer)
    new=jobs.latest_reports('2026-12-21')[0]['plan']
    if previous in (None,'rejected'):
        assert len(calls)==1 and new['plan_version']==2 and new['supersedes']==old
        assert new['message_id']==sent[-1]!=old and new['reviewed_at']==at(21,10).replace(minute=2).isoformat()
        assert state['results']['10:02'][c]['plan_version']==2 and new['cause']=='板块下行'
        close(21,10)
        ai.update(at(21))
        assert not jobs.evidence('2026-12-21')['issues']
    else:
        assert not calls and sent==[old] and new['message_id']==old


def test_s3_evidence_identity_visibility_tie():
    a,b='sh600002','sh600001'
    scan=_scan(a,b)
    src=dict(kind='资金',source='归档',source_id='原始',visible=at(18,16).isoformat(),fact=0,stance='支持',required=True)
    for row in scan['research']['candidates']:
        row['sources']=[src,dict(src,source='转载',kind='走势',stance='反对'),dict(src,kind='公告',visible=None,required=False)]
    ai.update(at(18))
    rec=jobs.research(scan,at(18),lambda *_:dict(reason='对照',plans=[_order(a),_order(b)]))
    reports=[dict(r,tradable=True) for r in rec['reports']]
    rank=investment.rank(scan,reports,at(18))
    assert rank['first'] is None and set(rank['tied'])=={a,b}
    assert all(r['independent_sources']==1 and r['evidence'][0]['fact']==0 for r in rank['choices'])
    assert '公告' in str(rank['gaps'][a]) and rank['choices'][0]['evidence'][1]['stance']=='反对'
    reports[0]['evidence'][0]=dict(src,visible=None)
    assert a in investment.rank(scan,reports,at(18))['excluded']


def test_selection_deduplicates_documents_and_reranks_all_themes():
    a,b,c,d = 'sh600000','sh600001','sh600002','sz300750'
    now = at(18)
    scan = _scan(a,b,c,d)
    def fact(source, **extra):
        return dict(kind='经营', source=source, visible=now.isoformat(), fact='交付', **extra)
    def report(code, *facts, theme='趋势'):
        return dict(code=code, day=scan['day'], reviewed_at=now.isoformat(), against='降价',
                    invalidation='交付中止', evidence=list(facts), tradable=True, themes=[theme])
    copied = report(a, fact('交易所',document_id='合同'), fact('转载',origin='合同',original_sha256='摘要'),
                    fact('再转载',original_sha256='摘要'))
    counter = report(b, fact('财报'), fact('公告',stance='反对'))
    holding = dict(report(c, fact('甲'),fact('乙'),fact('丙')), plan=dict(action='持有'))
    outside = report(d, fact('公告'),fact('销量'),theme='价值')
    reports = [copied,counter,holding,outside]
    market = investment.rank(scan,reports,now)
    assert market['first']==d and market['reserves']==[a,b] and market['by_theme']=={'趋势':[a],'价值':[d]}
    assert next(r for r in market['choices'] if r['code']==a)['independent_sources']==1
    assert investment.rank(scan,reports,now,personal=True)['first']==a
    outside['evidence'].append(fact('原件纠错',document_id='合同',conflict=True))
    assert investment.rank(scan,reports,now)['first']==b
    counter['evidence'][1]['material']=True
    assert investment.rank(scan,reports,now)['first'] is None
    only_negative=report(b,fact('公告',stance='反对'))
    assert b in investment.rank(scan,[only_negative],now)['excluded']
    inverse=report(a,fact('财报'),theme='逆势强股')
    assert a in investment.rank(scan,[inverse],now)['excluded']
    inverse['plan']=dict(action='买入',sector_check='独立订单已交付，行业退潮仍可能补跌')
    assert investment.rank(scan,[inverse],now)['first']==a


def test_selection_depth_gaps_and_replacement_are_recorded():
    a,b='sh600000','sh600001'
    rec=_review_day(_order(a),_order(b))
    assert rec['ranking']['status']=='等待条件'
    assert rec['coverage']==dict(scanned=2,nominated=2,submitted=2,planned=2)
    _minute(0,{},pytest.fail)
    _minute(1,{a:dict(ask=None),b:dict(ask=10.6)},pytest.fail)
    def send(path,mid,*_):
        assert mid==rec['reports'][1]['plan']['message_id']
        ai._save(path,dict(status='accepted',finish=at(21,10).replace(minute=2).isoformat()))
    state=_minute(2,{a:dict(ask_volume=.5),b:{}},send)
    assert state['rankings']['10:00']['market']['status']=='数据缺失'
    assert state['rankings']['10:01']['personal']['status']=='等待条件'
    assert state['rankings']['10:02']['market']['first']==b
    assert '卖量不足' in str(state['results']['10:02'][a]['issues'])
    assert state['results']['10:02'][b]['booking_state']=='已入账'


def test_return_requires_review_after_available_recovery_quote():
    code='sh600000'
    now=at(21,10)
    plan=dict(_order(code),at=at(18).isoformat(),reviewed_at=now.replace(minute=1).isoformat(),
              until=at(21,11).isoformat(),max_age=60,cause='回落',stabilized=True,sector_check='稳',
              flow_check='同源回流',new_evidence='价格恢复')
    early=dict(code=code,price_fen=940,quote_at=now.isoformat(),collected_at=now.isoformat())
    end=now.replace(minute=1,second=10)
    later=dict(early,price_fen=1000,quote_at=plan['reviewed_at'],collected_at=end.isoformat())
    assert investment.review(plan,[early,later],end)['status']=='需重评'
    assert investment.review(dict(plan,reviewed_at=end.isoformat()),[early,later],end)['status']=='仍有效'


def test_s3_packet_time_cannot_replace_unverified_quote():
    c = 'sh600000'
    scan = _scan(c)
    del scan['universe'][c]['available_at']
    ai.update(at(18))
    rec = jobs.research(scan, at(18), lambda *_:dict(reason='旧档', plans=[_order(c)]))
    assert rec['reports'][0]['evidence'][0]['visible'] is None
    assert rec['ranking']['excluded'][c] == ['必要证据待核 行情']
    state = _minute(0, {c:{}}, lambda *_:pytest.fail('不能用封包时刻替代行情时刻'))
    assert state['results']['10:00'][c]['delivery_state']=='未发送'


def test_s3_scout_sources_to_plan_and_minute():
    from ashare import scout
    ai.update(at(18))
    folder=paths.day_dir('2026-12-18')
    folder.mkdir(parents=True)
    ai._save(folder/'summary.json',dict(day=folder.name,zt=1))
    (folder/'source.txt').write_text('东财',encoding='utf8')
    (folder/'market.csv').write_text('code,name,trade_date,close,pct,volume,amount,net_main,available_at,flow_available_at\n'
        'sh600000,甲,2026-12-18,10,1,100,10000,0,,2026-12-18T15:04:00+08:00\n',encoding='utf8')
    (folder/'picks.csv').write_bytes(b'code,list,close\nsh600000,first,10\n')
    (folder/'zt.csv').write_bytes(b'code\nsh600000\n')
    scan=scout.build(folder.name,query_industry=False)
    rec=jobs.research(scan,at(18),lambda *_:dict(reason='合成',plans=[_order('sh600000')]))
    assert any(e['kind']=='全天净额' and e['fact']==0 for e in rec['reports'][0]['evidence'])
    assert '行情' in str(rec['ranking']['gaps']['sh600000'])
    state=_minute(0,{'sh600000':{}},lambda *_:pytest.fail('缺必要证据'))
    assert '必要证据待核 行情' in state['results']['10:00']['sh600000']['issues']


@pytest.mark.parametrize('q',[dict(suspended=True),dict(limit_up=10,ask=0,ask_volume=0),dict(issues=['停牌'])])
def test_s3_precheck_market(q):
    c='sh600000'
    _review_day(_order(c))
    state=_minute(0,{c:q},lambda *_:pytest.fail('不可买入'))
    row=state['results']['10:00'][c]
    assert row['delivery_state']=='未发送' and row['issues'] and row['decision']!='仍有效'


@pytest.mark.parametrize('depth',[dict(bid=990,bid_qty=200),dict(limit_down=900)])
def test_s3_missing_sell_market_is_unverified_but_booked(depth):
    close(18,10)
    ai.update(at(18),receipt=push('entry',qty=100))
    market=dict(quote_at=at(21,10).isoformat(),suspended=False,**depth)
    book=ai.update(at(21,10),receipt=push('exit',day=21,action='清仓',market=market))
    sale=book['trades'][-1]
    assert sale['execution']['status']=='待核' and sale['booking_state']=='已入账'
    assert sale['qty']==100 and not book['positions'] and book['realized']==-1052


@pytest.mark.parametrize('provider,row_source', [('东财','东财'), (sources.QQ_SOURCE,'腾讯'),
                                                (sources.MIXED_SINA_SOURCE,'腾讯')], ids=['em','qq','mixed'])
@pytest.mark.parametrize('action', ['买入','加仓','减仓','卖出','清仓'], ids=['buy','add','reduce','sell','clear'])
@pytest.mark.parametrize('business', ['无','可核','缺时刻','往日'], ids=['none','verified','untimed','prior'])
@pytest.mark.parametrize('timed', [False,True], ids=['no-close-time','timed-close'])
def test_s4_exit_evidence(provider, row_source, action, business, timed):
    from ashare import scout
    c = 'sh600000'
    close(18,10)
    ai.update(at(18), receipt=None if action=='买入' else push('entry',qty=200))
    scan = _scan(c)
    scan.update(quote_source=provider)
    stock = scan['universe'][c]
    stock.update(quote_source=row_source, available_at=at(18,15).isoformat() if timed else '',
                 collected_at=at(18,15).replace(second=5).isoformat())
    q = SimpleNamespace(Index=c, close=10, pct=1, volume=9999, net=None, pm=None, quote_source=row_source)
    report = dict(published='2026-12-17' if business=='往日' else scan['day'], source='公告', profit=1,
                  available_at=at(18,16).isoformat() if business=='可核' else '')
    facts = {'经营':report} if business!='无' else {}
    scan['research']['candidates'][0]['sources'] = scout._research_sources(scan['day'],q,scan,None,facts,report)
    order = dict(_order(c,action),new_evidence='新增投入独立依据')
    if action=='清仓':
        del order['qty']
    rec = jobs.research(scan,at(18),lambda *_:dict(reason='隔离',plans=[order]))
    assert rec['reports'][0]['evidence'][0]['source']==row_source
    if business=='往日':
        source=rec['packet']['facts'][0]['sources'][-1]
        assert source['visible']=='' and source['visible_date']=='2026-12-17' and source['fact']==report
        assert source==rec['reports'][0]['evidence'][-1]
        assert '经营可见时刻待核' not in rec['ranking']['gaps'].get(c,[])
        if timed:
            assert source in rec['ranking']['choices'][0]['evidence']
    if not timed:
        assert '行情可见时刻待核' in rec['ranking']['gaps'][c]
    if business=='缺时刻':
        assert '经营可见时刻待核' in rec['ranking']['gaps'][c]
    sent = []
    def send(path,mid,text,url,allowed):
        sent.append(mid)
        ai._save(path,dict(status='accepted',finish=at(21,10).isoformat(),errcode=0))
    state = _minute(0,{c:{}},send)
    row = state['results']['10:00'][c]
    assert row['evidence_gaps']==rec['ranking']['gaps'].get(c,[])
    if action in ('买入','加仓') and (not timed or business=='缺时刻'):
        assert not sent and row['delivery_state']=='未发送'
        assert '必要证据待核' in str(row['issues'])
        return
    assert not row['issues'] and row['delivery_state']=='已受理' and row['booking_state']=='已入账'
    assert row['qty']==(200 if action=='清仓' else 100)
    _minute(1,{c:{}},send)
    assert sent==[row['message_id']]
    assert [t['action'] for t in ai.update(at(21,11))['trades'] if t['message_id']==sent[0]]==[action]


def test_s4_exit_only_waives_missing_close_time_after_live_review():
    c = 'sh600000'
    now = at(21,10)
    scan = _scan(c)
    del scan['universe'][c]['available_at']
    ai.update(at(18))
    rec = jobs.research(scan,at(18),lambda *_:dict(reason='隔离',plans=[_order(c,'卖出')]))
    report = rec['reports'][0]
    q = dict(code=c,quote_at=now.isoformat(),collected_at=now.isoformat(),price_fen=1000)
    def decide(quote=q, stock=None, **changes):
        book = dict(positions={c:stock} if stock is not None else {c:dict(qty=100)},trades=[])
        return investment.decide(scan,[dict(report,**changes)],[quote],now,book)
    result = decide(dict(q, suspended=False,bid=999,bid_qty=100,limit_down=900))
    assert len(result['actions'])==1 and result['market']['gaps'][c]==['行情可见时刻待核']
    assert result['market']['choices'][0]['supporting_sources']==0
    assert not decide(stock=dict(qty=0))['actions']
    assert not decide(stock=dict(qty=100,sellable=0))['actions']
    assert not decide(dict(q,quote_at='2026-12-21T09:59:59+08:00'))['actions']
    assert not decide(dict(q,price_fen=949))['actions']
    assert not decide(dict(q,suspended=True))['actions']
    assert not decide(conflict=True)['actions']
    assert not decide(required=['合同'])['actions']
    assert '经营链待核' in str(decide(order_based=True, business={})['market']['excluded'][c])
    quote = dict(report['evidence'][0],source='东财')
    known = dict(kind='资金',source='独立源',visible=at(18,15).isoformat(),fact=123)
    assert not decide(evidence=[quote,known],required=['经营'])['actions']
    assert not decide(evidence=[dict(quote,visible=known['visible'],fact=None),known])['actions']
    assert not decide(evidence=[dict(quote,visible=now.isoformat(),fact=10),known])['actions']
    assert not decide(evidence=[quote,dict(known,kind='经营',required=True,visible=at(21,11).isoformat())])['actions']


@pytest.mark.parametrize('kind,published,visible', [
    ('行情','2026-12-17',''), ('经营','2026-12-18',''), ('经营','2026-12-19',''),
    ('经营','2026-11-31',''), ('经营','2026-12-17','2026-12-18'),
    ('经营','2026-12-17','2026-12-21T11:00:00+08:00')])
def test_s4_date_visibility_at_next_review(kind,published,visible):
    code='sh600000'
    scan=_scan(code)
    evidence=dict(kind=kind, visible=visible, visible_date=published, time_basis='公告日早于研究日',
                  source='隔离', fact=10, required=True)
    report=dict(code=code, day=scan['day'], evidence=[evidence], reviewed_at=at(21,10).isoformat(),
                against='反证', invalidation='失效')
    result=investment.rank(scan,[report],at(21,10))
    assert result['excluded'][code]==['必要证据待核 '+kind]


@pytest.mark.parametrize('others',[0,1,2])
def test_s4_exit_waiver_does_not_change_leaders(others):
    c,a,b = 'sh600000','sh600001','sh600002'
    scan = _scan(c,a,b)
    ai.update(at(18))
    del scan['universe'][c]['available_at']
    orders = [_order(c,'卖出'),_order(a),_order(b)]
    rec = jobs.research(scan,at(18),lambda *_:dict(reason='隔离',plans=orders))
    reports = [dict(r,tradable=True) for r in rec['reports'][:1+others]]
    reports[0]['evidence'].extend(dict(kind='资金',source=s,visible=at(18,15).isoformat(),fact=1)
                                  for s in ('甲','乙'))
    now = at(21,10)
    rows = [dict(code=r['code'],quote_at=now.isoformat(),collected_at=now.isoformat(),price_fen=1000,
                 suspended=False,bid=999,bid_qty=100,limit_down=900,ask=1001,ask_qty=100,limit_up=1100) for r in reports]
    result = investment.decide(scan,reports,rows,now,dict(positions={c:dict(qty=100)},trades=[]))
    assert result['actions'][0]['action']=='卖出'
    for ranking in (result['market'],result['personal']):
        assert ranking['first']==(a if others==1 else None)
        assert ranking['tied']==([a,b] if others==2 else [])


def _protect(code, **changes):
    return dict(_order(code,'减仓'), order_based=True, business=None,
                exit_below=985, exit_reason='连续跌破预案保护位', **changes)


def _depth(price=9.8):
    return dict(price=price, bid=price-.01, bid_volume=5, ask=price+.01, ask_volume=5,
                suspended=False, limit_up=11, limit_down=9)


def test_batch_prices_distinguish_observed_close_and_sellable_depth():
    c = 'sh600000'
    close(18,10)
    ai.update(at(18),receipt=push('entry',qty=200))
    _review_day(_order(c,'持有'))
    _minute(0,{c:dict(_depth(10.5),bid_volume=1)},pytest.fail)
    _minute(1,{c:_depth(10.2)},pytest.fail)
    close(21,10.1,10)
    b = ai.update(at(21),receipt=push('part',21,hour=11,action='减仓',qty=100,price=1010))
    lot = b['attribution']['lots']['entry']
    assert (lot['observed_peak'],lot['close_peak'],lot['executable_peak'])==(1050,1010,1019)
    assert lot['realized']==b['realized'] and lot['floating']==b['days'][-1]['floating']
    assert lot['net']==b['days'][-1]['total']


def test_forward_switch_needs_reapproval_after_price_return():
    from ashare import million_forward as forward
    c,b = 'sh600000','sh600001'
    close(18,10)
    ai.update(at(18),receipt=push('entry',qty=400))
    _review_day(_order(c,'持有'),_order(b))
    _minute(0,{b:_depth(10.7)},pytest.fail)
    _minute(1,{c:_depth(),b:_depth()},pytest.fail)
    close(21,10,10)
    result = forward.settle(ai.update(at(21)),at(21))
    group, = result['groups']
    assert result['isolated_samples']==1 and result['forward_samples']==0
    assert group['route']=='留现金' and group['route_reason']=='候选未通过复核'
    assert group['strategies']['C']['daily']==group['strategies']['D']['daily']


def _accepted_depth(code, stamp):
    return dict(code=code,quote_at=stamp.isoformat(),source='腾讯',price_fen=980,suspended=False,
                bid=979,bid_qty=500,ask=981,ask_qty=500,limit_down=900,limit_up=1100)


@pytest.mark.parametrize('flow,source,listed,expected', [(None,'东财',True,False),(-1,'腾讯',False,False),
    (10,'东财',True,False),(0,'东财',False,False),(-10,'新浪',True,True),(-10,'东财',False,True)])
def test_exit_conflict_requires_separate_observed_outflow(flow,source,listed,expected):
    c = 'sh600000'
    close(18,10)
    ai.update(at(18),receipt=push('held',qty=300))
    scan = _scan(c)
    scan['flow_source'] = source
    scan['universe'][c]['net'] = flow
    if not listed:
        scan['research']['candidates'] = []
    order = _protect(c, conflict=True, entry_invalidated=True)
    rec = jobs.research(scan,at(18),lambda *_:dict(reason='隔离研究',plans=[order]))
    assert c in rec['ranking']['excluded']
    sent = []
    def send(path,mid,*_):
        sent.append(mid)
        ai._save(path,dict(status='accepted',finish=at(21,10).replace(minute=1).isoformat()))
    _minute(0,{c:_depth()},send)
    assert not sent
    row = _minute(1,{c:_depth()},send,quote_at=_accepted_depth)['results']['10:01'][c]
    assert bool(sent)==expected
    assert ai.update(at(21,11))['positions'][c]['qty']==(200 if expected else 300)
    if expected:
        assert row['exit_proof']['flow']==dict(kind='全天净额',source=source,fact=flow,sealed_at=rec['at'])
        assert row['exit_proof']['prices']==[980,980]
        assert row['exit_proof']['entry_invalidated'] and row['exit_proof']['missing']
        late = dict(scan,sealed_at=at(18,18).isoformat())
        samples = json.loads((paths.DATA/'ai_million/monitor/2026-12-21.json').read_bytes())['samples']
        result = investment.decide(late,rec['reports'],samples,at(21,10).replace(minute=1),ai.update(at(21,11)))
        assert not result['actions'] and result['reviews'][c]['issues']==['独立退出信号待核']


@pytest.mark.parametrize('listed',[True,False])
def test_exit_conflict_from_close_file_without_flow_timestamp(listed):
    from ashare import scout
    c = 'sh600000'
    folder = paths.day_dir('2026-12-18')
    folder.mkdir(parents=True)
    ai._save(folder/'summary.json',dict(day=folder.name,zt=int(listed)))
    (folder/'source.txt').write_text('东财',encoding='utf8')
    (folder/'market.csv').write_text('code,name,trade_date,close,preclose,pct,volume,amount,net_main\n'
        'sh600000,甲,2026-12-18,10,10,0,100,10000,-1500\n',encoding='utf8')
    (folder/'picks.csv').write_bytes(b'code,list,close\n'+(b'sh600000,first,10\n' if listed else b''))
    (folder/'zt.csv').write_bytes(b'code\n'+(b'sh600000\n' if listed else b''))
    ai.update(at(18),receipt=push('entry',qty=300))
    scan = scout.build(folder.name,query_industry=False)
    assert bool(scan['research']['candidates'])==listed
    rec = jobs.research(scan,at(18),lambda *_:dict(reason='隔离研究',plans=[_protect(c,conflict=True)]))
    if listed:
        assert rec['packet']['stocks'][c]['net'] is None and rec['packet']['stocks'][c]['close'] is None
        assert rec['exit_reference'][c]==dict(close=10,net=-1500)
    assert not any(e.get('fact') for e in rec['reports'][0]['evidence'] if e['kind']=='全天净额')
    def send(path,mid,*_):
        ai._save(path,dict(status='accepted',finish=at(21,10).replace(minute=1).isoformat()))
    _minute(0,{c:_depth()},pytest.fail)
    row = _minute(1,{c:_depth()},send,quote_at=_accepted_depth)['results']['10:01'][c]
    assert row['exit_proof']['flow']==dict(source='东财',kind='全天净额',fact=-1500,sealed_at=rec['at'])
    assert row['qty']==100 and row['delivery_state']=='已受理'


def test_dynamic_target_pct_sale_stops_before_dispatch():
    c = 'sh600000'
    close(18,10)
    ai.update(at(18),receipt=push('entry',qty=1200))
    plan = _protect(c,target_pct=1)
    del plan['qty']
    _review_day(plan)
    _minute(0,{c:_depth()},pytest.fail)
    row = _minute(1,{c:_depth()},pytest.fail)['results']['10:01'][c]
    assert row['decision']=='需重评' and row['issues']==['退出请指定股数或持仓比例']
    assert row['delivery_state']=='未发送' and row['booking_state']=='未入账'
    assert not list((paths.DATA/'ai_million/plans').glob('*.json'))
    book = ai.update(at(21,11))
    assert book['positions'][c]['qty']==1200 and len(book['trades'])==1


def test_exit_protection_requires_current_valid_sell_plan_and_available_shares():
    c = 'sh600000'
    close(18,10)
    ai.update(at(18),receipt=push('held',qty=100))
    rec = _review_day(_protect(c, entry_invalidated=True))
    report = rec['reports'][0]
    book = ai.update(at(21,10),receipt=push('add',21,10,action='加仓',qty=200))
    now = at(21,10).replace(minute=1)
    def sample(t, price=980):
        return dict(code=c,source='腾讯',price_fen=price,quote_at=t.isoformat(),collected_at=t.isoformat(),
                    bid=979,bid_qty=500,limit_down=900,suspended=False)
    first, last = sample(at(21,10)), sample(now)
    def run(prev=first,q=last,**changes):
        r = dict(report,plan=dict(report['plan'],**changes),tradable=True)
        return investment.decide(_scan(c),[r],[prev,q],now,book)
    result = run()
    assert result['reviews'][c]['sellable']==100 and len(result['actions'])==1
    assert result['market']['first'] is None and c in result['personal']['excluded']
    assert not run(q=sample(now,1000))['actions']
    assert not run(prev=sample(now.replace(hour=9,minute=59)))['actions']
    assert not run(q=dict(last, bid_qty=0))['actions']
    assert not run(q=dict(last, suspended=True))['actions']
    assert not run(q=dict(last, limit_down=980))['actions']
    assert not run(invalidated=True)['actions']
    partial = run(action='清仓',qty=None)['actions'][0]
    assert partial['qty']==100 and partial['action']=='减仓'
    assert not run(action='加仓',new_evidence='预案')['actions']
    assert not run(action='买入',new_evidence='预案')['actions']


def test_order_exit_below_old_stop_to_close_and_evidence():
    c = 'sh600000'
    close(18,10)
    ai.update(at(18),receipt=push('entry',qty=400))
    rec = _review_day(_protect(c,stop=990,entry_invalidated=True))
    assert rec['ranking']['excluded'][c]
    seen = []
    def send(path,mid,*_):
        seen.append(mid)
        ai._save(path,dict(status='accepted',finish=at(21,10).replace(minute=4).isoformat()))
    for i,q in enumerate([_depth(),dict(_depth(),bid=None),_depth(9.35),_depth(),_depth()]):
        _minute(i,{c:q},send,quote_at=_accepted_depth)
        assert len(seen)==int(i==4)
    _minute(4,{c:_depth()},send,quote_at=_accepted_depth)
    close(21,9.7,10)
    book = ai.update(at(21))
    proof = jobs.evidence('2026-12-21')
    assert len(seen)==1 and book['positions'][c]['qty']==300 and not proof['issues']
    trade = book['trades'][-1]
    assert trade['price_fen']==980 and trade['execution']['status']=='盘口可覆盖'
    assert proof['accepted']==proof['executed']==1


def test_forward_includes_hold_and_preserves_account_on_success_and_fault(monkeypatch,capsys):
    from hashlib import sha256
    from ashare import million_forward as forward
    c,b = 'sh600000','sh600001'
    close(18,10)
    ai.update(at(18),receipt=push('entry',qty=400))
    _review_day(_order(c,'持有'),_order(b))
    def send(path,mid,*_):
        ai._save(path,dict(status='accepted',finish=at(21,10).isoformat()))
    _minute(0,{c:_depth(),b:_depth()},send)
    close(21,9.7,10)
    close(22,9.5,9.7)
    for day in (21,22):
        with (paths.day_dir(at(day).date())/'market.csv').open('a') as f:
            f.write(f'sh600001,2026-12-{day},10,5000,10\n')
    def snapshot():
        root = paths.DATA/'ai_million'
        return {p:sha256(p.read_bytes()).hexdigest() for p in root.rglob('*.json')}
    book = ai.update(at(21))
    before = snapshot()
    result = forward.settle(book,at(21))
    group, = result['groups']
    assert group['event']['action']=='持有' and group['route']=='换股'
    assert group['strategies']['B']['daily'][0]['positions']=={c:200}
    assert group['strategies']['C']['daily'][0]['positions']=={}
    assert group['strategies']['D']['daily'][0]['positions']=={b:100}
    assert forward.settle(book,at(21))==result and snapshot()==before
    book = ai.update(at(22))
    before = snapshot()
    result = forward.settle(book,at(22))
    group, = result['groups']
    assert group['strategies']['A']['horizons']['1']['net_fen']==-12000
    assert group['strategies']['D']['horizons']['3'] is None
    assert '换股' in (paths.REPORTS/'百万模拟退出对照.md').read_text('utf8')
    def fault(*_):
        raise OSError('隔离写入异常')
    monkeypatch.setattr(forward.million_exits,'evaluate',fault)
    assert forward.after_close(book,at(22)) is None
    assert '退出对照研究失败' in capsys.readouterr().out and snapshot()==before


def test_forward_does_not_select_a_later_better_quote():
    from ashare import million_forward as forward
    c = 'sh600000'
    close(18,10)
    ai.update(at(18),receipt=push('entry',qty=200))
    _review_day(_order(c,'持有'))
    _minute(0,{c:dict(_depth(),bid=None)},pytest.fail)
    _minute(1,{c:_depth()},pytest.fail)
    close(21,10)
    result = forward.settle(ai.update(at(21)),at(21))
    assert '首次盘口缺失' in result['groups'][0]['issue']


@pytest.mark.parametrize('case',['起点除权','缺档除权','缺档当日除权','复牌除权','缺昨收','缺档未除权','账本补基准'])
def test_forward_rights_across_gaps(case):
    from ashare import million_forward as forward
    c = 'sh600000'
    close(18,10)
    ai.update(at(18),receipt=push('entry',qty=200))
    _review_day(_order(c,'持有'))
    _minute(0,{c:_depth(10)},pytest.fail)
    first = 5 if case=='起点除权' else 10
    close(21,first,first)
    start = forward.settle(ai.update(at(21)),at(21))['groups'][0]
    if case=='起点除权':
        assert '起点权息' in start['issue'] and 'strategies' not in start
        return
    assert start['route_reason']=='无候选'
    if case=='复牌除权':
        book = ai.update(at(22),settlement=dict(day='2026-12-22',code=c,suspended=True,source='隔离'))
        forward.settle(book,at(22))
    if case=='账本补基准':
        close(22,9.8,10)
    if case=='缺档当日除权':
        close(22,5,5)
    if case in ('缺档未除权','账本补基准'):
        close(23,9.9,9.8 if case=='账本补基准' else 10)
    else:
        close(23,5,None if case=='缺昨收' else 5)
    group = forward.settle(ai.update(at(23)),at(23))['groups'][0]
    hold = group['strategies']['A']['daily'][2]
    sale = group['strategies']['C']['daily'][2]
    if case in ('缺档未除权','账本补基准'):
        assert hold['net_fen']==-2000 and hold['max_drawdown'] is None
        assert sale['avoided_loss_fen'] is not None
    else:
        assert '2026-12-23 sh600000 权息待核' in group['gaps']
        assert hold['net_fen'] is None and sale['avoided_loss_fen'] is None


@pytest.mark.parametrize('case',['候选盘口不可比','候选未通过复核','候选未成交'])
def test_forward_cash_reason(case):
    from ashare import million_forward as forward
    c,b = 'sh600000','sh600001'
    close(18,10)
    ai.update(at(18),receipt=push('entry',qty=200))
    _review_day(_order(c,'持有'),_order(b))
    q = _depth()
    if case=='候选盘口不可比':
        q.update(quote_at='20261221100001',collected_at='2026-12-21T10:00:01+08:00')
    elif case=='候选未通过复核':
        q = _depth(10.7)
    else:
        q['ask_volume'] = 0.5
    def send(path,mid,*_):
        ai._save(path,dict(status='accepted',finish=at(21,10).isoformat()))
    _minute(0,{c:_depth(),b:q},send)
    close(21,10,10)
    group = forward.settle(ai.update(at(21)),at(21))['groups'][0]
    assert group['route']=='留现金' and group['route_reason'].startswith(case)
    assert case in (paths.REPORTS/'百万模拟退出对照.md').read_text('utf8')
