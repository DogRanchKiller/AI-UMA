import json

import pandas as pd
import pytest

from ashare import finance_auction as auction, finance_sessions as sessions, paths


DAY, TARGET = '2026-12-04', '2026-12-07'


@pytest.fixture
def pair(tmp_path, monkeypatch):
    daily = tmp_path / 'daily'
    monkeypatch.setattr(paths, 'DAILY', daily)
    monkeypatch.setattr(sessions, '_DAILY', daily)
    monkeypatch.setattr(sessions, '_STORE', tmp_path / 'archive')
    codes = [f'sh60000{i}' for i in range(9)]
    close = pd.DataFrame(dict(code=codes, name=['甲', '乙', '丙', 'ST丁', '戊', '己', '庚', '辛', '壬'],
                              trade_date=DAY, close=10., open=10., high=10., low=10., preclose=9.5,
                              volume=[100] * 8 + [0], amount=100000., pct=5., turnover=2.,
                              vol_ratio=1., industry='银行', net_main=100.))
    for day in (DAY, TARGET):
        folder = daily / day
        folder.mkdir(parents=True)
        (folder / 'summary.json').write_text(json.dumps({'day': day}), encoding='utf-8')
        # 让当日收盘和昨收都能解释丙的 0%，前日实际收盘价却不能。
        frame = close if day == DAY else close.assign(trade_date=day, close=9., preclose=9.)
        frame.to_csv(folder / 'market.csv', index=False)
    bid = pd.DataFrame(dict(code=codes[:7] + codes[8:], name=['甲', '乙', '丙', '丁', '*ST戊', '己', '庚', '壬'],
                            amount=[500, 0, 500, 500, 500, 500, 500, 500],
                            close=[10.5, 10., 9., 10., 10., 0., 10., 10.],
                            pct=[5., 0., 0., 0., 0., 0., .01, 0.]))
    bid.to_csv(daily / TARGET / 'auction.csv', index=False)
    (daily / TARGET / 'auction_picks.csv').touch()
    return {day: item['revision'] for day, item in sessions.import_sessions().items()}


def test_weekend_pair_matches_real_brief_without_future_preclose(pair):
    # 竞价日后续收盘档不可用时也必须只从前一交易日取基准价。
    (paths.DAILY / TARGET / 'market.csv').unlink()
    (sessions._STORE / TARGET / pair[TARGET] / 'market.parquet').unlink()
    checked = auction.read_auction(DAY, pair[DAY], TARGET, pair[TARGET])
    assert checked['rows'] == {'sh600000': {'price': 10.5, 'pct': 5.}, 'sh600006': {'price': 10., 'pct': .01}}
    assert checked['date_basis'] == 'directory' and checked['marker']
    assert checked['eligible'] == 7 and checked['missing_codes'] == 1
    assert checked['excluded'] == dict(outside_previous=2, no_trade=1, price_mismatch=1,
                                       ineligible_name=1, invalid_quote=1)
    report = auction.compare(pair)[TARGET]
    assert report['old_valid'] == report['new_valid'] == report['common'] == 2
    assert report['old_excluded'] == report['new_excluded'] == 6
    assert report['code_diff'] == report['price_diff'] == report['pct_diff'] == report['prior_diff'] == 0


def test_marker_required_even_if_prices_exist(pair):
    (paths.DAILY / TARGET / 'auction_picks.csv').unlink()
    report = auction.compare(pair)[TARGET]
    assert report['status'] == 'missing_marker' and not report['marker']
    assert 'new_valid' not in report


def test_no_carry_over_missing_or_nonconsecutive_days(pair):
    assert auction.compare({DAY: pair[DAY]})[TARGET]['status'] == 'no_target_version'
    with pytest.raises(ValueError, match='相邻交易日'):
        auction.read_auction(DAY, pair[DAY], '2026-12-08', pair[TARGET])
    with pytest.raises(ValueError, match='已确认的交易日'):
        auction.read_auction('2026-12-06', pair[DAY], TARGET, pair[TARGET])
    (paths.DAILY / TARGET / 'auction.csv').unlink()
    pair[TARGET] = sessions.import_sessions()[TARGET]['revision']
    report = auction.compare(pair)[TARGET]
    assert report['marker'] and report['status'] == 'missing_auction' and 'new_valid' not in report


def test_raw_batch_revision_differences_are_visible(pair):
    path = paths.DAILY / TARGET / 'auction.csv'
    data = pd.read_csv(path)
    data.loc[0, ['close', 'pct']] = [10.4, 4.]
    data.loc[6, 'pct'] = .012
    data.to_csv(path, index=False)
    report = auction.compare(pair)[TARGET]
    assert report['price_diff'] == report['pct_diff'] == report['code_diff'] == 1
    assert report['raw_price_diff'] == 1 and report['raw_pct_diff'] == 2
    assert report['old_valid'] == 1 and report['new_valid'] == 2
