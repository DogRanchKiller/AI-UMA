"""离线探针只使用缩小的输入；不依赖工作树外数据。"""
import pandas as pd
import pytest

from ashare.finance_market import build_market


DAY = '2026-12-16'
RANK = ['10.40', '441482.00', '45728', '-545.19', '', '浦发银行', None]
BAR = [10.31, 10.43, 10.24, 10.4, 44148206, 457278330.0]
MARKET = dict(code='sh600000', name='浦发银行', trade_date=DAY, close=10.4, open=10.31,
              high=10.43, low=10.24, volume=441482, amount=457278330, net_main=41683949.82)


def test_units_provenance_and_independent_flow():
    probe = {
        'rank': {'total': 1, 'start': '2026-12-17T00:47:24+08:00', 'rows': {'SH600000': RANK}},
        'tdx20261216': {'rows': {'sh600000': BAR}},
        'tdx20261215': {'rows': {'sh600000': [1, 1, 1, 1, 100, 100]}},
        'quotes': {'rows': {'sh600000': ['20261216161456', '10.40', '441482',
                                        '10.40/441482/457278330', '10.38', '10.40']}},
        'tf600000.SH': {'rows': {'timestamp': [1797264000000, 1797350400000],
                                 'open': [10.21, 10.31], 'high': [10.40, 10.43],
                                 'low': [10.15, 10.24], 'close': [10.32, 10.4],
                                 'volume': [678084, 441482], 'amount': [701097210, 457278330]}},
    }
    tables = build_market(probe, pd.DataFrame([dict(MARKET, code='600000.SH')]), DAY)
    quotes = tables['quotes'].set_index('source')
    assert len(quotes) == 5 and quotes.code.eq('sh600000').all() and quotes.day.eq(DAY).all()
    assert quotes.loc['tdx', 'volume_shares'] == 44148206
    assert quotes.drop('tdx').volume_shares.eq(44148200).all()
    assert quotes.loc['tencent_rank', 'amount_yuan'] == 457280000
    assert quotes.loc['tencent_rank', 'request_started_at'] == probe['rank']['start']
    assert pd.isna(quotes.loc['tencent_rank', 'source_day'])
    assert quotes.quoted_at.dropna().to_dict() == {'tencent_quote': '2026-12-16T16:14:56'}
    assert tables['flows'].set_index('source').net_main_yuan.to_dict() == {
        'tencent_rank': -5451900, 'sina': 41683949.82}
    check = tables['checks'].iloc[0]
    assert check.volume_diff_shares == 6 and check.amount_diff_yuan == 1670
    assert check.tickflow_tdx_close_match and check.quote_tdx_close_match and check.market_tdx_ohlc_match
    assert check.flow_comparison == 'opposite' and check.flow_usable


@pytest.mark.parametrize('field', ['open', 'high', 'low', 'close'])
def test_missing_ohlc_keeps_independent_fields_and_checks(field):
    market = MARKET.copy()
    del market[field]
    bar = BAR.copy()
    bar[['open', 'high', 'low', 'close'].index(field)] = None
    tf = {k: [v] for k, v in market.items() if k in ('open', 'high', 'low', 'close', 'volume', 'amount')}
    probe = {'rank': {'rows': {'sh600000': RANK}}, 'tdx20261216': {'rows': {'sh600000': bar}},
             'tf600000.SH': {'rows': dict(tf, timestamp=[1797350400000])}}
    tables = build_market(probe, pd.DataFrame([market]), DAY)
    quotes = tables['quotes'].set_index('source')
    assert quotes.loc['tencent_rank', 'status'] == 'ok'
    partial = quotes.loc[['market', 'tdx', 'tickflow']]
    assert partial.status.eq('missing').all() and partial[field].isna().all()
    assert partial.amount_yuan.eq(457278330).all()
    check = tables['checks'].iloc[0]
    assert pd.isna(check.market_tdx_ohlc_match)
    assert check.volume_diff_shares == 6 and check.amount_diff_yuan == 1670
    if field == 'close':
        assert pd.isna(check.rank_tdx_close_match) and pd.isna(check.market_rank_close_match)
    else:
        assert partial.close.eq(10.4).all()
        assert check.rank_tdx_close_match and check.market_rank_close_match and check.tickflow_tdx_close_match
        assert check.flow_usable and check.flow_comparison == 'opposite'


def test_suspended_missing_bj_and_zero_are_distinct():
    rank = {'sz301611': ['78.42', '0.00', '0.00', '0.00', 'S', '珂玛科技', None],
            'bj920000': ['9.63', '4878.00', '472', '0.00', '', '安徽凤凰', None],
            'sh600000': [*RANK[:3], '0.00', *RANK[4:]], 'sz000001': RANK}
    probe = {'rank': {'total': 5, 'rows': rank},
             'tdx20261216': {'rows': {'sh688311': [0, 0, 0, 23.4, 0, 0]}}}
    tables = build_market(probe, pd.DataFrame([MARKET, dict(MARKET, code='000001', net_main=None)]), DAY)
    checks = tables['checks'].set_index('code')
    assert not checks.rank_total_ok.any() and checks.rank_unique.eq(4).all()
    assert checks.loc['sz301611', 'rank_status'] == 'suspended'
    assert checks.loc['sh688311', 'tdx_status'] == 'no_trade'
    assert checks.rank_tdx_close_match.isna().all()
    assert checks.loc['bj920000', 'tencent_flow_status'] == 'all_zero_bj'
    assert checks.loc['sz000001', 'sina_flow_status'] == 'missing'
    assert checks.flow_comparison.dropna().to_dict() == {'sh600000': 'zero'}
    flows = tables['flows']
    assert flows.loc[flows.status != 'ok', 'net_main_yuan'].isna().all()
    assert flows.loc[flows.code == 'bj920000', 'reported_net_yuan'].item() == 0


def test_duplicate_conflicts_and_suspect_flow_are_not_substituted():
    market = pd.DataFrame([MARKET, MARKET, dict(MARKET, code='sz000001'),
                           dict(MARKET, code='000001.SZ', net_main=1),
                           dict(MARKET, code='sz000826', amount=3512352, net_main=-3577392)])
    rank = {'sh600000': RANK, '600000.SH': ['10.41', *RANK[1:]],
            'sz000001': RANK, 'sz000826': RANK}
    tables = build_market({'rank': {'rows': rank}}, market, DAY)
    quotes = tables['quotes'].set_index(['source', 'code'])
    assert quotes.index.is_unique and quotes.loc[('market', 'sh600000'), 'input_count'] == 2
    assert pd.isna(quotes.loc[('tencent_rank', 'sh600000'), 'close'])
    checks = tables['checks'].set_index('code')
    assert checks.loc['sh600000', 'tencent_flow_status'] == 'conflict'
    assert checks.loc['sz000001', 'market_rank_close_match']
    assert checks.loc['sz000001', 'sina_flow_status'] == 'conflict'
    assert checks.flow_comparison.dropna().to_dict() == {'sz000826': 'same'}
    assert not checks.flow_usable.any()
    suspect = tables['flows'].query("status == 'exceeds_amount'").iloc[0]
    assert suspect.reported_net_yuan == -3577392 and pd.isna(suspect.net_main_yuan)


def test_precision_is_per_source_and_board():
    rank = {'sh600000': RANK, 'sz000001': RANK,
            'sh688981': ['119.72', '370379.15', '447815', '-45227.52', '', '中芯国际', None]}
    tdx = {'sh600000': [*BAR[:4], 44148250, 457275000],
           'sz000001': [*BAR[:3], 10.41, 44148251, 457274999.99],
           'sh688981': [120, 122.58, 119.11, 119.72, 37037915, 4478152472]}
    qq = {'sh688981': ['20261216161455', '119.72', '37037915', '119.72/37037915/4478152472', '', '']}
    tables = build_market({'rank': {'rows': rank}, 'tdx20261216': {'rows': tdx},
                           'quotes': {'rows': qq}}, pd.DataFrame(), DAY)
    checks = tables['checks'].set_index('code')
    assert checks.loc['sh600000', 'volume_within_precision'] and checks.loc['sh600000', 'amount_within_precision']
    assert not checks.loc['sz000001', 'volume_within_precision']
    assert not checks.loc['sz000001', 'amount_within_precision']
    assert not checks.loc['sz000001', 'rank_tdx_close_match']
    assert tables['quotes'].query("code == 'sh688981'").volume_shares.tolist() == [37037915] * 3


def test_stale_and_failed_sources_do_not_compare():
    old = {'sh600000': ['20261215161456', '10.40', '441482', '10.40/441482/457278330', '', '']}
    probe = {'rank': {'rows': {'sh600000': RANK}}, 'quotes': {'rows': old},
             'tdx20261216': {'status': 503, 'rows': {'sh600000': BAR}}}
    tables = build_market(probe, pd.DataFrame([dict(MARKET, trade_date='2026-12-15')]), DAY)
    check = tables['checks'].iloc[0]
    assert check.market_status == 'wrong_day' and check.rank_status == 'batch_date_conflict'
    assert pd.isna(check.tdx_status) and pd.isna(check.flow_comparison)
    assert tables['flows'].net_main_yuan.isna().all()
    assert all(df.empty for df in build_market({}, pd.DataFrame(), DAY).values())
    with pytest.raises(ValueError):
        build_market({}, pd.DataFrame(), '20261216')
    with pytest.raises(ValueError):
        build_market({}, pd.DataFrame([dict(MARKET, code='sz600000')]), DAY)
