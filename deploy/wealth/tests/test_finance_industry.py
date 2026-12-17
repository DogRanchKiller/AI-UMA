"""截面起止日、分源更新、缺失和旧行业隔离。"""
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd
import pytest

from ashare import finance_industry as industry


BAO = ('updateDate,code,industry,industryClassification\n'
       '2025-06-29,sh.600000,J66货币金融服务,证监会行业分类\n'
       '2025-06-29,sz.000001,,证监会行业分类\n')


@pytest.fixture
def sample(monkeypatch):
    industry.storage._STORE.mkdir(exist_ok=True, parents=True)
    with TemporaryDirectory(dir=industry.storage._STORE) as tmp:
        root = Path(tmp).resolve()
        monkeypatch.setattr(industry, '_ROOT', root)
        monkeypatch.setattr(industry.storage, '_STORE', root / 'output')
        (root / 'bao').mkdir()
        (root / 'csrc').mkdir()
        (root / 'bao/2025-07-01.csv').write_text(BAO, encoding='utf-8-sig')
        (root / 'csrc/2025-04-01.csv').write_text('code,industry\nsh600000,01\nsz000001,01\n', encoding='utf-8')
        yield root


def test_sources_never_mix_and_exact_date_bounds(sample):
    rev = industry.build()['revision']
    assert industry.read_industry('2025-07-01', rev, 'bao')['status'] == 'no_prior'
    assert industry.read_industry('2025-07-02', rev, 'csrc')['codes']['sh600000'] == '01'
    bao = industry.read_industry('2025-07-02', rev, 'bao')
    assert bao['codes'] == {'sh600000': '66'} and bao['names'] == {'66': '货币金融服务'}
    assert industry.read_industry('2026-07-01', rev, 'bao')['codes'] == bao['codes']
    expired = industry.read_industry('2026-07-02', rev, 'bao')
    assert expired['status'] == 'expired' and not expired['codes']


def test_new_snapshot_does_not_backfill_from_old_one(sample):
    old = industry.build()['revision']
    later = BAO.replace('2025-06-29', '2025-07-02').replace('sh.600000', 'sh.600001')
    (sample / 'bao/2025-07-02.csv').write_text(later, encoding='utf-8')
    new = industry.build()['revision']
    assert new != old
    assert industry.read_industry('2025-07-03', old, 'bao')['codes'] == {'sh600000': '66'}
    assert industry.read_industry('2025-07-02', new, 'bao')['codes'] == {'sh600000': '66'}
    assert industry.read_industry('2025-07-03', new, 'bao')['codes'] == {'sh600001': '66'}


@pytest.mark.parametrize('bad', [BAO.replace('sz.000001', 'sh600000'),
                                 BAO.replace('2025-06-29', '2025-08-01'),
                                 BAO.replace('证监会行业分类', '其他分类')])
def test_malformed_revision_cannot_displace_valid_snapshot(sample, bad):
    (sample / 'bao/2025-07-02.csv').write_text(bad, encoding='utf-8')
    result = industry.build()
    assert 'bao/2025-07-02.csv' in result['rejected']
    assert industry.read_industry('2025-08-02', result['revision'], 'bao')['stamp'] == '2025-07-01'


def test_unknown_publishing_time_never_implied_by_update_date(sample):
    rev = industry.build()['revision']
    result = industry.read_industry('2025-07-03', rev, 'bao', as_of=datetime(2025, 7, 4, tzinfo=timezone.utc))
    assert result['status'] == 'visibility_unknown' and not result['codes']
    with pytest.raises(ValueError, match='时区'):
        industry.read_industry('2025-07-03', rev, 'bao', as_of=datetime(2025, 7, 3))


def test_market_keeps_unknowns_out_of_denominators_and_ignores_other_labels(sample):
    day = '2025-07-03'
    rev = industry.build()['revision']
    market = pd.DataFrame(dict(code=['sh600000', 'sz000001', 'sh600002', 'sh600003'],
                               name=['浦发银行', '平安银行', '甲公司', '*ST乙'], industry='其他行业',
                               close=10, volume=100, trade_date=day, pct=[-0.5, None, 10, 1]))
    bao = industry.industry_stats(market, day, rev, 'bao')
    assert (bao['eligible'], bao['matched'], bao['unmatched']) == (3, 1, 2)
    assert bao['blank'] == ['sz000001'] and bao['absent'] == ['sh600002']
    csrc = industry.industry_stats(market, day, rev, 'csrc')
    assert csrc['sectors'] == {'01': dict(n=2, priced=1, up=0, down=1, median=-0.5)}
    assert market.industry.eq('其他行业').all()
    with pytest.raises(ValueError, match='错日'):
        industry.industry_stats(market, '2025-07-04', rev, 'bao')
    expired_day = '2026-07-02'
    expired = industry.industry_stats(market.assign(trade_date=expired_day), expired_day, rev, 'bao')
    assert expired['matched'] is None and expired['sectors'] is None
