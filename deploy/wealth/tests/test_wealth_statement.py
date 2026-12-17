from concurrent.futures import ThreadPoolExecutor
import http.client
import json
import threading

import pytest

from ashare import wealth_book, wealth_service, wealth_statement as st


OPEN = dict(kind='open', at='2026-12-16 09:30:00', cash='20000', lots='')
BUY = dict(kind='fill', at='2026-12-16 10:00:00', code='603926', side='买入', qty='100',
           price='10.00', fee='5.00', deal='001', order='')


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
