import json
from datetime import date

import pandas as pd
import pytest

from ashare import paths, scout_track


DAY = '2026-09-30'
D1, D2, D3 = '2026-10-08', '2026-10-09', '2026-10-12'
TODAY = date.fromisoformat(D3)
A, B, C, D = 'sh600000', 'sz000001', 'sz000002', 'sz000003'


@pytest.fixture
def universe(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(paths, 'DAILY', tmp_path/'daily')
    return {
        A: dict(name='甲', industry='电子', close=10, groups=['趋势波段', '收盘新高'], origin='四榜外'),
        B: dict(name='乙', industry='电子', close=10, groups=['回调', '突破'], origin='回调、突破'),
        C: dict(name='丙', industry='电子', close=10, groups=[], origin='四榜外'),
        D: dict(name='丁', industry='', close=10, groups=['趋势波段'], origin='四榜归属待核'),
    }


def _market(day, *rows):
    folder = paths.day_dir(day)
    folder.mkdir(parents=True)
    frame = pd.DataFrame(rows, columns=['code', 'preclose', 'open', 'close'])
    frame.assign(name='当日报价', industry='新行业', volume=100, trade_date=day).to_csv(folder/'market.csv', index=False)
    (folder/'summary.json').write_text(json.dumps(dict(day=day)), encoding='utf8')
    return folder


def test_price_groups_peers_and_fixed_horizon_net(universe):
    _market(D1, (A, 10, 10.5, 10.8), (B, 10, 10, 9.8), (C, 10, 10, 10.2), (D, 10, 10, 9.9))
    _market(D2, (A, 10.8, 10.7, 11.55), (B, 9.8, 9.9, 10))
    _market(D3, (A, 11.55, 11.5, 10.5))
    report = scout_track.track(DAY, universe, TODAY, missed=(A, A, C, 'sh600001'))
    json.dumps(report, allow_nan=False)
    groups = report['groups']
    assert groups['全部候选']['D+1']['total'] == 3
    assert groups['原四榜']['D+1']['close'] == dict(n=1, median_pct=-2)
    assert groups['未入选']['D+1']['close'] == dict(n=1, median_pct=2)
    assert groups['四榜归属待核']['D+1']['close'] == dict(n=1, median_pct=-1)
    assert groups['明确错过'] == groups['四榜外候选']
    assert groups['明确错过']['D+1'] == dict(total=1, open=dict(n=1, median_pct=5), close=dict(n=1, median_pct=8))
    assert groups['明确错过']['D+2']['net'] == dict(n=1, median_pct=9.7)
    assert groups['明确错过']['D+3']['net'] == dict(n=1, median_pct=-.3)
    assert groups['全部候选']['D+3']['close'] == dict(n=1, median_pct=5)
    first, second, third = report['stocks'][A]
    assert D1 in first and '较同行 +8.00 个百分点（2/2）' in first and 'T+1' in first
    assert D2 in second and '扣费 +9.70%' in second and '（1/2）' in second
    assert D3 in third and '同行样本不足' in third
    assert '行业待核' in report['stocks'][D][0]
    assert '延迟' in ''.join(report['notes']) and '不可核' in ''.join(report['notes'])


def test_research_only_nomination_tracks_original_cohort_and_absent_day(universe):
    universe[C]['research_themes']=['低波稳步走强','提前跟踪']
    _market(D1, (C,10,10,10.3))
    _market(D2, (C,10.3,10.3,10.5))
    report=scout_track.track(DAY,universe,TODAY,missed=[C])
    research=report['research']
    assert research['全部提名']==research['明确错过']==research['四榜外提名']==research['低波稳步走强']
    assert research['提前跟踪']['D+1']['close']==dict(n=1,median_pct=3)
    assert research['全部提名']['D+2']['net']==dict(n=1,median_pct=4.7)
    assert research['全部提名']['D+3']['net']==dict(n=0,median_pct=None)
    assert report['groups']['全部候选']['D+1']['total']==3


def test_strategy_uses_only_unselected_sector_peers_and_separates_missing_exits(universe):
    _market(D1, (A, 10, 10, 10), (B, 10, 10, 10), (C, 10, 10, 10), (D, 10, 10, 10))
    _market(D2, (A, 10, 10, 9.8), (B, 10, 10, 10.8), (C, 10, 10, 9.5), (D, 10, 10, 10.2))
    _market(D3, (A, 9.8, 10, 10), (C, 9.5, 9, 8.55))
    groups = scout_track.track(DAY, universe, TODAY)['strategies']
    trend = groups['趋势波段']
    assert trend['total'] == 2
    assert trend['days'][0] == dict(n=2, losses=1, pairs=1, net=-0.3, excess=3, worst=-2.3, code=A)
    assert trend['days'][1]['n'] == 1 and trend['days'][1]['excess'] is None
    assert groups['突破']['days'][0]['excess'] == 13
    assert groups['收盘新高']['days'][0]['n'] == 1


def test_missing_day_not_shifted_and_future_not_read(universe, monkeypatch):
    _market(D2, (A, 10, 10, 10.1))
    _market(D3, (A, 10.1, 10.1, 10.6))
    read = []
    original = paths.day_dir
    monkeypatch.setattr(paths, 'day_dir', lambda day: read.append(day) or original(day))
    report = scout_track.track(DAY, universe, date(2026, 10, 11))
    assert read == [D1, D2]
    first, second, third = report['stocks'][A]
    assert '缺收盘档' in first and '+1.00%' in second and '未到期' in third
    assert report['groups']['四榜外候选']['D+2']['net'] == dict(n=0, median_pct=None)
    assert '明确错过暂无记录' in report['summary']


def test_limits_t1_and_exit_dates_are_independent(universe):
    _market(D1, (A, 10, 11, 10.6), (B, 10, 10, 10), (D, 10, 9, 9))
    _market(D2, (A, 10.6, 10.5, 10.9), (B, 10, 9.1, 9), (D, 9, 9, 9.9))
    _market(D3, (A, 10.9, 11, 11), (B, 9, 9.1, 9.2))
    report = scout_track.track(DAY, universe, TODAY)
    assert '开盘涨停未买入' in report['stocks'][A][2]
    assert '收盘跌停' in report['stocks'][B][1]
    assert '开盘跌停' in report['stocks'][D][0] and '收盘涨停' in report['stocks'][D][1]
    assert report['groups']['全部候选']['D+2']['net'] == dict(n=1, median_pct=9.7)
    assert report['groups']['全部候选']['D+3']['net'] == dict(n=1, median_pct=-8.3)


def test_suspension_requires_dated_evidence_and_does_not_shift_entry(universe):
    _market(D1, (B, 10, 10, 10))
    _market(D2, (A, 10, 10, 10.3), (D, 10, 10, 10.2))
    _market(D3, (B, 10, 10, 10.5))
    for day, code in [(D1, A), (D2, B)]:
        folder = paths.DATA/'minute'/day
        folder.mkdir(parents=True)
        (folder/'check.json').write_text(json.dumps(dict(day=day, stocks={code: dict(suspended=True, valid=0)})))
    report = scout_track.track(DAY, universe, TODAY)
    assert '停牌无法买入' in report['stocks'][A][0]
    assert '停牌待核' in report['stocks'][D][0]
    assert '次日停牌未买入' in report['stocks'][A][1]
    assert '停牌无法卖出' in report['stocks'][B][1]
    assert report['groups']['原四榜']['D+3']['net'] == dict(n=1, median_pct=4.7)


@pytest.mark.parametrize('problem', ['日期', '重复', '部分', '重算'])
def test_bad_snapshot_cannot_supply_a_simulated_fill(universe, problem):
    folder = _market(D1, (A, 10, 10, 10.1))
    if problem == '部分':
        (folder/'summary.json').write_text(json.dumps(dict(day=D1, partial_snapshot=True)))
    elif problem == '重算':
        (folder/'rebuild_snapshot.pending').touch()
    else:
        file = folder/'market.csv'
        frame = pd.read_csv(file)
        bad = frame.assign(trade_date=DAY) if problem == '日期' else pd.concat([frame, frame])
        bad.to_csv(file, index=False)
    _market(D2, (A, 10.1, 10.1, 10.2))
    group = scout_track.track(DAY, universe, TODAY)['groups']['四榜外候选']
    assert group['D+1']['close']['n'] == group['D+2']['net']['n'] == 0
    assert group['D+2']['close']['n'] == 1


def test_price_break_and_missing_fields_keep_raw_price_separate(universe):
    _market(D1, (A, 10, 10, 10), (B, 10, None, 10), (D, 10, 10, float('inf')))
    _market(D2, (A, 5, 5, 5.1), (B, 10, 10, 10))
    _market(D3, (A, 5.1, 5.1, 5.2))
    report = scout_track.track(DAY, universe, TODAY)
    json.dumps(report, allow_nan=False)
    assert '昨收不衔接' in report['stocks'][A][1] and '-49.00%' in report['stocks'][A][1]
    assert '缺开盘价' in report['stocks'][B][0] and '缺收盘价' in report['stocks'][D][0]
    assert report['groups']['全部候选']['D+1']['close']['n'] == 2
    assert all(report['groups']['全部候选'][key]['net']['n'] == 0 for key in ('D+2', 'D+3'))


def test_invalid_base_is_not_a_flat_return_or_a_peer(universe):
    universe[A]['close'] = 0
    universe[C]['close'] = float('nan')
    _market(D1, (A, 10, 10, 10), (B, 10, 10, 10.4), (C, 10, 10, 10))
    report = scout_track.track(DAY, universe, TODAY)
    json.dumps(report, allow_nan=False)
    assert '选股日收盘价待核' in report['stocks'][A][0]
    assert '同行样本不足' in report['stocks'][B][0]
    assert report['groups']['全部候选']['D+1']['close'] == dict(n=1, median_pct=4)


def test_environment_uses_selection_universe_including_unselected_and_skips_missing(universe):
    for stock, pct in zip(universe.values(), [1, -1, 0, float('nan')]):
        stock['pct'] = pct
    tracking = scout_track.track(DAY, universe, TODAY)
    assert tracking['environment'] == dict(label='平衡', n=3, up=1, down=1, flat=1, total=4)
    universe[C]['pct'] = -0.01
    assert scout_track.track(DAY, universe, TODAY)['environment']['label'] == '跌多'
    universe[C]['pct'] = 0.01
    assert scout_track.track(DAY, universe, TODAY)['environment']['label'] == '涨多'
    for stock in universe.values():
        stock['pct'] = None
    scan = dict(mode='preview', tracking=scout_track.track(DAY, universe, TODAY))
    empty = dict(mode='preview')
    scout_track.environment_history({DAY: dict(scout=scan), D1: dict(scout=empty)})
    for item in (scan, empty):
        assert '缺失' in item['history']['summary'] and item['history']['groups'] == {}
    assert '0/4' in scan['history']['notes'][0]


def test_environment_history_equal_days_cutoff_and_first_version(universe):
    _market(D1, (A, 10, 10, 10), (B, 10, 10, 10), (C, 10, 10, 10))
    _market(D2, (A, 10, 10, 10.6), (B, 10, 10, 10), (C, 10, 10, 10.1))
    _market(D3, (A, 10.6, 10, 10.2), (B, 10, 10, 9.4), (C, 10.1, 10, 10.2))

    def scan(day, codes, mode='seal', pct=1, program='甲'):
        stocks = {c: dict(universe[c], pct=pct, groups=['回调'] if c in codes else ['突破'] if c != C else [])
                  for c in (A, B, C)}
        return dict(mode=mode, program=program, tracking=scout_track.track(day, stocks, TODAY))

    first, second = scan(DAY, [A]), scan(DAY, [B])
    other = scan(DAY, [A], 'replay')
    replay = scan(D1, [A], 'replay')
    down, changed = scan(D1, [B], pct=-1), scan(D1, [B], program='乙')
    days = {D2: dict(scout=scan(D2, [A])),
            DAY: dict(scout=first, older=[second, other]),
            D1: dict(scout=scan(D1, [A, B]), older=[down, changed, replay])}
    scout_track.environment_history(days)
    json.dumps(days, allow_nan=False)
    assert '1 个选股日' in first['history']['summary']
    assert '+5.70%' in first['history']['groups']['回调'][1]
    assert '-0.30%' in second['history']['groups']['回调'][1]
    assert '1 个选股日' in down['history']['summary'] and '1 个选股日' in changed['history']['summary']
    assert '2 个选股日' in replay['history']['summary']
    assert all(line.startswith('事后回看') for line in replay['history']['groups']['回调'])
    assert '无法证明选股当时可见' in replay['history']['notes'][0]
    current, review, _, third = days[D1]['scout']['history']['groups']['回调']
    assert '未到期 2 天' in current and '净收益 待核' in current and '亏损 待核' in current
    assert '暂无已到期样本' in current
    assert '净收益 +1.70%' in review and '亏损 1 天' in review and '同行超额 +0.50' in review
    assert '退出 3/3 只' in review and '未到期 1 天' in third and '跨日样本不足' in third
    current, _, third, _ = days[D2]['scout']['history']['groups']['回调']
    assert '有效 1 天' in current and '+5.70%' in current and '未到期 3 天' in third


def test_environment_history_distinguishes_missing_exit_and_peer(universe):
    universe[A]['pct'] = 1
    _market(D1, (A, 10, 10, 10))
    _market(D2, (A, 10, 10, 10))
    scan = dict(mode='preview', tracking=scout_track.track(DAY, universe, TODAY))
    scout_track.environment_history({DAY: dict(scout=scan)})
    second, third = scan['history']['groups']['趋势波段']
    assert '退出 1/2 只' in second and '同行超额 待核' in second and '亏损 1 天' in second
    assert '未到期 0 天，缺有效退出 1 天' in third and '净收益 待核' in third


@pytest.mark.parametrize('entry,close,net,losses', [
    (10, 10.02, -0.1, 1), (10, 10.03, 0.0, 0), (10, 10.04, 0.1, 0),
    (1000.01, 1003.01, -0.00000299997, 1),
])
def test_fee_boundary_consistent_for_stock_strategy_and_history(universe, entry, close, net, losses):
    stocks = {A: dict(universe[A], close=entry, pct=1)}
    _market(D1, (A, entry, entry, entry))
    _market(D2, (A, entry, entry, close))
    _market(D3, (A, close, close, close))
    tracking = scout_track.track(DAY, stocks, TODAY)
    scan = dict(mode='replay', tracking=tracking)
    scout_track.environment_history({DAY: dict(scout=scan)})
    for index, row in enumerate(tracking['strategies']['趋势波段']['days']):
        assert row['net'] == pytest.approx(net) and row['losses'] == losses
        line = scan['history']['groups']['趋势波段'][index]
        assert f'亏损 {losses} 天' in line
        if net == 0:
            assert '扣费 +0.00%' in tracking['stocks'][A][index+1]
            assert '净收益 +0.00%' in line and str(row['net']) == '0.0'


def test_changed_archive_excluded_from_current_and_later_days(universe):
    _market(D1, (A, 10, 10, 10), (B, 10, 10, 10))
    _market(D2, (A, 10, 10, 10.6), (B, 10, 10, 10))

    def scan(day, code, changed):
        stocks = {code: dict(universe[code], pct=1, groups=['回调'])}
        return dict(mode='seal', changed=changed, tracking=scout_track.track(day, stocks, TODAY))

    bad = scan(DAY, A, ['market.csv'])
    good = scan(DAY, B, [])
    missing = scan(D1, A, ['summary.json'])
    current = scan(D2, A, [])
    days = {DAY: dict(scout=bad, older=[good]), D1: dict(scout=missing), D2: dict(scout=current)}
    scout_track.environment_history(days)
    for excluded in (bad, missing):
        assert '原档已变更' in excluded['history']['summary'] and not excluded['history']['groups']
    assert '1 个选股日' in good['history']['summary']
    assert '2 个选股日' in current['history']['summary'] and '排除同环境 2 个版本' in current['history']['summary']
    cutoff, review, *_ = current['history']['groups']['回调']
    assert all('净收益 -0.30%' in line and '亏损 1 天' in line for line in (cutoff, review))
