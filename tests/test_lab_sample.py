import json

import pandas as pd
import pytest

from ashare import bars
from ashare.lab import sample
from helpers import make_bars, trading_days


def test_real_open_day_limits_wait_and_future_isolation(tmp_path):
    dates = trading_days(69)
    a = make_bars('sh600001', [10.] * 69, days=dates)
    b = make_bars('sz000001', [10.] * 69, days=dates)
    a.loc[62, ['open', 'low']] = 9.0  # 一天持有期到期日开盘跌停
    a.loc[63, ['open', 'high']] = 10.5
    b.loc[61, ['open', 'high']] = 11.0
    frame = pd.concat([a, b], ignore_index=True)
    records = pd.DataFrame({'date': [dates[60]], 'code': ['sh600001']})
    p, _ = sample._panel(frame, dates, records, tmp_path)
    first = p[p.date == dates[60]].set_index('code')
    assert first.loc['sh600001', 'y1'] == pytest.approx(4.7)
    assert first.loc['sh600001', 'end1'] == dates[63]
    assert first.loc['sh600001', 'listed']
    assert pd.isna(first.loc['sz000001', 'end1']) and pd.isna(first.loc['sz000001', 'y1'])
    before, _ = sample._panel(frame[frame.date <= dates[60]], dates[:61], records, tmp_path)
    assert before.y1.isna().all()
    pd.testing.assert_frame_equal(before.loc[:, :'listed'], p.iloc[:2].loc[:, :'listed'])


def test_split_gap_and_name_are_checked_as_of_signal(tmp_path):
    dates = trading_days(67)
    a = make_bars('sh600001', [10.] * 60 + [5.] * 7, days=dates)
    a.loc[60:, 'adj'] = 2.
    a.loc[60, ['preclose', 'open', 'high']] = 5.
    b = make_bars('sh600002', [10.] * 67, days=dates).drop(58)
    folder = tmp_path / dates[61]
    folder.mkdir()
    (folder / 'market.csv').write_text('code,name,trade_date,close\nsh600001,ST甲,' + dates[61] + ',5\n', encoding='utf-8')
    p, checked = sample._panel(pd.concat([a, b]), dates, pd.DataFrame(columns=['date', 'code']), tmp_path)
    assert checked == [dates[61]]
    assert dates[61] not in p.date.values and set(p.code) == {'sh600001'}
    assert p.iloc[0].r60 == 0 and p.iloc[0].ma20 == 5 and pd.isna(p.iloc[0].vx)
    assert pd.isna(p.iloc[0].y1)


def test_missing_market_day_is_not_skipped(tmp_path):
    dates = pd.bdate_range('2026-05-06', periods=66).strftime('%Y-%m-%d').tolist()
    bars.save(make_bars('sh600001', [10.] * 66, days=dates).drop(48), tmp_path / 'bars.csv.gz')
    with pytest.raises(ValueError, match='连续 61 日'):
        sample.load(tmp_path)


def _seed(root, frame):
    folder = root / 'raw' / 'baostock_raw_v1'
    folder.mkdir(parents=True, exist_ok=True)
    for code, rows in frame.groupby('code'):
        rows.drop(columns='preclose').rename(columns={'adj': 'adj_factor'}).to_csv(
            folder / f'{code}.csv', index=False)


def test_history_per_stock_split_and_cutoff(tmp_path):
    dates = trading_days(80)
    a = make_bars('sh600001', [10.] * 63 + [5.] * 17, adj=3.)
    a.loc[63:, 'adj'] = 6.
    a.loc[63, ['preclose', 'open', 'high']] = 5.
    b = make_bars('sz000001', [10.] * 80, adj=2.)
    c = make_bars('sh600002', [10.] * 80)
    d = make_bars('sh600003', [10.] * 80)
    _seed(tmp_path, pd.concat([a.iloc[:63], b.iloc[:67], d]))
    a.loc[62:, 'adj'] /= 3.
    b.loc[67:, 'adj'] = 1.
    bars.save(pd.concat([a.iloc[62:70], b.iloc[67:70], c.iloc[:70]]), tmp_path / 'bars.csv.gz')
    ctx = sample.load(tmp_path)
    assert ctx['day'] == dates[69] and ctx['calendar'] == dates[:70]
    assert ctx['coverage']['seams'] == 2 and ctx['coverage']['bridges'] == 1
    assert ctx['coverage']['new_codes'] == 1 and ctx['coverage']['lines']
    json.dumps(ctx['coverage'], allow_nan=False)
    frame, p = ctx['bars'], ctx['panel']
    assert len(frame) == 280 and list(frame) == bars.COLS
    for table, keys in [(frame, ['code', 'date']), (p, ['date', 'code'])]:
        index = pd.MultiIndex.from_frame(table[keys])
        assert index.is_unique and index.is_monotonic_increasing
        assert isinstance(table.date.iat[0], str) and isinstance(table.code.iat[0], str)
    assert p.r60.eq(0).all() and len(p) == 40
    first = p.iloc[0]
    assert first.y3 == pytest.approx(-.3) and first.end3 == dates[64]
    assert p.loc[p.date == dates[69], 'y1'].isna().all()
    assert p.loc[(p.date == dates[63]) & (p.code == 'sh600001'), 'vx'].isna().all()
    cut = sample.load(tmp_path, through=dates[64])
    assert cut['day'] == cut['bars'].date.max() == dates[64]
    assert cut['panel'].y5.isna().all()
    pd.testing.assert_frame_equal(cut['panel'].loc[:, :'listed'], p.loc[p.date <= dates[64], :'listed'])


def test_history_identity_and_bad_seam_do_not_rewrite_past(tmp_path):
    dates = trading_days(130)
    a = make_bars('sh600001', [10.] * 130)
    b = make_bars('sh600002', [10.] * 130)
    a['isST'] = 0
    a.loc[61, 'isST'] = 1
    _seed(tmp_path, pd.concat([a.iloc[:65], b.iloc[:65]]))
    b.loc[64, ['open', 'close', 'high']] = 10.5  # 两库同日不同价
    bars.save(pd.concat([a.iloc[64:], b.iloc[64:]]), tmp_path / 'bars.csv.gz')
    (tmp_path / 'info.csv').write_text('code,name\nsh600001,ST现名\n', encoding='utf-8')
    folder = tmp_path / 'research' / 'd1-3m-20261211' / 'bao'
    folder.mkdir(parents=True)
    (folder / 'sh600001.json').write_text(json.dumps([
        {'date': dates[66], 'code': 'sh.600001', 'isST': '1'},
        {'date': dates[67], 'code': 'sh.600002', 'isST': '1'}]), encoding='utf-8')
    ctx = sample.load(tmp_path)
    assert ctx['coverage']['broken_seams'] == 1
    p = ctx['panel'].set_index(['code', 'date'])
    stock = p.loc['sh600001']
    assert dates[61] not in stock.index and dates[66] not in stock.index and dates[67] in stock.index
    assert stock.loc[dates[60]].isna().y1 and stock.loc[dates[65]].isna().y1
    other = p.loc['sh600002']
    assert other.loc[dates[60]].end1 == dates[62] and pd.isna(other.loc[dates[63]].end1)
    assert other.index.tolist() == dates[60:65] + dates[125:]


def test_old_index_hole_and_suspension_preserve_market_dates(tmp_path):
    dates = pd.bdate_range('2019-01-02', periods=130).strftime('%Y-%m-%d').tolist()
    a = make_bars('sh600001', [10.] * 130, days=dates).drop(63)
    b = make_bars('sh600002', [10.] * 130, days=dates).drop(63)
    b.loc[67, 'volume'] = 0.
    index = make_bars('sh000001', [3000.] * 130, days=dates)
    _seed(tmp_path, pd.concat([a, b, index]))
    ctx = sample.load(tmp_path)
    assert ctx['calendar'] == dates
    p = ctx['panel'].set_index(['code', 'date'])
    assert p.loc['sh600001'].index.tolist() == dates[60:63] + dates[124:]
    assert p.loc['sh600002'].index.tolist() == dates[60:63] + dates[128:]
    assert p.loc[('sh600001', dates[61]), 'end1'] == dates[64]
    assert pd.isna(p.loc[('sh600001', dates[62]), 'end1'])


def test_missing_overlap_and_changed_preclose_cannot_bridge_gap(tmp_path):
    dates = trading_days(72)
    a = make_bars('sh600001', [10.] * 65 + [9.] * 7)
    b = make_bars('sh600002', [10.] * 72)
    _seed(tmp_path, pd.concat([a.iloc[:65], b.iloc[:65]]))
    bars.save(pd.concat([a.iloc[66:], b.iloc[64:]]), tmp_path / 'bars.csv.gz')
    ctx = sample.load(tmp_path)
    assert ctx['coverage']['broken_seams'] == 1
    row = ctx['panel'].set_index(['date', 'code']).loc[(dates[62], 'sh600001'), :]
    assert row.end1 == dates[64] and pd.isna(row.end3)
