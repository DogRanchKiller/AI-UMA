import json
import os
from datetime import date, datetime, timedelta

import pandas as pd
import pytest

from ashare import decision_feed, exchange_calendar, paths, scout_review, sources, study_stock


DAY = '2026-12-17'
CODE = 'sz001229'


@pytest.fixture
def archive(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(paths, 'DAILY', tmp_path / 'daily')
    folder = paths.day_dir(DAY)
    folder.mkdir(parents=True)
    (folder / 'summary.json').write_text(json.dumps(dict(day=DAY, zt=1, flow_source='新浪')), encoding='utf8')
    for file in ('source.txt', 'midday_source.txt'):
        (folder / file).write_text(sources.SINA_SOURCE, encoding='utf8')
    frame = pd.DataFrame([
        [CODE, '魅视科技', 31.36, 10, 354, 199520716, 47658008.65, '计算机设备'],
        ['sz000002', '*ST乙', 10, 1, 200, 1000000, 50, '计算机设备'],
    ], columns=['code', 'name', 'close', 'pct', 'volume', 'amount', 'net_main', 'industry'])
    frame['trade_date'] = DAY
    frame.to_csv(folder / 'market.csv', index=False)
    frame.loc[0, ['amount', 'net_main']] = [133434441, 8423824.85]
    frame.to_csv(folder / 'midday.csv', index=False)
    (folder / 'zt.csv').write_text(f'code\n{CODE}\n', encoding='utf8')
    (folder / 'picks.csv').write_text(f'code,list,close\n{CODE},first,31.36\n', encoding='utf8')
    days = [d for i in range(110) if exchange_calendar.is_session(d := date.fromisoformat(DAY) - timedelta(days=i))]
    bars = [(str(d), CODE, 29, 30.48, 28, 100, 1) for d in days[1:61]]
    bars.extend([(DAY, CODE, 31.36, 31.36, 28.42, 354, 1), ('2026-12-18', CODE, 27, 28, 26, 100, 1)])
    pd.DataFrame(bars, columns=['date', 'code', 'close', 'high', 'low', 'volume', 'adj']).to_csv(
        tmp_path / 'bars.csv.gz', index=False)
    report = dict(period='2026-09-30', published='2026-10-26', source='新浪', profit=859791.16,
                  yoy=-97.861, ttm=.30, core=-942009.94, ocf=24219462.8)
    feed = dict(day=DAY, updated=DAY + 'T20:46', reports={CODE: report},
                quotes={CODE: dict(pe=149.23), 'sz000002': dict(pe=10)}, start='2026-12-11',
                news={CODE: dict(source='巨潮', rows=[])})
    (tmp_path / 'decision').mkdir()
    file = tmp_path / 'decision' / f'{DAY}.json'
    file.write_text(json.dumps(feed), encoding='utf8')
    quality = tmp_path / 'research/factor-study/quality/visible.csv.gz'
    quality.parent.mkdir(parents=True)
    pd.DataFrame([dict(code=CODE, period='2026-09-30', published='2026-10-26', net_profit=838132,
                       roe=0, eps_ttm=.210148, gross_margin=0, net_margin=0, revenue=0, cfo_to_profit=0,
                       debt_ratio=0)]).to_csv(quality, index=False)
    stamp = datetime(2026, 12, 14, tzinfo=decision_feed.BJ).timestamp()
    os.utime(quality, (stamp, stamp))
    return file, quality


def test_price_flow_and_conflicting_denominators(archive):
    result = study_stock.build(DAY)
    json.dumps(result, allow_nan=False)
    row, = result['rows']
    assert row['code'] == CODE and '魅视科技' in row['title']
    assert result['coverage'] == dict(candidates=1, split=1, reports=1, comparable=1, conflicts=1, sign_conflicts=0)
    for text in ('收盘突破', '低于 30.48 元', '3.54 倍', '+842.38 万元', '+3923.42 万元',
                 '归母净利润同比下降 97.9%', '扣非后未盈利', '该范围内未见公告', '财报原文',
                 '2026-10-26 披露', '2026-12-17 20:46', '腾讯市盈率 149.23 倍',
                 '0.210148 元 = 149.23 倍', '0.300000 元 = 104.53 倍', '上年全年加本期累计减上年同期'):
        assert text in row['detail']


def test_excludes_late_snapshots_and_unsupported_splits(archive):
    file, quality = archive
    feed = json.loads(file.read_bytes())
    feed['updated'] = DAY + 'T16:01:00+00:00'
    file.write_text(json.dumps(feed), encoding='utf8')
    late = datetime(2026, 12, 18, tzinfo=decision_feed.BJ).timestamp()
    os.utime(quality, (late, late))
    (paths.day_dir(DAY) / 'midday_source.txt').write_text('东财', encoding='utf8')
    result = study_stock.build(DAY)
    assert result['coverage'] == dict(candidates=1, reports=0, comparable=0, conflicts=0, sign_conflicts=0, split=0)
    text = result['rows'][0]['detail']
    assert '分时资金待核' in text and '当日公告清单待核' in text
    assert all(x not in text for x in ('149.23', '104.53', '3923.42', '97.9%', '未见公告'))
    assert '快照晚于研究日' in ''.join(result['gaps'])


def test_retrospective_is_separate_and_missing_day_does_not_fall_back(archive):
    plan = paths.DATA / 'decision/D1/plans/2026-12-18.json'
    plan.parent.mkdir(parents=True)
    row = dict(code=CODE, name='魅视科技', why=['走势'], against=[], caution=[], missing=[])
    plan.write_text(json.dumps(dict(day=DAY, target='2026-12-18', rows=[row])), encoding='utf8')
    packet = scout_review.packet(DAY, CODE)
    note = dict(digest=packet['digest'], code=CODE, recorded='2026-12-19T00:10:41+08:00',
                analyst='复核人', finding='事后发现', counter='存疑', verify='查原文')
    file = paths.DATA / 'scout-reviews' / DAY / 'review.json'
    file.parent.mkdir(parents=True)
    file.write_text(json.dumps(note), encoding='utf8')
    result = study_stock.build(DAY)
    assert result['retrospective'][0]['finding'] == '事后发现'
    assert '事后发现' not in str(result['rows'])
    missing = study_stock.build('2026-12-18')
    assert not missing['rows'] and not missing['retrospective']
    assert '缺可核收盘档' in missing['summary'] and missing['gaps']


def _session(day, listed, *, sina=True, partial=False):
    folder = paths.day_dir(day)
    folder.mkdir(parents=True, exist_ok=True)
    summary = dict(day=day, zt=int(listed), flow_source='新浪' if sina else '东财', partial_snapshot=partial)
    (folder / 'summary.json').write_text(json.dumps(summary), encoding='utf8')
    for file in ('source.txt', 'midday_source.txt'):
        (folder / file).write_text(sources.SINA_SOURCE if sina else '东财', encoding='utf8')
    for file, net, amount in [('market.csv', -120000, 5000000), ('midday.csv', -20000, 3000000)]:
        (folder / file).write_text('code,name,close,pct,volume,amount,net_main,industry,trade_date\n'
                                  f'{CODE},魅视科技,29,-1,100,{amount},{net},计算机设备,{day}\n', encoding='utf8')
    (folder / 'picks.csv').write_text('code,list,close\n' + (f'{CODE},first,29\n' if listed else ''), encoding='utf8')
    (folder / 'zt.csv').write_text('code\n' + (CODE + '\n' if listed else ''), encoding='utf8')
    if not listed:
        (folder / 'zt.empty').touch()


def test_reentry_prior_exit_and_revision_are_visible(archive):
    _session('2026-12-15', True)
    _session('2026-12-16', False)
    file, _ = archive
    earlier = json.loads(file.read_bytes())
    earlier.update(day='2026-12-16', updated='2026-12-16T20:46')
    earlier['reports'][CODE]['ttm'] = .5
    earlier['quotes'][CODE]['pe'] = 98.6
    file.with_name('2026-12-16.json').write_text(json.dumps(earlier), encoding='utf8')
    yesterday, = study_stock.build('2026-12-16')['rows']
    assert '退出四榜' in yesterday['title'] and '旧结论不自动延续' in yesterday['detail']
    row, = study_stock.build(DAY)['rows']
    assert '退出后再入' in row['title']
    text = row['detail']
    assert text.split('\n\n')[1].startswith('反证与风险')
    for expected in ('上次上榜 2026-12-15 首板', '2026-12-16 → 2026-12-17，四榜外 → 首板',
                     '全天净额 -12.00 → +4765.80 万元', '复权变化 +8.14%', '同报告期摘要发生变化',
                     '滚动每股收益 0.5 → 0.3 元', '腾讯市盈率 98.60 → 149.23 倍', '重新核实'):
        assert expected in text


@pytest.mark.parametrize('partial', [False, True])
def test_missing_or_partial_session_blocks_reentry_and_daily_change(archive, partial):
    _session('2026-12-15', True)
    if partial:
        _session('2026-12-16', False, partial=True)
    result = study_stock.build(DAY)
    row, = result['rows']
    assert '相邻日待核' in row['title']
    assert '2026-12-16 缺可核收盘档' in ''.join(result['gaps'])
    assert '2026-12-15' not in row['detail'] and '上日收盘' not in row['detail']


def test_first_within_contiguous_range_and_cross_source_flow(archive):
    _session('2026-12-11', True)
    _session('2026-12-15', False)
    _session('2026-12-16', False, sina=False)
    result = study_stock.build(DAY)
    row, = result['rows']
    assert '区间首次覆盖' in row['title'] and '2026-12-15 起连续可核范围内首次上榜' in row['detail']
    assert '2026-12-14 收盘档缺失' in ''.join(result['gaps'])
    assert '资金来源 东财 → 新浪' in row['detail'] and '上次上榜' not in row['detail']
    assert '由净出转净入' not in row['detail']


def test_previous_candidate_followed_without_current_group_or_quote(archive):
    _session('2026-12-15', True)
    _session('2026-12-16', False)
    row, = study_stock.build('2026-12-16')['rows']
    assert '上日候选跟踪 · 退出四榜' in row['title']
    assert '初筛记录 首板 → 未见' in row['detail']


@pytest.mark.parametrize('factor,expected', [
    (1, '收盘失守上日平台 32.00 元，上日突破依据失效'),
    (1.05, '本日等值 30.48 元，盘中跌破后收盘收回'),
    (1.01, '收盘失守上日平台 31.68 元，上日突破依据失效'),
])
def test_prior_breakout_uses_original_level_at_current_adjustment(archive, factor, expected):
    prior = '2026-12-16'
    _session(prior, False)
    market = paths.day_dir(prior) / 'market.csv'
    frame = pd.read_csv(market)
    frame['close'] = 33
    frame.to_csv(market, index=False)
    bars = paths.DATA / 'bars.csv.gz'
    frame = pd.read_csv(bars, dtype={'adj': float})
    frame.loc[frame.date < prior, 'high'] = 32
    frame.loc[frame.date == prior, ['high', 'close']] = [34, 33]
    frame.loc[frame.date == DAY, 'adj'] = factor
    frame.to_csv(bars, index=False)
    row, = study_stock.build(DAY)['rows']
    assert '上日突破平台 32.00 元' in row['detail'] and expected in row['detail']
    if factor == 1.05:
        assert '上日突破依据失效' not in row['detail']
    else:
        assert '上日突破依据失效' in row['detail'].split('\n\n')[1]
        assert '重新站上' in row['detail']


def test_mismatched_prior_close_cannot_confirm_failure(archive):
    _session('2026-12-16', False)
    bars = paths.DATA / 'bars.csv.gz'
    frame = pd.read_csv(bars)
    frame.loc[frame.date < '2026-12-16', 'high'] = 32
    frame.loc[frame.date == '2026-12-16', ['high', 'close']] = [34, 33]
    frame.to_csv(bars, index=False)
    row, = study_stock.build(DAY)['rows']
    assert '上日行情与日线衔接待核' in row['detail'] and '原平台状态待核' in row['detail']
    assert '上日突破依据失效' not in row['detail'] and '突破失败' not in row['detail']
