import json
from hashlib import sha256

import pandas as pd
import pytest

from ashare import finance_bars, finance_history, finance_reader as reader


DAYS = ['2026-11-30', '2026-12-01', '2026-12-02', '2026-12-03', '2026-12-04', '2026-12-07']
CODE = 'sz000001'


@pytest.fixture
def sample(tmp_path, monkeypatch):
    monkeypatch.setattr(finance_bars, '_STORE', tmp_path / 'bars')
    monkeypatch.setattr(finance_history, '_STORE', tmp_path / 'archive')
    inputs = tmp_path / 'input'
    rows = []
    for i, day in enumerate(DAYS):
        folder = inputs / 'daily' / day
        folder.mkdir(parents=True)
        for code in (CODE, 'sh600000'):
            if i == 3 and code != CODE:
                continue
            rows.append(dict(date=day, code=code, open=10, high=16, low=9, close=10 + i,
                             preclose=10, volume=1.15, amount=1200.25, adj=2))
    pd.DataFrame(rows).to_csv(inputs / 'bars.csv.gz', index=False)
    snap = pd.DataFrame([dict(trade_date=DAYS[-1], code=CODE, name='当日名', close=15, open=10,
                              high=16, low=9, preclose=10, volume=1.15, amount=1200.25, net_main=5)])
    snap.to_csv(folder / 'market.csv', index=False)
    (folder / 'source.txt').write_text('东财', encoding='utf-8')
    history = finance_bars.build(inputs, DAYS[0], DAYS[-1])
    pins = [dict(day=r['day'], layer='bars', revision=r['revision']) for r in history[:-1]]
    pins.append(dict(day=DAYS[-1], layer='market', revision=finance_history.import_day(folder)['revision']))
    path = tmp_path / 'versions.json'
    path.write_text(json.dumps(pins), encoding='utf-8')
    return path, pins, folder


def test_fixed_revision_and_no_identity_backfill(sample):
    path, pins, folder = sample
    (folder / 'source.txt').write_text('待确认', encoding='utf-8')
    other = finance_history.import_day(folder)
    assert other['revision'] != pins[-1]['revision']
    data = reader.read_range(DAYS[0], DAYS[-1], path)
    early = data.loc[data.layer.eq('bars')]
    assert early[['name', 'eligible', 'net_main', 'flow_source', 'quote_batch']].isna().all().all()
    assert early.amount_precision.eq('bars_limited').all()
    assert data[['industry', 'isST', 'available_at']].isna().all().all()
    latest = data.loc[data.layer.eq('market')].iloc[0]
    assert latest.revision == pins[-1]['revision'] and latest.net_main == 5 and latest['name'] == '当日名'
    assert pd.isna(latest.adj) and latest.volume_shares == 115
    pins[-1]['revision'] = other['revision']
    path.write_text(json.dumps(pins), encoding='utf-8')
    revised = reader.read_range(DAYS[-1], DAYS[-1], path).iloc[0]
    assert revised.flow_source == 'unknown' and pd.isna(revised.net_main) and revised.reported_net_yuan == 5


def test_business_checks_and_ma_crossing_layers(sample):
    path, _, _ = sample
    data = reader.read_range(DAYS[0], DAYS[-1], path)
    raw = reader.research_ma(data, adjusted=False)
    adjusted = reader.research_ma(data, adjusted=True)
    assert raw.loc[(DAYS[-1], CODE), 'ma5'] == 13
    assert adjusted.loc[(DAYS[-2], CODE), 'ma5'] == 24
    assert pd.isna(adjusted.loc[(DAYS[-1], CODE), 'ma5'])
    assert pd.isna(raw.loc[(DAYS[-2], 'sh600000'), 'ma5'])
    subset = data.loc[~data.date.eq(DAYS[3]) & data.code.eq(CODE)]
    assert reader.research_ma(subset, adjusted=False).ma5.isna().all()
    assert reader.price_checks(data).all()
    data.loc[data.date.eq(DAYS[-1]), 'close'] = 15.001
    data.loc[data.date.eq(DAYS[-2]), 'high'] = 10
    assert reader.price_checks(data).sum() == len(data) - 3


@pytest.mark.parametrize('conflict', ['version', 'layer', 'same'])
def test_duplicate_day_refused(sample, conflict):
    path, pins, _ = sample
    other = dict(pins[-1])
    if conflict == 'version':
        other['revision'] = 'b' * 64
    if conflict == 'layer':
        other['layer'] = 'bars'
    path.write_text(json.dumps([*pins, other]), encoding='utf-8')
    with pytest.raises(ValueError, match='修订冲突'):
        reader.read_range(DAYS[0], DAYS[-1], path)


def test_missing_pin_and_missing_file_never_select_another_version(sample):
    path, pins, _ = sample
    path.write_text(json.dumps(pins[1:]), encoding='utf-8')
    with pytest.raises(ValueError, match=DAYS[0]):
        reader.read_range(DAYS[0], DAYS[-1], path)
    pins[-1]['revision'] = '0' * 64
    path.write_text(json.dumps(pins), encoding='utf-8')
    with pytest.raises(FileNotFoundError):
        reader.read_range(DAYS[0], DAYS[-1], path)
    earlier = reader.read_range(DAYS[0], DAYS[-2], path)
    assert len(earlier) == 9 and earlier.net_main.isna().all()


def test_embedded_revision_is_checked(sample):
    path, pins, _ = sample
    day = DAYS[0]
    actual = finance_bars.read_day(day, pins[0]['revision'])
    pins[0]['revision'] = 'a' * 64
    actual.to_parquet(finance_bars._STORE / day / ('a' * 64 + '.parquet'), index=False)
    path.write_text(json.dumps(pins), encoding='utf-8')
    with pytest.raises(ValueError, match='版本'):
        reader.read_range(day, day, path)


@pytest.fixture
def posthoc(tmp_path, monkeypatch):
    monkeypatch.setattr(finance_bars, '_STORE', tmp_path / 'bars')
    monkeypatch.setattr(finance_history, '_STORE', tmp_path / 'market')
    inputs = tmp_path / 'input'
    rows, pins = [], []
    for i, day in enumerate(('2026-12-10', '2026-12-11', '2026-12-14', '2026-12-15', '2026-12-16')):
        folder = inputs / 'daily' / day
        folder.mkdir(parents=True)
        snap = []
        for code in (CODE, 'sh600255'):
            split = code == CODE and i >= 2
            row = dict(date=day, code=code, open=10, high=15, low=5, close=10 + i,
                       preclose=5.5 if split and i == 2 else 9 + i, volume=100, amount=100000,
                       adj=4 if split else 2)
            rows.append(row)
            if i and not (i == 2 and code == 'sh600255'):
                snap.append(dict(row, trade_date=day, name='样本', net_main=10))
        if snap:
            pd.DataFrame(snap).drop(columns=['adj', 'date']).to_csv(folder / 'market.csv', index=False)
            (folder / 'source.txt').write_text('东财', encoding='utf-8')
            pins.append(dict(day=day, layer='market', revision=finance_history.import_day(folder)['revision']))
    reference = inputs / 'bars.csv.gz'
    pd.DataFrame(rows).to_csv(reference, index=False)
    anchor, = finance_bars.build(inputs, '2026-12-10', '2026-12-10')
    pins.insert(0, dict(day=anchor['day'], layer='bars', revision=anchor['revision']))
    versions = tmp_path / 'pins.json'
    versions.write_text(json.dumps(pins), encoding='utf-8')
    return dict(start='2026-12-10', end='2026-12-16', versions=versions, reference=reference,
                versions_sha256=sha256(versions.read_bytes()).hexdigest(),
                bars_sha256=sha256(reference.read_bytes()).hexdigest())


def test_posthoc_is_separate_and_research_gap_needs_two_sides(posthoc):
    strict = reader.read_posthoc(**posthoc).set_index(['date', 'code'])
    assert strict.loc[('2026-12-14', CODE), 'adj'] == 4
    assert ('2026-12-14', 'sh600255') not in strict.index
    assert pd.isna(strict.loc[('2026-12-16', 'sh600255'), 'adj'])
    full = reader.read_posthoc(**posthoc, include_gap=True)
    added, = full.loc[full.layer.eq('research_bar')].to_dict('records')
    assert added['code'] == 'sh600255' and added['revision'] == posthoc['bars_sha256']
    assert all(pd.isna(added[k]) for k in ('name', 'industry', 'eligible', 'isST', 'net_main',
                                         'flow_source', 'available_at', 'quote_batch', 'observed_at'))
    ma = reader.research_ma(full, adjusted=True)
    assert ma.loc[('2026-12-16', 'sh600255'), 'ma5'] == 24
    assert ma.loc[('2026-12-16', CODE), 'ma5'] == 39.6
    until = reader.read_posthoc(**dict(posthoc, end='2026-12-14'), include_gap=True)
    assert not until.layer.eq('research_bar').any()
    original = reader.read_range(posthoc['start'], posthoc['end'], posthoc['versions'])
    assert len(original) == 9 and original.loc[original.layer.eq('market'), 'adj'].isna().all()


@pytest.mark.parametrize('key', ['reference', 'versions'])
def test_posthoc_file_change_blocked(posthoc, key):
    with posthoc[key].open('ab') as file:
        file.write(b' ')
    with pytest.raises(ValueError, match='SHA256'):
        reader.read_posthoc(**posthoc)


@pytest.mark.parametrize('fault', ['open', 'high', 'low', 'close', 'preclose', 'volume',
                                   'duplicate', 'missing', 'factor', 'bad_seam', 'anchor'])
def test_posthoc_ambiguous_link_blocks_downstream(posthoc, fault):
    path = posthoc['reference']
    table = pd.read_csv(path)
    selected = table.code.eq(CODE) & table.date.eq('2026-12-10' if fault == 'anchor' else '2026-12-14')
    if fault == 'duplicate':
        table = pd.concat([table, table.loc[selected]])
    elif fault == 'missing':
        table = table.loc[~selected]
    elif fault in ('factor', 'bad_seam', 'anchor'):
        table.loc[selected, 'adj'] = 0 if fault == 'factor' else 3
    else:
        table.loc[selected, fault] += 1
    table.to_csv(path, index=False)
    # 即使另一文件被显式锁定，逐行和接缝核对也必须独立生效。
    posthoc['bars_sha256'] = sha256(path.read_bytes()).hexdigest()
    result = reader.read_posthoc(**posthoc, include_gap=True)
    assert result.loc[result.code.eq(CODE) & result.date.ge('2026-12-14'), 'adj'].isna().all()
    assert result.loc[result.code.eq('sh600255'), 'adj'].notna().all()


@pytest.fixture
def cross_source(tmp_path, monkeypatch):
    """复现实际 14+9 日期边界和两组原报昨收，其余价量用构造值。"""
    from ashare.archive_identity import RELEASE_SHA256

    monkeypatch.setattr(finance_bars, '_STORE', tmp_path / 'bars')
    monkeypatch.setattr(finance_history, '_STORE', tmp_path / 'archive')
    dates = pd.bdate_range('2026-11-16', '2026-12-16').strftime('%Y-%m-%d').tolist()
    inputs = tmp_path / 'input'
    rows, pins = [], []
    for day in dates:
        folder = inputs / 'daily' / day
        folder.mkdir(parents=True)
        for code, price in [('sh600763', 34.47), ('sh600380', 10.13), (CODE, 10)]:
            rows.append(dict(date=day, code=code, open=price, high=price, low=price, close=price,
                             preclose=price, volume=100, amount=10000 * price, adj=2))
        if day > '2026-12-03':
            snap = pd.DataFrame(rows[-3:]).drop(columns=['adj', 'date']).assign(trade_date=day, name='样本')
            snap.to_csv(folder / 'market.csv', index=False)
            pins.append(dict(day=day, layer='market', revision=finance_history.import_day(folder)['revision']))
    reference = inputs / 'bars.csv.gz'
    pd.DataFrame(rows).to_csv(reference, index=False)
    evidence = []
    for item in finance_bars.build(inputs, dates[0], '2026-12-03'):
        day, revision = item['day'], item['revision']
        pins.append(dict(day=day, layer='bars', revision=revision))
        evidence.append(finance_bars.read_day(day, revision))
    proof = pd.concat(evidence, ignore_index=True)
    for k in ('open', 'high', 'low', 'close', 'preclose'):
        proof['study_' + k] = proof[k]
    proof.loc[proof.day.eq('2026-11-25') & proof.code.eq('sh600763'), 'study_preclose'] = 34.02
    proof.loc[proof.day.eq('2026-12-01') & proof.code.eq('sh600380'), 'study_preclose'] = 9.58
    file = tmp_path / 'precision.parquet'
    proof.assign(study_sha256=RELEASE_SHA256, study_gap=False, study_tradestatus=1).to_parquet(file, index=False)
    monkeypatch.setattr(reader, '_PRECISION', file)
    monkeypatch.setattr(reader, '_PRECISION_SHA256', sha256(file.read_bytes()).hexdigest())
    versions = tmp_path / 'versions.json'
    versions.write_text(json.dumps(pins), encoding='utf-8')
    return dict(versions=versions, reference=reference, versions_sha256=sha256(versions.read_bytes()).hexdigest(),
                bars_sha256=sha256(reference.read_bytes()).hexdigest())


def test_cross_source_blocks_from_conflict_not_before(cross_source):
    full = reader.read_cross_source('2026-11-16', '2026-12-16', **cross_source)
    early = reader.read_cross_source('2026-11-16', '2026-11-24', **cross_source)
    cols = ['date', 'code', 'local_adj', 'adj', 'preclose', 'study_preclose', 'study_status', 'blocked_since']
    pd.testing.assert_frame_equal(early[cols], full.loc[full.date.le('2026-11-24'), cols].reset_index(drop=True))
    assert early.blocked_since.isna().all()
    first = full.loc[full.code.eq('sh600763') & full.date.eq('2026-11-25')].iloc[0]
    assert (first.preclose, first.study_preclose, first.local_adj) == (34.47, 34.02, 2)
    assert first.study_status == 'preclose_conflict' and pd.isna(first.adj)
    assert full.loc[full.date.ge('2026-12-04'), 'study_status'].eq('not_covered').all()
    ma = reader.research_ma(full, adjusted=True)
    assert ma.loc[('2026-11-25', 'sh600380'), 'ma5'] == 20.26
    assert pd.isna(ma.loc[('2026-12-01', 'sh600380'), 'ma5'])
    assert ma.loc[('2026-12-16', 'sh600763')].isna().all()
    assert ma.loc[('2026-12-16', CODE), 'ma20'] == 20
    late = reader.read_cross_source('2026-12-15', '2026-12-16', **cross_source)
    assert late.loc[late.code.eq('sh600380'), 'blocked_since'].eq('2026-12-01').all()


@pytest.mark.parametrize('fault', ['digest', 'revision', 'study_sha256', 'day', 'code', 'preclose'])
def test_cross_source_wrong_proof_rejected(cross_source, monkeypatch, fault):
    path = reader._PRECISION
    if fault == 'digest':
        with path.open('ab') as out:
            out.write(b' ')
    else:
        proof = pd.read_parquet(path)
        proof.loc[0, fault] = {'day': '2026-11-17', 'code': 'sh601000', 'preclose': 34.02}.get(fault, 'a' * 64)
        proof.to_parquet(path, index=False)
        monkeypatch.setattr(reader, '_PRECISION_SHA256', sha256(path.read_bytes()).hexdigest())
    with pytest.raises(ValueError, match='精度档'):
        reader.read_cross_source('2026-11-16', '2026-12-16', **cross_source)


@pytest.mark.parametrize('day,layer,original', [('2026-11-16', finance_bars, 10.78),
                                                ('2026-12-16', finance_history, 10.40)])
def test_locked_parquet_same_revision_tampered_close(tmp_path, monkeypatch, day, layer, original):
    from ashare import finance_evidence, finance_lookup, finance_timeline

    versions = finance_history._LOCK.with_name('versions.json')
    pin, = [v for v in json.loads(versions.read_bytes()) if v['day'] == day]
    rev = pin['revision']
    data = layer.read_day(day, rev)
    selected = data.code.eq('sh600000')
    assert data.loc[selected, 'close'].item() == original
    data.loc[selected, 'close'] += .01
    folder = tmp_path / day
    folder.mkdir()
    data.to_parquet(folder / f'{rev}.parquet', index=False, compression='zstd')
    monkeypatch.setattr(layer, '_STORE', tmp_path)
    with pytest.raises(ValueError, match='Parquet.*SHA256'):
        reader.read_range(day, day, versions)
    with pytest.raises(ValueError, match='Parquet.*SHA256'):
        finance_lookup._recent('sh600000', day)
    if layer is finance_history:
        with pytest.raises(ValueError, match='Parquet.*SHA256'):
            finance_timeline.timeline('sh600000', day, day)
        with pytest.raises(ValueError, match='Parquet.*SHA256'):
            finance_evidence.read_market(day, rev)
        with pytest.raises(ValueError, match='Parquet.*SHA256'):
            layer.read_day(day, rev, columns=['code'])


def test_locked_manifest_and_lock_tampering(tmp_path, monkeypatch):
    lock = tmp_path / 'parquet-lock.json'
    lock.write_bytes(finance_history._LOCK.read_bytes())
    versions = tmp_path / 'versions.json'
    versions.write_bytes(finance_history._LOCK.with_name('versions.json').read_bytes() + b' ')
    monkeypatch.setattr(finance_history, '_LOCK', lock)
    with pytest.raises(ValueError, match='批次版本清单 SHA256'):
        reader.read_range('2026-11-16', '2026-11-16', versions)
    lock.write_bytes(b'{}')
    with pytest.raises(ValueError, match='摘要锁 SHA256'):
        reader.read_range('2026-11-16', '2026-11-16', versions)


def test_locked_batch_scope_excludes_unrelated_revisions(sample, tmp_path, monkeypatch):
    records = finance_history.batch_lock()['files']
    assert len(records) == 23
    assert {row['revision'][:16] for row in records} == finance_history._LOCK_PREFIXES
    monkeypatch.setattr(finance_history, '_LOCK', tmp_path / 'absent' / 'parquet-lock.json')
    assert len(reader.read_range(DAYS[0], DAYS[-1], sample[0])) == 10
    with pytest.raises(ValueError, match='摘要锁缺失'):
        finance_history.batch_lock()
