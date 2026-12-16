import pandas as pd
import pytest

from ashare.quality_archive import normalize


def test_visible_dates_and_units():
    source = pd.DataFrame([
        ['sh.600000', '2025-12-31', '2026-04-10', '0.1234'],
        ['sh.600000', '2025-12-31', '2026-12-11', ''],
        ['sh.600000', '2025-12-31', '2026-12-12', '1'],
        ['sh.600000', '2025-12-31', '', '2'],
        ['sh.600000', '2026-03-31', '2026-03-31', '3'],
        ['sh.600000', '2026-03-31', '2026-02-28', '4'],
        ['sz.300001', '2026-03-31', '2026-04-18', '5'],
    ], columns=['code', 'statDate', 'pubDate', 'roeAvg'])
    rows = normalize(source, {'sh.600000'}, {'roeAvg': 'roe'})
    assert rows.code.tolist() == ['sh600000', 'sh600000']
    assert rows.published.tolist() == [pd.Timestamp('2026-04-10'), pd.Timestamp('2026-12-11')]
    assert rows.roe.iloc[0] == 0.1234
    assert pd.isna(rows.roe.iloc[1])


def test_same_day_conflicting_revisions():
    source = pd.DataFrame({'code': 'sz.000001', 'statDate': '2022-12-31',
                           'pubDate': '2023-03-10', 'netProfit': ['10', '10', '12']})
    assert len(normalize(source.iloc[:2], {'sz.000001'}, {'netProfit': 'net_profit'})) == 1
    with pytest.raises(ValueError, match='同一披露日'):
        normalize(source, {'sz.000001'}, {'netProfit': 'net_profit'})
