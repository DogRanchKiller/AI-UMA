import json

import pytest

from ashare import paths, sources, study_flow


DAY = '2026-12-17'


@pytest.fixture
def save(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DAILY', tmp_path)

    def write(day=DAY, *, nets=(536300000, 100000000, -395470000), moves=(1, -2, -3),
              source='东财', noon=False, first=0, industry='通信设备', amount=1000000000):
        folder = paths.day_dir(day)
        folder.mkdir(exist_ok=True)
        data = 'code,name,pct,net_main,amount,industry,trade_date\n'
        for i, (net, pct) in enumerate(zip(nets, moves), first):
            sector = industry if isinstance(industry, str) else industry[i]
            data += f'sh60000{i},公司{i},{pct},{net},{amount},{sector},{day}\n'
        (folder / ('midday.csv' if noon else 'market.csv')).write_text(data, encoding='utf8')
        (folder / ('midday_source.txt' if noon else 'source.txt')).write_text(source, encoding='utf8')
        if not noon:
            summary = dict(day=day, flow_source=sources.FLOW_NAMES[source], flow_total=len(nets))
            (folder / 'summary.json').write_text(json.dumps(summary), encoding='utf8')
        return folder

    return write


def test_direction_change_and_price_conflict(save):
    save()
    result = study_flow.build(DAY)
    json.dumps(result, allow_nan=False)
    item = result['sectors']['通信设备']
    assert item['net_yuan'] == 240830000 and item['conflict']
    leader = item['leader']
    assert leader['flipped'] and leader['rest_yuan'] == -295470000
    assert leader['share'] == pytest.approx(5363 / 6363, abs=1e-6)
    assert leader['rest_up'] == 0 and leader['rest_inflow'] == 1
    assert result['rows'][0]['code'] == 'sh600000'
    assert '+2.41亿' in result['rows'][0]['detail'] and '-2.95亿' in result['rows'][0]['detail']


def test_expansion_then_missing_day_stops_streak(save):
    save('2026-12-14')
    save('2026-12-16')
    save(nets=(30, 10, 20), moves=(3, 2, 1))
    result = study_flow.build(DAY)
    item = result['sectors']['通信设备']
    assert item['streak'] == 2 and '12-15' in item['continuity']
    assert '上涨面扩大' in item['tags'] and '剔除后上涨与净入均过半' in item['tags']
    assert any('12-15 缺收盘档' in gap for gap in result['gaps'])


@pytest.mark.parametrize('prior', [dict(first=1), dict(source=sources.SINA_SOURCE), dict(nets=(1, '', 3))])
def test_incomparable_members_source_or_missing_flow(save, prior):
    save('2026-12-15')
    save('2026-12-16', **prior)
    save()
    item = study_flow.build(DAY)['sectors']['通信设备']
    assert item['streak'] is None and '连续性待核' in item['continuity']


def test_sina_only_counts_and_dated_classification(save):
    save('2026-12-15')
    save(source=sources.SINA_SOURCE, industry='')
    save('2026-12-18', industry='未来行业')
    result = study_flow.build(DAY)
    assert list(result['sectors']) == ['通信设备']
    item = result['sectors']['通信设备']
    assert item['inflow'] == 2 and item['up'] == 1
    assert item['net_yuan'] is item['leader'] is item['conflict'] is item['streak'] is None
    assert '中位数下跌但净入家数更多' in item['tags']
    assert any('沿用 2026-12-15' in text for text in result['gaps'])


def test_noon_only_then_mixed_sources(save):
    save(noon=True, source=sources.SINA_SOURCE)
    result = study_flow.build(DAY)
    assert not result['rows'] and '缺收盘档' in result['gaps'][0]
    save()
    result = study_flow.build(DAY)
    assert any('异源' in text for text in result['gaps'])
    assert result['sectors']['通信设备']['pm_inflow'] is None
    detail = result['rows'][0]['detail']
    assert '午间新浪净入 2/3' in detail and '收盘东财净入 2/3' in detail
    assert '转出' not in detail and '午后净入' not in detail


def test_afternoon_excludes_impossible_turnover_and_keeps_outflow_leader(save):
    save(noon=True, nets=(-30, 40, 500000000), amount=900000000)
    save(nets=(-10, -60, 20))
    item = study_flow.build(DAY)['sectors']['通信设备']
    assert item['pm_count'] == 2 and item['pm_inflow'] == 1
    assert item['out_to_in'] == item['in_to_out'] == 1 and 'pm_yuan' not in item
    assert item['leader']['code'] == 'sh600001' and item['leader']['rest_yuan'] == 10


def test_zero_and_rejected_net_are_distinct(save):
    save(nets=(0, 0, 0))
    item = study_flow.build(DAY)['sectors']['通信设备']
    assert item['net_yuan'] == 0 and item['leader'] is None
    save(nets=(0, 0, 1000000001))
    item = study_flow.build(DAY)['sectors']['通信设备']
    assert item['covered'] == 2 and item['net_yuan'] is None
    assert item['median'] == -2 and item['conflict'] is None


def test_same_members_relative_rotation_and_leader_changes(save):
    industries = ['通信设备'] * 3 + ['电力'] * 2
    save('2026-12-16', nets=(60, 10, 20, 5, 0), moves=(6, 1, 2, -2, -3), industry=industries)
    save(nets=(-70, 20, -10, 20, 10), moves=(-4, -1, 2, 2, 3), industry=industries)
    result = study_flow.build(DAY)
    row = result['rows'][0]
    assert row['members'] == ['sh600000', 'sh600001', 'sh600002']
    assert '价格退潮风险' in row['title'] and '跨日转净出' in row['title']
    assert '排名 1 → 2' in row['detail'] and '上涨 3 → 1 家' in row['detail']
    assert '涨幅第一从公司0 +6.00%换为公司2 +2.00%' in row['detail']
    assert '净入第一从公司0 +60元换为公司1 +20元' in row['detail']
    assert '前一日领先股当日 -70元' in row['detail']
    assert '价格回暖' in result['rows'][1]['title'] and '排名 2 → 1' in result['rows'][1]['detail']
    assert '1 个有价格退潮风险' in result['summary']


def test_price_rotation_independent_of_source_and_tied_leaders(save):
    save('2026-12-16', moves=(3, 3, 1))
    save(source=sources.SINA_SOURCE, moves=(-5, 1, -1))
    row = study_flow.build(DAY)['rows'][0]
    assert '价格退潮风险' in row['title'] and '涨幅第一并列' in row['detail']
    assert '净入第一' not in row['detail'] and '连续性待核' in row['detail']
    save(first=1)
    row = study_flow.build(DAY)['rows'][0]
    assert '轮动待核' in row['detail'] and '退潮' not in row['title']


def test_intraday_reversal_replayed_with_revised_noon(save):
    save(nets=(30, -10, 0))
    save(noon=True, nets=(10, -20, 0), amount=1000)
    original = study_flow.build(DAY)['sectors']['通信设备']
    save(noon=True, nets=(50, -20, 0), amount=1000)
    revised = study_flow.build(DAY)['sectors']['通信设备']
    assert original['pm_yuan'] == 30 and '午后由出转入' in original['split_text']
    assert revised['pm_yuan'] == -10 and '午后由入转出' in revised['split_text']
    assert revised['net_yuan'] == 20 and revised['out_to_in'] == revised['in_to_out'] == 1


def test_sina_reversals_count_only_strict_sign_changes(save):
    save(noon=True, source=sources.SINA_SOURCE, nets=(10, 0, -20), amount=1000)
    save(source=sources.SINA_SOURCE, nets=(5, 10, -20))
    result = study_flow.build(DAY)
    item = result['sectors']['通信设备']
    assert item['in_to_out'] == 1 and item['out_to_in'] == 0
    assert '入转出 1 家，出转入 0 家' in result['rows'][0]['detail']
    assert 'pm_yuan' not in item and '午后由' not in item['split_text']
