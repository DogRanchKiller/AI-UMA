"""资金观察的公开契约。不读网络、历史行情、冻结回测或模拟账本。"""
import copy
import json

import pytest

from ashare.flow_watch import build_report, render_markdown

DAY, NEXT = '2026-11-30', '2026-12-01'
SOURCE_URL = 'https://example.org/reports/close'


def stock(code='600001', name='甲股份', sector='电子', net=100_000_000, pct=2.5, **extra):
    return dict(code=code, name=name, sector=sector, net_yuan=net, pct_change=pct, **extra)


def snapshot(*rows, **kwargs):
    return dict(dict(as_of=DAY, source='测试收盘源', source_url=SOURCE_URL, coverage='partial',
                     coverage_note='只披露部分股票。', rows=list(rows)), **kwargs)


def report(snap, **args):
    return build_report(snap, **(dict(as_of=DAY, next_trade_date=NEXT) | args))


def codes(rows):
    return [row['code'] for row in rows]


def test_sample_uses_all_eligible_signed_rows_not_winners_and_not_other_boards():
    snap = snapshot(stock(net=100), stock('000001', net=-380, pct=3), stock('601001', net=80, pct=-1),
                    stock('300001', net=10**10), stock('688001', sector='只有科创的行业', net=10**11),
                    stock('002001', sector='银行', net=50),
                    sector_totals={'电子': 3_200_000_000, '只有科创的行业': 10**12})
    result = report(snap)
    assert result['sectors'] == [dict(sector='银行', sample_net_yuan=50, sample_count=1, source_all_board_net_yuan=None),
                                 dict(sector='电子', sample_net_yuan=-200, sample_count=3, source_all_board_net_yuan=3_200_000_000)]
    assert codes(result['candidates']) == ['600001', '002001']
    assert result['counts'] == dict(input_rows=6, eligible_rows=4, excluded_rows=2, invalid_rows=0)
    assert result['coverage'] == 'partial'


@pytest.mark.parametrize('field,value', [('code', v) for v in (
    '300001', '301001', '302001', '688001', '689001', '430001', '830001', '920001', '900001', '200001',
    '510300', '399001', '110001', '127001', '730001', '609001', '004001')] + [
    ('asset_type', 'ETF'), ('security_type', '指数'), ('kind', 'index'), ('name', '沪深300'), ('name', '平安转债'), ('name', '上证50ETF'),
    ('name', '*ST某某'), ('name', 's*st旧股'), ('name', 'ＳＴ甲'), ('name', '退市甲'), ('name', '甲退'),
    ('name', 'N新股'), ('name', ' C新股'), ('name', '甲（停牌）'), ('exchange', 'BJ'), ('exchange', 'SH')])
def test_excluded_security_cannot_seed_or_raise_a_sector(field, value):
    outside = dict(stock('000001', sector='不应出现', net=10**11), **{field: value})
    result = report(snapshot(outside, stock(code='600003'), coverage='full'))
    assert codes(result['candidates']) == ['600003']
    assert [s['sector'] for s in result['sectors']] == ['电子']
    assert result['counts']['excluded_rows'] == 1
    assert result['coverage'] == 'full'  # 有意排板不等于上游缺数。


@pytest.mark.parametrize('prefix,exchange', [('600', 'SH'), ('601', 'SSE'), ('603', 'sh'), ('605', '1'),
                                             ('000', 'SZ'), ('001', 'SZSE'), ('002', 'sz'), ('003', 0)])
def test_main_board_whitelist_is_exchange_aware(prefix, exchange):
    code = prefix + '123'
    row = stock(code, exchange=exchange, trade_date=DAY, quote_time=DAY + 'T07:00:00Z',
                security_type='A股', kind='stock', close=10, volume=300, amount=2830, isST='0', quote_available=True,
                is_suspended=False, trade_status='正常交易', tradestatus='1')
    assert codes(report(snapshot(row))['candidates']) == [code]


@pytest.mark.parametrize('bad', [None, [], {'code': 601001},
                                  *[dict(stock(), code=v) for v in (1234, '１２００００', 'sh600001', '600001.SH', ' 600001', '00001')],
                                  *[dict(stock(), **{key: v}) for key, v in [('net_yuan', True), ('net_yuan', '100万'),
                                    ('net_yuan', float('nan')), ('net_yuan', float('-inf')), ('pct_change', None),
                                    ('pct_change', False), ('pct_change', float('inf')), ('pct_change', -100),
                                    ('net_yuan', 10**400), ('name', ' -- '), ('sector', None), ('sector', ''),
                                    ('sector', '未分类'), ('price', None), ('amount', -1), ('close', '--'),
                                    ('source_url', 'javascript:void(0)'), ('source_url', 'https://example.org:bad/'),
                                    ('source_url', 'https://example.org:0/'), ('source_url', 'https://example.org/a|b'),
                                    ('quote_available', '未知'), ('latest_price', None), ('is_suspended', '未知'),
                                    ('trade_status', None), ('trade_date', '2026-11-27'), ('as_of', NEXT),
                                    ('quote_time', 'bad'), ('quote_time', DAY + 'T16:00:00'),
                                    ('quote_time', DAY + 'T06:59:59Z'), ('quote_time', DAY + 'T17:00:00Z')]]])
def test_unverifiable_row_downgrades_full_to_partial_without_contaminating_sample(bad):
    result = report(snapshot(bad, stock('601002', net=3), coverage='full'))
    assert result['counts'] == dict(input_rows=2, eligible_rows=1, excluded_rows=0, invalid_rows=1)
    assert result['coverage'] == 'partial' and result['status'] == 'ok'
    assert result['sectors'][0]['sample_net_yuan'] == 3
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize('bad', [{'volume': 0}, {'amount_yuan': 0}, {'price': 0}, {'suspended': True},
                                  {'is_halted': 1}, {'trade_status': '停牌'}, {'tradestatus': '0'}, {'isST': 1},
                                  {'is_st': True}, {'quote_available': False}])
def test_halted_names_removed_before_sector_and_no_trade_signal(bad):
    result = report(snapshot(stock(net=10**9, **bad), stock(code='000002', net=-2), coverage='full'))
    assert result['status'] == 'no_candidates'
    assert result['counts']['excluded_rows'] == 1
    assert result['sectors'][0]['sample_net_yuan'] == -2


def test_candidate_requires_strictly_positive_funds_and_price_no_turnover_substitute():
    result = report(snapshot(stock('000001', net=-1, pct=1, amount_yuan=10**11), stock('000002', net=0),
                             stock('000003', net=1, pct=0), stock('000004', net=10, pct=-0.01)))
    assert result['status'] == 'no_candidates'
    assert result['candidates'] == result['risk_watch'] == []
    assert result['counts']['eligible_rows'] == 4


def test_near_limit_goes_only_in_risk_list_and_does_not_backfill_normal_list():
    result = report(snapshot(stock('000001', net=3, pct=9.799), stock('600001', net=4, pct=9.8),
                             stock('600003', net=5, pct=10.02), stock('600004', net=-2, pct=10)))
    assert codes(result['candidates']) == ['000001']
    assert codes(result['risk_watch']) == ['600003', '600001']
    assert all('不能据此确认封板' in r['reason'] for r in result['risk_watch'])
    assert result['status'] == 'ok'


def test_only_risk_is_valid_no_candidates_not_a_failed_scan():
    result = report(snapshot(stock(pct=9.8)))
    assert result['status'] == 'no_candidates' and not result['candidates'] and len(result['risk_watch']) == 1


def test_stable_ranking_limit_and_pure_repeatable_results():
    rows = [stock('600002', net=90, pct=1), stock('600003', net=100, pct=1), stock('000001', net=90, pct=1),
            stock('003001', net=90, pct=2), stock('600004', net=300, pct=10), stock('600005', net=310, pct=9.9),
            stock('600006', net=290, pct=10), stock('600007', net=30, pct=10)]
    snap = snapshot(*rows)
    before = copy.deepcopy(snap)
    result = report(snap, limit=3)
    assert result == report(snapshot(*reversed(rows)), limit=3)
    assert snap == before
    assert codes(result['candidates']) == ['600003', '003001', '000001']
    assert codes(result['risk_watch']) == ['600005', '600004', '600006']


def test_duplicate_quarantine_is_order_independent_not_a_double_count():
    rows = [stock(net=50), stock(net=60, sector='冲突行业'), stock(net=70), stock(code='601002', net=3)]
    result = report(snapshot(*rows, coverage='full'))
    assert result == report(snapshot(*reversed(rows), coverage='full'))
    assert result['coverage'] == 'partial'
    assert result['counts']['invalid_rows'] == 3
    assert codes(result['candidates']) == ['601002'] and result['sectors'][0]['sample_net_yuan'] == 3


@pytest.mark.parametrize('conflict', [dict(tradestatus='0'), dict(name='*ST甲股份'), dict(name='退市甲'),
                                      dict(quote_available=False), dict(pct_change=None)])
def test_same_mainboard_security_has_conflicting_rows_neither_can_be_ranked(conflict):
    valid = stock('000001', sector='不能污染行业', net=900_000_000, exchange='SZ')
    contradicted = dict(valid, **conflict)
    unaffected = stock('600001', sector='独立行业', net=-500)
    rows = [valid, contradicted, unaffected]
    result = report(snapshot(*rows, coverage='full'))
    assert result == report(snapshot(*reversed(rows), coverage='full'))
    assert result['status'] == 'no_candidates' and result['coverage'] == 'partial'
    assert result['candidates'] == result['risk_watch'] == []
    assert result['counts'] == dict(input_rows=3, eligible_rows=1, excluded_rows=0, invalid_rows=2)
    assert result['sectors'] == [dict(sector='独立行业', sample_count=1, sample_net_yuan=-500,
                                      source_all_board_net_yuan=None)]
    assert report(snapshot(valid, contradicted))['status'] == 'insufficient_data'


@pytest.mark.parametrize('outside', [dict(exchange='SH'), dict(name='上证指数'), dict(kind='ETF'), dict(code='300001')])
def test_other_security_with_similar_code_does_not_quarantine_a_mainboard_stock(outside):
    valid = stock('000001', sector='银行', net=123, exchange='SZ')
    other = dict(valid, **(dict(name='另一证券', sector='外部行业', net_yuan=10**10) | outside))
    result = report(snapshot(other, valid, coverage='full'))
    assert result == report(snapshot(valid, other, coverage='full'))
    assert result['coverage'] == 'full' and codes(result['candidates']) == ['000001']
    assert result['counts'] == dict(input_rows=2, eligible_rows=1, excluded_rows=1, invalid_rows=0)
    assert [(s['sector'], s['sample_net_yuan']) for s in result['sectors']] == [('银行', 123)]


@pytest.mark.parametrize('snap', [None, [], {}, snapshot(), snapshot(rows='bad'), snapshot(stock('300123')),
                                  snapshot(stock(pct=None)), snapshot(stock(), as_of='2026-11-27'),
                                  snapshot(stock(), as_of='20261130'), snapshot(stock(), source=''),
                                  snapshot(stock(), coverage='other'), snapshot(stock(), coverage_note=None),
                                  snapshot(stock(), source_url='http://[unterminated'), snapshot(stock(), source_url=''),
                                  snapshot(stock(), source_url='https://u:p@example.org'), snapshot(stock(), source_url='file:///x'),
                                  snapshot(stock(), evidence=None), snapshot(stock(), evidence={'trade_date': NEXT}),
                                  snapshot(stock(), evidence={'trade_date': DAY, 'timezone': 'Asia/Shanghai', 'close_verified': False})])
def test_bad_or_empty_evidence_never_becomes_successful_no_candidates(snap):
    result = report(snap)
    assert result['status'] == 'insufficient_data'
    assert result['candidates'] == result['risk_watch'] == result['sectors'] == []
    assert '数据不足' in render_markdown(result)


@pytest.mark.parametrize('args', [dict(as_of='20260230'), dict(as_of='2026-02-30'), dict(as_of=None),
                                  dict(next_trade_date='2026-02-30'), dict(next_trade_date='20261201'),
                                  dict(next_trade_date=DAY), dict(next_trade_date='2026-11-27'),
                                  dict(limit=0), dict(limit=-1), dict(limit=True), dict(limit=1.5)])
def test_bad_programmer_inputs_rejected(args):
    with pytest.raises(ValueError):
        report(snapshot(stock()), **args)


def test_unknown_next_date_not_replaced_with_tomorrow_or_a_weekday():
    result = report(snapshot(stock()), next_trade_date=None)
    assert result['next_trade_date'] is None
    assert '次交易日：待交易日历确认' in render_markdown(result)


def test_verified_optional_evidence_and_row_source_attribution():
    per_stock_url = 'https://example.org/report/bank'
    result = report(snapshot(stock(source_url=per_stock_url), evidence={'trade_date': DAY, 'timezone': 'Asia/Shanghai',
                            'close_verified': True}))
    assert result['source_url'] == SOURCE_URL
    assert result['candidates'][0]['source_url'] == per_stock_url
    markdown = render_markdown(result)
    assert SOURCE_URL in markdown and per_stock_url in markdown


def test_missing_independent_aggregate_is_not_synthesized_and_zero_is_not_missing():
    snap = snapshot(stock(), stock('002001', sector='银行', net=-300), stock('600002', sector='机械', net=1),
                    sector_totals={'电子': 0, '银行': float('nan')})
    result = report(snap)
    assert {s['sector']: s['source_all_board_net_yuan'] for s in result['sectors']} == {'电子': 0, '银行': None, '机械': None}
    text = render_markdown(result)
    assert '| 电子 | 1 只 | +1.00亿元 | 0.00元 |' in text
    assert '| 银行 | 1 只 | -300.00元 | 未提供 |' in text
    json.dumps(result, allow_nan=False)


def test_sector_overflow_does_not_leak_infinity_or_sell_as_no_candidates():
    result = report(snapshot(stock(net=1e308), stock('601002', net=1e308)))
    assert result['status'] == 'insufficient_data' and not result['sectors']
    json.dumps(result, allow_nan=False)


def test_readable_receipt_has_signed_small_and_large_amounts_pct_reasons_and_scope():
    snap = snapshot(stock(net=123_456_789, name='甲|乙', pct=3.2), stock('003001', net=20_000, sector='银行', pct=10),
                    sector_totals={'电子': -330_000_000})
    text = render_markdown(report(snap))
    for expected in [DAY, NEXT, '测试收盘源', '披露样本', '不是沪深主板口径', '不是成交额', '甲\\|乙', '600001', '003001',
                     '电子', '银行', '+1.23亿元', '+2.00万元', '-3.30亿元', '+3.2%', '观察理由', '主板样本中净额排第',
                     '风险观察', '确认：', '失效：', '不是封板证据', '运行状态']:
        assert expected in text
