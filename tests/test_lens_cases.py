import json

import numpy as np

from ashare import horizons, lens_cases, paths
from helpers import trading_days


def test_cases_show_dated_evidence_and_matched_peer(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    days = trading_days(30)
    winner, peer, other, failed, gap, st = [f'sh60000{i}' for i in range(1, 7)]
    prices = {winner: [10.] * 25 + [10.1, 10.5, 11, 11.5, 13],
              peer: [10.] * 25 + [10.1, 10.1, 10, 10, 10],
              other: [10.] * 30, failed: [10.] * 25 + [10.4, 10, 9, 9, 8],
              gap: [10.] * 26 + [None, 12, 13, 14], st: [10.] * 29 + [12]}
    start = days[25]
    market = {start: dict(rows={c: ['ST甲' if c == st else '甲', '乙业' if c == other else '甲业',
                                    1, 10, None, 20000 if c == winner else 0, False] for c in prices},
                          fallback=0, flow='东财', complete=True, lists={failed: '突破'})}
    data = dict(dates=days, price=prices, market=market)
    desk = dict(day=days[28], stocks={winner: dict(industry='后来的行业')})
    # 同日快照到第 28 日的三天窗口，不能以末日高价、后一天行业或持仓解读。
    data['price'][winner][28] = 11.5
    result = lens_cases.build(data, desk)
    table = result['tables'][1]
    records = [dict(zip(table['columns'], r)) for r in table['rows'] if r[1] == 3]
    assert {r['类型'] for r in records} == {'大涨', '持续走强', '突破成功', '突破失败', '严重回撤', '四榜漏选'}
    match = next(r for r in records if r['类型'] == '大涨')
    assert (match['案例代码'], match['对照代码'], match['对照涨跌']) == (winner, peer, '-0.99%')
    assert gap not in result['byCode'] and st not in result['byCode']
    details = result['byCode'][winner]['tables'][0]
    row = next(dict(zip(details['columns'], r)) for r in details['rows'] if r[3] == 3)
    assert (row['起点行业'], row['起点收盘资金'], row['起点四榜']) == ('甲业', '东财 +2.0 万元', '榜外')
    assert row['起点比前20日收盘高点'] == '+1.00%'
    json.dumps(result, allow_nan=False)
    data['price'][winner][-1] = 900
    assert result == lens_cases.build(data, desk)

    # 名单或行业未经核实，不填“未入榜”，也不使用最新行业配对。
    market[start].update(complete=False, fallback=1, flow='')
    unknown = lens_cases.build(data, desk)
    assert all(r[0] != '四榜漏选' and r[-2] == '无匹配' for r in unknown['tables'][1]['rows'])
    assert all(r[-1] == '待核' for r in unknown['tables'][0]['rows'])
    assert all(r[4] == '缺资料' and r[8] == '缺资料' for r in unknown['byCode'][winner]['tables'][0]['rows'])


def test_long_window_adjustment_gap_volume_and_archive_membership(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    days = trading_days(70)
    codes = ['sz000001', 'sz000002', 'sz000003']
    grid = np.ones((7, len(days), len(codes)))
    grid[:4] *= 10
    grid[:4, 20:, 0] = 5
    grid[5, 20:, 0] = 2
    grid[:4, -1, 0] = 6.5
    grid[4] *= 100
    grid[4, 9] = 200
    grid[:, 40, 1] = np.nan
    theme = tmp_path / 'themes'
    theme.mkdir()
    (theme / f'{days[9]}.csv').write_text('code,name\nsz000001,甲\nsz000002,乙\nsz000003,ST丙\n', encoding='utf-8')
    data = dict(candles=horizons._candles(grid, codes), candleDays=days, market={})
    result = lens_cases.build(data, dict(day=days[-1]))
    long_window = result['tables'][0]['rows'][-1]
    assert long_window[:7] == ['60 日', 1, 0, 1, '+30.00%', 0, 0]
    assert long_window[7:] == [1, 0, 0, 0, 0, '待核']
    assert set(result['byCode']) == {codes[0]}
    details = result['byCode'][codes[0]]['tables'][0]
    row = dict(zip(details['columns'], details['rows'][0]))
    assert (row['起点量/前5日均量'], row['最大回撤'], row['起点四榜']) == ('2.00 倍', '+0.00%', '名单待核')


def test_no_history_is_explicit(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    result = lens_cases.build(dict(dates=[], price={}, market={}), dict(day='2026-12-11'))
    assert result['title'] == '尚无可核的到期案例'
    assert len(result['tables'][0]['rows']) == 5
    assert not result['byCode']
