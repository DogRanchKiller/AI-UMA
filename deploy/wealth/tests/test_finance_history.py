import pandas as pd
import pytest

from ashare import finance_history as history, sources


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(history, '_STORE', tmp_path / 'archive')
    day = tmp_path / 'daily/2026-12-04'
    day.mkdir(parents=True)
    return day


def _write(day, label, **changes):
    row = dict(code='sz000001', name='样本', trade_date=day.name, open=10, high=11, low=9,
               close=10.01, preclose=10, pct=.1, volume=1.15, amount=1150.15, net_main=-40.01)
    pd.DataFrame([{**row, **changes}]).to_csv(day / 'market.csv', index=False)
    if label is not None:
        (day / 'source.txt').write_text(label, encoding='utf-8')


def test_versions_and_visibility(folder):
    _write(folder, '东财')
    first = history.import_day(folder)
    file, = history._STORE.rglob('*.parquet')
    original = file.read_bytes()
    assert history.import_day(folder) == {**first, 'status': 'existing'}
    _write(folder, sources.SINA_SOURCE)
    second = history.import_day(folder)
    _write(folder, sources.SINA_SOURCE, close=10.02)
    third = history.import_day(folder)
    assert len({item['revision'] for item in (first, second, third)}) == 3
    assert file.read_bytes() == original
    old = history.read_day(folder.name, first['revision']).iloc[0]
    new = history.read_day(folder.name, third['revision']).iloc[0]
    assert old.day == old.source_day == '2026-12-04'
    assert pd.isna(old.available_at) and old.observed_at.tzinfo is not None
    assert (old.volume_lots, old.volume_shares, old.amount_yuan) == (1.15, 115, 1150.15)
    assert (old.close, old.price_basis, old.flow_source) == (10.01, 'unadjusted', 'eastmoney')
    assert (new.close, new.quote_batch, new.flow_source, new.net_main_yuan) == (10.02, 'tencent', 'sina', -40.01)


@pytest.mark.parametrize('label, net, status, source', [
    (None, 1, 'unknown_source', 'unknown'),
    ('未核', 1, 'unknown_source', 'unknown'),
    (sources.QQ_SOURCE, 1, 'unknown_source', 'unknown'),
    (sources.QQ_SOURCE, None, 'missing', 'none'),
    (sources.SINA_SOURCE, None, 'missing', 'sina'),
    ('东财', -1150.16, 'exceeds_amount', 'eastmoney'),
])
def test_unusable_flow(folder, label, net, status, source):
    _write(folder, label, net_main=net)
    item = history.import_day(folder)
    row = history.read_day(folder.name, item['revision']).iloc[0]
    assert (row.flow_status, row.flow_source) == (status, source)
    assert pd.isna(row.net_main_yuan)
    assert pd.isna(row.reported_net_yuan) if net is None else row.reported_net_yuan == net


def test_duplicate_conflict_and_wrong_day(folder):
    _write(folder, '东财（腾讯补 2 只）', net_main=0)
    file = folder / 'market.csv'
    frame = pd.read_csv(file)
    pd.concat([frame, frame]).to_csv(file, index=False)
    item = history.import_day(folder)
    rows = history.read_day(folder.name, item['revision'])
    assert len(rows) == 1 and rows.iloc[0].net_main_yuan == 0 and rows.iloc[0].quote_batch == 'mixed'
    pd.concat([frame, frame.assign(close=11)]).to_csv(file, index=False)
    with pytest.raises(ValueError, match='冲突'):
        history.import_day(folder)
    _write(folder, '东财', trade_date='2026-12-03')
    with pytest.raises(ValueError, match='日期'):
        history.import_day(folder)
    assert len(list(history._STORE.rglob('*.parquet'))) == 1


def test_compare_real_consumer_and_missing_archive(folder):
    _write(folder, None)  # 12-07 以前正式消费者在缺标签时回推东财，隔离档不回推。
    missing = folder.parent / '2026-12-07'
    missing.mkdir()
    day = folder.parent / '2026-12-08'
    day.mkdir()
    _write(day, sources.SINA_SOURCE)
    frame = pd.read_csv(day / 'market.csv')
    pd.concat([frame, frame.assign(code='sz000002', name='ST样本')]).to_csv(day / 'market.csv', index=False)
    old, gap, matched = history.compare(folder.parent, folder.name, day.name)['days']
    assert not old['match'] and old['csv']['coverage'] == 1 and old['parquet']['coverage'] == 0
    assert gap == {'day': missing.name, 'status': 'missing_market'}
    assert matched['raw_rows'] == 2 and matched['match']
    assert matched['parquet'] == dict(rows=1, amount_fen=115015, flow_source='新浪', coverage=1)
