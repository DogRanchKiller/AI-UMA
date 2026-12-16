import json
import shutil
import subprocess

import numpy as np
import pandas as pd
import pytest

from ashare import assets, horizons, paths
from helpers import make_bars, trading_days


def _market(frame, dates):
    return {d: dict(rows={r.code: ['甲', '机场', 0, r.close, None, None, False]
                          for r in frame[frame.date == d].itertuples()}, lists={}, complete=True) for d in dates}


def test_completed_returns_skip_open_period_and_require_all_sessions(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    days = pd.bdate_range('2026-08-31', '2026-10-09').strftime('%Y-%m-%d').tolist()
    days = [d for d in days if d != '2026-09-25' and not '2026-10-01' <= d <= '2026-10-07']
    a, b = 'sh600001', 'sh600002'
    prices = {'2026-08-31': 10, '2026-09-18': 11, '2026-09-24': 12, '2026-09-30': 6.6,
              '2026-10-08': 5, '2026-10-09': 9}
    frame = make_bars(a, [prices.get(d, 10) for d in days], days=days)
    frame.loc[frame.date >= '2026-09-30', 'adj'] = 2.
    frame = pd.concat([frame, frame[frame.date != '2026-09-29'].assign(code=b)])
    market = _market(frame, days[-4:])
    data = horizons.build(frame, days, market, [a, b])
    def move(day, code, period):
        return market[day]['rows'][code][7 + data['horizons'].index(period)]
    assert move('2026-09-29', a, 'week') == pytest.approx(9.090909)
    assert market['2026-09-30']['periodEnd'] == {'week': True, 'month': True}
    assert market['2026-10-08']['closed'] == {'week': '2026-09-30', 'month': '2026-09-30'}
    assert move('2026-10-08', a, 'week') == 10
    assert move('2026-10-08', a, 'month') == 32
    assert move('2026-10-08', b, 'week') is None and move('2026-10-08', b, 'month') is None
    # 上周末是节前 9 月 30 日收盘 6.60，本周收盘 9.00。
    assert move('2026-10-09', a, 'week') == pytest.approx(36.363636)
    past = _market(frame, ['2026-10-08'])
    horizons.build(frame, days, past, [a, b])
    assert past['2026-10-08'] == market['2026-10-08']
    missing = _market(frame, ['2026-09-30'])
    horizons.build(frame, set(days) - {'2026-09-28'}, missing, [a,b])
    assert not missing['2026-09-30']['closed']


def test_overhead_uses_adjusted_prior_volume_and_stops_at_missing_sessions():
    grid = np.ones((7, 122, 1))
    grid[3, :, 0] = [90.] + [11.]*20 + [9.]*100 + [10.]
    grid[4, -1, 0] = 50000
    grid[5, :21, 0] = 1.05
    assert horizons._overhead(grid, 121, ['a'])['a'] == dict(days=120, above=16.67, wall=11.55)
    grid[5, 90, 0] = np.nan
    assert not horizons._overhead(grid, 121, ['a'])


def test_aligned_history_real_cent_flat_gap_and_peers(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    root = tmp_path / 'raw' / 'baostock_raw_v1'
    root.mkdir(parents=True)
    codes = ['sh600001', 'sh600002', 'sh600003', 'sh600004', 'sh600005']
    days = trading_days(256)
    frames = []
    for i, code in enumerate(codes):
        # 两个来源复权精度不同；第一只平价，第二只真实高出一分，第三只停牌，第四只接缝价对不上。
        f = make_bars(code, [10.26]*120 + [10.]*135 + [10.26 + .01*i], adj=1.425675)
        old = f.iloc[:121].copy()
        if i == 3:
            old.loc[120, 'close'] = 9.9
        old[['date', 'open', 'close', 'high', 'low', 'volume', 'amount', 'adj', 'code']].rename(
            columns={'adj': 'adj_factor'}).to_csv(root / f'{code}.csv', index=False)
        f.loc[120:, 'adj'] = 1.42568
        if i == 2:
            f = f.drop(250)
        frames.append(f.iloc[120:])
    frame = pd.concat(frames)
    market = _market(frame, days[-2:])
    data = horizons.build(frame, days[120:], market, codes)
    m = market[days[-1]]
    facts = [dict(zip(data['horizons'], m['rows'][c][7:])) for c in codes]
    assert [f['new250'] for f in facts] == [0, 1, None, None, 1]
    assert facts[2]['gap'] and facts[3]['seam'] == 0
    assert m['width']['windows'][-1]['n'] == 3
    assert m['width']['n'] == 4 and m['width']['high60'] == 4
    assert facts[0]['n20'] == 3 and facts[0]['peer20'] == pytest.approx(-.3)
    assert facts[1]['slope250'] < 0
    assert data['desk']['stocks'][codes[2]]['atr'] is None
    assert data['desk']['stocks'][codes[3]]['r250'] is None
    past = _market(frame, [days[-2]])
    older = horizons.build(frame, days[120:], past, codes)
    assert older['candleDays'][-1] == older['desk']['day'] == days[-2]
    assert past[days[-2]] == market[days[-2]]
    assert older['desk']['stocks'][codes[0]]['r20'] == 0


@pytest.mark.skipif(not shutil.which('node'), reason='需要 Node 核对离线解码与周期合成')
def test_chart_split_missing_and_research_filters(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    days = trading_days(65)
    codes = ['sh600001', 'sh600002', 'sh600003']
    a = make_bars(codes[0], [20.]*30 + [10.]*33 + [10.3, 10.4])
    a.loc[30:, 'adj'] = 2.
    a.loc[30, ['preclose', 'high', 'open']] = 10.
    a.loc[63, 'high'] = 10.5
    a.loc[64, 'low'] = 9.99
    b = make_bars(codes[1], [10.]*63 + [9.9, 10.])
    c = make_bars(codes[2], [10.]*65).drop(61)
    f = pd.concat([a,b,c])
    market = _market(f, days[-3:])
    market[days[-1]]['complete'] = False
    data = horizons.build(f, days, market, codes)
    assert data['desk']['breadth']['out60'] is None
    assert data['desk']['bookDates'] == days
    assert data['desk']['stocks'][codes[0]]['rawCents'][29:31] == [2000, 1000]
    assert data['desk']['stocks'][codes[2]]['rawCents'][61] is None
    assert np.isclose(data['desk']['stocks'][codes[0]]['r60'], 4)
    data.update(dates=days, market=market, price={}, volume={})
    dates = ['2026-09-23', '2026-09-24', '2026-09-30', '2026-10-30']
    bars = make_bars(codes[0], [10.] * len(dates), days=dates)
    sessions = _market(bars, dates)
    data['holidays'] = dict(market=sessions, dates=dates, **horizons.build(bars, dates, sessions, [codes[0]]))
    script = assets.text('discover-research.js') + '\n' + assets.text('discover-chart.js') + r'''
const assert = require('node:assert/strict');
const data = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
const R = research(data), holiday = research(data.holidays);
const last = R.days.at(-1), rows = R.snapshot(last);
const screen = preset => R.screen(rows,{preset, min:'', ratio:''},R.breadth(last));
assert.deepEqual(screen('new60').yes.map(r=>r.code),['sh600001']);
assert.deepEqual(screen('cross').yes,[]);
assert.deepEqual(screen('retest').yes.map(r=>r.code),['sh600001']);
assert.deepEqual(screen('repair').yes.map(r=>r.code),['sh600002']);
assert.deepEqual(screen('new60').missing.map(r=>r.code),['sh600003']);
assert.equal(R.breadth(last,false,60).get(rows[0].ind).n,2);
(async()=>{
  const a = await discoverBars(R,'sh600001',last), short = await discoverBars(R,'sh600001',R.days[0]);
  assert.equal(a[0].close,10);
  assert.equal(short.at(-1).day,R.days[0]);
  assert.equal(short.at(-1).close,10);
  assert.equal(discoverPeriods(short,'week').at(-1).unfinished,true);
  const w = discoverPeriods(a,'week').at(-1);
  assert.deepEqual([w.open,w.high,w.low,w.close,w.volume,w.unfinished],[10,10.5,9.99,10.4,5000,false]);
  assert.equal(discoverPeriods(a,'month').at(-1).unfinished,true);
  const c = await discoverBars(R,'sh600003',last);
  assert.equal(discoverPeriods(c,'week').at(-1).gap,true);
  for (const [day,week,month] of [['2026-09-23',true,true],['2026-09-24',false,true],
                                  ['2026-09-30',false,false],['2026-10-30',false,false]]) {
    const candles = await discoverBars(holiday,'sh600001',day);
    assert.equal(discoverPeriods(candles,'week').at(-1).unfinished, week, day);
    assert.equal(discoverPeriods(candles,'month').at(-1).unfinished, month, day);
  }
})().catch(e=>{console.error(e);process.exitCode=1});
'''
    result = subprocess.run(['node', '-e', script], input=json.dumps(data, allow_nan=False),
                            capture_output=True, encoding='utf-8', timeout=15)
    assert result.returncode == 0, result.stderr
