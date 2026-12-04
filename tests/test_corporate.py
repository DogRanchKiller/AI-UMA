"""公司行为记录的读取契约，以及与回测账本的对接。"""
from __future__ import annotations

import pandas as pd
import pytest

from ashare import backtest as bt
from ashare import corporate as cp

ROW = {
    'code': 'sz.002810', 'dividPreNoticeDate': '', 'dividAgmPumDate': '2021-04-08',
    'dividPlanAnnounceDate': '2021-03-17', 'dividPlanDate': '2021-05-27',
    'dividRegistDate': '2021-06-01', 'dividOperateDate': '2021-06-02',
    'dividPayDate': '', 'dividStockMarketDate': '2021-06-02',
    'dividCashPsBeforeTax': '', 'dividCashPsAfterTax': '',
    'dividStocksPs': '0.000000', 'dividCashStock': '10转7',
    'dividReserveToStockPs': '0.700000',
}


def write(directory, name, rows):
    frame = pd.DataFrame(rows)[list(cp.FIELDS)]
    frame.to_csv(directory / name, index=False, encoding='utf-8', lineterminator='\n')


def test_missing_directory_returns_empty_frame(tmp_path):
    frame = cp.load_actions(tmp_path / 'nope')
    assert frame.empty
    assert list(frame.columns) == list(cp.FIELDS)


def test_reads_fragments_as_raw_strings_and_dedupes(tmp_path):
    write(tmp_path, 'a.csv', [ROW])
    write(tmp_path, 'b.csv', [ROW, {**ROW, 'code': 'sh.600000', 'dividOperateDate': '2022-07-14'}])

    frame = cp.load_actions(tmp_path)

    assert len(frame) == 2
    assert set(frame['code']) == {'sz.002810', 'sh.600000'}
    # 原始串必须原样保留：回测不允许把空值当成 NaN 或把数值重新格式化
    assert frame.loc[frame['code'] == 'sz.002810', 'dividCashPsBeforeTax'].iat[0] == ''
    assert frame.loc[frame['code'] == 'sz.002810', 'dividReserveToStockPs'].iat[0] == '0.700000'
    assert all(isinstance(v, str) for v in frame.iloc[0])


def test_missing_field_is_rejected(tmp_path):
    frame = pd.DataFrame([ROW])[list(cp.FIELDS)].drop(columns=['dividPayDate'])
    frame.to_csv(tmp_path / 'a.csv', index=False, encoding='utf-8', lineterminator='\n')

    with pytest.raises(ValueError, match='缺少字段'):
        cp.load_actions(tmp_path)


def test_loaded_row_settles_a_crossing_position():
    event = bt._event_index(pd.DataFrame([ROW]))[ (pd.Timestamp('2021-06-02'), 'sz002810') ][0]

    # 10 转 7：前收 10.00，除权参考价 10/1.7，累计因子由 1.0 跳到 1.7
    cash, shares, pay, listing = bt._terms(
        event, 'sz002810', pd.Timestamp('2021-06-02'), pd.Timestamp('2021-06-01'),
        10.0, 1.0, 1.7,
    )

    assert cash == 0
    assert float(shares) == pytest.approx(0.7)
    assert pay is None
    assert listing == pd.Timestamp('2021-06-02')


def test_plan_mismatch_still_blocks_valuation():
    bad = {**ROW, 'dividStocksPs': '0.800000'}
    event = bt._event_index(pd.DataFrame([bad]))[(pd.Timestamp('2021-06-02'), 'sz002810')][0]

    with pytest.raises(ValueError, match='拒绝估值'):
        bt._terms(event, 'sz002810', pd.Timestamp('2021-06-02'), pd.Timestamp('2021-06-01'),
                  10.0, 1.0, 1.7)


def _cash_event(field, plan):
    row = {**ROW, 'code': 'sz.000507', 'dividOperateDate': '2021-06-29',
           'dividRegistDate': '2021-06-28', 'dividPlanDate': '2021-06-22',
           'dividPayDate': '2021-06-29', 'dividStockMarketDate': '',
           'dividStocksPs': '0.000000', 'dividReserveToStockPs': '',
           'dividCashPsBeforeTax': field, 'dividCashStock': plan}
    return bt._event_index(pd.DataFrame([row])[list(cp.FIELDS)])[(pd.Timestamp('2021-06-29'), 'sz000507')][0]


def test_field_rounded_to_its_own_precision_is_accepted():
    """实测 sz000507 2021-06-29：方案 10派0.605094元，字段按 6 位小数给出 0.060509。"""
    event = _cash_event('0.060509', '10派0.605094元（含税，扣税后0.544585或0.605094元）')
    prev = 5.0
    cash, shares, _, _ = bt._terms(event, 'sz000507', pd.Timestamp('2021-06-29'),
                                   pd.Timestamp('2021-06-28'), prev, 1.0, prev / (prev - 0.0605094))
    assert str(cash) == '0.0605094' and shares == 0


@pytest.mark.parametrize('field', ['0.060510', '0.06051', '0.0605', '0.060508', '0.1'])
def test_field_beyond_rounding_is_still_rejected(field):
    event = _cash_event(field, '10派0.605094元')
    with pytest.raises(ValueError, match='每股字段与公告方案不一致'):
        bt._terms(event, 'sz000507', pd.Timestamp('2021-06-29'), pd.Timestamp('2021-06-28'),
                  5.0, 1.0, 5.0 / (5.0 - 0.0605094))


def test_conflicting_duplicates_are_settled_by_the_factor():
    """实测 sh600989 2021-05-20 返回两条口径（10派3.2091元 / 10派2.6472元），只能靠因子定案。"""
    other = {**ROW, 'code': 'sh.600989', 'dividOperateDate': '2021-05-20',
             'dividRegistDate': '2021-05-19', 'dividPlanDate': '2021-05-12',
             'dividPayDate': '2021-05-20', 'dividStockMarketDate': '',
             'dividStocksPs': '0.000000', 'dividReserveToStockPs': '0.000000',
             'dividCashPsBeforeTax': '0.32091', 'dividCashStock': '10派3.2091元（含税，扣税后2.8882或3.2091元）'}
    wrong = {**other, 'dividCashPsBeforeTax': '0.26472', 'dividCashStock': '10派2.6472元（含税，扣税后2.3825或2.6472元）'}
    rows = pd.DataFrame([other, wrong])[list(cp.FIELDS)]
    candidates = bt._event_index(rows)[(pd.Timestamp('2021-05-20'), 'sh600989')]

    cash, shares, _, _ = bt._pick_terms(candidates, 'sh600989', pd.Timestamp('2021-05-20'),
                                        pd.Timestamp('2021-05-19'), 20.0, 1.0, 20.0 / (20.0 - 0.32091))
    assert float(cash) == pytest.approx(0.32091)

    with pytest.raises(ValueError, match='拒绝估值'):
        bt._pick_terms(candidates, 'sh600989', pd.Timestamp('2021-05-20'),
                       pd.Timestamp('2021-05-19'), 20.0, 1.0, 1.5)
    with pytest.raises(ValueError, match='拒绝估值'):
        bt._pick_terms([], 'sh600989', pd.Timestamp('2021-05-20'),
                       pd.Timestamp('2021-05-19'), 20.0, 1.0, 1.0)


def test_two_candidates_that_both_reconcile_are_rejected_as_ambiguous():
    """10派2元 与 10派2.0元 措辞不同、条款相同：都与因子吻合，因而不能选一条。"""
    first = {**ROW, 'dividCashPsBeforeTax': '0.2', 'dividCashStock': '10派2元',
             'dividPayDate': '2021-06-02', 'dividStocksPs': '0.000000', 'dividReserveToStockPs': ''}
    second = {**first, 'dividCashStock': '10派2.0元'}
    candidates = bt._event_index(pd.DataFrame([first, second])[list(cp.FIELDS)])

    with pytest.raises(ValueError, match='条款不能唯一确定'):
        bt._pick_terms(candidates[(pd.Timestamp('2021-06-02'), 'sz002810')], 'sz002810',
                       pd.Timestamp('2021-06-02'), pd.Timestamp('2021-06-01'), 20.0, 1.0, 20.0 / 19.8)


def _ledger_case(mismatch, reserve_ps='0.800000'):
    """10转7 但每股字段写成 0.8：条款对不上，只有因子 1.0→1.7 可信。"""
    days = pd.to_datetime(['2021-06-01', '2021-06-02'])
    factor = pd.DataFrame({'sz002810': [1.0, 1.7]}, index=days)
    close = pd.DataFrame({'sz002810': [10.0, 10.0 / 1.7]}, index=days)
    mats = {'adj_factor': factor, 'close': close}
    changed = pd.DataFrame({'sz002810': [False, True]}, index=days)
    ledger = bt._Entitlements(pd.DataFrame([{**ROW, 'dividReserveToStockPs': reserve_ps}])[list(cp.FIELDS)], mismatch)
    return ledger, days, mats, changed


def test_mismatch_raises_by_default():
    ledger, days, mats, changed = _ledger_case('raise')
    with pytest.raises(ValueError, match='拒绝估值'):
        ledger.at_open(days[1], days[0], mats, changed, {'sz002810': 1000.0})


def test_mismatch_factor_mode_keeps_value_and_logs_event():
    ledger, days, mats, changed = _ledger_case('factor')
    shares = {'sz002810': 1000.0}
    ledger.at_open(days[1], days[0], mats, changed, shares)
    assert shares['sz002810'] == pytest.approx(1700.0)
    assert ledger.applied == 0
    assert len(ledger.fallbacks) == 1
    entry = ledger.fallbacks[0]
    assert entry['code'] == 'sz002810' and entry['factor_ratio'] == pytest.approx(1.7)
    assert '拒绝估值' in entry['reason']


def test_factor_mode_still_settles_matching_terms_normally():
    ledger, days, mats, changed = _ledger_case('factor', reserve_ps='0.700000')
    shares = {'sz002810': 1000.0}
    ledger.at_open(days[1], days[0], mats, changed, shares)
    assert ledger.applied == 1 and ledger.fallbacks == []
    assert shares['sz002810'] == pytest.approx(1700.0)  # 上市日即除权日，股份当日到账


def test_factor_mode_uses_last_visible_factor_across_suspension():
    days = pd.to_datetime(['2021-05-31', '2021-06-01', '2021-06-02'])
    factor = pd.DataFrame({'sz002810': [1.0, float('nan'), 2.0]}, index=days)
    close = pd.DataFrame({'sz002810': [10.0, float('nan'), 5.0]}, index=days)
    changed = pd.DataFrame({'sz002810': [False, False, True]}, index=days)
    ledger = bt._Entitlements(pd.DataFrame(columns=list(cp.FIELDS)), 'factor')
    shares = {'sz002810': 100.0}
    ledger.at_open(days[2], days[1], {'adj_factor': factor, 'close': close}, changed, shares)
    assert shares['sz002810'] == pytest.approx(200.0)
    assert ledger.fallbacks[0]['factor_ratio'] == pytest.approx(2.0)


def test_unknown_mismatch_mode_is_rejected():
    with pytest.raises(ValueError, match='corporate_mismatch'):
        bt._Entitlements(pd.DataFrame(columns=list(cp.FIELDS)), 'skip')
