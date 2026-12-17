"""只用内存样例核对来源隔离、单位、未知值及批次边界。"""
import pandas as pd
import pytest

from ashare import finance_compare as compare


@pytest.fixture
def tables():
    common = dict(day='2026-12-16', source_day='2026-12-16', input_count=1, status='ok')
    quotes = pd.DataFrame([
        dict(common, source='market', code='sh600000', name='浦发银行', close=10.4, amount_yuan=500),
        dict(common, source='market', code='sz000001', name='平安银行', close=10.05, amount_yuan=800),
        dict(common, source='tencent_rank', code='sh600000', name='浦发银行', close=10.5, amount_yuan=600),
    ])
    flows = pd.DataFrame([
        dict(common, source='tencent_rank', code='sh600000', reported_net_yuan=250, net_main_yuan=250),
        dict(common, source='sina', code='sz000001', reported_net_yuan=-900, net_main_yuan=None, status='exceeds_amount'),
        dict(common, source='sina', code='sh600000', reported_net_yuan=None, net_main_yuan=None, status='missing'),
    ])
    return dict(quotes=quotes, flows=flows)


def test_compare_uses_original_source_by_code_and_keeps_missing(tables):
    silver = compare._silver(tables)
    values = compare._calculate(silver)
    assert values.loc['sh600000', ['limit', 'dip', 'cut']].tolist() == [11.44, 10.09, 10.06]
    assert pd.isna(values.at['sh600000', 'ratio'])
    assert values.at['sz000001', 'ratio'] == -1.125
    assert values.at['sz000001', 'limit'] == 11.06
    assert compare._changes(silver.net_main, silver.usable) == ['sz000001']


def test_missing_column_or_missing_sina_row_cannot_borrow_another_source(tables):
    flows = tables['flows']
    tables['flows'] = flows.drop(columns='reported_net_yuan')
    with pytest.raises(KeyError, match='reported_net_yuan'):
        compare._silver(tables)
    tables['flows'] = flows.iloc[:2]
    with pytest.raises(ValueError, match='代码集合'):
        compare._silver(tables)


@pytest.mark.parametrize('field, value', [('source_day', None), ('day', '2026-12-15'), ('input_count', 2)])
def test_no_cross_day_or_collapsed_duplicates(tables, field, value):
    tables['quotes'].loc[0, field] = value
    with pytest.raises(ValueError, match='来源日期或原始行数'):
        compare._silver(tables)


def test_filter_is_by_name_not_just_market_code(tables):
    tables['quotes'].loc[1, 'name'] = '*ST样例'
    assert compare._calculate(compare._silver(tables)).index.tolist() == ['sh600000']
