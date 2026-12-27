"""固定发布档的只读回归样本；不复制源文件。"""
import pandas as pd
import pytest

from ashare import finance_long as long
from ashare import finance_timeline as joined


def test_share_units_and_archive_cutoff():
    row = long.history('SH.600000', '2018-01-01', '2018-01-02').iloc[0]
    assert row.code == 'sh600000' and row.date == '2018-01-02'
    assert row.volume_shares == 31323053 and row.volume == 313230.53
    assert row.amount == 398614966 and row.close == 12.72
    assert row.identity_ok and row.tradestatus == 1 and row.isST == 0
    assert long.history('sh600000', '2026-12-12', '2026-12-17').empty


def test_st_suspension_is_not_zero_turnover():
    frame = long.history('sh600078', '2022-02-25', '2022-02-25')
    assert len(frame) == 1 and frame.identity_ok.all()
    assert frame.isST.iat[0] == 1 and frame.tradestatus.iat[0] == 0
    assert frame[['volume', 'volume_shares', 'amount']].isna().all().all()


def test_legacy_factor_parity_across_reference_price_change():
    data = long.history('sh600000', '2018-07-12', '2018-07-13')
    assert data.close.iat[0] == 9.57 and data.preclose.iat[1] == 9.47
    result = long.compare('sh600000', '2018-06-01', '2018-07-31')
    for key in ('reverse20', 'burst'):
        metric = result['metrics'][key]
        assert metric['paired'] == result['days'] - 20 > 0
        assert metric['mismatch'] == 0 and metric['max_abs_error'] < 1e-10


def test_bad_range_and_code():
    with pytest.raises(ValueError):
        long.history('sh600000', '2019-01-01', '2018-12-31')
    with pytest.raises(ValueError):
        long.history("sh600000' OR 1=1", '2018-01-01', '2018-12-31')


def test_combined_overlap_is_comparison_only():
    frame = joined.timeline('SH.600000')
    assert frame.date.is_unique and len(frame) == 2173
    assert frame.layer.value_counts().to_dict() == {'archive': 2170, 'market': 3}
    checks = frame.attrs['overlap']
    assert len(checks) == 20 and all(d['archive'] and d['recent'] for d in checks)
    assert all(d['delta']['close'] == 0 and d['st_match'] is None for d in checks)
    assert checks[-1]['delta']['volume_shares'] == -3
    assert frame.iloc[-4].volume_shares == 66600903
    assert frame.tail(3).link_previous.tolist() == [False, True, True]
    assert frame.tail(3)[['isST', 'tradestatus', 'identity_ok']].isna().all().all()
    assert frame.tail(3).listing_status.eq('unknown').all()
    assert frame.tail(3).trading_confirmed.isna().all()
    assert frame.available_at.isna().all() and frame.observed_at.notna().sum() == 3
    assert frame.price_basis.eq('unadjusted').all() and 'adj' not in frame
    assert joined.decision_rows(frame, '2026-12-17T10:00:00+08:00').empty


def test_decision_visibility_is_version_specific_and_does_not_bridge_holes():
    frame = joined.timeline('sh600000', '2026-12-07', '2026-12-11')
    with pytest.raises(ValueError, match='时区'):
        joined.decision_rows(frame, '2026-12-11 15:30')
    # 只在内存模拟逐日封存时刻，第三行事后修订、第四行迟到。
    frame['available_at'] = frame['observed_at'] = pd.to_datetime(frame.date + 'T14:30:00+08:00', utc=True)
    frame.loc[1, 'isST'] = 1
    frame.loc[2, 'available_at'] = pd.Timestamp('2026-12-11T07:01Z')
    frame.loc[3, 'observed_at'] = pd.Timestamp('2026-12-11T07:02Z')
    assert joined.decision_rows(frame, '2026-12-11T06:59:59Z').date.tolist() == ['2026-12-07']
    seen = joined.decision_rows(frame, '2026-12-11T07:00Z')
    assert seen.date.tolist() == ['2026-12-07', '2026-12-11'] and not seen.attrs
    assert not seen.link_previous.any()
    frame.loc[4, 'preclose'] = frame.loc[3, 'close'] - 0.1
    late = joined.decision_rows(frame, '2026-12-11T15:02+08:00')
    assert late.date.tolist() == ['2026-12-07', '2026-12-09', '2026-12-10', '2026-12-11']
    assert not late.link_previous.iloc[-1]


def test_missing_snapshot_is_a_break_not_a_suspension():
    frame = joined.timeline('sh600255', '2026-12-11', '2026-12-16')
    assert frame.status.tolist() == ['traded', 'missing', 'snapshot', 'snapshot']
    assert frame.link_previous.tolist() == [False, False, False, True]
    assert frame.iloc[1].seam and frame.iloc[1].date == '2026-12-14'
    assert frame.loc[1, ['close', 'volume', 'amount', 'tradestatus', 'isST']].isna().all()
    assert list(frame.attrs['missing_snapshot_revisions']) == ['2026-12-14']
    assert frame.iloc[2].preclose == 3.07 and frame.iloc[0].close == 2.97
    assert frame.listing_status.tolist() == ['listed', 'unknown', 'unknown', 'unknown']


def test_timeline_boundaries_and_unknowns():
    assert joined.timeline('sh600000', '2026-12-12', '2026-12-13').empty
    with pytest.raises(ValueError):
        joined.timeline('sh600000', '2026-12-16', '2026-12-17')
    assert joined.timeline('sh600255', '2026-12-14', '2026-12-14').status.tolist() == ['missing']
    assert joined.timeline('sh600000', '2026-12-16', '2026-12-16').status.tolist() == ['snapshot']
    assert joined.timeline('sh600078', '2022-02-25', '2022-02-25').status.tolist() == ['suspended']


def test_bad_archive_or_pin_never_falls_back(monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(long, 'META_SHA256', '0' * 64)
        with pytest.raises(ValueError, match='名册摘要'):
            joined.timeline('sh600068', '2021-09-13', '2021-09-13')
    with monkeypatch.context() as patch:
        patch.setitem(long._SHA256, 'identity', 'f' * 64)
        with pytest.raises(ValueError, match='归档摘要'):
            joined.timeline('sh600000', '2026-12-11', '2026-12-16')
    monkeypatch.setattr(joined, '_VERSIONS', joined._TREE / 'data/long-test/no-versions.json')
    with pytest.raises(FileNotFoundError):
        joined.timeline('sh600000', '2026-12-11', '2026-12-11')


def test_out_date_excluded_even_when_suspended_record_survives():
    raw = long.history('sh600068', '2021-09-13', '2021-09-13', verified_calendar=True)
    assert raw.tradestatus.tolist() == [0] and raw.identity_trade.tolist() == [0]
    frame = joined.timeline('sh600068', '2021-09-10', '2021-09-14')
    assert frame.attrs['out_date'] == '2021-09-13'
    assert frame.status.tolist() == ['suspended', 'delisted', 'delisted']
    assert frame.listing_status.tolist() == ['listed', 'delisted', 'delisted']
    assert frame.iloc[1].close == 9.93 and frame.iloc[1].identity_ok
    assert frame.iloc[1].tradestatus == frame.iloc[1].identity_trade == 0
    assert frame.iloc[1].isST == frame.iloc[1].identity_st == 0
    assert not frame.link_previous.any() and frame.trading_confirmed.eq(False).all()


def test_ipo_inclusive_and_unlisted_code_unknown():
    frame = joined.timeline('sz001381', '2026-11-02', '2026-11-04')
    assert frame.attrs['ipo_date'] == '2026-11-03'
    assert frame.status.tolist() == ['pre_ipo', 'traded', 'traded']
    assert frame.trading_confirmed.tolist() == [False, True, True]
    assert frame.link_previous.tolist() == [False, False, True]
    assert frame.iloc[1].close == 84.55
    unknown = joined.timeline('sh999999', '2026-11-02', '2026-11-04')
    assert unknown.status.eq('unknown_identity').all() and len(unknown) == 3
    assert unknown.trading_confirmed.isna().all() and not unknown.link_previous.any()


def test_removed_listed_record_stays_missing(monkeypatch):
    raw = long.history('sh600000', '2026-11-02', '2026-11-04', verified_calendar=True)
    monkeypatch.setattr(long, 'history', lambda *a, **kw: raw.drop(index=1))
    frame = joined.timeline('sh600000', '2026-11-02', '2026-11-04')
    assert frame.status.tolist() == ['traded', 'missing', 'traded']
    assert frame.listing_status.eq('listed').all() and not frame.link_previous.any()
    assert frame.trading_confirmed.isna().tolist() == [False, True, False]
