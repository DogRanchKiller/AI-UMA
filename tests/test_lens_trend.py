import csv
import json

import numpy as np
import pandas as pd

from ashare import horizons, lens_trend, paths


CODE = 'sh600000'


def _inputs(values, *, day_index=-1, factor=None, gap=None):
    close = np.asarray(values, dtype=float)
    dates = pd.bdate_range('2025-01-01', periods=len(close)).strftime('%Y-%m-%d').tolist()
    day = dates[day_index]
    grid = np.stack([close, close+.2, close-.2, close, np.arange(len(close))+100,
                     np.ones(len(close)) if factor is None else factor, close])[:, :, None]
    if gap is not None:
        grid[:, gap] = np.nan
    return (dict(candleDays=dates, candles=horizons._candles(grid, [CODE]),
                 market={day: {'periodEnd': {'week': False, 'month': False}}}),
            dict(day=day, stocks={CODE: {}}, candidates=[CODE]))


def test_asof_and_adjustments(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    data, desk = _inputs([20.0]*100 + [10.0]*20 + [10.6, 30, 50], day_index=120,
                         factor=[1]*100 + [2]*21 + [3, 5])
    truncated, _ = _inputs([20.0]*100 + [10.0]*20 + [10.6], factor=[1]*100+[2]*21)
    result = lens_trend.build(data, desk)
    assert result == lens_trend.build(truncated, desk)
    assert result['byCode'][CODE]['title'] == '收盘突破'
    assert result['byCode'][CODE]['metrics'] == [['比较平台上沿', '10.20 元']]
    daily, weekly, monthly = result['byCode'][CODE]['tables'][0]['rows']
    assert daily[3] == '+6.00%'
    assert weekly[1] < desk['day'] and weekly[2] == '交错或持平'
    assert monthly[1] < desk['day'] and monthly[5] == '—'
    assert '待积累' in result['metrics'][-1]
    json.dumps(result, allow_nan=False)


def test_stage_transitions_and_missing_day():
    close = np.array([10.0]*21 + [11.0, 10.3, 9.8])
    high, low = close+.2, close-.2
    high[-1] = 12.0
    stage, platform = lens_trend._phases(close, high, low)
    assert stage[-4:].tolist() == [1, 4, 5, 6]
    assert platform[-3] == 10.2
    close[-2] = 10.0
    stage, _ = lens_trend._phases(close, high, low)
    assert stage[-2] == 6
    close[10], high[10], low[10] = np.nan, np.nan, np.nan
    stage, _ = lens_trend._phases(close, high, low)
    assert not stage.any()


def test_history_uses_prior_completed_nonoverlapping_episodes():
    stages = np.array([1, 4, 5, 4, 2, 2, 1, 4, 4, 4, 4])
    starts = np.flatnonzero(np.r_[True, stages[1:] != stages[:-1]])
    days = [f'第{i}日' for i in range(len(stages))]
    close = np.array([10, 10, 12, 9, 11, 10, 12, 16, 20, 30, 40])
    changes, returns = lens_trend._history(days, stages, close, starts)
    assert changes['rows'][-1] == ['第7日', '区间整理', '收盘突破']
    assert returns['rows'] == [[1, '+20.00%', '+10.00%', '-25.00%', '-25.00%']]
    close = close.astype(float)
    close[3] = np.nan
    assert not lens_trend._history(days, stages, close, starts)[1]['rows']


def test_minute_archive_skips_invalid_gaps_and_lunch(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    data, desk = _inputs([10.]*30)
    day = desk['day']
    folder = tmp_path / 'minute' / day
    folder.mkdir(parents=True)
    with (folder / 'detail.csv').open('w', newline='', encoding='utf-8-sig') as f:
        writer = csv.writer(f)
        writer.writerow(['day', 'code', 'minute', 'price', 'delta_volume', 'issues', 'interval_issue'])
        for t in [*range(570, 691), *range(780, 801)]:
            issue = '报价过期' if t == 786 else ''
            writer.writerow([day, CODE, f'{t//60:02d}:{t%60:02d}', 10 + (t-570)/100,
                             3, issue, '时段首档' if t in (570, 780) else ''])
    rows = lens_trend.build(data, desk)['byCode'][CODE]['tables'][-1]['rows']
    assert [r[1] for r in rows] == [27, 8, 4, 2]
    assert rows[0][2] == '13:15–13:20'
    assert rows[-1][2:] == ['10:30–11:30', '+5.66%', '5.66%', '180']
    data['candles'].clear()
    detail = lens_trend.build(data, desk)['byCode'][CODE]
    assert detail['title'] == '日线待积累'
    assert detail['tables'][0]['rows'] == rows


def test_indicators_for_a_linear_price_path(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DAILY', tmp_path)
    data, desk = _inputs(range(1, 51))
    day = desk['day']
    data['market'][day]['width'] = {'windows': [{'days': 20, 'mid': 10.0}]}
    data['desk'] = {'day': day, 'overhead': {CODE: {'days': 65, 'above': 11.2, 'wall': 55.5}}}
    folder = tmp_path / day
    folder.mkdir()
    pd.DataFrame([dict(code=CODE, trade_date=day, close=50, low=49.8, high=50.2,
                       volume=149, amount=149*100*49.95)]).to_csv(folder/'market.csv', index=False)
    rows = lens_trend.build(data, desk)['byCode'][CODE]['tables'][3]['rows']
    values = {k:v for k,v,_ in rows}
    assert values == {'MACD':'DIF +7.000，DEA +7.000，柱 +0.000', 'RSI':'100.00',
                      'KDJ':'K 97.62，D 97.62，J 97.62', 'BOLL':'下 28.97，中 40.50，上 52.03 元',
                      'ATR':'1.200 元（2.40%）', 'ADX':'100.00（+DI 83.3，−DI 0.0）',
                      'OBV':'+0.28 万手', 'RS':'+56.67 个百分点', '跳空':'向上 49.20–49.80 元',
                      '前后高低点':'高 45.20 → 50.20，低 40.80 → 45.80 元',
                      'VWAP':'49.950 元，收盘偏离 +0.10%', '成交分布近似':'近 65 日，上方量占 11.2%，最近上方集中区 55.50 元'}
    pd.DataFrame([dict(code=CODE, trade_date=day, amount=800_000)]).to_csv(folder/'midday.csv', index=False)
    assert not lens_trend._vwaps(day, [CODE])


def test_outside_search_and_indicator_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DAILY', tmp_path)
    data, desk = _inputs([10.]*30 + [11., 10.3], gap=3)
    desk['candidates'] = []
    result = lens_trend.build(data, desk)['byCode'][CODE]
    assert result['title'] == '回踩守住'
    assert any('10.20 元' in note and '失效' in note for note in result['notes'])
    assert any(f"{data['candleDays'][-2]} 收盘突破" in note for note in result['notes'])
    desk['candidates'] = [CODE]
    rows = lens_trend.build(data, desk)['byCode'][CODE]['tables'][3]['rows']
    assert dict((k,v) for k,v,_ in rows)['MACD'] == '—'


def test_same_day_stage_matched_increment_with_missing_and_unpaired_rows():
    days = [f'第{i}日' for i in range(8)]
    close = np.ones((5, 8))*10
    close[:,5] = [12, 8, 12, 10, 8]
    close[:,6] = [13.2, 7.6, 15, 15, np.nan]
    stages = np.ones_like(close, dtype='u1')
    stages[2,5] = 2
    table = lens_trend._matched_study(days, stages, close, {5:list(range(5)), 7:[0,1]})
    assert table['rows'] == [['区间整理', 1, 1, 1, '+10.00%', '-5.00%', '+15.00']]
    assert '缺失 1 股次，平盘 1 股次，单边无法配对 1 股次' in table['note']
