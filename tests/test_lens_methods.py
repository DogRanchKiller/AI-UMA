import json
from types import SimpleNamespace

import pytest

from ashare import lens_methods as lens


def test_stock_fees_lots_t1_and_locked_exit():
    days = ['2026-12-07', '2026-12-08', '2026-12-09', '2026-12-10']
    code = 'sh600001'
    quotes = {(day, code): SimpleNamespace(open=op, preclose=pre, close=close)
              for day, op, pre, close in zip(days[1:], [10., 9., 10.], [10., 10., 9.], [10., 9., 10.])}
    assert lens._stock_trade(days[:2], 0, code, quotes, 1) == ('待结算', None)
    assert lens._stock_trade(days[:3], 0, code, quotes, 1) == ('待结算', None)
    # 2 万元含费只够 1900 股，平价卖出仍有双边费用 5.19 + 14.69 元。
    state, net = lens._stock_trade(days, 0, code, quotes, 1)
    assert state == '已结算' and net == pytest.approx(-.0994)
    quotes[days[1], code].open = 11.
    assert lens._stock_trade(days, 0, code, quotes, 1) == ('买不进', 0.)
    quotes.pop((days[1], code))
    assert lens._stock_trade(days, 0, code, quotes, 1) == ('路径缺数', None)


def test_dividends_only_for_record_date_holder_and_no_locked_buy():
    rows = [['2026-12-07', 5], ['2026-12-08', 5], ['2026-12-09', 4.9], ['2026-12-10', 4.9]]
    dist = [['2026-12-08', '2026-12-09', '2026-12-10', .1]]
    # 3900 份 × 每份 0.1 元补平除息价差，只扣买入佣金 5.85 元。
    assert lens._fund_run(rows, dist, 1) == [1, 0, '-0.03%', '-0.03%']
    rows[1][1] = 5.5
    assert lens._fund_run(rows, dist, 1) == [0, 1, '+0.00%', '+0.00%']


def test_report_uses_signal_day_universe_and_visible_disclosures(tmp_path, monkeypatch):
    monkeypatch.setattr(lens.paths, 'DATA', tmp_path)
    archive = tmp_path / 'research' / 'd1-3m-20261211'
    code = 'sh600001'
    day = '2026-12-07'
    files = {'news/2026-12-07-0.json': {code: {'rows': [{'day': day, 'title': '回购进展公告'}]}},
             'news/2026-12-08-0.json': {'sh600002': {'rows': []}},
             f'reports/{code}.json': [dict(period='2026-06-30', published='2026-08-01', profit=10, yoy=-5),
                                      dict(period='2026-09-30', published='2026-12-08', profit=100, yoy=900)],
             f'bao/{code}.json': [dict(code='sh.600001', date=day, isST='0', peTTM='12', pbMRQ='1')]}
    for name, value in files.items():
        target = archive / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(value), encoding='utf-8')
    studies = lens._cohorts({}, day)
    assert studies['盈利成长'] == {day: {code: False}}
    assert studies['公告事件'] == studies['低估值'] == {day: {code: True}}
    result = lens.build({}, dict(day=day, study={'end': '2026-12-08', 'methods': [{}]}))
    assert not result['tables'][1]['rows']
    for table in result['tables']:
        assert all(len(row) == len(table['columns']) for row in table['rows'])
    json.dumps(result, allow_nan=False)


def test_cash_in_comparison_and_pending_at_right_edge(tmp_path, monkeypatch):
    import pandas as pd

    monkeypatch.setattr(lens.paths, 'DATA', tmp_path)
    day, entry, exit_day = '2026-12-07', '2026-12-08', '2026-12-09'
    a, b = 'sh600001', 'sh600002'
    bars = [[entry, a, 11, 11, 10, 100], [entry, b, 10, 10, 10, 100],
            [exit_day, b, 10, 10, 10, 100]]
    frame = pd.DataFrame(bars, columns=['date', 'code', 'open', 'close', 'preclose', 'volume'])
    frame.to_csv(tmp_path / 'bars.csv.gz', index=False)
    cohorts = {'首板名单': {day: {a: True, b: False}, exit_day: {b: True}}}
    row = lens._cohort_rows(cohorts, exit_day)[0]
    assert row[:8] == ['首板名单', 2, 1, 0, 1, 1, '+0.00%', '-0.05%']


def test_paths_use_previous_close_and_defer_locked_sales():
    # 股价以分计，初始本金 2 万元。首日开盘 10 元，按涨停价 11 元预留买 1800 股。
    bars = [(1000, 960, 960, 1100, 900), (864, 864, 864, 1056, 864),
            (900, 900, 900, 950, 778)] + [(900, 900, 900, 990, 810)] * 3
    fee = lens.decision_auto.fees
    net, dd, fills = lens._run_path('ATR 波动止损', bars, 1000, 20, fee)
    # 第一天收盘刚好碰两倍 ATR，第二天跌停开盘，第三天开盘才卖。
    expected = (-100 * 1800 - fee(1000 * 1800) - fee(900 * 1800, True)) / 20000
    assert net == pytest.approx(expected)
    assert dd < net and fills == 2
    assert lens._run_path('空仓', bars, 1000, 20, fee) == (0., 0., 0)
    assert lens._run_path('回踩确认', bars, 1000, 20, fee) == (0., 0., 0)
    locked = [(810, 810, 810, 990, 810)]
    assert lens._run_path('一次建仓', bars[:5] + locked, 1000, 20, fee) is None


def test_paths_adjust_once_after_confirmation():
    fee = lens.decision_auto.fees
    bars = [(1000, 999, 1050, 1100, 900), (1050, 1040, 1050, 1155, 945),
            (1040, 990, 990, 1155, 945), (960, 950, 960, 1089, 891),
            (1000, 995, 1000, 1056, 864), (1010, 1000, 1010, 1100, 900)]
    for mode in ('定时分批', '顺势加仓', '分批减仓'):
        assert lens._run_path(mode, bars, 1000, 20, fee)[2] == 3
    # 首日确认回踩，第二日 10.50 元买，不能回填为第一天 10 元。
    qty = 1700
    expected = ((1010 - 1050) * qty - fee(1050 * qty) - fee(1010 * qty, True)) / 20000
    assert lens._run_path('回踩确认', bars, 1000, 20, fee)[0] == pytest.approx(expected)
    assert lens._run_path('移动退出', bars, 1000, 20, fee)[0] < lens._run_path('时间退出', bars, 1000, 20, fee)[0]


def test_same_sample_and_asof_cutoff(tmp_path, monkeypatch):
    import pandas as pd

    monkeypatch.setattr(lens.paths, 'DATA', tmp_path)
    days = pd.bdate_range('2026-11-02', periods=21).strftime('%Y-%m-%d').tolist()
    code = 'sh600001'
    bars = pd.DataFrame([[d, code, 10, 10.1, 9.9, 10, 10, 100] for d in days], columns=
                        ['date', 'code', 'open', 'high', 'low', 'close', 'preclose', 'volume'])
    bars.to_csv(tmp_path / 'bars.csv.gz', index=False)
    picks = pd.DataFrame([[days[13], code, '甲股', 'first'], [days[13], code, '甲股', 'breakout'],
                          [days[-1], code, '甲股', 'first']], columns=['date', 'code', 'name', 'list'])
    picks.to_csv(tmp_path / 'picks.csv', index=False)
    assert all(r[2] == 0 for r in lens._path_table(days[18])['rows'])
    table = lens._path_table(days[-1])
    assert len(table['rows']) == 9 and all(r[2] == 1 for r in table['rows'])
    assert '去重 2 笔' in table['note'] and '观察期未满 1 笔' in table['note']
    assert table['rows'][0][5] == '+0.00' and table['rows'][-1][3] == 0
