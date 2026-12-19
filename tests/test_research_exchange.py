import json
from types import SimpleNamespace

from ashare import research_exchange as exchange


DAY = '2026-12-18'


def test_collect_and_attach(monkeypatch, tmp_path):
    monkeypatch.setattr(exchange.paths, 'DATA', tmp_path)
    monkeypatch.setattr(exchange.time, 'sleep', lambda seconds: None)
    calls = []

    def get(session, url, **options):
        calls.append(url)
        assert options['allow_redirects'] is False
        if 'queryMargin.do' in url:
            batch = [dict(opDate='20261218', stockCode='600868', securityAbbr='梅雁吉祥',
                          rzmre=40395326, rzche=28014646, rzye=182883012, rqyl=652100)]
            packet = dict(detailsDate='20261218', actionErrors=[], fieldErrors={}, result=batch,
                          pageHelp=dict(pageNo=1, pageCount=1, total=1, data=batch))
        elif '1842_xxpl_after' in url:
            page = int(url[-1])
            meta = dict(catalogid='1842_xxpl_after', tabkey='tab1', pageno=page, pagecount=2, recordcount=2,
                        conditions=[dict(name=k, defaultValue=DAY) for k in ('txtStart', 'txtEnd')])
            reason = '日价格涨幅偏离值达到10.73%' if page == 1 else '日价格振幅达到17.45%'
            packet = [dict(metadata=meta, data=[dict(dqrq=DAY, zqdm='000721', zqjc='西安饮食', plyy=reason)])]
        else:
            return SimpleNamespace(status_code=503)
        return SimpleNamespace(status_code=200, content=json.dumps(packet).encode())

    monkeypatch.setattr(exchange.requests.Session, 'get', get)
    counts = exchange.collect(DAY)
    assert counts['sh-margin'] == 1 and counts['sz-public'] == 2 and counts['sz-margin'] is None
    assert len(calls) == 7
    names = {'sh600868': '梅雁吉祥', 'sz000721': '西安饮食', 'sz000001': '平安银行'}
    rows = {code: {} for code in names}
    exchange.attach(DAY, names, rows)
    assert '净买入 +1,238.07 万元' in rows['sh600868']['exchange'][0]
    assert rows['sz000721']['exchange'] == ['龙虎榜 · 日价格涨幅偏离值达到10.73%、日价格振幅达到17.45%']
    assert rows['sz000001'] == {}
    names['sh600868'] = '其他简称'
    (exchange._folder(DAY) / 'sz-public2.json').write_bytes(b'[]')
    exchange.attach(DAY, names, rows)
    assert all('exchange' not in row for row in rows.values())
    assert len(calls) == 7


def test_block_transactions_and_wrong_day(monkeypatch, tmp_path):
    monkeypatch.setattr(exchange.paths, 'DATA', tmp_path)
    folder = exchange._folder(DAY)
    folder.mkdir(parents=True)
    batch = [dict(tradedate=DAY, stockid='603668', abbrname='天马科技', tradeamount=v)
             for v in ('468.6', '467.96', '383.4', '204.48')]
    batch.append(dict(tradedate='2026-12-17', stockid='600868', abbrname='梅雁吉祥', tradeamount='900'))
    packet = dict(actionErrors=[], fieldErrors={}, sqlId='COMMON_SSE_XXPL_JYXXPL_DZJYXX_L_1', result=batch,
                  pageHelp=dict(pageNo=1, pageCount=1, total=5, data=batch))
    exchange._raw(folder, DAY, 'sh-block', 1, lambda url, ref: json.dumps(packet).encode())
    names = {'sh603668': '天马科技', 'sh600868': '梅雁吉祥'}
    rows = {code: {} for code in names}
    exchange.attach(DAY, names, rows)
    assert rows['sh603668']['exchange'] == ['大宗交易（成交价格申报）4 笔，合计 1,524.44 万元']
    assert rows['sh600868'] == {}
