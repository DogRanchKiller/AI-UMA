"""历史题材与池内行业：不借其他日期、不借同业、不把缺档当成零。"""
import json
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd
import pytest

from ashare import finance_sector as sector


DAY, NEXT = '2026-12-15', '2026-12-16'
STOCK = 'code,name,reason,high_days\nsh600000,浦发银行,示例,首板\n'
BLOCK = 'rank,block_code,block,up_main,up_all,main_codes\n1,001,示例板块,1,2,sh600000\n'
POOL = 'code,name,industry,boards\nsh600000,浦发银行,银行,1\n'


@pytest.fixture
def root(monkeypatch):
    sector._STORE.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=sector._STORE) as tmp:
        path = Path(tmp).resolve()
        monkeypatch.setattr(sector, '_SOURCE', path / 'source')
        monkeypatch.setattr(sector, '_STORE', path / 'output')
        source = path / 'source'
        (source / 'themes').mkdir(parents=True)
        (source / 'themes' / f'{DAY}.csv').write_text(STOCK, encoding='utf-8')
        (source / 'themes' / f'{DAY}_blocks.csv').write_text(BLOCK, encoding='utf-8')
        folder = source / 'daily' / DAY
        folder.mkdir(parents=True)
        (folder / 'summary.json').write_text(json.dumps({'day': DAY, 'zt': 1}), encoding='utf-8')
        (folder / 'zt.csv').write_text(POOL, encoding='utf-8')
        yield source


def test_missing_day_and_unproven_visibility(root):
    rev = sector.build()['revision']
    assert sector.read_day(NEXT, rev) is None
    assert sector.read_day(DAY, rev)['available_at'] is None
    at = datetime(2026, 12, 16, 9, tzinfo=timezone.utc)
    assert sector.read_day(DAY, rev, as_of=at) is None
    assert not list(sector.search(rev, DAY, NEXT, block='001', as_of=at))
    assert sector.stock_themes([DAY], rev, as_of=at) == {}
    with pytest.raises(ValueError, match='时区'):
        sector.read_day(DAY, rev, as_of=at.replace(tzinfo=None))


def test_versioned_stock_window_and_no_future_membership(root):
    first = sector.build()['revision']
    assert sector.build()['revision'] == first
    (root / 'themes' / f'{NEXT}.csv').write_text(STOCK.replace('sh600000', 'sz000001'), encoding='utf-8')
    (root / 'themes' / f'{NEXT}_blocks.csv').write_text(BLOCK.replace('sh600000', 'sz000001'), encoding='utf-8')
    rev = sector.build()['revision']
    assert first != rev and sector.read_day(NEXT, first) is None
    assert sector.stock_themes([DAY], rev)['sh600000']['counts'] == [1]
    rows = sector.stock_themes([DAY, NEXT], rev)
    assert rows['sh600000']['counts'] == [1, 1]
    assert rows['sh600000']['day'] == DAY
    assert sector.read_day(NEXT, rev)['industries'] == {}
    assert [r['code'] for r in sector.search(rev, DAY, NEXT, block='001')] == ['sh600000', 'sz000001']
    with pytest.raises(ValueError, match='递增'):
        sector.stock_themes([NEXT, DAY], rev)


@pytest.mark.parametrize('replacement', [BLOCK.replace('1,2,sh600000', '2,2,sh600000 sh600000'),
                                         BLOCK.replace('sh600000', 'sh600001'),
                                         BLOCK + BLOCK.splitlines(True)[1]])
def test_bad_membership_quarantines_groups_only(root, replacement):
    (root / 'themes' / f'{DAY}_blocks.csv').write_text(replacement, encoding='utf-8')
    data = sector.read_day(DAY, sector.build()['revision'])
    assert data['groups'] is None and 'groups' in data['issues']
    assert data['stocks']['sh600000']['reason'] == '示例'


def test_missing_file_and_empty_pool_are_distinct(root):
    (root / 'themes' / f'{NEXT}.csv').write_text(STOCK, encoding='utf-8')
    folder = root / 'daily' / DAY
    (folder / 'summary.json').write_text(json.dumps({'day': DAY, 'zt': 0}), encoding='utf-8')
    (folder / 'zt.csv').write_text(POOL.splitlines(True)[0], encoding='utf-8')
    rev = sector.build()['revision']
    assert sector.read_day(NEXT, rev)['groups'] is None
    assert 'zt' not in sector.read_day(DAY, rev)['pools']
    (folder / 'zt.empty').touch()
    assert sector.read_day(DAY, sector.build()['revision'])['pools']['zt']['rows'] == {}


def test_bad_dates_and_duplicate_stock(root):
    stocks = root / 'themes' / f'{DAY}.csv'
    stocks.write_text(STOCK + STOCK.splitlines(True)[1], encoding='utf-8')
    assert sector.read_day(DAY, sector.build()['revision'])['stocks'] is None
    stocks.write_text('code,name,reason,high_days,trade_date\nsh600000,浦发银行,示例,首板,' + NEXT, encoding='utf-8')
    assert '日期不符' in sector.read_day(DAY, sector.build()['revision'])['issues']['stocks']
    (root / 'daily' / DAY / 'summary.json').write_text(json.dumps({'day': NEXT, 'zt': 1}), encoding='utf-8')
    with pytest.raises(ValueError, match='摘要日期'):
        sector.build()


@pytest.mark.parametrize('marker', ['zt_rebuilt', 'zt.ths'])
def test_no_industry_from_later_or_current_info(root, marker):
    (root / 'daily' / DAY / marker).touch()
    data = sector.read_day(DAY, sector.build()['revision'])
    assert data['industries'] == {}
    assert data['pools']['zt']['rows']['sh600000']['industry'] == '银行'


def test_conflicting_labels_and_market_isolation(root):
    rev = sector.build()['revision']
    market = pd.DataFrame({'code': ['sz000001', 'sh600000'], 'trade_date': [DAY, DAY], 'industry': ['', '原称']})
    enriched = sector.market_evidence(market, DAY, rev)
    assert enriched.industry.tolist() == ['', '原称']
    assert pd.isna(enriched.pool_industry.iloc[0]) and enriched.pool_industry.iloc[1] == '银行'
    assert enriched.limit_concepts.iloc[1] == ['001'] and 'pool_industry' not in market
    with pytest.raises(ValueError, match='同日'):
        sector.market_evidence(market, NEXT, rev)
    (root / 'daily' / DAY / 'yzt.csv').write_text(POOL.replace('银行,1', '其他,1'), encoding='utf-8')
    data = sector.read_day(DAY, sector.build()['revision'])
    assert data['industries']['sh600000']['label'] is None
    assert data['industries']['sh600000']['evidence'] == {'zt': '银行', 'yzt': '其他'}
