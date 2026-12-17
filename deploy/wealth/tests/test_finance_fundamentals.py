from datetime import date

import pandas as pd
import pytest

from ashare import finance_fundamentals as ff, quality_archive


def raw(fields, *records):
    return pd.DataFrame(records, columns=['code', 'statDate', 'pubDate', *fields], dtype=str)


def profit(value='120', period='2025-12-31', published='2026-04-15'):
    values = {'roeAvg': '0.12', 'netProfit': value}
    return ['sh.600000', period, published, *(values.get(k, '') for k in quality_archive.PROFIT)]


def reports(*rows):
    return ff.snapshot(raw(quality_archive.PROFIT, *rows), raw(quality_archive.CASH), raw(quality_archive.BALANCE))


def test_snapshot_is_not_known_on_original_publication_or_observation_day():
    h = ff.append_snapshot(None, reports(profit()), '2026-05-10', 'one')
    for day in ('2026-04-15', '2026-04-16', '2026-05-10'):
        assert ff.as_of(h, day).empty
    assert ff.as_of(h, date(2026, 5, 11)).net_profit.tolist() == [120]
    assert ff.as_of(h, '2027-04-15').roe.tolist() == [0.12]
    assert ff.as_of(h, '2027-04-16').empty
    with pytest.raises(ValueError, match='早于披露日'):
        ff.append_snapshot(None, reports(profit()), '2026-04-14', 'impossible')


def test_same_publication_corrected_later_does_not_rewrite_the_past():
    first = ff.append_snapshot(None, reports(profit()), '2026-04-15', 'one')
    same = ff.append_snapshot(first, reports(profit()), '2026-04-16', 'recheck')
    pd.testing.assert_frame_equal(first, same)
    amended = ff.append_snapshot(same, reports(profit('-8')), '2026-05-01', 'two')
    assert amended.revision.tolist() == [1, 2]
    assert ff.as_of(amended, '2026-05-01').snapshot_id.tolist() == ['one']
    assert ff.as_of(amended, '2026-05-02').net_profit.tolist() == [-8]
    assert ff.as_of(amended, '2026-04-20').net_profit.tolist() == [120]
    with pytest.raises(ValueError, match='倒填'):
        ff.append_snapshot(amended, reports(profit('1')), '2026-04-30', 'late')


def test_late_annual_correction_cannot_displace_new_quarter():
    rows = reports(profit(), profit('30', '2026-03-31'))
    h = ff.append_snapshot(None, rows, '2026-04-15', 'one')
    h = ff.append_snapshot(h, reports(profit('100', published='2026-05-01')), '2026-05-01', 'two')
    assert ff.history_as_of(h, '2026-05-02').net_profit.tolist() == [100, 30]
    assert ff.as_of(h, '2026-05-02').net_profit.tolist() == [30]
    assert ff.as_of(h, '2026-05-01', annual=True).net_profit.tolist() == [120]
    assert ff.as_of(h, '2026-05-02', annual=True).net_profit.tolist() == [100]


def test_conflict_rejected_at_source_and_on_same_observation_day():
    assert len(reports(profit(), profit())) == 1
    with pytest.raises(ValueError, match='同披露日冲突'):
        reports(profit(), profit('0'))
    h = ff.append_snapshot(None, reports(profit()), '2026-04-15', 'one')
    with pytest.raises(ValueError, match='观察日.*冲突'):
        ff.append_snapshot(h, reports(profit('0')), '2026-04-15', 'two')


def test_cash_and_debt_require_exact_code_period_publication_and_never_fill_missing_values():
    key = profit()[:3]
    cash = raw(quality_archive.CASH, [*key, '0', '', '-0.2'],
               ['sz.000001', *key[1:], '1', '2', '3'])
    debt = raw(quality_archive.BALANCE, [*key[:2], '2026-04-16', '0.8', '1', '1', '0'])
    rows = ff.snapshot(raw(quality_archive.PROFIT, profit(), profit('30', '2026-03-31')), cash, debt)
    assert rows.cash_matched.tolist() == [True, False]
    assert rows.cfo_to_revenue.iloc[0] == 0 and pd.isna(rows.cfo_to_revenue.iloc[1])
    assert rows.cfo_to_profit.isna().all() and rows.debt_ratio.isna().all()
    assert rows.cfo_to_total_revenue.iloc[0] == -0.2


@pytest.mark.parametrize('row', [profit('inf'), profit(period='2026-02-28'), profit(published='2025-12-31')])
def test_invalid_report_rejected(row):
    with pytest.raises(ValueError):
        reports(row)
