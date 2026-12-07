from datetime import date
from types import SimpleNamespace

import pytest
from requests import HTTPError, Response

from ashare import net, sources

ROW = {'c': '600001', 'm': 1, 'n': '甲', 'p': 11000, 'zdp': 10.0, 'amount': 1e8, 'ltsz': 1e9, 'hs': 2.0,
       'lbc': 1, 'fbt': 93000, 'lbt': 101500, 'fund': 1e7, 'zbc': 0, 'hybk': '电力'}


@pytest.fixture
def api(monkeypatch):
    """假接口：qdate 永远是 12-04；12-03 有数据，周六和太早的日子是空表，12-05 给 12-04 的数据。"""
    def fake(url, params):
        d = params['date']
        rows = [ROW, {**ROW, 'c': '300001', 'm': 0}] if d in ('20261203', '20261204', '20261205') else []
        return {'rc': 0, 'data': {'qdate': 20261204, 'pool': rows, 'tc': len(rows)}}
    monkeypatch.setattr(sources, 'get_json', fake)


def test_pool_dates(api):
    got, df = sources.pool('zt', date(2026, 12, 3))
    assert got == date(2026, 12, 3)
    assert df['code'].tolist() == ['sh600001']            # 创业板去掉
    assert df['close'].iloc[0] == 11.0 and df['first_seal'].iloc[0] == '09:30' and df['last_seal'].iloc[0] == '10:15'
    assert sources.pool('zt', date(2026, 12, 5))[0] == date(2026, 12, 4)
    assert sources.pool('zt', date(2026, 11, 28))[0] is None
    assert sources.pool('zt', date(2026, 9, 1))[0] is None


def test_pool_refetches_until_clean(monkeypatch):
    """坏回包的行数照样等于 tc，只是有重复、漏票：重取到干净的为止；一直不干净就报错，不能拿来用。"""
    dirty, clean = [ROW, ROW], [ROW, {**ROW, 'c': '600002'}]
    replies = [dirty, dirty, clean]
    monkeypatch.setattr(sources, 'POOL_WAIT', 0)
    monkeypatch.setattr(sources, 'get_json',
                        lambda url, params: {'rc': 0, 'data': {'qdate': 20261204, 'tc': 2, 'pool': replies.pop(0)}})
    assert sources.pool('zt', date(2026, 12, 3))[1]['code'].tolist() == ['sh600001', 'sh600002']
    assert not replies
    monkeypatch.setattr(sources, 'get_json', lambda url, params: {'rc': 0, 'data': {'qdate': 20261204, 'tc': 2, 'pool': dirty}})
    with pytest.raises(sources.PoolError) as dirty_error:
        sources.pool('zt', date(2026, 12, 3))
    assert dirty_error.value.queryable
    with pytest.raises(sources.PoolError) as stale_error:
        sources.pool('zt', date(2026, 12, 5))
    assert not stale_error.value.queryable


@pytest.fixture
def qq(monkeypatch):
    replies, batches, waits = [], [], []

    def get(url, timeout):
        batches.append(url.removeprefix(sources.QQ).split(','))
        status, text = replies.pop(0)
        response = Response()
        response.status_code = status
        response.encoding = 'gbk'
        response._content = text.encode('gbk')
        return response

    monkeypatch.setattr(net, '_session', lambda direct: SimpleNamespace(get=get))
    monkeypatch.setattr(sources.time, 'sleep', waits.append)
    return replies, batches, waits


def test_qq_retries_batch(qq):
    replies, batches, waits = qq
    codes = [f'sh600{i:03}' for i in range(61)]
    quotes = []
    for code in codes:
        fields = ['1'] * 51
        fields[1:3] = ['甲', code[2:]]
        fields[30] = '20261204150000'
        quotes.append(f'v_{code}="{"~".join(fields)}";')
    replies.extend([(200, ''.join(quotes[:60])), (503, 'unavailable'), (200, quotes[-1])])
    assert sources.snapshot_qq(codes)['code'].tolist() == codes
    assert batches == [codes[:60], codes[60:], codes[60:]] and waits == [1]


@pytest.mark.parametrize('status,text,error', [(503, 'unavailable', HTTPError), (200, '<html>错误</html>', ValueError)])
def test_qq_rejects_bad_batch(qq, status, text, error):
    replies, batches, waits = qq
    replies.extend([(status, text)] * 3)
    with pytest.raises(error):
        sources.snapshot_qq(['sh600001'])
    assert len(batches) == 3 and waits == [1, 1]


def test_qq_accepts_none_match(qq):
    replies, batches, waits = qq
    replies.append((200, 'v_pv_none_match="1";'))
    assert sources.snapshot_qq(['unknown']).empty
    assert len(batches) == 1 and not waits
