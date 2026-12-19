import json
from datetime import date, timedelta

import pandas as pd
import pytest

from ashare import exchange_calendar, study_trend


def _days(end):
    dates = [date.fromisoformat(end) - timedelta(days=i) for i in range(180, -1, -1)]
    return [str(d) for d in dates if exchange_calendar.is_session(d)]


def _snapshot(root, day, price):
    folder = root/'daily'/day
    folder.mkdir(parents=True, exist_ok=True)
    (folder/'market.csv').write_text('code,name,close,trade_date\n'
                                     f'sh600482,中国动力,{price},{day}\n'
                                     f'sz000001,ST样本,1,{day}\n', encoding='utf8')


@pytest.fixture
def archive(tmp_path, monkeypatch):
    monkeypatch.setattr(study_trend.paths, 'DATA', tmp_path)
    days = _days('2026-12-17')
    # 突破后第二日除权并回踩，随后恢复、失守、收回、再失守。
    bars = [(19, 20, 18, 19, 1)] * (len(days)-7) + [
        (19, 22, 19, 21, 1), (21, 21.8, 20.5, 21.2, 1),
        (10.4, 10.5, 9.9, 10.1, 2), (10.2, 10.9, 10.1, 10.8, 2),
        (10.5, 10.6, 9.7, 9.8, 2), (9.9, 10.3, 9.8, 10.1, 2), (10, 10.2, 9.7, 9.9, 2)]
    rows = []
    for d, (op, hi, lo, close, adj) in zip(days, bars):
        rows.append(dict(date=d, code='sh600482', open=op, high=hi, low=lo, close=close,
                         preclose=op, volume=100, adj=adj, amount=1000))
        if d in days[-7:]:
            _snapshot(tmp_path, d, close)
    pd.DataFrame(rows).to_csv(tmp_path/'bars.csv.gz', index=False)
    return days, tmp_path


def test_replay_adjusted_recovery_and_repeated_failure(archive):
    days, root = archive
    replay = study_trend.build(days[-4])
    row, = replay['rows']
    assert row['code'] == 'sh600482' and '中国动力' in row['title']
    assert f'{days[-5]} 回踩守住' in row['detail'] and f'{days[-4]} 恢复上行' in row['detail']
    assert '低于 10.00 元' in row['detail'] and '失守' not in row['detail']
    assert replay['review']['known'] == 0
    current = study_trend.build(days[-1])
    detail = current['rows'][0]['detail']
    assert f'{days[-3]} 失守 → {days[-2]} 收回 → {days[-1]} 失守' in detail
    assert '本周暂态' in detail and '本月暂态' in detail and '截至 2026-12-11' in detail
    assert '截至 2026-11-30' in detail and '原突破已失效' in detail
    assert current['review']['failed'] == 1 and current['review']['confirmed'] == 0
    assert current['review']['日线突破']['mean'] == pytest.approx(20.2/21 - 1 - .003)
    assert current['review']['delay']['5']['mean'] is None
    json.dumps(current, allow_nan=False)
    bars = pd.read_csv(root/'bars.csv.gz')
    bars[bars.date <= days[-4]].to_csv(root/'bars.csv.gz', index=False)
    assert study_trend.build(days[-4]) == replay


def test_missing_day_partial_and_inconsistent_snapshots(archive):
    days, root = archive
    missing = study_trend.build('2026-12-18')
    assert missing['rows'] == [] and '暂态' in missing['gaps'][0]
    _snapshot(root, days[-1], 600)
    assert '待核' in study_trend.build(days[-1])['rows'][0]['detail']
    (root/'daily'/days[-1]/'summary.json').write_text('{"partial_snapshot": true}')
    assert study_trend.build(days[-1])['rows'] == []


def test_missing_bar_interrupts_confirmation(archive):
    days, root = archive
    bars = pd.read_csv(root/'bars.csv.gz')
    bars[bars.date != days[-3]].to_csv(root/'bars.csv.gz', index=False)
    report = study_trend.build(days[-1])
    assert '待核' in report['rows'][0]['detail']
    assert report['review']['missing'] == 1 and report['review']['known'] == 0


def test_complete_periods_and_conflict(tmp_path, monkeypatch):
    monkeypatch.setattr(study_trend.paths, 'DATA', tmp_path)
    days = _days('2026-12-11')
    levels = {'2026-09-30': 30, '2026-10-30': 25, '2026-11-30': 20,
              '2026-11-27': 18, '2026-12-04': 19, '2026-12-11': 21}
    bars = [dict(code='sz000002', date=d, open=x, close=x, high=x, low=x, volume=100,
                 preclose=x, adj=1, amount=1000) for d in days for x in [levels.get(d, 19)]]
    pd.DataFrame(bars).to_csv(tmp_path/'bars.csv.gz', index=False)
    folder = tmp_path/'daily'/days[-1]
    folder.mkdir(parents=True)
    (folder/'market.csv').write_text('code,name,close,trade_date\nsz000002,样本,21,2026-12-11\n', encoding='utf8')
    report = study_trend.build(days[-1])
    detail = report['rows'][0]['detail']
    assert '周线连续走高' in detail and '本周暂态' not in detail
    assert '月线连续走低' in detail and '本月暂态+5.00%' in detail
    assert '周月分歧' in detail and report['counts']['分歧'] == 1
    # 国庆节前最后一个交易日是周三，周月同时收线。
    end = _days('2026-09-30')
    assert all(study_trend._periods(end)[unit][-1][1] == len(end) for unit in ('周', '月'))


def _quote(root, day, minute, ask, **changes):
    folder = root/'minute'/day/'slots'
    folder.mkdir(parents=True, exist_ok=True)
    row = dict(issues=[], preclose=21, limit_up=23.1, ask=ask, ask_volume=10,
               quote_at=day.replace('-', '')+minute.replace(':', '')+'10',
               collected_at=f'{day}T{minute}:12+08:00')
    row.update(changes)
    slot = dict(day=day, minute=minute, source='腾讯', rows={'sh600482': row})
    (folder/(minute.replace(':', '')+'.json')).write_text(json.dumps(slot), encoding='utf8')


def test_delays_require_observed_ask_and_t1(archive):
    days, root = archive
    day = days[-6]
    _quote(root, day, '09:35', 21.1)
    _quote(root, day, '09:40', 21.2)
    _quote(root, day, '09:45', 21.3)
    _quote(root, day, '10:00', 21.4)
    pending = study_trend.build(day)
    first = pending['review']['delay']['5']
    assert first['valid'] == 1 and first['short']['mean'] is None
    assert '09:35:10 卖一 21.10' in pending['rows'][0]['detail']
    assert '退出待核' in pending['rows'][0]['detail']
    report = study_trend.build(days[-5])
    stats = report['review']
    assert stats['delay']['0']['valid'] == 0
    assert stats['delay']['5']['mean'] is None
    assert stats['delay']['30']['short']['mean'] == pytest.approx(20.2/21.4 - 1 - .003)
    assert stats['common']['5']['delta'] == pytest.approx(20.2/21.1 - 20.2/21)
    assert stats['common']['5']['giveback'] == pytest.approx(1/21.1)
    assert stats['common']['5']['reversed'] == 1
    assert any('有效 1/1（100.0%）' in line for line in report['sources'])
    assert study_trend.build(days[-1])['review']['delay']['5']['mean'] == pytest.approx(20.2/21.1 - 1 - .003)


def test_invalid_minutes_and_limit_not_filled_by_close(archive):
    days, root = archive
    day = days[-6]
    _quote(root, day, '09:30', 21.1, collected_at=f'{day}T09:30:09+08:00')
    _quote(root, day, '09:35', 21.1, collected_at=f'{day}T09:36:10+08:00')
    _quote(root, day, '09:40', 21.1, ask_volume=0)
    _quote(root, day, '09:45', 23.1)
    _quote(root, day, '10:00', 21.1, issues=['未来报价'])
    report = study_trend.build(days[-1])
    assert all(d['valid'] == 0 and d['mean'] is None for d in report['review']['delay'].values())
    assert report['review']['delay']['15']['blocked'] == 1
    assert report['review']['delay']['15']['short']['avoided'] == 1
    assert '涨停排队待核' in report['rows'][0]['detail']


def test_confirmation_uses_next_open_and_shared_exit(archive):
    days, _ = archive
    report = study_trend.build(days[-1])
    methods = report['review']['methods']
    wait = methods['等收盘越过突破日高点']
    assert wait['traded'] == 0 and wait['avoided'] == 1 and wait['cash_mean'] == 0
    pullback = methods['等回踩守住']
    assert pullback['pairs'] == 1 and pullback['mean'] == pytest.approx(10.1/10.2 - 1 - .003)
    assert pullback['giveback'] == pytest.approx(.7/10.2) and pullback['reversed'] == 1
    assert any('等回踩守住' in line and '盈转亏 1' in line for line in report['sources'])


def test_limit_down_rolls_to_next_open_without_future_close(archive):
    days, root = archive
    bars = pd.read_csv(root/'bars.csv.gz')
    bars.loc[bars.date == days[-2], ['preclose','low','close']] = [10, 9, 9]
    bars.loc[bars.date == days[-1], ['preclose','open','low','high','close']] = [9, 9.1, 9, 9.9, 9.9]
    bars.to_csv(root/'bars.csv.gz', index=False)
    _snapshot(root, days[-2], 9)
    assert study_trend.build(days[-2])['review']['methods']['突破次日']['settled'] == 0
    trade = study_trend.build(days[-1])['review']['methods']['突破次日']
    assert trade['mean'] == pytest.approx(18.2/21 - 1 - .003)
    assert trade['giveback'] == pytest.approx((21.6-18.2)/21)


def test_no_close_reports_previous_breakout_quotes_only(archive):
    days, root = archive
    day = days[-6]
    (root/'daily'/day/'market.csv').rename(root/'daily'/day/'midday.csv')
    _quote(root, day, '09:35', 21.1)
    report = study_trend.build(day)
    assert report['rows'] == [] and '收盘待核' in report['summary']
    assert '5 分钟 1/1（100.0%）' in report['summary'] and '10 分钟 0/1' in report['summary']
    assert 'review' not in report and '净收益' not in report['summary']
