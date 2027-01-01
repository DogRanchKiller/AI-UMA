from concurrent.futures import ThreadPoolExecutor
import http.client
import json
import os
import threading

import pytest

from ashare import wealth_book, wealth_service, wealth_statement as st


OPEN = dict(kind='open', at='2026-12-16 09:30:00', cash='20000', lots='')
BUY = dict(kind='fill', at='2026-12-16 10:00:00', code='603926', side='买入', qty='100',
           price='10.00', fee='5.00', deal='001', order='')


def record_form(ledger, form, expected='已确认'):
    preview = ledger.dispatch(json.dumps(dict(op='preview', form=form)))
    reply = ledger.dispatch(json.dumps(dict(op='confirm', form=form, confirmed=True,
                                           signature=preview['signature'])))
    assert reply['result'] == expected
    return preview


def test_private_confirmation_keeps_million_and_personal_separate(tmp_path,monkeypatch):
    monkeypatch.setenv('HOME' if os.name=='posix' else 'USERPROFILE',str(tmp_path))
    key = tmp_path/'.config/uma-private/personal.key'
    key.parent.mkdir(parents=True)
    key.write_bytes(os.urandom(32))
    key.chmod(0o600)
    root = tmp_path/'state/data'
    (root/'ai_million').mkdir(parents=True)
    for flag in ('formal','independent','personal_book'):
        (root.parent/(flag+'_enabled')).touch()
    account = root/'ai_million/account.json'
    sim = dict(cash=99000000,capital=100000000,positions={'sh603926':dict(qty=700)},days=[],pending=[],trades=[])
    account.write_text(json.dumps(sim))
    before = account.read_bytes()
    ledger = st.Ledger(root,personal_data=root)
    assert ledger.dispatch('{"op":"read"}')['state']=={'version':0}
    with pytest.raises(ValueError,match='原件'):
        ledger.dispatch(b'isolated statement',file=True)
    with pytest.raises(ValueError,match='原件'):
        ledger.dispatch(json.dumps(dict(op='preview',form=dict(OPEN,screenshot='isolated'))))
    record_form(ledger,dict(OPEN,cash='15000',lots='603926 200 200 2000 10'))
    form = dict(BUY,deal='isolated-fill')
    preview = ledger.dispatch(json.dumps(dict(op='preview',form=form)))
    req = dict(op='confirm',form=form,confirmed=True,signature=preview['signature'])
    for change in (dict(confirmed=False),dict(form=dict(form,qty='200'))):
        with pytest.raises(ValueError,match='核对'):
            ledger.dispatch(json.dumps(dict(req,**change)))
    assert len(wealth_book.load(root,'personal')[0])==1
    assert ledger.dispatch(json.dumps(req))['version']==2
    with pytest.raises(ValueError,match='核对'):
        ledger.dispatch(json.dumps(req))
    data = st.Ledger(root,personal_data=root).dispatch('{"op":"read"}')
    assert (data['state']['cash'],data['state']['positions'],data['state']['sellable'])==(
        1399500,{'sh603926':300},{'sh603926':200})
    assert data['simulation']['positions']==sim['positions'] and account.read_bytes()==before
    assert all(set(json.loads(page.read_bytes()))=={'private_v1'} for page in (root/'personal').glob('*.json'))


@pytest.mark.parametrize('code', ['sh510300', 'sz159915', 'sh518880', 'sh513100', 'sh511010', 'sz123001'])
def test_personal_mobile_existing_instrument_and_sellable(tmp_path, code):
    from ashare import wealth_admission

    ledger = st.Ledger(tmp_path, personal_data=tmp_path)
    bare = code[2:]
    opening = dict(OPEN, lots=f'{bare} 200 100 1800 10')
    if bare != '510300':
        with pytest.raises(ValueError, match='仅支持'):
            st.prepare(opening, [], {}, st.ACCOUNT)
    record_form(ledger, opening)
    snap = ledger.dispatch('{"op":"read"}')
    assert snap['state']['sellable'] == {code: 100}
    sell = dict(BUY, side='卖出', code=bare)
    event, _, _ = st.prepare(sell, snap['events'], snap['state'], 'personal')
    assert (event['code'], event['side'], event['fee']) == (code, 'sell', 500)
    assert record_form(ledger, sell)['change'] == 99500
    with pytest.raises(ValueError, match='可卖'):
        record_form(ledger, dict(sell, deal='002'))
    rec = dict(kind='reconcile', at='2026-12-16 15:00:00', cash='20995', values=f'{bare} 100')
    record_form(ledger, rec)
    state = st.Ledger(tmp_path, personal_data=tmp_path).dispatch('{"op":"read"}')['state']
    assert state['positions'] == {code: 100} and state['sellable'] == {code: 0}
    assert state['lots'][0]['cost'] == 90000 and state['reconciliation'] == '已核对'
    assert code not in wealth_admission.PERSONAL_ETFS
    assert wealth_book.load(tmp_path, st.ACCOUNT) == ([], None)


@pytest.mark.parametrize('code,free', [
    ('sz123001', 200), ('sh513100', 200), ('sh518880', 200), ('sh511010', 200),
    ('sz159915', 100), ('sh510300', 100), ('sh510880', 100), ('sh603926', 100), ('sz000001', 100),
])
def test_personal_old_and_new_lots_weekend_and_next_session(tmp_path, code, free):
    from datetime import datetime
    from ashare.wealth_policy import desk_review

    ledger = st.Ledger(tmp_path, personal_data=tmp_path)
    bare = code[2:]
    record_form(ledger, dict(OPEN, at='2026-12-18 09:30:00', lots=f'{bare} 100 100 900 10'))
    record_form(ledger, dict(BUY, at='2026-12-18 10:00:00', code=bare))
    snap = ledger.dispatch('{"op":"read"}')
    assert snap['state']['positions'] == {code:200} and snap['state']['sellable'] == {code:free}
    for date, expected in [('18', free), ('19', free), ('20', free), ('21', 200)]:
        at = datetime.fromisoformat(f'2026-12-{date}T10:01:00')
        assert desk_review(tmp_path, {}, at)['funds']['sellable'] == {code:expected}
    sell = dict(BUY, code=bare, side='卖出', qty='200', deal='002', at='2026-12-18 10:02:00')
    with pytest.raises(ValueError, match='交易日'):
        record_form(ledger, dict(sell, at='2026-12-19 10:02:00'))
    if free == 100:
        with pytest.raises(ValueError, match='可卖'):
            record_form(ledger, sell)
        record_form(ledger, dict(sell, qty='100'))
        assert ledger.dispatch('{"op":"read"}')['state']['sellable'] == {code:0}
        sell.update(at='2026-12-21 10:02:00', qty='100', deal='003')
    record_form(ledger, sell)
    state = st.Ledger(tmp_path, personal_data=tmp_path).dispatch('{"op":"read"}')['state']
    assert not state['positions'] and not state['lots'] and state['cash'] == (2099000 if free == 200 else 2098500)


@pytest.mark.parametrize('code', ['123001', '513100', '518880', '511010'])
def test_personal_intraday_supplementary_fill_and_order_freeze(tmp_path, code):
    from ashare.wealth_plan import personal_funds

    ledger = st.Ledger(tmp_path, personal_data=tmp_path)
    symbol = st.symbol(code, 'personal')
    record_form(ledger, OPEN)
    record_form(ledger, dict(kind='pause', at='2026-12-16 11:00:00'))
    record_form(ledger, dict(BUY, code=code, qty='300'))
    sell = dict(BUY, code=code, side='卖出', deal='002', at='2026-12-16 10:10:00')
    with pytest.raises(ValueError, match='成交时可卖量'):
        record_form(ledger, dict(sell, at='2026-12-16 09:59:00'))
    record_form(ledger, sell)
    snap = ledger.dispatch('{"op":"read"}')
    assert [e['trade_at'] for e in snap['events'][-2:]] == ['2026-12-16T10:00:00', '2026-12-16T10:10:00']
    assert snap['state']['sellable'] == {symbol:200}
    order = dict(kind='order', at='2026-12-16 11:01:00', code=code, side='卖出', qty='200', price='10', fee='5', order='A')
    record_form(ledger, order)
    with pytest.raises(ValueError, match='可卖'):
        record_form(ledger, dict(order, order='B', qty='100'))
    record_form(ledger, dict(sell, order='A', at='2026-12-16 11:02:00', deal='003'))
    state = ledger.dispatch('{"op":"read"}')['state']
    assert state['positions'] == {symbol:100} and state['orders']['A']['remaining'] == 100
    assert personal_funds(state, '2026-12-16T11:02:01')['sellable'] == {symbol:0}
    record_form(ledger, dict(kind='cancel', at='2026-12-16 11:03:00', order='A'))
    assert ledger.dispatch('{"op":"read"}')['state']['sellable'] == {symbol:100}


def test_formal_market_only_preserves_empty_read_without_writes(tmp_path):
    (tmp_path/'formal_enabled').touch()
    ledger = st.Ledger(tmp_path, personal_data=tmp_path/'data')
    assert ledger.dispatch('{"op":"read"}')['state'] == {'version':0}
    with pytest.raises(ValueError, match='未启用'):
        record_form(ledger, OPEN)
    assert not (tmp_path/'data/personal').exists()


def test_future_personal_event_cannot_block_desk_readback(tmp_path):
    ledger = st.Ledger(tmp_path, personal_data=tmp_path)
    record_form(ledger, OPEN)
    with pytest.raises(ValueError, match='北京时间'):
        record_form(ledger, dict(kind='mark', at='2099-01-01 09:30:00', values=''))
    assert ledger.dispatch('{"op":"read"}')['state']['version'] == 1


def test_paused_late_fill_uses_execution_time_and_isolates_sample(tmp_path):
    personal = st.Ledger(tmp_path, personal_data=tmp_path)
    sample = st.Ledger(tmp_path)
    record_form(sample, dict(OPEN, cash='30000'))
    record_form(sample, dict(BUY, kind='statement', qty='200'))
    baseline = sample.dispatch('{"op":"read"}')
    record_form(personal, OPEN)
    record_form(personal, dict(kind='pause', at='2026-12-16 11:00:00'))
    preview = record_form(personal, BUY)
    assert '10:00:00' in preview['note'] and '11:00:00' in preview['note']
    snap = st.Ledger(tmp_path, personal_data=tmp_path).dispatch('{"op":"read"}')
    state, fill = snap['state'], snap['events'][-1]
    assert fill['trade_at'] == '2026-12-16T10:00:00' and fill['at'] == '2026-12-16T11:00:00'
    assert state['paused'] and state['cash'] == 1899500 and state['sellable'] == {'sh603926': 0}
    with pytest.raises(ValueError, match='重复'):
        record_form(personal, BUY)
    external = dict(fill, id='receipt', order='receipt', source='statement', at=fill['trade_at'])
    del external['trade_at']
    assert wealth_book.confirm(tmp_path, 'personal', external) == '重复'
    assert wealth_book.preview(snap['events'], [external])[0]['status'] == '重复'
    assert st.compare(st.trade(BUY), st.matched(snap['events']))[0] == '重复'
    wrong = dict(BUY, at='2026-12-16 11:00:00')
    assert record_form(personal, wrong, '待对账')['available'] == 0
    d = personal.dispatch('{"op":"read"}')['events'][-1]
    assert d['reported'] == st.trade(wrong) and d['original'] == fill['id'] and '10:00:00' in d['difference']
    with pytest.raises(ValueError, match='已冻结'):
        record_form(personal, dict(BUY, fee='6'))
    assert sample.dispatch('{"op":"read"}') == baseline


def test_missing_previous_day_fill_only_freezes_and_requires_reconcile(tmp_path):
    ledger = st.Ledger(tmp_path, personal_data=tmp_path)
    record_form(ledger, OPEN)
    record_form(ledger, dict(kind='mark', at='2026-12-17 09:35:00', values=''))
    preview = record_form(ledger, BUY, '待对账')
    assert '跨日漏记' in preview['note'] and preview['change'] == 0 and preview['available'] == 0
    snap = ledger.dispatch('{"op":"read"}')
    assert not snap['state']['positions'] and not snap['state']['orders'] and snap['state']['fees'] == 0
    dispute = snap['events'][-1]
    assert dispute['original'] is None and dispute['reported'] == st.trade(BUY) and dispute['day']=='2026-12-16'
    with pytest.raises(ValueError, match='已冻结'):
        record_form(ledger, BUY)
    rec = dict(kind='reconcile', at='2026-12-17 10:00:00', cash='20000', values='')
    assert record_form(ledger, rec)['available'] == 2000000


@pytest.mark.parametrize('bare,free', [('603926', 0), ('159915', 0), ('518880', 100), ('123001', 100)])
def test_order_only_receipt_cross_source_fee_and_cancel(tmp_path, bare, free):
    ledger = st.Ledger(tmp_path, personal_data=tmp_path)
    record_form(ledger, OPEN)
    code = st.symbol(bare, 'personal')
    order = dict(BUY, kind='order', order='A01', qty='300', code=bare)
    del order['deal']
    record_form(ledger, order)
    raw = dict(account='personal', confirmed=True, id='local', source='statement', kind='fill',
               order='A01', at='2026-12-16T10:01:00', deal='001', qty=100, price=10000, fee=200)
    assert wealth_book.confirm(tmp_path, 'personal', raw) == '已确认'
    initial = ledger.dispatch('{"op":"read"}')['state']
    assert initial['orders']['A01']['remaining'] == 200 and initial['sellable'] == {code:free}
    row = dict(BUY, order='A01', at=raw['at'], fee='2', code=bare)
    with pytest.raises(ValueError, match='重复'):
        record_form(ledger, row)
    with pytest.raises(ValueError, match='补核成交编号'):
        record_form(ledger, dict(row, deal='', order='A02'))
    fixed = dict(row, fee='2.10')
    record_form(ledger, fixed, '待对账')
    frozen = ledger.dispatch('{"op":"read"}')
    assert frozen['state']['disputes'] and frozen['funds']['sellable'] == {code:0}
    with pytest.raises(ValueError, match='已冻结'):
        record_form(ledger, dict(row, fee='2.20'))
    assert record_form(ledger, fixed)['change'] == -10
    assert record_form(ledger, dict(kind='cancel', at='2026-12-16 10:02:00', order='A01'))['reserved'] == 0
    assert ledger.dispatch('{"op":"read"}')['state']['sellable'] == {code:0}
    rec = dict(kind='reconcile', at='2026-12-16 10:03:00', cash='18997.90', values=f'{bare} 100')
    assert record_form(ledger, rec)['available'] == 1899790
    state = ledger.dispatch('{"op":"read"}')['state']
    assert state['lots'][0]['cost'] == 100210 and state['fees'] == 210
    assert state['sellable'] == {code:free} and not state['disputes']
    assert state['orders']['A01']['filled'] == 100 and state['orders']['A01']['status'] == '已撤'


def test_intraday_does_not_release_opening_balance_or_unlisted_bonus(tmp_path):
    from ashare.wealth_plan import personal_funds

    ledger = st.Ledger(tmp_path, personal_data=tmp_path)
    record_form(ledger, dict(OPEN, lots='518880 200 100 1800 10'))
    record_form(ledger, dict(kind='dividend', code='518880', amount='0', bonus='50', at='2026-12-16 09:40:00'))
    record_form(ledger, dict(BUY, code='518880'))
    state = ledger.dispatch('{"op":"read"}')['state']
    assert state['positions'] == {'sh518880':350} and state['sellable'] == {'sh518880':200}
    assert personal_funds(state, '2026-12-17T10:00:00')['sellable'] == {'sh518880':300}
    sell = dict(BUY, code='518880', side='卖出', qty='350', at='2026-12-17 10:00:00')
    with pytest.raises(ValueError, match='可卖'):
        record_form(ledger, sell)
    record_form(ledger, dict(sell, qty='300'))
    snap = ledger.dispatch('{"op":"read"}')
    assert snap['state']['sellable'] == {'sh518880':0} and snap['state']['positions'] == {'sh518880':50}
    assert 'unlisted' not in snap['events'][1] and 'available' not in snap['events'][2]
    sample = [dict(e, account=st.ACCOUNT) for e in snap['events'][:3]]
    assert wealth_book.replay(st.ACCOUNT, sample)['sellable'] == {'sh518880':100}


def test_personal_service_uses_shared_instrument_units(tmp_path):
    assert st.PERSONAL_INSTRUMENTS is wealth_book.PERSONAL_INSTRUMENTS
    (tmp_path/'office.json').write_text(json.dumps(dict(cards=[dict(account='sample-office')],
                                                        media=[], summary={}, gaps=0, unanswered=0)))
    with wealth_service.local_server(tmp_path, tmp_path/'state.json', private=True, personal_data=tmp_path) as server:
        units = server.office.data['units']
        assert units['123001'] == '张' and units['159915'] == units['518880'] == '份'


def test_same_fill_two_clients(tmp_path):
    (tmp_path/'office.json').write_text(json.dumps(dict(cards=[dict(account='sample-office')],
                                                        media=[],summary={},gaps=0,unanswered=0)))
    server = wealth_service.local_server(tmp_path,tmp_path/'trial.json')
    thread = threading.Thread(target=server.serve_forever)
    thread.start()

    def send(path, raw=None, **headers):
        conn = http.client.HTTPConnection(server.host, timeout=5)
        conn.request('GET' if raw is None else 'POST', path, body=raw, headers=headers)
        res = conn.getresponse()
        data = res.read()
        conn.close()
        return res,data

    try:
        res,_ = send(server.start_url.split(server.host)[1])
        headers = {'Cookie':res.getheader('Set-Cookie').split(';')[0],'Origin':'http://'+server.host,'Content-Type':'application/json'}
        for path,mime in [('/book','application/json'),('/statement','text/csv')]:
            for k,v in [('Host','example.invalid'),('Origin','http://example.invalid'),('Cookie',''),('Content-Type','image/png')]:
                assert send(path,b'{}',**{**headers,'Content-Type':mime,k:v})[0].status==403
        assert send('/statement',b'x',**{**headers,'Content-Type':'text/csv','Content-Length':'524289'})[0].status==400

        def post(**req):
            response,raw = send('/book',json.dumps(req).encode(),**headers)
            assert response.status==200 and response.getheader('Cache-Control')=='no-store'
            return json.loads(raw)

        first = post(op='preview',form=OPEN)
        assert post(op='read')['state']['version']==0
        post(op='confirm',signature=first['signature'],form=OPEN,confirmed=True)
        previews = [post(op='preview',form=form) for form in (BUY,dict(BUY,kind='statement'))]
        assert 'error' in post(op='confirm',signature=previews[0]['signature'],form=dict(BUY,qty='200'),confirmed=True)
        assert 'error' in post(op='confirm',signature=previews[0]['signature'],form=BUY,confirmed=False)
        assert post(op='read')['state']['version']==1
        with ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(post,op='confirm',signature=p['signature'],form=f,confirmed=True)
                       for f,p in zip((BUY,dict(BUY,kind='statement')),previews)]
            results = [f.result() for f in futures]
        assert sum(r.get('result')=='已确认' for r in results)==1
        assert sum('变化' in r.get('error','') for r in results)==1
        assert '重复' in post(op='preview',form=BUY)['error']
        assert '可卖' in post(op='preview',form=dict(BUY,side='卖出',deal='002'))['error']
        final = post(op='read')['state']
        assert (final['version'], final['cash'], final['positions'])==(2,1899500,{'sh603926':100})
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_bills_and_replay(tmp_path):
    ledger = st.Ledger(tmp_path)

    def record(form):
        preview = ledger.dispatch(json.dumps(dict(op='preview',form=form)))
        ledger.dispatch(json.dumps(dict(op='confirm',signature=preview['signature'],form=form,confirmed=True)))
        return preview

    record(OPEN)
    record(BUY)
    row = '2026-12-16 10:00:00,603926,买入,100,10.00,5.00,001,\r\n'
    header = ','.join(st.HEADERS)+'\r\n'
    raw = (header+row+row.replace('603926','002472')+row.replace('买入','卖出')+row.replace('001','')+row.replace('001','002')*2).encode('gb18030')
    result = ledger.dispatch(raw,True)['rows']
    assert [r['status'] for r in result]==['重复','成交差异','成交差异','待匹配','待确认','文件内重复']
    assert result[3]['note']=='同日候选 001'
    for bad in [header+row+row.replace('10.00','1e2'),header+row.replace('001','=1+2'),header+row.replace('5.00','5.001'),header+row*501, '证券代码,姓名\n']:
        with pytest.raises(ValueError):
            ledger.dispatch(bad.encode(),True)
    assert len(wealth_book.load(tmp_path,st.ACCOUNT)[0])==2
    assert record(dict(BUY,kind='statement',price='10.50'))['available']==0
    assert record(dict(kind='reconcile',at='2026-12-17 09:30:00',cash='18995',values='603926 100'))['available']==1899500
    record(dict(BUY,at='2026-12-17 10:00:00',side='卖出',price='11',fee='6'))
    for amount in ('1000','-1000'):
        record(dict(kind='flow',amount=amount,at='2026-12-17 11:00:00',values=''))
    state = st.Ledger(tmp_path).dispatch('{"op":"read"}')['state']
    assert state['cash']==2008900 and state['positions']=={} and state['fees']==1100
    assert [p['gain'] for p in state['curve']]==[0,0.00445,0.00445]


@pytest.mark.parametrize('code', ['510300', '510880'])
def test_etf_statement_fee_and_balance(tmp_path, code):
    ledger = st.Ledger(tmp_path, archives=tmp_path/'archives')

    def record(form, expected='已确认'):
        preview = ledger.dispatch(json.dumps(dict(op='preview', form=form)))
        reply = ledger.dispatch(json.dumps(dict(op='confirm', form=form, confirmed=True,
                                                signature=preview['signature'])))
        assert reply['result'] == expected
        return preview

    header = '成交时间,证券代码,买卖方向,成交数量,成交价格,费用,成交编号,委托编号,证券类别\n'
    buy = f'2026-12-16 10:00:00,{code},买入,100,3.456,0.37,F1,,国内普通股票型ETF\n'

    def bill(line):
        return ledger.dispatch((header + line).encode('utf-8-sig'), file=True)['rows'][0]

    record(OPEN)
    first = bill(buy)
    assert (first['asset'], first['unit'], first['status']) == ('国内普通股票型ETF', '份', '待确认')
    assert ledger.dispatch('{"op":"read"}')['state']['version'] == 1
    form = dict(first['form'], kind='statement')
    assert record(form)['cash'] == 1965403
    assert bill(buy)['status'] == '重复'
    assert bill(buy.replace('F1', ''))['status'] == '待匹配'
    difference = bill(buy.replace('100,3.456', '200,3.456'))
    assert difference['status'] == '成交差异' and '100 份' in difference['note']
    snap = ledger.dispatch('{"op":"read"}')
    assert snap['state']['sellable'] == {'sh'+code: 0}
    with pytest.raises(ValueError, match='可卖'):
        record(dict(form, side='卖出', deal='F2'))
    with pytest.raises(ValueError, match='仅供样例对账'):
        ledger.dispatch(json.dumps(dict(op='compare', account=st.ACCOUNT, head=snap['head'], at='2026-12-16T10:01')))

    corrected = buy.replace('0.37', '0.42')
    correction = bill(corrected)
    assert correction['status'] == '费用差异'
    revised = dict(correction['form'], kind='statement')
    assert record(revised, expected='待对账')['available'] == 0
    assert record(revised)['change'] == -5
    assert bill(corrected)['status'] == '重复'
    state = ledger.dispatch('{"op":"read"}')['state']
    assert (state['cash'], state['fees'], state['lots'][0]['cost']) == (1965398, 42, 34602)
    rec = dict(kind='reconcile', at='2026-12-16 15:30:00', cash='19653.98', values=f'{code} 99')
    assert '-1 份' in record(rec, expected='待对账')['note']
    assert record(dict(rec, values=f'{code} 100'))['available'] == 1965398
    sell = f'2026-12-17 10:00:00,{code},卖出,100,3.500,0.19,F2,,国内普通股票型ETF\n'
    assert record(dict(bill(sell)['form'], kind='statement'))['change'] == 34981
    record(dict(rec, at='2026-12-17 15:30:00', cash='20003.79', values=''))
    final = st.Ledger(tmp_path).dispatch('{"op":"read"}')['state']
    assert (final['cash'], final['fees'], final['positions'], final['reconciliation']) == (2000379, 61, {}, '已核对')


def test_etf_legacy_columns_and_rejected_inputs():
    header = ','.join(st.HEADERS)
    stock = '2026-12-16 10:00:00,603926,买入,100,3.456,0,001,'
    fund = stock.replace('603926', '510300')
    raw = '\n'.join((header, stock, fund.replace('001', '002'))).encode('gb18030')
    rows = st.statement([], raw)['rows']
    assert [(r['asset'], r['unit']) for r in rows] == [('沪深主板股票', '股'), ('国内普通股票型ETF', '份')]
    assert st.trade(rows[1]['form'])['fee'] == 0
    for code in ('510900', '518880', '511010', '513100', '159915', '511880', '159999', '588000', '123001'):
        # 声称属于股票型 ETF 或省略类别，均不能替代码通过校验。
        for category in ('', ',国内普通股票型ETF'):
            fields = header + (',证券类别' if category else '')
            data = fields + '\n' + fund.replace('510300', code) + category
            with pytest.raises(ValueError, match='第 2 行'):
                st.statement([], data.encode())
    for row, asset in ((fund, '沪深主板股票'), (stock, '国内普通股票型ETF'), (fund, '跨境ETF'), (fund, '')):
        with pytest.raises(ValueError, match='类别与代码不符'):
            st.statement([], f'{header},证券类别\n{row},{asset}'.encode())
    for fee in ('', '未知', '-1', '0.001'):
        with pytest.raises(ValueError, match='第 2 行'):
            st.statement([], (header+'\n'+fund.replace(',0,001', f',{fee},001')).encode())
