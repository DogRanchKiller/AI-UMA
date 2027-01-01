from copy import deepcopy
from datetime import datetime
import json

import pytest

from ashare.wealth_policy import SampleApplications, assess, close_protection
from ashare import wealth_admission, wealth_book, wealth_policy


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


def desk(tmp_path, instruction, quotes, *, context=None, code='sh600001', **packet):
    slots = tmp_path/'minute'/DAY/'slots'
    slots.mkdir(parents=True, exist_ok=True)
    (slots/'1013.json').write_text(json.dumps(dict(day=DAY, minute='10:13', source='腾讯', rows=quotes)))
    folder = tmp_path/'ai_million'/'research'
    folder.mkdir(parents=True, exist_ok=True)
    p = dict(message_id='p1', low=990, high=1000, stop=950, objective=1100, reason='趋势', against='回落',
             invalidation='破位', reviewed_at=DAY+'T09:00:00+08:00', check='11:00', until=DAY+'T11:00:00+08:00')
    stocks = {code:dict(name='样例银行', industry='银行', current_industry=True)}
    research = dict(status='已有预案', day='2026-12-16', target=DAY,
                    packet=dict(day='2026-12-16', target=DAY, stocks=stocks, **packet),
                    reports=[dict(code=code, plan=p|instruction)])
    (folder/f'{DAY}.json').write_text(json.dumps(research))
    return wealth_policy.desk_review(tmp_path, {'version':0}, datetime.fromisoformat(AT), trusted=context)


def test_personal_dynamic_exit_requires_two_minutes_and_own_depth(tmp_path):
    c = 'sh600001'
    opening = dict(CASH, account='personal', lots=[dict(code=c, qty=600, sellable=400, cost=660000)], prices={c:11000})
    wealth_book.confirm(tmp_path, 'personal', opening)
    previous = '2026-12-16T19:00:00+08:00'
    sale = dict(code=c, action='清仓', exit_policy='dynamic-v1', low=980, high=1050, stop=1020,
                at=previous, reviewed_at=previous, max_age=60, order_based=True, business={},
                exit_below=1000, exit_reason='连续跌破前低')
    q = dict(QUOTE, bid=9.99, bid_volume=2, limit_down=9.9, suspended=False)
    monitor = tmp_path/'ai_million'/'monitor'
    monitor.mkdir(parents=True)
    tape = monitor/f'{DAY}.json'
    def check(minutes, quote=q, **options):
        samples = [dict(code=c, quote_at=DAY+f'T10:{m}:01+08:00', collected_at=DAY+f'T10:{m}:02+08:00',
                        source='腾讯', price_fen=1000, suspended=False) for m in minutes]
        tape.write_text(json.dumps(dict(samples=samples)))
        desk(tmp_path, sale|options, {c:quote})
        path = tmp_path/'ai_million'/'research'/f'{DAY}.json'
        sealed = json.loads(path.read_bytes())
        sealed['packet']['stocks'][c]['close'] = 11
        sealed['reports'][0].update(day='2026-12-16', order_based=True)
        path.write_text(json.dumps(sealed))
        return wealth_policy.desk_review(tmp_path, {}, datetime.fromisoformat(AT))['plans'][0]
    for minutes in ([], [11], [13]):
        assert '独立退出信号待核' in check(minutes)['gaps']
    card = check([12,13])
    assert (card['action'],card['sellable'],card['qty']) == ('减仓',400,200)
    assert '买一' in card['constraint']
    assert check([12], dict(q,bid_volume=8))['qty']==400
    for patch in [dict(bid_volume=0),dict(bid=9.79),dict(limit_down=10),dict(suspended=True)]:
        assert check([12],q|patch)['qty']==0
    assert check([12],signal_only=True)['qty']==0
    assert check([12],switch=True)['qty']==0
    assert check([12],switch=True,sell_without_replacement=True)['qty']==200
    assert check([12],conflict=True)['qty']==0
    assert wealth_book.load(tmp_path,'personal')[0]==[opening]


def test_reentry_requires_review_after_personal_sale_and_live_ask(tmp_path):
    c = 'sh600001'
    for e in (dict(CASH,cash=3800000,lots=[dict(code=c,qty=200,sellable=200,cost=200000)],prices={c:10000}),
              event('fill','09:35',code=c,side='sell',order='fill09:35',deal='A',qty=200,fee=600,price=10000),
              event('reconcile','09:36',positions={},cash=3999400)):
        wealth_book.confirm(tmp_path,'personal',dict(e,account='personal'))
    original = wealth_book.load(tmp_path,'personal')
    receipt = dict(key=['方法','v1','personal',c],at=AT,status='限定使用',reasons=[],approval='a',ledger=3,
                   expires=DAY+'T11:00:00',grade='有利',action='分批建仓',budget=1000000,qty=600,plan_id='p1')
    context = dict(account='personal',day=DAY,at=AT,until=receipt['expires'],head=original[1],source='复核',
                   market='有利',groups={'银行':'金融'},strategies={'p1':receipt},assets={c:dict(depth=10000)})
    buy = dict(code=c,action='买入',buy_pct=10,exit_policy='dynamic-v1',at=DAY+'T09:00:00+08:00',
               reviewed_at=DAY+'T10:12:00+08:00',max_age=60,new_evidence='新订单已确认',high=1020)
    quote = dict(QUOTE, price=10.1,ask=10.11,ask_volume=5,limit_up=11,suspended=False)
    def read(q=quote, **patch):
        return desk(tmp_path,buy|patch,{c:q},context=context)['plans'][0]
    assert read()['qty']==300
    for patch in (dict(new_evidence='  '),dict(reviewed_at=DAY+'T09:34:00+08:00')):
        card = read(**patch)
        assert not card['qty'] and '再参与' in card['detail']
    for patch in (dict(ask=10.21),dict(ask_volume=None),dict(ask_volume=0)):
        assert not read(quote|patch)['qty']
    monitor = tmp_path/'ai_million'/'monitor'
    monitor.mkdir()
    past = dict(code=c,price_fen=1030,quote_at=DAY+'T10:12:02+08:00',collected_at=DAY+'T10:12:03+08:00')
    (monitor/f'{DAY}.json').write_text(json.dumps(dict(samples=[past])))
    assert '越界后回归' in read()['detail']
    assert wealth_book.load(tmp_path,'personal')==original


def test_personal_switch_only_spends_confirmed_proceeds_once(tmp_path):
    a, b = 'sh600001', 'sh600002'
    def post(e):
        return wealth_book.confirm(tmp_path,'personal',dict(e,account='personal'))
    def funds():
        return wealth_policy.desk_review(tmp_path,{},datetime.fromisoformat(AT))['funds']
    post(dict(CASH,cash=150000,lots=[dict(code=a,qty=500,sellable=500,cost=500000)],prices={a:10000}))
    post(event('reserve','09:30',amount=50000,purpose='等待公告',review_at=DAY+'T10:10:00'))
    post(event('order','09:31',code=a,side='sell',qty=400,price=10000,fee=700))
    assert funds()['spendable']==100000 and funds()['sellable']=={a:100}
    sold = event('fill','09:32',order='order09:31',deal='A',qty=200,price=10000,fee=600)
    post(sold)
    assert post(dict(sold,id='bill',source='statement'))=='重复'
    assert funds()['spendable']==299400 and funds()['sellable']=={a:100}
    post(event('order','09:33',code=b,side='buy',qty=200,price=12500,fee=500))
    post(event('fill','09:34',order='order09:33',deal='B',qty=100,price=12400,fee=300))
    f = funds()
    assert (f['cash'],f['reserved'],f['spendable'],f['sellable'])==(225100,125200,49900,{a:100,b:0})
    post(event('cancel','09:35',order='order09:31'))
    post(event('cancel','09:36',order='order09:33'))
    assert funds()['spendable']==175100 and funds()['sellable']=={a:300,b:0}
    assert funds()['due']==['reserve09:30']
    assert not (tmp_path/'ai_million').exists()


def test_private_reminders_separate_channel_booking_and_personal_state(tmp_path):
    from hashlib import sha256
    root = tmp_path/'ai_million'
    instruction = dict(action='买入', qty=500)
    def snapshot():
        return desk(tmp_path, instruction, {'sh600001':QUOTE})
    first = snapshot()
    assert first['reminders'][0]['delivery_state']=='未发送'
    assert [r['account'] for r in first['comparisons']]==['A1','A2','D1']
    assert all(r['equity'] is None for r in first['comparisons'])
    folder = root/'delivery'
    folder.mkdir()
    path = folder/(sha256(b'p1').hexdigest()+'.json')
    for status, label in [('blocked','发送前受阻'),('rejected','明确拒绝'),('unknown','结果未知'),('accepted','已受理')]:
        path.write_text(json.dumps(dict(status=status, time=AT, finish=AT, errcode=0 if status=='accepted' else None)))
        item = snapshot()['reminders'][0]
        assert item['delivery_state']==label and item['qty'] is None
        assert item['booking_state']==('入账待核' if status=='accepted' else '未入账')
        assert item['received'] is None and item['read'] is None
    trade = dict(code='sh600001', message_id='p1', qty=500, finish=AT, action='买入')
    book = dict(trades=[trade], days=[], positions={'sh600001':{'qty':500}}, pending=[])
    (root/'account.json').write_text(json.dumps(book))
    view = snapshot()
    assert view['reminders'][0]['booking_state']=='已入账' and view['reminders'][0]['qty']==500
    assert view['funds'] is None and view['plans'][0]['qty']==0
    assert view['plans'][0]['check']=='11:00' and view['plans'][0]['message_id']=='p1'
    later = wealth_policy.desk_review(tmp_path, {}, datetime(2026,12,18,10))
    assert later['reminders']==view['reminders'] and not later['plans']


def test_desk_retains_only_verified_exit_after_strategy_change(tmp_path,monkeypatch):
    from ashare import close_proof, research_levels
    root = tmp_path/'data'
    c = 'sh600001'
    desk(root,dict(action='清仓'),{c:QUOTE},positions={c:{'qty':100}})
    folder = root/'ai_million'
    file = folder/'research'/f'{DAY}.json'
    record = json.loads(file.read_bytes())
    record['study'] = dict(first='sh600002',ranked=[dict(code='sh600002')])
    record['reports'].append(dict(code='sh600002',plan=dict(action='买入')))
    file.write_text(json.dumps(record))
    (folder/'account.json').write_text(json.dumps(dict(positions={c:{'qty':100}},trades=[],days=[],pending=[])))
    (tmp_path/'unified_enabled').touch()
    monkeypatch.setattr(close_proof,'audit',lambda *_:research_levels.STRATEGY_CHANGED)
    view = wealth_policy.desk_review(root,{},datetime.fromisoformat(AT))
    assert [m['code'] for m in view['reminders']]==[c] and [p['code'] for p in view['plans']]==[c]
    assert '停止新增' in view['research'] and not view['ranked'] and view['first'] is None
    monkeypatch.setattr(close_proof,'audit',lambda *_:research_levels.UNPROVEN)
    view = wealth_policy.desk_review(root,{},datetime.fromisoformat(AT))
    assert view['research_status']=='缺资料' and not view['reminders'] and not view['plans']


def test_reminder_does_not_anticipate_a_later_fill(tmp_path):
    c = 'sh600001'
    desk(tmp_path,dict(action='买入',qty=100),{c:QUOTE})
    folder = tmp_path/'ai_million'
    finish = DAY+'T10:15:00+08:00'
    trade = dict(finish=finish,qty=100,message_id='p1')
    (folder/'account.json').write_text(json.dumps(dict(positions={},trades=[trade],days=[],pending=[])))
    (folder/'monitor').mkdir()
    results = {'10:13':{c:dict(at=AT,status='复评中')},'10:15':{c:dict(at=finish,status='已受理')}}
    (folder/'monitor'/f'{DAY}.json').write_text(json.dumps(dict(results=results)))
    early = wealth_policy.desk_review(tmp_path,{},datetime.fromisoformat(AT))
    item, = early['reminders']
    assert early['simulation'] is None and item['qty'] is None and item['decision']=='复评中'
    later, = wealth_policy.desk_review(tmp_path,{},datetime.fromisoformat(finish))['reminders']
    assert later['qty']==100 and later['decision']=='已受理'


def test_desk_keeps_replaced_notice_and_uses_partial_booking(tmp_path):
    c = 'sh600001'
    desk(tmp_path, dict(action='买入', qty=500), {c:QUOTE})
    root = tmp_path/'ai_million'
    first = json.loads((root/'research'/f'{DAY}.json').read_bytes())['reports'][0]['plan']
    new = dict(first, message_id='p2', supersedes='p1', plan_version=2, reviewed_at=DAY+'T10:12:00+08:00')
    log = dict(revisions={c:dict(status='已复评', plan=new)}, results={
        '10:11':{c:dict(message_id='p1', decision='需重评')},
        '10:12':{c:dict(message_id='p2', decision='已受理', quote_at=DAY+'T10:12:00+08:00')},
        '10:13':{c:dict(message_id='p2', decision='资料不足', issues=['缺档'])}})
    (root/'monitor').mkdir()
    (root/'monitor'/f'{DAY}.json').write_text(json.dumps(log))
    trade = dict(message_id='p2', booking_state='部分入账', qty=200, unfilled=300)
    (root/'account.json').write_text(json.dumps(dict(trades=[dict(qty=100),trade], days=[], positions={}, pending=[])))
    view = wealth_policy.desk_review(tmp_path, {}, datetime.fromisoformat(AT))
    assert [p['message_id'] for p in view['plans']]==['p2']
    latest, old = view['reminders']
    assert latest['supersedes']==old['message_id']=='p1' and old['decision']=='需重评'
    assert latest['booking_state']=='部分入账' and latest['qty']==200 and old['qty'] is None
    assert latest['decision']=='已受理' and latest['quote_at']==DAY+'T10:12:00+08:00'


@pytest.mark.parametrize('trade,booking,issues', [
    (None, '入账待核', ['入账待核','报价偏旧']), (dict(qty=200), '已入账', ['报价偏旧']),
    (dict(qty=200, booking_state='部分入账'), '部分入账', ['报价偏旧']), (dict(qty=0), '未成交', ['报价偏旧']),
    (dict(qty=0, booking_state='入账待核'), '入账待核', ['入账待核','报价偏旧'])])
def test_booked_notice_drops_only_the_stale_booking_issue(tmp_path, trade, booking, issues):
    from hashlib import sha256
    c, root = 'sh600001', tmp_path/'ai_million'
    desk(tmp_path, dict(action='买入', qty=500), {c:QUOTE})
    for name in ('monitor','delivery'):
        (root/name).mkdir()
    row = dict(message_id='p1', decision='已受理', issues=['入账待核','报价偏旧'])
    log = root/'monitor'/f'{DAY}.json'
    log.write_text(json.dumps(dict(results={'10:12':{c:row}})))
    (root/'delivery'/(sha256(b'p1').hexdigest()+'.json')).write_text(json.dumps(dict(status='accepted', errcode=0, time=AT, finish=AT)))
    trades = [dict(trade, message_id='p1')] if trade else []
    (root/'account.json').write_text(json.dumps(dict(trades=trades, days=[], positions={}, pending=[])))
    before = log.read_bytes()
    item = wealth_policy.desk_review(tmp_path, {}, datetime.fromisoformat(AT))['reminders'][0]
    assert (item['booking_state'], item['issues'], item['decision'])==(booking, issues, '已受理')
    assert log.read_bytes()==before


def test_desk_shows_sent_version_and_only_matching_phone_evidence(tmp_path):
    from ashare import evo_store
    from hashlib import sha256
    root = tmp_path/'session-review'/DAY
    receipt = dict(status='accepted',time=DAY+'T08:30:10+08:00',sha256='a'*64,finish=DAY+'T08:30:13+08:00',
                   http=200,errcode=0,has_msgid=True,message_sha256=sha256(b'ai-sample').hexdigest())
    entry = dict(receipt=receipt,version='version-one',at=DAY+'T08:30:00+08:00',title='盘前',
                 report=[DAY,'2026-12-16',[['上日收盘','原判断']]])
    evo_store.seal(root/'notices/sample.json',entry)
    def snapshot(hm):
        row, = wealth_policy.desk_review(tmp_path,{},datetime.fromisoformat(DAY+'T'+hm))['digests']
        assert row['text']=='原判断' and row['version']=='version-one' and row['delivery_state']=='已受理'
        return row['received'],row['read']
    proof = dict(source='本人微信确认',received=DAY+'T08:33:00+08:00',read=DAY+'T08:39:00+08:00')
    evo_store.seal(root/'confirmed/wrong.json',proof)
    assert snapshot('08:40')==(None,None)
    evo_store.seal(root/'confirmed'/f'{evo_store.digest(receipt)}.json',proof)
    assert snapshot('08:36')==(proof['received'],None)
    assert snapshot('08:40')==(proof['received'],proof['read'])


def test_desk_channel_as_of_submission_and_result(tmp_path):
    from hashlib import sha256
    from ashare import evo_store
    key = '20261217-wealth-0830'
    file = tmp_path/'session-review'/DAY/'notices'/(key+'.json')
    receipt = dict(time=DAY+'T08:30:10+08:00',finish=DAY+'T08:30:15+08:00',sha256='a'*64,
                   message_sha256=sha256(('ai-'+key).encode()).hexdigest(),status='accepted',http=200,errcode=0,has_msgid=True)
    entry = dict(at=DAY+'T08:30:01+08:00',version='a'*64,title='盘前',report=None,receipt=receipt)
    evo_store.seal(file,entry)
    def read(second):
        row, = wealth_policy.desk_review(tmp_path,{},datetime.fromisoformat(DAY+'T08:30:'+second))['digests']
        assert not row['received'] and not row['read']
        return row['delivery_state'],row['submitted_at'],row['finished_at']
    assert read('09')==('结果未知',None,None)
    assert read('11')==('结果未知',receipt['time'],None)
    assert read('15')==('已受理',receipt['time'],receipt['finish'])
    for patch in [dict(message_sha256='b'*64),dict(has_msgid=False),dict(errcode=False),dict(http=503),
                  dict(finish=None),dict(status='attempt'),dict(status='unknown')]:
        file.write_text(json.dumps(dict(entry,receipt=dict(receipt,**patch))))
        assert read('20')[0]=='结果未知'
    file.write_text(json.dumps(dict(entry,receipt=dict(receipt,status='rejected',errcode=42001,has_msgid=False))))
    assert read('11')[0]=='结果未知' and read('20')[0]=='明确拒绝'


def test_desk_summaries_only_count_observed_codes_in_each_window(tmp_path):
    morning = desk(tmp_path, dict(action='买入', qty=100), {'sh600001':QUOTE})
    assert [d['title'] for d in morning['digests']]==['盘前']
    folder = tmp_path/'ai_million'/'monitor'
    folder.mkdir()
    batch = {'sh600001':dict(status='需重评')}
    log = dict(results={'10:13':batch,'10:14':batch,'14:15':{'sh600001':dict(status='资料不足')},'14:31':batch},
               gaps=[dict(code='sh600001',at='14:15')])
    (folder/f'{DAY}.json').write_text(json.dumps(log))
    rows = wealth_policy.desk_review(tmp_path, {}, datetime(2026,12,17,17))['digests']
    assert [r['title'] for r in rows]==['盘前','午间','尾盘','收盘']
    assert [r['text'] for r in rows]==['盘前研究待核','已复评 1 只','未取到复评记录，1 只曾缺行情','模拟日结待核']


@pytest.mark.parametrize('code,qty,free', [
    ('sz123001', 30, 30), ('sh513100', 300, 300), ('sh518880', 300, 300),
    ('sh511010', 300, 300), ('sz159915', 300, 0), ('sh600001', 300, 0),
])
def test_desk_sale_uses_actual_fills_and_pending_orders(tmp_path, code, qty, free):
    def read(action):
        result = desk(tmp_path, action, {code:QUOTE}, code=code)
        card = result['plans'][0]
        assert card['sellable'] == result['funds']['sellable'][code]
        return card

    wealth_book.confirm(tmp_path, 'personal', dict(CASH, account='personal'))
    buy = event('fill', '10:00', code=code, side='buy', qty=qty, price=10000, fee=500, deal='D', order='fill10:00')
    wealth_book.confirm(tmp_path, 'personal', dict(buy, account='personal'))
    sale = read(dict(action='清仓'))
    assert sale['sellable'] == sale['qty'] == free
    if free:
        assert read(dict(action='减仓', sell_pct=50))['qty'] == qty//3
        order = event('order', '10:01', code=code, side='sell', qty=qty//3, price=10000, fee=500)
        wealth_book.confirm(tmp_path, 'personal', dict(order, account='personal'))
        waiting = read(dict(action='清仓'))
        assert waiting['sellable'] == qty*2//3 and waiting['qty'] == 0 and '已有委托' in waiting['constraint']


def test_personal_weekend_mark_does_not_release_friday_lots(tmp_path):
    code = 'sh600001'
    opening = dict(CASH, at='2026-12-18T14:00:00', account='personal', prices={code:10000},
                   lots=[dict(code=code, qty=200, sellable=100, cost=200000)])
    wealth_book.confirm(tmp_path, 'personal', opening)
    def available(at):
        return wealth_policy.desk_review(tmp_path, {}, datetime.fromisoformat(at))['funds']['sellable'][code]
    assert available('2026-12-19T09:30:00') == 100
    mark = dict(event('mark', '10:00', prices={code:10000}), at='2026-12-19T10:00:00', account='personal')
    wealth_book.confirm(tmp_path, 'personal', mark)
    assert wealth_book.replay('personal', [opening, mark])['sellable'][code] == 100
    assert available('2026-12-20T10:00:00') == 100
    assert available('2026-12-21T09:30:00') == 200
    order = dict(event('order','10:00', code=code, side='sell', qty=100, price=10000, fee=500),
                 at='2026-12-21T10:00:00', account='personal')
    wealth_book.confirm(tmp_path, 'personal', order)
    assert available('2026-12-21T10:01:00') == 100


def test_sale_only_requires_own_quote_and_sellable_but_target_needs_portfolio(tmp_path):
    c, other = 'sh600001', 'sh600002'
    sale = dict(action='减仓', sell_pct=30)
    quotes = {c:QUOTE}
    missing = desk(tmp_path, sale, quotes)
    assert missing['funds'] is None and missing['plans'][0]['qty_status']=='pending'
    lots = [dict(code=c, qty=1000, sellable=400, cost=1000000), dict(code=other, qty=200, sellable=0, cost=200000)]
    wealth_book.confirm(tmp_path,'personal',dict(CASH, account='personal', cash=800000, lots=lots, prices={c:10000,other:10000}))
    def read(p, rows=quotes):
        return desk(tmp_path,p,rows)['plans'][0]
    ready = read(sale)
    assert (ready['qty'],ready['qty_status'],ready['intent'],ready['sellable'])==(300,'ready','减仓',400)
    assert ready['name']=='样例银行' and ready['risk'] is None and ready['quote_at']==DAY+'T10:13:01'
    assert [gap['label'] for gap in ready['gap_details']]==ready['gaps']
    assert any(gap['key']=='quote' and other in gap['label'] and gap['at'] is None for gap in ready['gap_details'])
    assert read(dict(action='清仓'))['qty']==400
    assert read(sale,{**quotes,other:QUOTE})['qty']==300
    target = dict(action='卖出',target_pct=35)
    pending = read(target)
    assert (pending['qty'],pending['qty_status'],pending['intent'])==(0,'pending','减仓')
    measured = read(target,{**quotes,other:QUOTE})
    assert measured['qty']==300 and measured['sizing']['base']==2000000
    assert read(dict(action='减仓',qty=200))['qty_status']=='pending'
    for bad in ({}, {c:dict(QUOTE, collected_at=DAY+'T10:13:06+08:00')}, {c:dict(QUOTE,issues=['停牌'])}):
        card = read(sale,bad)
        assert card['qty_status']=='pending' and card['qty']==0
    assert read(sale,{c:dict(QUOTE,price=12)})['qty_status']=='blocked'
    wealth_book.confirm(tmp_path,'personal',dict(event('order','10:04',code=c,side='sell',qty=400,price=10000,fee=500),account='personal'))
    assert read(sale)['qty']==0 and read(sale)['sellable']==0


def test_desk_uses_bound_personal_evidence_only_and_reprices_cash(tmp_path):
    c = 'sh600001'
    for e in (dict(CASH,cash=10000000), event('reserve','09:30',amount=1000000,purpose='等公告',review_at=DAY+'T10:00:00'),
              event('reconcile','09:40',positions={},cash=10000000)):
        wealth_book.confirm(tmp_path,'personal',dict(e,account='personal'))
    events, head = wealth_book.load(tmp_path,'personal')
    key = ['验证方法','v1','personal',c]
    rule = dict(method=key[0],version=key[1],asset='主板非ST',environments=['趋势'],minutes=15,
                protocol='独立验证',actions=['分批建仓'])
    grant = dict(id='批准',key=key,confirmed=True,start=DAY,until=DAY+'T11:00:00',parameters='P',
                 environments=['趋势'],minutes=15,budget=1500000)
    checks = dict(key=key,at=AT,ledger=3,parameters='P',environment='趋势',minutes=5,name='样例银行',grade='有利',
                  protocol='独立验证',receipt='R',fees=True,registered=True,history=True,independent=True,
                  simulation=True,stable=True,scope=True,risk=True,forward=True)
    receipt = wealth_admission.assess(rule,AT,grant=grant,checks=checks,
        batch=dict(day=DAY,mode='live',forward_eligible=True,receipt='R',issues=[]),
        card=dict(account='personal',at=AT,day=DAY,ledger=3,reconciliation='已核对',code=c,plan_id='p1',
                  qty=1200,action='分批建仓',net=1200500,valuation={'maximum':0},until=grant['until']))
    assert receipt['status']=='限定使用'
    context = dict(account='personal',day=DAY,at=AT,until=grant['until'],head=head,source='内部复核',
                   market='有利',groups={'银行':'金融'},strategies={'p1':receipt})
    quotes = {c:dict(QUOTE,ask=10,ask_volume=20)}
    buy = dict(action='买入',buy_pct=10)
    def read(ctx, p=buy, rows=quotes):
        return desk(tmp_path,p,rows,context=ctx,market='有利',holdings='有利',validation='有利',
                    groups=context['groups'],strategies=context['strategies'],cash=100000000)['plans'][0]
    assert read(None)['qty']==0
    good = read(context)
    assert (good['qty'],good['qty_status'],good['constraint'])==(800,'ready','个人比例含费预算')
    assert good['sizing']==dict(mode='个人可安排现金',base=9000000,pct=10,target=900)
    assert good['estimate']['net']==800500 and good['estimate']['fee']==500
    assert 0.079<good['estimate']['weight']<0.081 and 0<good['estimate']['loss']<150000
    assert good['risk']['budgets']=={'本次计划损失':150000,'单股累计风险':300000,'组合风险':500000}
    assert good['risk']['funding']['after_purchase']==8199500 and good['risk']['funding']['objective_net']>0
    assert good['risk']['funding']['due']==['reserve09:30'] and good['risk']['funding']['after_release']==10000000
    root = tmp_path/'ai_million'
    record = root/'research'/f'{DAY}.json'
    from hashlib import sha256
    frozen = dict(order=dict(message_id='p1',code=c,action='买入',buy_pct=10),planned_qty=9900,budget=10000000)
    (root/'plans').mkdir()
    (root/'plans'/(sha256(b'p1').hexdigest()+'.json')).write_text(json.dumps(frozen))
    trade = dict(message_id='p1',code=c,qty=9800,fee=2450,price_fen=1010,booking_state='部分入账',
                 execution=dict(status='受限',issues=['对手盘不足']))
    (root/'account.json').write_text(json.dumps(dict(cash=90099550,positions={c:dict(qty=9800)},days=[],
                                                     trades=[trade],pending=[])))
    view = wealth_policy.desk_review(tmp_path, {}, datetime.fromisoformat(AT), trusted=context)
    assert view['plans'][0]==good and view['simulation']['cash']==90099550
    notice = view['reminders'][0]
    assert notice['current'] and notice['planned_qty']==9900 and notice['qty']==9800
    assert notice['execution']['issues']==['对手盘不足'] and notice['fee']==2450
    sealed = json.loads(record.read_bytes())
    sealed['ranking'] = dict(excluded={c:['必要证据待核 行情']})
    record.write_text(json.dumps(sealed))
    paused = wealth_policy.desk_review(tmp_path, {}, datetime.fromisoformat(AT), trusted=context)['plans'][0]
    assert paused['qty']==0 and paused['estimate'] is None and '必要证据待核 行情' in paused['gaps']
    (root/'monitor').mkdir()
    log = root/'monitor'/f'{DAY}.json'
    log.write_text(json.dumps(dict(results={'10:12':{c:dict(message_id='p1',decision='需重评')}})))
    paused = read(context)
    assert paused['qty']==0 and '预案需重新复评' in paused['gaps']
    log.write_text(json.dumps(dict(results={'10:13':{c:dict(message_id='p1',decision='仍有效')}})))
    assert read(context,dict(action='买入',target_pct=10))['qty']==900
    assert read(context,dict(action='买入',target_pct=25))['qty']==1200
    assert read(context,rows={c:dict(QUOTE,ask=10,ask_volume=2)})['qty']==200
    assert '卖一价量待核' in read(context,rows={c:QUOTE})['gaps']
    assert read(context,dict(action='买入',qty=400))['qty_status']=='pending'
    for patch in [dict(account='sample-policy'),dict(head='other'),dict(at=DAY+'T10:14:00'),dict(until=AT),
                  dict(groups={}),dict(market=None),dict(strategies={'p1':dict(receipt,ledger=2)}),
                  dict(strategies={'p1':dict(receipt,status='停用')}),dict(strategies={'p1':dict(receipt,plan_id='p2')})]:
        card = read(context|patch)
        assert card['qty']==0 and card['research_only'] and card['gaps']
    summary = tmp_path/'daily'/'2026-12-16'
    summary.mkdir(parents=True)
    (summary/'summary.json').write_text(json.dumps(dict(day='2026-12-16',mood='偏弱')))
    folder = tmp_path/'personal-risk'
    folder.mkdir()
    del context['market']
    (folder/f'{DAY}.json').write_text(json.dumps(context))
    recovered = read(None)
    assert recovered['basis']['first_loss']['bp']==50 and recovered['qty']==800
    assert '2026-12-16' in recovered['sources']['market']
    assert wealth_book.load(tmp_path,'personal')==(events,head)


def test_desk_fixed_shares_are_not_personal_sizes(tmp_path):
    held, new = 'sh600000', 'sh600001'
    opening = dict(CASH, account='personal', cash=9900000, prices={held:10000},
                   lots=[dict(code=held, qty=1000, sellable=1000, cost=1000000)])
    wealth_book.confirm(tmp_path, 'personal', opening)
    original = wealth_book.load(tmp_path, 'personal')
    state = wealth_book.replay('personal', original[0])
    slots = tmp_path/'minute'/DAY/'slots'
    slots.mkdir(parents=True)
    (slots/'1013.json').write_text(json.dumps(dict(day=DAY, minute='10:13', rows={held:QUOTE, new:QUOTE})))
    folder = tmp_path/'ai_million'/'research'
    folder.mkdir(parents=True)
    stocks = {c:dict(name='样例银行', industry='银行') for c in (held, new)}
    base = dict(low=990, high=1010, stop=980, reason='合成复核', against='成交偏低', invalidation='收复支撑',
                reviewed_at=DAY+'T09:00:00+08:00', check='11:00', until=DAY+'T11:00:00+08:00')

    def read(sale, purchase):
        reports = [dict(code=held, plan=dict(base, message_id='sell', **sale)),
                   dict(code=new, plan=dict(base, message_id='buy', action='买入', **purchase))]
        research = dict(status='已有预案', target=DAY, packet=dict(stocks=stocks), reports=reports)
        (folder/f'{DAY}.json').write_text(json.dumps(research))
        return wealth_policy.desk_review(tmp_path, state, datetime.fromisoformat(AT))['plans']

    sell, buy = read(dict(action='减仓', qty=200), dict(qty=100))
    assert sell['qty'] == 0 and sell['trial_cap_qty'] is None and '个人股数待核' in sell['detail']
    assert sell['risk']['adjustments'][0]['sellable'] == 1000
    assert buy['qty'] == 0 and buy['research_only'] and buy['action'] == '仅研究'
    assert buy['trial_cap_qty'] == 1100 and '试算上限 1100 股' in buy['detail']
    assert '策略验证' in buy['gaps'] and '个人股数待核' in buy['detail']
    sell, buy = read(dict(action='卖出', sell_pct=30), dict(buy_pct=10))
    assert sell['qty'] == 300 and not sell['research_only']
    assert buy['qty'] == 0 and buy['trial_cap_qty'] == 900 and '策略验证' in buy['gaps']
    assert read(dict(action='清仓'), dict(qty=500))[0]['qty'] == 1000
    assert wealth_book.load(tmp_path, 'personal') == original


def test_personal_held_target_add_only_uses_verified_links_and_no_sample_exception(tmp_path):
    c = 'sh600001'
    holding = dict(code=c,qty=200,sellable=200,cost=200000)
    for e in (dict(CASH,cash=3800000,lots=[holding],prices={c:10000}),
              event('reconcile','09:40',positions={c:200},cash=3800000)):
        wealth_book.confirm(tmp_path,'personal',dict(e,account='personal'))
    events,head = wealth_book.load(tmp_path,'personal')
    quotes = {c:dict(QUOTE,ask=10,ask_volume=20)}
    receipt = dict(key=['样例','v2','personal',c],at=AT,status='限定使用',reasons=[],approval='a',ledger=2,
                   expires=DAY+'T11:00:00',grade='有利',action='加仓',budget=1000000,qty=600,plan_id='p1')
    context = dict(account='personal',day=DAY,at=AT,until=receipt['expires'],head=head,source='内部复核',
                   market='有利',groups={'银行':'金融'},strategies={'p1':receipt})
    add = dict(action='加仓',target_pct=13,new_evidence='新签约')
    pending = desk(tmp_path,add,quotes,context=context)['plans'][0]
    assert pending['qty']==0 and '持仓共同客户或产业链待核' in pending['gaps']
    context['assets'] = {c:dict(customers=['甲'],chains=['产业'])}
    card = desk(tmp_path,add,quotes,context=context)['plans'][0]
    assert card['qty']==300 and card['sizing']['target']==320 and card['risk']['after']['events']['产业链·产业']==500000
    assert card['basis']['cumulative']['bp']==225 and card['risk']['after']['sectors']=={'金融':500000}
    assert desk(tmp_path,dict(add,new_evidence=''),quotes,context=context)['plans'][0]['qty_status']=='blocked'
    assert desk(tmp_path,dict(add,action='买入'),quotes,context=context)['plans'][0]['qty_status']=='blocked'
    args = dict(INPUT,plan=dict(PLAN,account='personal',code=c,action='加仓',evidence='新签约'),events=events,
                quotes=quotes,assets={c:dict(ASSETS['甲'],name='样例银行')},validation='偏弱',exception={'first_loss':100})
    assert SampleApplications().request(**args)['exception'] is None


@pytest.mark.parametrize('code', ['sh510300', 'sz159915', 'sh518880', 'sh513100', 'sh511010', 'sz123001'])
def test_verified_is_not_personal_approval_and_existing_lots_can_exit(tmp_path, code):
    wealth_book.confirm(tmp_path, 'personal', dict(CASH, account='personal'))
    asset = dict(ASSETS['甲'], name='样例', type='国内股票型ETF', verified=True, weights={'甲':10000})
    assets = {code:asset, '甲':ASSETS['甲']}

    def read(root, action):
        return wealth_policy.personal_review(root, dict(PLAN, code=code, action=action, evidence='新依据'),
            AT, {code:QUOTE}, assets, market='有利', holdings='有利', validation='有利', groups=INPUT['groups'])['regular']

    buy = read(tmp_path, '分批建仓')
    assert buy['qty'] == 0 and '个人参与品种资格待核' in buy['reason'] and buy['trial_cap_qty'] is None
    held_root = tmp_path/'held'
    wealth_book.confirm(held_root, 'personal', dict(CASH, account='personal', prices={code:10000},
        lots=[dict(code=code, qty=500, sellable=400, cost=500000)]))
    assert read(held_root, '加仓')['qty'] == 0
    assert read(held_root, '持有')['positions'] == {code:500}
    assert read(held_root, '减仓')['qty'] == 300
    del assets['甲']
    exit_card = read(held_root, '退出')
    assert exit_card['qty'] == 400 and exit_card['before']['unknown'] == 500000


def test_personal_name_and_evidence_gates(tmp_path):
    wealth_book.confirm(tmp_path, 'personal', dict(CASH, account='personal'))
    code = 'sh600001'
    context = dict(market='有利', holdings='有利', validation='有利', groups=INPUT['groups'])
    def read(name, **updates):
        return wealth_policy.personal_review(tmp_path, dict(PLAN, code=code), AT, {code:QUOTE},
            {code:dict(ASSETS['甲'], name=name)}, **(context | updates))
    assert read('样例银行')['regular']['qty'] == 300
    for name in ('ST样例', '＊ＳＴ样例', '＊ｓ ｔ样例', '退市样例', '', None):
        card = read(name)['regular']
        assert card['qty'] == 0 and '个人参与品种资格待核' in card['reason']
    for key, label in [('market','市场环境'), ('holdings','持仓风险'), ('validation','策略验证'), ('groups','行业相关方向映射')]:
        trial = read('样例银行', **{key:None}, exception={'first_loss':100})
        card = trial['regular']
        assert trial['gaps'] == [label] and trial['exception'] is None
        assert card['research_only'] and card['qty'] == 0 and card['trial_cap_qty'] == 100
        assert 'net' not in card and card['after'] == card['before'] and label in card['reason']


def test_confirmed_account_target_reserve_pause_and_scope(tmp_path):
    asset = dict(ASSETS, sh600001=dict(ASSETS['甲'], name='测试'))
    def read(code='sh600001'):
        return wealth_policy.personal_review(tmp_path, dict(PLAN, code=code), AT,
            {code:QUOTE, '乙':dict(QUOTE, price=8)}, asset, market='有利', holdings='有利',
            validation='有利', groups=INPUT['groups'])['regular']
    def confirm(e):
        return wealth_book.confirm(tmp_path, 'personal', dict(e, account='personal'))
    assert read()['equity'] is None
    opening = dict(HELD, cash=1000000, lots=[dict(HELD['lots'][0], qty=1000, sellable=1000, cost=1000000)])
    confirm(opening)
    asset['乙'] = dict(ASSETS['乙'], loss=10, sector='设备')
    # 按跌后市价卖出，验证触及管理目标且空仓时仍能按三层预算重新试算。
    assert read()['risk_review']['target_hit'] and not read()['risk_state']['paused']
    confirm(event('mark', '09:40', prices={'乙':8000}))
    confirm(event('fill', '09:50', order='fill09:50', side='sell', code='乙', qty=1000, price=8000, fee=0, deal='s'))
    assert read()['qty'] > 0 and read()['risk_review']['exceeds_room']
    assert read('sz300001')['qty'] == 0
    confirm(event('reserve', '10:01', amount=1790000, purpose='等公告', review_at=DAY+'T11:00:00'))
    assert read()['spendable'] == 10000 and read()['qty'] == 0
    confirm(event('release', '10:02', reserve='reserve10:01'))
    confirm(event('pause', '10:03'))
    assert read()['qty'] == 0 and read()['risk_state']['paused']
    confirm(event('resume', '10:04'))
    assert read()['qty'] > 0 and read()['equity'] == 1800000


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
