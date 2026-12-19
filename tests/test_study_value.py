import gzip
import json
import os
from datetime import datetime

import pytest

from ashare import paths, study_value


DAY = '2026-12-17'
A = 'sh600101'


@pytest.fixture
def archive(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(paths, 'DAILY', tmp_path / 'daily')
    (tmp_path / 'decision').mkdir()

    def save(day=DAY, *, update=None, quotes=None, reports=None):
        folder = paths.day_dir(day)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'summary.json').write_text(json.dumps(dict(day=day)), encoding='utf8')
        (folder / 'source.txt').write_text('东财', encoding='utf8')
        stocks = [('甲', '机械'), ('乙', '机械'), ('丙', '机械'), ('丁', '机械'), ('戊', '机械'),
                  ('银行甲', '银行Ⅱ'), ('证券甲', '证券Ⅱ'), ('保险甲', '保险Ⅱ'), ('*ST退', '机械')]
        lines = ['code,name,industry,close,pct,volume,amount,trade_date']
        for i, (name, industry) in enumerate(stocks, 1):
            lines.append(f'sh60010{i},{name},{industry},{10*i},1,100,10000,{day}')
        (folder / 'market.csv').write_text('\n'.join(lines), encoding='utf8')
        (folder / 'picks.csv').write_text('code,list,close\nsh600101,first,10\n', encoding='utf8')
        feed = dict(day=day, updated=update or day + 'T18:00', reports=reports or {}, quotes=quotes or {},
                    news={}, funds={})
        (tmp_path / 'decision' / f'{day}.json').write_text(json.dumps(feed), encoding='utf8')
        return folder

    return save


def test_revision_visible_only_after_disclosure_and_cash_uses_consolidated_net(archive, monkeypatch):
    annual = dict(type='财报', period='2025-12-31', published='2026-03-30', version=1,
                  data=dict(net=10, profit=9, core=6, ocf=6, capex=4, shares=100000000),
                  ref='年报', url='https://example.org/annual.pdf')
    revision = dict(annual, published=DAY, time='18:00', version=2, ref='更正公告', data=dict(annual['data'], net=8))
    future = dict(annual, published='2026-12-18', version=3, data=dict(annual['data'], net=1))
    firm = dict(kind='一般企业', unit='亿元', records=[future, revision, annual])
    monkeypatch.setattr(study_value.assets, 'text', lambda name: json.dumps({A: firm}))
    archive('2026-12-16')
    archive()
    previous = study_value.build('2026-12-16')['byCode'][A]['report']
    current = study_value.build(DAY)['byCode'][A]
    assert previous['cashRatio'] == .6 and len(previous['versions']) == 1
    assert current['report']['cashRatio'] == .75
    assert current['report']['coreRatio'] == pytest.approx(2/3)
    assert current['report']['cashAfterCapex'] == 200000000
    assert [r['ref'] for r in current['report']['versions']] == ['年报', '更正公告']
    assert 'scenarios' not in current  # 只有过期年报


def test_peers_financials_and_strict_json(archive):
    summary = dict(source='新浪', published='2026-10-29', period='2026-09-30', profit=100, ocf=-20,
                   core=-5, roe=float('nan'), bv=5, ttm=2)
    reports = {f'sh60010{i}': summary for i in range(1, 10)}
    quotes = {c: dict(pe=pe, pb=2) for c, pe in zip(reports, (5, 10, 15, 20, -3, 90, 80, 70, 100))}
    archive(reports=reports, quotes=quotes)
    result = study_value.build(DAY)
    json.dumps(result, allow_nan=False)
    assert result['coverage']['market'] == 8
    stock = result['byCode'][A]
    assert stock['peerMultiples'] == {'sh600102': 10, 'sh600103': 15, 'sh600104': 20}
    assert stock['peerMedian'] == 15 and stock['scenarios'] == [21.6, 30, 39.6]
    assert stock['report']['cashRatio'] is None
    assert '盈利但经营净现金为负' in result['rows'][0]['detail']
    assert 'scenarios' not in result['byCode']['sh600105']
    for i, kind in enumerate(('银行', '券商', '保险'), 6):
        firm = result['byCode'][f'sh60010{i}']
        assert (firm['kind'], firm['metric'], firm['base']) == (kind, 'PB', 5)
        assert 'cashRatio' not in firm['report'] and firm['peerCount'] == 0
        assert firm['anchorSource'] == '自身收盘隐含'


def test_broad_archive_same_period_fallback_and_snapshot_date(archive):
    summary = dict(source='新浪', published='2026-10-29', period='2026-09-30', profit=100, ttm=1)
    archive(reports={A: summary}, quotes={A: dict(pe=9)})
    path = paths.DATA / 'research/factor-study/quality/visible.csv.gz'
    path.parent.mkdir(parents=True)
    with gzip.open(path, 'wt', encoding='utf8') as f:
        f.write('code,period,published,net_profit,roe,eps_ttm,gross_margin,net_margin,revenue,cfo_to_profit,debt_ratio\n')
        for i in range(1, 7):
            f.write(f'sh60010{i},2026-09-30,2026-10-29,200,0.1,{2 if i != 5 else -1},,,,0.7,0.4\n')
        f.write('sh600102,2025-09-30,2025-10-25,100,0.2,1,,,,0.6,0.5\n')
    stamp = datetime(2026, 12, 14).timestamp()
    os.utime(path, (stamp, stamp))
    stocks = study_value.build(DAY)['byCode']
    assert stocks[A]['peerSource'] == 'BaoStock估算'
    assert stocks[A]['multiple'] == 9 and stocks[A]['peerMedian'] == 15
    assert stocks[A]['base'] == 2 and stocks[A]['scenarios'] == [21.6, 30, 39.6]
    assert stocks['sh600102']['report']['yoy'] == 100
    assert stocks['sh600102']['report']['cashRatio'] == .7
    assert 'scenarios' not in stocks['sh600106']  # 银行没有每股净资产，不能使用 EPS
    stamp = datetime(2026, 12, 18).timestamp()
    os.utime(path, (stamp, stamp))
    delayed = study_value.build(DAY)
    assert delayed['coverage']['profit'] == 1 and delayed['byCode'][A]['peerCount'] == 0


def test_future_report_late_batch_and_missing_close(archive):
    report = dict(source='新浪', published='2026-12-18', period='2026-09-30', profit=20, ttm=1)
    archive(reports={A: report})
    assert not study_value.build(DAY)['byCode'][A]['report']
    folder = archive(reports={A: dict(report, published=DAY)}, quotes={A: dict(pe=10)},
                     update='2026-12-17T17:00:00+00:00')
    stock = study_value.build(DAY)['byCode'][A]
    assert not stock['report'] and stock['multiple'] is None
    (folder / 'market.csv').rename(folder / 'midday.csv')
    missing = study_value.build(DAY)
    assert missing['rows'] == [] and missing['byCode'] == {} and '缺收盘档' in missing['gaps']


def test_non_main_board_invalidates_market_archive(archive):
    folder = archive()
    with (folder / 'market.csv').open('a', encoding='utf8') as f:
        f.write(f'\nsz300123,创业板,机械,100,1,100,10000,{DAY}')
    report = study_value.build(DAY)
    assert report['gaps'] and not report['rows']


def test_contract_revision_scope_and_collection():
    framework = dict(type='框架', amount=500000)
    contract = dict(type='合同', order='A', subject='子公司', product='甲', term='四季度', scope='全部',
                    ref='签署公告', version=1, published='2026-12-01', effective='2026-12-01',
                    price=100, unitCost=70, volume=1000)
    cut = dict(contract, type='修订', version=2, price=90, published='2026-12-15', effective=DAY, ref='修订公告')
    later = dict(cut, published='2026-12-18', version=3, price=75)
    terms = [framework, later, cut, contract, cut]
    args = dict(fulfillment=.8, unit_cost_change=.1, delay_days=10, period_days=100, fixed_expense=6500)
    assert study_value.order_scenario([framework], DAY, **args) is None
    before = study_value.order_scenario(terms, '2026-12-16', **args)
    assert before['sales'] == 80000 and before['terms'] == [contract]
    after = study_value.order_scenario(terms, DAY, **args)
    assert after['terms'] == [contract, cut]
    assert after['delivered'] == 800 and after['sales'] == 72000
    assert after['grossProfit'] == pytest.approx(10400)
    assert after['requiredVolume'] == pytest.approx(2307.69230769)
    assert after['breakEvenVolume'] == pytest.approx(500)
    assert after['costCutAtSameVolume'] == pytest.approx(1 / 7)
    assert after['delayedCash'] == 7200
    for changed in [dict(cut, subject='母公司'), dict(cut, scope='部分'), dict(cut, volume=800), dict(cut, price=None)]:
        with pytest.raises(ValueError):
            study_value.order_scenario([contract, changed], DAY, **args)
    with pytest.raises(ValueError, match='冲突'):
        study_value.order_scenario(terms + [dict(cut, price=85)], DAY, **args)


def test_margin_unattainable_and_absent_values():
    args = dict(gross_margin=.2, price_cut=.1, unit_cost_change=.125, fulfillment=.5,
                delay_days=120, period_days=90, revenue=1000)
    zero = study_value.margin_scenario(**args)
    assert zero['grossProfit'] == 0 and zero['volumeMultiple'] is None
    assert zero['delayedCash'] == 450 and zero['delivered'] is None
    loss = study_value.margin_scenario(**dict(args, unit_cost_change=.25))
    assert loss['grossProfit'] == pytest.approx(-50) and loss['requiredVolume'] is None
    partial = study_value.margin_scenario(**dict(args, gross_margin=None))
    assert partial['grossProfit'] is None and partial['delayedCash'] == 450
    for invalid in [dict(gross_margin=float('nan')), dict(fulfillment=1.01), dict(period_days=0),
                    dict(price_cut=-1), dict(delay_days=-1), dict(revenue=False)]:
        with pytest.raises(ValueError):
            study_value.margin_scenario(**dict(args, **invalid))


def test_pressure_visible_with_and_without_original(archive, monkeypatch):
    report = dict(period='2026-09-30', published='2026-10-29', source='新浪', revenue=273000000, profit=20, ttm=2)
    archive(reports={A: report, 'sh600102': report, 'sh600106': report})
    statement = dict(type='财报', period=report['period'], published=report['published'], ref='三季报第 8 页',
                     version=1, data=dict(revenue=273000, cost=218400, profit=200, received=250000), prior={})
    firm = dict(kind='一般企业', unit='千元', records=[statement])
    monkeypatch.setattr(study_value.assets, 'text', lambda name: json.dumps({A: firm}))
    result = study_value.build(DAY)
    rows = {r['code']: r for r in result['rows']}
    original = rows[A]['detail']
    assert '需增量 5.26%' in original and '需增量 9.89%' in original and '需降本 1.25%' in original
    assert '晚收 1 天多占用约 89.10 万元' in original and '三季报第 8 页' in original
    assert '缺三表原文' in rows['sh600102']['title'] and '毛利率缺失' in rows['sh600102']['detail']
    assert '情景试算未验证' in rows['sh600102']['detail']
    assert '晚收 1 天' in rows['sh600102']['detail'] and '需增量' not in rows['sh600102']['detail']
    assert '压力试算' not in rows['sh600106']['detail']
    assert result['coverage']['cashStress'] == 2 and result['coverage']['marginStress'] == 1
    assert any('框架上限' in s for s in result['gaps'])
    json.dumps(result, allow_nan=False)


def test_pressure_archive_matching_does_not_infer_order_profit(archive):
    report = dict(period='2026-09-30', published='2026-10-29', source='新浪', revenue=273000000, profit=20)
    archive(reports={A: report, 'sh600102': dict(report, published='2026-10-30')})
    path = paths.DATA / 'research/factor-study/quality/visible.csv.gz'
    path.parent.mkdir(parents=True)
    with gzip.open(path, 'wt', encoding='utf8') as f:
        f.write('code,period,published,net_profit,roe,eps_ttm,gross_margin,net_margin,revenue,cfo_to_profit,debt_ratio\n')
        for code in (A, 'sh600102', 'sh600103'):
            f.write(f'{code},2026-09-30,2026-10-29,200,0.1,2,0.2,,,0.7,0.4\n')
    stamp = datetime(2026, 12, 14).timestamp()
    os.utime(path, (stamp, stamp))
    result = study_value.build(DAY)
    stock = result['byCode'][A]['pressure']
    assert stock['marginSource'] == 'BaoStock' and stock['partial']['grossProfit'] is None
    assert stock['price']['requiredVolume'] is None and stock['partial']['delayedCash'] == 891000
    assert result['byCode']['sh600102']['pressure']['marginSource'] is None
    assert 'partial' not in result['byCode']['sh600103']['pressure']
    assert 'BaoStock毛利率' in result['rows'][0]['detail'] and '订单量价未核' in result['rows'][0]['detail']
