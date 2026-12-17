import http.client
import io
import json
import subprocess
import threading
import wave

import pytest

from ashare import wealth_media, wealth_service


def test_partial_fill_and_ambiguous_rows():
    text='证券代码：002472 交易方向：卖出 委托数量：3000 委托价格：12.30 成交均价：12.03 成交数量：200'
    assert wealth_media.candidate(text)==dict(code='002472',side='卖出',qty='200',price='12.03')
    assert not any(wealth_media.candidate(text+'\n证券代码：603926 买入').values())
    assert wealth_media.candidate('代码603926 买入 委托价格12.30 委托数量3000')['price']==''
    assert wealth_media.candidate('代码603926 买入 成交价格12.30 成交数量0')['qty']==''
    columns='证券代码\n交易方向\n委托数量\n成交价格\n成交数量\n002472\n卖出\n3000\n1 2 ． 03\n200'
    assert wealth_media.candidate(columns)==dict(code='002472',side='卖出',qty='200',price='12.03')


@pytest.mark.parametrize('code,side,quantity,ocr_price', [
    ('603926', '买入', '100', '1 230'),
    ('601988', '卖出', '1000', '532'),
])
def test_ocr_missing_decimal_requires_manual_price(code, side, quantity, ocr_price):
    text = f'证券代码\n交易方向\n委托数量\n成交价格\n成交数量\n{code}\n{side}\n3000\n{ocr_price}\n{quantity}'
    assert wealth_media.candidate(text) == dict(code=code, side=side, qty=quantity, price='')


def test_recorded_voice_error_requires_manual_price_at_both_entries(monkeypatch, tmp_path):
    # R02 虚构 02.wav 的固定转写。原价 23.22，识别器将末位读成八。
    row = dict(file='02.wav', confidence=0.9864895, error=None, text='代码六零零一七一买入价格二三点二八成交三零零股')
    def recognize(command, **kwargs):
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps(row).encode())

    monkeypatch.setattr(subprocess, 'run', recognize)
    buffer = io.BytesIO()
    with wave.open(buffer, 'wb') as audio:
        audio.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
        audio.writeframes(b'\0\0' * 160)
    expected = dict(code='600171', side='买入', qty='300', price='')
    assert wealth_media.upload('audio/wav', buffer.getvalue()) == dict(fields=expected)
    item, = wealth_media.recognize(tmp_path)
    assert item == dict(file='02.wav', fields=expected, confidence=0.9864895, unavailable=False)


def test_timeout_and_invalid_media(monkeypatch):
    def timeout(*args,**kwargs):
        raise subprocess.TimeoutExpired('本机识别',25)
    monkeypatch.setattr(subprocess,'run',timeout)
    assert '手动' in wealth_media.upload('image/png',b'\x89PNG\r\n\x1a\n')['error']
    for mime in ['audio/wav','image/png','image/jpeg','text/plain']:
        with pytest.raises(ValueError):
            wealth_media.upload(mime,b'not media')


def test_media_is_separate_from_office(tmp_path,monkeypatch):
    folder=tmp_path/'sample'
    folder.mkdir()
    (folder/'office.json').write_text(json.dumps(dict(cards=[dict(account='sample-office')],summary={},media=[],gaps=0,unanswered=0)))
    state=tmp_path/'state.json'
    server=wealth_service.local_server(folder,state,public_ai=True)
    t=threading.Thread(target=server.serve_forever)
    t.start()
    def send(path,body=None,**headers):
        conn=http.client.HTTPConnection(server.host,timeout=5)
        conn.request('GET' if body is None else 'POST',path,body=body,headers=headers)
        res=conn.getresponse()
        raw=res.read()
        conn.close()
        return res,raw
    try:
        res,_=send(server.start_url.split(server.host)[1])
        cookie=res.getheader('Set-Cookie').split(';')[0]
        headers={'Cookie':cookie,'Origin':'http://'+server.host,'Content-Type':'image/png'}
        for key,value in [('Cookie',''),('Origin','https://example.invalid'),('Host','example.invalid')]:
            assert send('/media',b'png',**{**headers,key:value})[0].status==403
        assert send('/media',b'x'*524288,**{**headers,'Cookie':''})[0].status==403
        assert send('/media',b'bad png',**headers)[0].status==400
        assert send('/media',b'x',**headers,**{'Content-Length':str(wealth_media.MAX_UPLOAD+1)})[0].status==400
        assert send('/office',b'png',**headers)[0].status==403
        def ocr(command,**kwargs):
            assert kwargs['input'].endswith(b'private')
            assert 'private' not in str(command)
            return subprocess.CompletedProcess(command,0,stdout=json.dumps(dict(text='代码603926 买入 价格12.30 成交100股 姓名张三')))
        monkeypatch.setattr(subprocess,'run',ocr)
        res,raw=send('/media',b'\x89PNG\r\n\x1a\nprivate',**headers)
        assert res.status==200 and res.getheader('Cache-Control')=='no-store'
        assert json.loads(raw)=={'fields':dict(code='603926',side='买入',price='12.30',qty='100')}
        assert not state.exists()
    finally:
        server.shutdown();t.join();server.server_close()
