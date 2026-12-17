from hashlib import sha256

import pandas as pd
import pytest

from ashare import finance_evidence as evidence, finance_history, paths, sources


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(finance_history, '_STORE', tmp_path / 'archive')
    monkeypatch.setattr(paths, 'DAILY', tmp_path / 'empty')
    day = tmp_path / 'original/2026-12-16'
    day.mkdir(parents=True)
    row = dict(code='sh600000', name='样本', trade_date=day.name, close=10.2, pct=2.,
               volume=3, amount=3000, net_main=-100)
    pd.DataFrame([row, dict(row, code='sh600001', name='ST样本')]).to_csv(day / 'market.csv', index=False)
    (day / 'source.txt').write_text(sources.SINA_SOURCE, encoding='utf-8')
    noon = day / 'midday.csv'
    pd.DataFrame([dict(code='sh600000', name='样本', pct=1, amount=1000, net_main=20)]).to_csv(noon, index=False)
    (day / 'midday_source.txt').write_text(sources.SINA_SOURCE, encoding='utf-8')
    noon.with_suffix('.sha256').write_text(f'{day.name} {sha256(noon.read_bytes()).hexdigest()}', encoding='utf-8')
    return day


def _compare(folder):
    revision = finance_history.import_day(folder)['revision']
    return evidence.compare_day(folder.parent, folder.name, revision)


def test_public_facts_and_eligibility(folder):
    report = _compare(folder)
    assert report['match'] and report['rows'] == report['net_count'] == 1
    assert report['quote'] == '腾讯' and report['source'] == '新浪' and report['available_at'] == 0
    for side in report['example_sh600000'].values():
        assert side == {'dialogue': [10.2, 2., -100], 'web_stock': (20, -120, '')}


@pytest.mark.parametrize('case,issue', [('missing', '午间缺日期校验'), ('wrong', '午间档日期或内容待核'),
                                        ('mixed', '午间与收盘异源')])
def test_unverified_noon_cannot_split(folder, case, issue):
    stamp = folder / 'midday.sha256'
    if case == 'missing':
        stamp.unlink()
    elif case == 'wrong':
        stamp.write_text(stamp.read_text().replace(folder.name, '2026-12-15'), encoding='utf-8')
    else:
        (folder / 'midday_source.txt').write_text('东财', encoding='utf-8')
    item = _compare(folder)['example_sh600000']['parquet']
    assert item['web_stock'] == (None, None, issue)
    assert item['dialogue'][2] == -100


@pytest.mark.parametrize('net,expected,issue', [(0, 0, ''), (None, None, '收盘资金未核'),
                                                (3001, None, '净额超过成交额，已剔除'),
                                                (-1990, -1990, '分段净额与成交额待核')])
def test_net_and_segment_limits(folder, net, expected, issue):
    market = folder / 'market.csv'
    pd.read_csv(market).assign(net_main=net).to_csv(market, index=False)
    report = _compare(folder)
    assert report['match']
    item = report['example_sh600000']['parquet']
    assert item['dialogue'][2] == expected
    assert item['web_stock'] == ((None, None, issue) if issue else (20, -20, ''))


def test_no_fallback_and_stale_source(folder):
    rev = finance_history.import_day(folder)['revision']
    assert evidence.read_market('2026-12-15', rev).empty
    (folder / 'source.txt').write_text('东财', encoding='utf-8')
    report = evidence.compare_day(folder.parent, folder.name, rev)
    assert not report['match'] and 'source.txt' in report['issue']


def test_wrong_source_day_or_modified_value(folder):
    rev = finance_history.import_day(folder)['revision']
    file, = finance_history._STORE.rglob('*.parquet')
    data = finance_history.read_day(folder.name, rev)
    data.assign(source_day='2026-12-15').to_parquet(file)
    assert evidence.read_market(folder.name, rev).empty
    data.assign(close=11.).to_parquet(file)
    report = evidence.compare_day(folder.parent, folder.name, rev)
    assert not report['match'] and report['different_codes'] == {'dialogue': ['sh600000'], 'web_stock': []}
