import hashlib
import json

import pandas as pd
import pytest

from ashare import finance_sessions as sessions, sources


DAY = '2026-12-16'


@pytest.fixture
def folder(tmp_path, monkeypatch):
    daily = tmp_path / 'daily'
    path = daily / DAY
    path.mkdir(parents=True)
    monkeypatch.setattr(sessions, '_DAILY', daily)
    monkeypatch.setattr(sessions, '_STORE', tmp_path / 'archive')
    close = pd.DataFrame({
        'code': ['sh600000', 'sz000001', 'sh600004', 'sz000002'],
        'name': ['甲', '乙', '丙', '*ST丁'], 'trade_date': DAY, 'pct': 1.5,
        'close': 10.15, 'open': 10.1, 'high': 10.2, 'low': 10., 'preclose': 10.,
        'volume': 1.25, 'amount': 1260., 'turnover': 3.2, 'vol_ratio': 1.2,
        'industry': ['银行', None, None, '地产'], 'net_main': [50., 1200., None, -20.],
    })
    close.to_csv(path / 'market.csv', index=False)
    close[['code', 'name', 'pct', 'amount', 'net_main', 'trade_date']].assign(
        amount=800., net_main=10.).to_csv(path / 'midday.csv', index=False)
    close[['code', 'name', 'pct', 'close', 'amount']].assign(amount=50.).to_csv(path / 'auction.csv', index=False)
    for label in ('source.txt', 'midday_source.txt'):
        (path / label).write_text(sources.SINA_SOURCE, encoding='utf-8')
    (path / 'summary.json').write_text(json.dumps({'day': DAY, 'flow_source': '新浪'}), encoding='utf-8')
    return path


@pytest.mark.parametrize('timed,ratios', [(False, {}), (True, {}), (True, {'pe':None, 'pb':None}),
                                          (True, {'pe':-12.34, 'pb':1.67})])
def test_original_columns_units_and_splits(folder, timed, ratios):
    if timed:
        path = folder / 'market.csv'
        pd.read_csv(path).assign(quote_source='腾讯', available_at=DAY+'T15:39:56+08:00',
                                 collected_at=DAY+'T15:40:08.864455+08:00', **ratios).to_csv(path, index=False)
    item = sessions.import_sessions()[DAY]
    revision = item['revision']
    close = sessions.read_market(DAY, revision)
    pd.testing.assert_frame_equal(close, sources.saved_table(folder / 'market.csv', require_date=True), check_exact=True)
    assert close.name.iloc[-1] == '*ST丁' and close.industry.isna().sum() == 2
    full = sessions.read_session(DAY, revision, 'market')
    assert full.volume_lots.eq(1.25).all() and full.volume_shares.eq(125).all()
    assert full.flow_source.eq('新浪').all() and full.date_basis.eq('trade_date').all()
    auction = sessions.read_session(DAY, revision, 'auction')
    assert auction.source_label.isna().all() and auction.flow_source.isna().all()
    assert auction.date_basis.eq('directory').all() and 'trade_date' not in auction
    assert auction.amount.eq(50).all() and 'net_main' not in auction
    splits = sessions.read_splits(DAY, revision)
    assert splits.status.to_dict() == {'sh600000': 'ok', 'sz000001': '午后净额绝对值超过午后成交额',
                                      'sh600004': 'missing_net'}
    assert splits.net_am.dropna().to_dict() == {'sh600000': 10.}
    assert splits.net_pm.dropna().to_dict() == {'sh600000': 40.}
    row = splits.loc['sh600000']
    assert row.pm_per_minute == pytest.approx(40 / 120)
    assert row.pm_share == pytest.approx(100 * 40 / 460)
    assert row.pm_price_pct == 0


def test_directory_date_is_not_an_endpoint(folder):
    noon = folder / 'midday.csv'
    pd.read_csv(noon).drop(columns='trade_date').to_csv(noon, index=False)
    revision = sessions.import_sessions()[DAY]['revision']
    split = sessions.read_splits(DAY, revision)
    assert split.status.eq('unverified_midday_date').all()
    assert split.drop(columns='status').isna().all().all()
    assert sessions.read_market(DAY, revision).net_main.iloc[0] == 50


def test_replay_source_revision_and_old_version(folder):
    first = sessions.import_sessions()[DAY]
    revision = first['revision']
    file = sessions._STORE / DAY / revision / 'market.parquet'
    before = file.stat().st_mtime_ns
    assert sessions.import_sessions()[DAY] == first
    assert file.stat().st_mtime_ns == before
    (folder / 'midday_source.txt').write_text('东财', encoding='utf-8')
    other = sessions.import_sessions()[DAY]
    assert other['revision'] != revision and other['splits'] == {'source_conflict': 3}
    assert sessions.read_splits(DAY, other['revision']).net_pm.isna().all()
    (folder / 'midday_source.txt').unlink()
    assert sessions.import_sessions()[DAY]['splits'] == {'unknown_source': 3}
    assert sessions.read_splits(DAY, revision).net_pm.dropna().to_dict() == {'sh600000': 40.}
    assert sessions.read_market(DAY, revision).net_main.iloc[0] == 50.


def test_wrong_midday_digest_is_a_gap_not_zero(folder):
    noon = folder / 'midday.csv'
    pd.read_csv(noon).drop(columns='trade_date').to_csv(noon, index=False)
    stamp = folder / 'midday.sha256'
    digest = hashlib.sha256((folder / 'midday.csv').read_bytes()).hexdigest()
    stamp.write_text(f'{DAY} {digest}', encoding='utf-8')
    old = sessions.import_sessions()[DAY]['revision']
    assert sessions.read_session(DAY, old, 'midday').date_basis.eq('midday.sha256').all()
    stamp.write_text(f'2026-12-15 {digest}', encoding='utf-8')
    (folder / 'auction.csv').unlink()
    item = sessions.import_sessions()[DAY]
    assert item['gaps'] == {'midday': '午间日期或摘要不符', 'auction': 'missing'}
    assert item['revision'] != old and len(sessions.read_market(DAY, item['revision'])) == 4
    assert sessions.read_splits(DAY, item['revision']).net_am.isna().all()
    with pytest.raises(FileNotFoundError):
        sessions.read_session(DAY, item['revision'], 'midday')


@pytest.mark.parametrize('change', ['day', 'source', 'duplicate', 'summary', 'nonmain', 'unknown', 'volume'])
def test_reject_mismatched_close_but_report_other_gaps(folder, change):
    path = folder / 'market.csv'
    frame = pd.read_csv(path)
    if change == 'day':
        frame.loc[0, 'trade_date'] = '2026-12-15'
    elif change == 'source':
        (folder / 'source.txt').write_text('东财', encoding='utf-8')
    elif change == 'duplicate':
        frame.loc[0, 'code'] = 'sz000001'
    elif change == 'summary':
        (folder / 'summary.json').write_text('{"day":"2026-12-15"}', encoding='utf-8')
    elif change == 'unknown':
        frame['unexpected'] = 1
    elif change == 'volume':
        frame.loc[0, 'volume'] = -1
    else:
        frame.loc[0, 'code'] = 'sz300001'
    frame.to_csv(path, index=False)
    (folder.parent / '2026-12-15').mkdir()
    result = sessions.import_sessions()
    assert result[DAY]['status'] == 'rejected' and 'revision' not in result[DAY]
    assert result['2026-12-15']['status'] == 'missing_market'


def test_revision_and_table_checks(folder):
    revision = sessions.import_sessions()[DAY]['revision']
    root = sessions._STORE / DAY / revision
    with pytest.raises(ValueError, match='版本'):
        sessions.read_market(DAY, '../other')
    with pytest.raises(FileNotFoundError):
        sessions.read_market('2026-12-15', revision)
    other = root.with_name('0' * 64)
    root.rename(other)
    with pytest.raises(ValueError, match='日期或版本'):
        sessions.read_market(DAY, other.name)
    other.rename(root)
    (root / 'market.parquet').write_bytes((root / 'auction.parquet').read_bytes())
    with pytest.raises(ValueError, match='摘要不符'):
        sessions.read_market(DAY, revision)
    assert sessions.import_sessions()[DAY]['status'] == 'rejected'
