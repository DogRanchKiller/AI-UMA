import json
from datetime import date
from unittest.mock import Mock

import pytest
import requests

from ashare import link_quotes, sources


@pytest.fixture(autouse=True)
def get(monkeypatch):
    session = Mock()
    monkeypatch.setattr(link_quotes.net, '_session', lambda trust_env: session)
    monkeypatch.setattr(link_quotes.time, 'sleep', lambda seconds: None)
    return session.get


def response(body, status=200):
    result = requests.Response()
    result.status_code = status
    result._content = body if isinstance(body, bytes) else json.dumps(body).encode()
    return result


def quote(code='sh600000', *, day='2026-12-16', stamp='09:25:37', shares='12345', amount='129622.50'):
    fields = ['浦发 银行', '10.1', '10', '10.5', '11', '9', '0', '0', shares, amount]
    fields += ['0'] * 20 + [day, stamp, '00']
    return f'var hq_str_{code}="{",".join(fields)}";\n'.encode('gbk')


def test_dated_quote_hand_units_and_unknown_fields(get):
    get.return_value = response(quote() + quote('sz000001') + quote('sh688001'))
    frame = link_quotes.sina(['sh600000', 'sh688001', 'sh600000'])
    assert set(frame.columns) == set(sources.snapshot_qq([]).columns) | {'quote_time'}
    assert frame.code.tolist() == ['sh600000']
    row = frame.iloc[0]
    assert row['name'] == '浦发银行' and row.industry == ''
    assert (row.trade_date, row.quote_time) == (date(2026, 12, 16), '09:25:37')
    assert (row.open, row.preclose, row.close, row.high, row.low, row.pct) == (10.1, 10, 10.5, 11, 9, 5)
    assert (row.volume, row.amount) == (123.45, 129622.5)
    assert frame[['net_main', 'turnover', 'vol_ratio']].isna().all().all()
    assert get.call_args.args[0] == 'https://hq.sinajs.cn/list=sh600000'
    assert get.call_args.kwargs['headers']['Referer'].startswith('https://finance.sina.com.cn')


@pytest.mark.parametrize('bad', [quote(day='2026-02-29'), quote(stamp=''), quote(stamp='25:00:00'),
                                 quote(stamp='09:25'), quote(shares='0'), quote(amount='inf'),
                                 quote() + quote(stamp='09:25:38'), b'var hq_str_sh600000="";'])
def test_missing_or_unusable_quote_is_not_filled(get, bad):
    get.return_value = response(bad + quote('sz000001'))
    frame = link_quotes.sina(['sh600000', 'sz000001', 'sh600001'])
    assert frame.code.tolist() == ['sz000001']
    get.assert_called_once()


def test_later_batch_failure_keeps_valid_quotes_and_stops(get):
    get.side_effect = [response(quote()), requests.Timeout()]
    frame = link_quotes.sina([f'sh{600000 + n}' for n in range(201)])
    assert frame.code.tolist() == ['sh600000'] and frame.attrs['partial']
    assert get.call_count == 2


@pytest.mark.parametrize('reply', [response(b'forbidden', 403), response(b'<html></html>')])
def test_first_batch_failure_not_retried(get, reply):
    get.return_value = reply
    with pytest.raises((requests.HTTPError, ValueError)):
        link_quotes.sina(['sh600000'])
    get.assert_called_once()


def sina_rows(count):
    return [dict(code=str(600000 + n), symbol=f'sh{600000 + n}', trade='999', ticktime='15:00:00')
            for n in range(count)]


def test_sina_count_before_and_after_includes_non_main(get):
    get.side_effect = [response('101'), response(sina_rows(100)),
                       response([dict(code='688001', symbols='sh688001')]), response(101)]
    result = link_quotes.coverage('sina')
    assert json.loads(json.dumps(result)) == dict(provider='sina', total=101, unique=101, pages=2,
                                                  codes=[f'sh{600000 + n}' for n in range(100)] + ['sh688001'])
    before, first, last, after = get.call_args_list
    assert before == after and before.args[0].endswith('getHQNodeStockCount')
    assert first.kwargs['params'] == dict(node='hs_a', sort='code', asc=1, num=100, page=1)
    assert last.kwargs['params']['page'] == 2


@pytest.mark.parametrize('replies', [
    [0], [8001], ['1.5'], [None], [100, sina_rows(95)], [1, sina_rows(2)],
    [101, sina_rows(100), []], [101, sina_rows(100), sina_rows(1)], [1, sina_rows(1), 2],
    [1, [{'symbol': 'sh600000', 'code': '000001'}]], [1, [None]],
])
def test_bad_sina_page_or_count_fails_without_retry(get, replies):
    get.side_effect = [response(r) for r in replies]
    with pytest.raises(ValueError):
        link_quotes.coverage('sina')
    assert get.call_count == len(replies)


def rank(total, codes):
    return response(dict(code=0, data=dict(total=total, rank_list=[dict(code=c, zxj='99') for c in codes])))


def test_tencent_full_market_coverage_only(get):
    first = [f'sz{n:06}' for n in range(1, 201)]
    get.side_effect = [rank('201', first), rank(201, ['bj920000'])]
    result = link_quotes.coverage('tencent')
    assert json.loads(json.dumps(result)) == dict(provider='tencent', total=201, unique=201, pages=2,
                                                  codes=['bj920000', *first])
    assert [c.kwargs['params']['offset'] for c in get.call_args_list] == [0, 200]
    assert get.call_args.args[0].endswith('/hs/getBoardRankList')


@pytest.mark.parametrize('tail', [rank(202, ['sz000001']), rank(201, []), rank(201, ['600000']),
                                  rank(201, ['sh600000']), response({'code': 1, 'data': {}})])
def test_tencent_bad_tail_total_or_duplicate(get, tail):
    get.side_effect = [rank(201, [f'sh{600000 + n}' for n in range(200)]), tail]
    with pytest.raises(ValueError):
        link_quotes.coverage('tencent')
    assert get.call_count == 2


def test_tencent_live_probe_gap_even_when_all_pages_report_same_total(get):
    # 12-17 本机探针只保存去重结果。构造同样的 5582 报数、5577 个唯一代码。
    codes = [f'sh{600000 + n}' for n in range(5577)]
    codes += codes[:5]
    get.side_effect = [rank(5582, codes[i:i + 200]) for i in range(0, 5582, 200)]
    with pytest.raises(ValueError, match='重复代码'):
        link_quotes.coverage('tencent')
    assert get.call_count == 28


def test_unknown_provider(get):
    with pytest.raises(ValueError, match='provider'):
        link_quotes.coverage('other')
    get.assert_not_called()
