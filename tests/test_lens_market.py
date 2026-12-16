import json

import numpy as np
import pytest

from ashare import horizons, lens_market


def snapshot(pcts, above=6):
    rows = {str(i): ['股票', '甲' if i < 3 else '乙', x] for i, x in enumerate(pcts)}
    return {'rows': rows, 'width': {'n': 10, 'above20': above}}


def tables(result):
    return {x['title']: x['rows'] for x in result['tables']}


@pytest.mark.parametrize('pcts,above,label', [
    ([1, 1, 1, -1, -1], 5, '强势扩散'), ([1, 1, 1, -1, -1], 4, '弱势反弹'),
    ([1, 1, -1, -1, -1], 5, '强势回落'), ([1, 1, -1, -1, -1], 4, '弱势普跌'),
    ([1, -1], 5, '强势分化'), ([1, -1], 4, '弱势整理')])
def test_state_boundaries(pcts, above, label):
    data = {'dates': ['a'], 'market': {'a': snapshot(pcts, above)}}
    assert lens_market.build(data, {'day': 'a'})['title'] == label


def test_mature_comparisons_and_date_cutoff():
    dates = list('abcdef')
    market = {d: snapshot([p]) for d, p in zip(dates, [1, -2, 3, 4, 5, -99])}
    out = lens_market.build({'dates': dates, 'market': market}, {'day': 'e'})
    assert out == lens_market.build({'dates': dates[:-1], 'market': market}, {'day': 'e'})
    comp = tables(out)['历史同类环境后的市场涨跌']
    assert comp[0][:4] == ['后1日', '同类环境', 3, '+2.33%']
    assert comp[1][:4] == ['后1日', '全部可比日', 4, '+2.50%']
    assert comp[2][:4] == ['后3日', '同类环境', 1, '+4.98%']
    assert comp[3][2] == 2
    assert dict(out['metrics'])['可核连续日'] == '3 个交易日'
    json.dumps(out, allow_nan=False)


def test_gaps_do_not_bridge_or_impute():
    data = {'dates': list('abcd'), 'market': {'a': snapshot([1]), 'c': snapshot([1]), 'd': snapshot([1])}}
    out = lens_market.build(data, {'day': 'd'})
    assert dict(out['metrics'])['可核连续日'] == '2 个交易日'
    assert dict(out['metrics'])['近5日市场日波动'] == '—'
    one, _, three, _ = tables(out)['历史同类环境后的市场涨跌']
    assert (one[2], three[2], three[3]) == (1, 0, '—')
    assert tables(out)['量价与强弱风格'][0][2] == '—'
    data['market']['d']['width'] = {}
    out = lens_market.build(data, {'day': 'd'})
    assert out['title'] == '均线宽度待核'
    assert tables(out)['历史同类环境后的市场涨跌'][0][2] == '—'
    assert lens_market.build(data, {'day': 'b'})['title'] == '市场环境待核'


def test_rotation_distribution_and_style_use_observed_pairs():
    data = {'dates': ['a', 'b'], 'market': {'a': snapshot([2, 2, 2, -2, -2, -2]),
                                           'b': snapshot([-3, -1, 0, 3, 1, 2])},
            'changes': {'a': {'0': [None]*7 + [1]}, 'b': {'0': [None]*6 + [2, -1]}}}
    out = tables(lens_market.build(data, {'day': 'b'}))
    assert [row[1] for row in out['收盘涨跌分布']] == [1, 1, 1, 2, 1]
    assert out['行业领涨与轮动'][0] == ['乙', 3, '-2.00%', '+2.00%', 2, 1]
    assert out['量价与强弱风格'][2] == ['前期上涨', 1, '-3.00%']


def bar_data(close, factors=None):
    close = np.array(close, dtype=float).T
    days = [f'{i:03}' for i in range(len(close))]
    codes = [f'sh60{i:04}' for i in range(close.shape[1])]
    grid = np.stack([close] * 4 + [np.ones_like(close), np.ones_like(close), close])
    if factors is not None:
        grid[5] = np.array(factors).T
    grid[:, ~np.isfinite(close)] = np.nan
    return dict(dates=days, market={}, candles=horizons._candles(grid, codes), candleDays=days)


def test_reconstructed_groups_paired_to_same_day_and_cutoff():
    a = [100] * 20 + [110, 60.5, 10]
    b = [110] * 19 + [100, 105, 94.5, 300]
    data = bar_data([a, b], [[1] * 21 + [2, 2], [1] * 23])
    desk = {'day': '021', 'stocks': dict.fromkeys(data['candles'])}
    out = lens_market.build(data, desk)
    # 当日虽无快照，复权后的趋势组涨 10%、反转组跌 10%，两组的同日基准均为零。
    assert out['title'] == '市场环境待核'
    rows = tables(out)['日线重建 · 各环境下的方法观察']
    assert ['强势扩散', '趋势延续', '后1日', 1, 1, '+10.00%', '+0.00%', '+10.00'] in rows
    reversal = next(r for r in rows if r[:3] == ['强势扩散', '短跌转涨', '后1日'])
    assert reversal[3:] == [1, 1, '-10.00%', '+0.00%', '-10.00']
    assert all(row[3] == 0 for row in rows if row[2] == '后3日')
    truncated = bar_data([a[:-1], b[:-1]], [[1] * 21 + [2], [1] * 22])
    assert lens_market.build(truncated, desk) == out
    json.dumps(out, allow_nan=False)


def test_bar_extremes_direction_and_gap():
    a = [100] * 90 + [110, 80]
    data = bar_data([a, [100] * 88 + [np.nan, 105, 160, 200]])
    out = lens_market.build(data, {'day': '091', 'stocks': dict.fromkeys(data['candles'])})
    before, high, low = tables(out)['日线重建 · 最近五日环境'][-3:]
    assert before[2] == high[2] == low[2] == 1
    assert before[-1] == '0.00%（常态）'
    assert high[4:6] == ['1 / 0', '1 / 0']
    assert low[4:6] == ['0 / 1', '0 / 1']
    assert high[-2:] == ['上行 +10.00%', '4.47%（极高）']
    assert low[-2].startswith('下行')
