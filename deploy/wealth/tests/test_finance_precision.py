from hashlib import sha256

import pandas as pd
import pytest

from ashare import finance_precision as precision


DAY, NEXT = precision.DAYS[:2]
CODE = 'sh600000'
BAR = dict(day=DAY, code=CODE, open=10.45, high=10.78, low=10.39, close=10.78,
           preclose=10.4, volume_lots=964157., volume_shares=96415700,
           amount_yuan=1027920000., bars_adj=13.367, price_basis='unadjusted',
           source='bars.csv.gz', revision='a' * 64)
RAW = dict(date=DAY, code=CODE, open='10.45', high='10.78', low='10.39', close='10.78',
           volume='964157.01', amount='1027916511.95', adj_factor='13.367013')
PREV = dict(RAW, date='2026-11-13', close='10.4')
STUDY = dict(open=10.45, high=10.78, low=10.39, close=10.78, preclose=10.4,
             volume=96415701., amount=1027916511.95, tradestatus=1)


@pytest.fixture
def sample(tmp_path, monkeypatch):
    store = tmp_path / 'bars'
    seed = tmp_path / 'seed'
    seed.mkdir()
    study = tmp_path / 'daily_bs.parquet'
    monkeypatch.setattr(precision.finance_bars, '_STORE', store)
    monkeypatch.setattr(precision, '_SEED', seed)
    monkeypatch.setattr(precision, '_STUDY', study)
    monkeypatch.setattr(precision, '_OUT', tmp_path / 'out')
    monkeypatch.setattr(precision, 'DAYS', (DAY, NEXT))
    pd.DataFrame([PREV, RAW]).to_csv(seed / f'{CODE}.csv', index=False)
    rows = [BAR, dict(BAR, day=NEXT, open=10.78, high=10.88, low=10.73, close=10.86,
                      preclose=10.78, volume_lots=925247.41, volume_shares=92524741,
                      amount_yuan=1001244200.)]
    for row in rows:
        folder = store / row['day']
        folder.mkdir(parents=True)
        pd.DataFrame([row]).to_parquet(folder / (row['revision'] + '.parquet'), index=False)
    # 窗口外重复键不应进入比较。
    other = dict(STUDY, date='2026-12-11', code='sh.600000')
    pd.DataFrame([dict(STUDY, date=DAY, code='sh.600000'),
                  dict(STUDY, date=NEXT, code='sh.600000', open=10.78, high=10.88, low=10.73,
                       close=10.86, preclose=10.78, volume=92524741., amount=1001244168.64),
                  other, other]).to_parquet(study, index=False)
    monkeypatch.setattr(precision.archive_identity, 'RELEASE_SHA256', sha256(study.read_bytes()).hexdigest())
    return store


def test_immutable_reports_two_sources_and_exact_units(sample):
    original = {p: p.read_bytes() for p in sample.glob('*/*.parquet')}
    frame = precision.audit()
    path = precision.save(frame)
    result = pd.read_parquet(path)
    assert result.day.tolist() == [DAY, NEXT]
    assert result.verified_by.tolist() == ['csv', 'study']
    assert result.exact_shares.tolist() == [96415701, 92524741]
    assert result.exact_fen.tolist() == [102791651195, 100124416864]
    assert result.volume_shares.tolist() == [96415700, 92524741]
    assert result.amount_yuan.tolist() == [1027920000., 1001244200.]
    assert result.csv_source.isna().all() and result.available_at.isna().all()
    assert result.csv_gap.iloc[1] == 'missing_day'
    assert result.csv_volume_lots.iloc[0] == '964157.01'
    assert result.csv_adj_check.iloc[0] == 'sig6'
    assert result.study_amount_check.tolist() == ['sig6', 'sig8']
    assert original == {p: p.read_bytes() for p in sample.glob('*/*.parquet')}


@pytest.mark.parametrize('seed,study,issue', [
    (None, None, 'no_original'),
    (dict(RAW, open='10.46'), STUDY, 'csv_open'),
    (dict(RAW, adj_factor='1'), STUDY, 'csv_adj'),
    (dict(RAW, source='other'), STUDY, 'csv_source'),
    (dict(RAW, volume='964157.001'), STUDY, 'csv_units'),
    (dict(RAW, amount='1027916511.951'), STUDY, 'csv_units'),
    (dict(RAW, amount='NaN'), STUDY, 'csv_invalid'),
    (dict(RAW, amount='1027925000.01'), STUDY, 'csv_amount'),
    (RAW, dict(STUDY, amount=1027916511.96), 'sources_disagree'),
    (RAW, dict(STUDY, preclose=10.39), 'study_preclose'),
    (RAW, dict(STUDY, tradestatus=0), 'study_not_traded'),
    (RAW, dict(STUDY, close=10.77), 'study_close'),
    (None, STUDY, 'bars_no_anchor'),
])
def test_conflicts_never_mix_sources(seed, study, issue):
    row = precision._compare(BAR, None, {DAY: (seed, PREV)} if seed else None, study)
    assert issue in row['issues'].split('|')
    assert row['verified_by'] is row['exact_fen'] is row['exact_shares'] is None
    assert row['volume_shares'] == 96415700


def test_study_rejects_whole_lot_guess_and_wrong_chain():
    prior = dict(BAR, day='2026-11-13', close=10.4)
    bar = dict(BAR, amount_yuan=1027916500.)
    row = precision._compare(bar, prior, None, STUDY)
    assert row['issues'] == 'study_whole_lot_only' and row['exact_shares'] is None
    row = precision._compare(dict(bar, volume_lots=964157.01, volume_shares=96415701),
                             dict(prior, bars_adj=1.), None, STUDY)
    assert row['issues'] == 'bars_chain' and row['exact_fen'] is None


def test_csv_skips_suspended_anchor_and_requires_previous_trade():
    row = precision._compare(BAR, None, {DAY: (RAW, None)}, None)
    assert row['issues'] == 'csv_no_anchor'
    # 前一交易日除权前收盘 20.8，因子为当前的一半。
    prev = dict(PREV, close='20.8', adj_factor='6.6835065')
    row = precision._compare(BAR, None, {DAY: (RAW, prev)}, None)
    assert row['study_gap'] and row['verified_by'] == 'csv' and row['exact_shares'] == 96415701


def test_hash_and_duplicate_keys_rejected(sample, monkeypatch):
    monkeypatch.setattr(precision.archive_identity, 'RELEASE_SHA256', '0' * 64)
    with pytest.raises(ValueError, match='摘要'):
        precision.audit()
    path = precision._STUDY
    frame = pd.read_parquet(path)
    pd.concat([frame, frame.iloc[:1]]).to_parquet(path, index=False)
    monkeypatch.setattr(precision.archive_identity, 'RELEASE_SHA256', sha256(path.read_bytes()).hexdigest())
    with pytest.raises(ValueError, match='重复'):
        precision.audit()
    pd.DataFrame([PREV, RAW, RAW]).to_csv(precision._SEED / f'{CODE}.csv', index=False)
    with pytest.raises(ValueError, match='重复'):
        precision._seed_rows(CODE)


def test_ambiguous_report_version_rejected(sample):
    pd.DataFrame([BAR]).to_parquet(sample / DAY / ('b' * 64 + '.parquet'), index=False)
    with pytest.raises(ValueError, match='版本不唯一'):
        precision.audit()
