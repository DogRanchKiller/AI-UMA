import json

import pandas as pd
import pytest

from ashare import flow_audit, industry_flow, paths, sources


DAY = '2026-12-14'
INDUSTRIES = pd.Series({'sh600000': '旧分类', 'sz000001': '银行', 'sh600002': '电力'})


@pytest.fixture
def snapshot(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DAILY', tmp_path)
    folder = paths.day_dir(DAY)
    folder.mkdir()
    (folder / 'market.csv').write_text(
        'code,name,pct,amount,net_main,trade_date,industry\n'
        f'sh600000,浦发银行,3,100,50,{DAY},银行\n'
        f'sz000001,平安银行,-1,100,0,{DAY},\n'
        f'sh600002,甲,0,100,-25,{DAY},\n'
        f'sh600003,ST乙,5,100,90,{DAY},银行\n', encoding='utf8')
    (folder / 'source.txt').write_text('东财', encoding='utf8')
    (folder / 'summary.json').write_text(json.dumps(dict(day=DAY, flow_count=3, flow_total=3)), encoding='utf8')
    return folder


def test_snapshot_members_zero_and_missing_day(snapshot):
    current, prior = flow_audit.history(DAY, 4, limit=2)
    data = flow_audit.industry_day(current, INDUSTRIES)
    assert data['fallback'] == 2 and data['unmapped'] == 0
    assert data['sectors']['银行'] == dict(n=2, priced=2, up=1, down=1, median=1,
                                         covered=2, inflow=1, outflow=0, net_yuan=50)
    assert data['sectors']['电力']['net_yuan'] == -25
    assert prior.day == '2026-12-11' and not flow_audit.industry_day(prior, INDUSTRIES)['sectors']
    json.dumps(data, allow_nan=False)


def test_invalid_amount_excluded_without_rejecting_other_quotes(snapshot):
    path = snapshot / 'market.csv'
    path.write_text(path.read_text(encoding='utf8').replace('100,-25,', '20,-25,'), encoding='utf8')
    result = flow_audit.inspect(DAY, 4)
    assert not result.close.issue and result.close.rejected == 1 and result.close.count == 2
    assert not result.close.ok and not result.board_total
    item = flow_audit.industry_day(result, INDUSTRIES)['sectors']['电力']
    assert item['median'] == 0 and item['covered'] == 0
    assert item['net_yuan'] is item['outflow'] is item['inflow'] is None


def test_sina_breadth_only_and_independent_price_coverage(snapshot):
    (snapshot / 'source.txt').write_text(sources.SINA_SOURCE, encoding='utf8')
    summary = snapshot / 'summary.json'
    mismatch = flow_audit.industry_day(flow_audit.inspect(DAY, 4), INDUSTRIES)
    assert mismatch['sectors']['银行']['median'] == 1 and mismatch['sectors']['银行']['covered'] == 0
    summary.write_text(json.dumps(dict(day=DAY, flow_source='新浪')), encoding='utf8')
    data = flow_audit.industry_day(flow_audit.inspect(DAY, 4), INDUSTRIES)
    assert data['sectors']['银行']['inflow'] == 1 and data['sectors']['电力']['outflow'] == 1
    assert all(row['net_yuan'] is None for row in data['sectors'].values())
    summary.write_text(json.dumps(dict(day=DAY, partial_snapshot=True)), encoding='utf8')
    assert not flow_audit.industry_day(flow_audit.inspect(DAY, 4), INDUSTRIES)['sectors']


def test_industry_sections_keep_missing_days_and_distinguish_sources(snapshot):
    hot = [{'industry': '电力'}]
    md, html = industry_flow.sections(DAY, INDUSTRIES, hot)
    assert '|12-08|12-09|12-10|12-11|12-14|' in md
    assert '|电力|+0.00%|0 涨 0 跌 · 1 只|—|—|—|—|0/1|' in md
    for text in (md, html):
        assert '12-11 缺收盘档' in text and '东财 3/3' in text and '行业补缺 2' in text
        assert '-25元' in text and '+50元' in text and '银行' in text
    (snapshot / 'source.txt').write_text(sources.SINA_SOURCE, encoding='utf8')
    (snapshot / 'summary.json').write_text(json.dumps(dict(day=DAY, flow_source='新浪')), encoding='utf8')
    for text in industry_flow.sections(DAY, INDUSTRIES, hot):
        assert '新浪 3/3' in text and '行业净额 —' in text and '0/1' in text and '1/2' in text
        assert '-25元' not in text and '+50元' not in text


def test_brief_uses_verified_flow_and_contiguous_adjusted_prices(snapshot):
    table = snapshot / 'market.csv'
    market = pd.read_csv(table).assign(close=40)
    market.to_csv(table, index=False)
    dates = pd.bdate_range(end=DAY, periods=30).strftime('%Y-%m-%d')
    bars = pd.DataFrame(dict(date=dates, code='sh600000', volume=10, adj=1, close=range(11, 41)))
    picks = market.iloc[:1].assign(lists='突破')
    for text in industry_flow.sections(DAY, INDUSTRIES, [], picks=picks, bars=bars):
        assert '浦发银行 · 银行 · 突破' in text and '20 日 +100.0%' in text
        assert '近 5 日仅当日可核' in text and '合计 +50元' not in text
    for bad in (bars.drop(17), bars.assign(adj=[2] * 29 + [1]), bars.assign(close=bars.close + 1)):
        more = pd.concat([bad, bars.iloc[:1].assign(date='2026-12-15')])
        md, html = industry_flow.sections(DAY, INDUSTRIES, [], picks=picks, bars=more)
        assert '浦发银行' not in md and 'class="sf-pick"' not in html
    market.loc[0, 'net_main'] = 101
    market.to_csv(table, index=False)
    for text in industry_flow.sections(DAY, INDUSTRIES, [], picks=picks, bars=bars):
        assert '浦发银行' not in text and '当日行业净额待核' in text


def test_pending_only_visible_to_matching_current_publish(snapshot):
    (snapshot / 'rebuild_snapshot.pending').touch()
    summary = json.loads((snapshot / 'summary.json').read_text('utf8'))
    for publishing in (None, dict(summary, flow_count=2)):
        assert not flow_audit.history(DAY, 4, limit=1, publishing=publishing)[0].close.quotes_ok
    assert flow_audit.history(DAY, 4, limit=1, publishing=summary)[0].close.ok
    assert not flow_audit.history('2026-12-15', 4, limit=2, publishing=summary)[1].close.quotes_ok
