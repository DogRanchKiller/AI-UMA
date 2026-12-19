import json

import pandas as pd
import pytest

from ashare import bars, paths, study_candle


@pytest.fixture
def history(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(paths, 'DAILY', tmp_path / 'daily')
    monkeypatch.setattr(paths, 'BARS', tmp_path / 'bars.csv.gz')
    days = pd.bdate_range(end='2026-12-17', periods=28).strftime('%Y-%m-%d')
    return pd.DataFrame(dict(date=days, code='sh600000', open=10., high=10.2, low=9.8,
                             close=10., preclose=10., volume=100, amount=100000, adj=1.))


def replay(frame, day='2026-12-17'):
    bars.save(frame)
    folder = paths.day_dir(day)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / 'summary.json').write_text(json.dumps({'day': day}), encoding='utf-8')
    snap = frame[frame.date.eq(day)].assign(name='浦发银行', trade_date=day)
    snap.to_csv(folder / 'market.csv', index=False)
    result = study_candle.build(day)
    json.dumps(result, allow_nan=False)
    return result['rows'][0]


def test_ex_rights_and_asof(history):
    history.loc[:26, bars.PRICE + ['preclose']] *= 2
    history.loc[27, ['adj', 'volume']] = [2, 300]
    row = replay(history)
    assert '跳空' not in row['title'] and '区间内' in row['title']
    assert '前低支撑 9.8000' in row['detail'] and '前高压力 10.2000' in row['detail']
    assert '量能待核' in row['detail'] and '放量' not in row['detail']
    assert '原收 20.00 × 0.50000000 折至当日 10.0000' in row['detail']
    assert '原价 19.60，按研究日折算 9.8000' in row['detail']
    assert '个人实际成交价待回报核对' in row['detail']
    future = history.tail(1).assign(date='2026-12-18', adj=4., high=100., close=90.)
    assert replay(pd.concat([history, future])) == row
    history.loc[27, 'adj'] = 1.
    broken = replay(history)
    assert '平台待核' in broken['title'] and '跳空' not in broken['title']
    assert '因子或参考昨收待核' in broken['detail']


def test_ex_rights_real_loss_and_recovery(history):
    history.loc[:25, bars.PRICE + ['preclose']] *= 2
    history.loc[26:, 'adj'] = 2.
    history.loc[26, ['low', 'close']] = [9.5, 9.6]
    history.loc[27, 'preclose'] = 9.6
    lost = replay(history, '2026-12-16')
    assert '收盘跌破' in lost['title'] and '变动日同尺度收盘仍跌破' in lost['detail']
    assert '2026-12-17' not in lost['detail']
    recovery = replay(history)['detail']
    assert '2026-12-17 同尺度收盘 10.0000 首次收复' in recovery
    assert '2026-12-16 跌破 9.8000，2026-12-17 收盘失效' in recovery


def test_event_before_split_keeps_original_platform(history):
    history.loc[:26, bars.PRICE + ['preclose']] *= 2
    history.loc[26, ['low', 'close']] = [19., 19.2]
    history.loc[27, ['preclose', 'adj']] = [9.6, 2.]
    row = replay(history)
    assert '确认日原收 19.20，当时技术位 19.6000，按研究日折算 9.8000' in row['detail']
    assert '原价 10.00，同尺度 10.0000，收复原前低' in row['detail']


@pytest.mark.parametrize('i,factor', [(27, float('nan')), (26, 0.), (18, -1.)])
def test_unknown_factor_stops_comparison(history, i, factor):
    history.loc[i, 'adj'] = factor
    row = replay(history)
    assert '待核' in row['title'] and '因子' in row['detail']
    assert '前低支撑' not in row['detail'] and '跌破' not in row['title']


def test_reference_conflict_and_archive_availability(history):
    history.loc[:23, bars.PRICE + ['preclose']] *= 2
    history.loc[24:, 'adj'] = 2.
    folder = paths.DATA / 'research/factor-study/dividends'
    folder.mkdir(parents=True)
    (folder / 'coverage.json').write_text('{"end":"2026-12-17"}', encoding='utf-8')
    pd.DataFrame([dict(code='sh600000', ex_date='2026-12-14', cash=.5)]).to_csv(folder / 'events.csv.gz', index=False)
    assert '每股分红待核' in replay(history, '2026-12-14')['detail']
    assert '税前每股派息 0.5 元，仅扣息无法对齐' in replay(history, '2026-12-15')['detail']
    market = paths.day_dir('2026-12-14') / 'market.csv'
    pd.read_csv(market).assign(preclose=20.).to_csv(market, index=False)
    row = study_candle.build('2026-12-14')['rows'][0]
    assert '平台待核' in row['title'] and '因子或参考昨收待核' in row['detail']
    assert '变动日同尺度' not in row['detail']


def test_false_breakout_and_price_context(history):
    history.loc[27, ['high', 'close', 'volume']] = [10.8, 10.1, 180]
    row = replay(history)
    assert '长上影' in row['title'] and '盘中越前高，收盘未突破' in row['title']
    assert '已越最高收盘价 10.0000' in row['detail'] and '区间的75%' in row['detail']
    assert '放量，前5日均量的1.80倍' in row['detail']
    assert '前高压力 10.2000（10.1000–10.3000，触及20日' in row['detail']
    history.loc[27, 'close'] = 10.2
    assert '收盘突破' not in replay(history)['title']


def test_locked_platform_retest_and_first_failure(history):
    history.loc[24, ['high', 'close']] = [10.8, 10.5]
    history.loc[25, ['open', 'high', 'low', 'close', 'preclose']] = [10.5, 10.6, 10.15, 10.3, 10.5]
    history.loc[26, ['open', 'high', 'close', 'preclose']] = [10.3, 10.4, 10., 10.3]
    history.loc[27, ['high', 'close']] = [10.5, 10.4]
    assert '收盘突破' in replay(history, '2026-12-14')['title']
    assert '2026-12-14 突破 10.2000，回踩守住' in replay(history, '2026-12-15')['detail']
    assert '2026-12-14 突破 10.2000，2026-12-16 收盘失效' in replay(history)['detail']


def test_downside_and_flat_candle(history):
    history.loc[26, ['low', 'close']] = [9.4, 9.6]
    history.loc[27, 'preclose'] = 9.6
    history.loc[27, bars.PRICE] = 10.
    prior = replay(history, '2026-12-16')
    assert '收盘跌破' in prior['title'] and '前低压力 9.8000' in prior['detail']
    row = replay(history)
    assert '一字线' in row['title'] and '影' not in row['title']
    assert '跌破 9.8000，2026-12-17 收盘失效' in row['detail']


def test_missing_duplicate_and_conflicting_prices(history):
    assert '平台待核' in replay(history.drop(index=22))['title']
    assert '平台待核' in replay(pd.concat([history, history.iloc[[22]]]))['title']
    replay(history)
    history.loc[27, 'close'] = 10.1
    bars.save(history)
    result = study_candle.build('2026-12-17')
    assert '冲突' in result['rows'][0]['detail'] and '突破 0' not in result['summary']


def test_searchable_universe_and_incomplete_close(history):
    replay(history)
    day = '2026-12-17'
    folder = paths.day_dir(day)
    snap = pd.read_csv(folder / 'market.csv')
    pd.concat([snap, snap.assign(code='sz300001'), snap.assign(code='sh600001', name='*ST测试'),
               snap.assign(code='sz000001', name='平安银行')]).to_csv(folder / 'market.csv', index=False)
    rows = study_candle.build(day)['rows']
    assert [row['code'] for row in rows] == ['sh600000', 'sz000001']
    assert '浦发银行 sh600000' in rows[0]['title'] and '平安银行 sz000001 · 待核' in rows[1]['title']
    (folder / 'summary.json').write_text(json.dumps(dict(day=day, partial_snapshot=True)), encoding='utf-8')
    assert study_candle.build(day)['rows'] == []
    midday = paths.day_dir('2026-12-18')
    midday.mkdir()
    snap.to_csv(midday / 'midday.csv', index=False)
    result = study_candle.build('2026-12-18')
    assert result['rows'] == [] and result['gaps'] and '收盘未确认' in result['summary']


def test_local_history_adjustment_and_false_breakdown(monkeypatch):
    # 财富联验的日档在 state/data，金融问答要求程序目录内的 daily 留空。
    if paths.ROOT.parts[-2:] == ('wt', 'finance-1217'):
        archive = paths.ROOT.parents[1]
        monkeypatch.setattr(paths, 'DATA', archive)
        monkeypatch.setattr(paths, 'DAILY', archive / 'daily')
        monkeypatch.setattr(paths, 'BARS', archive / 'bars.csv.gz')
    days = ['2026-12-14', '2026-12-16', '2026-12-17']
    if not paths.BARS.is_file() or not all((paths.day_dir(d) / 'market.csv').is_file() for d in days):
        pytest.skip('本机 2026 年 12 月回放档未安装')
    results = {}
    for day in days:
        report = study_candle.build(day)
        json.dumps(report, allow_nan=False)
        results[day] = {row['code']: row for row in report['rows']}
    bank = results[days[0]]['sh601939']
    assert '盘中破前低，收盘收回' in bank['title']
    assert '原收 12.04' in bank['detail'] and '参考昨收 11.84，当日原收 11.58' in bank['detail']
    assert '原价 11.74，按研究日折算 11.5450' in bank['detail'] and '2026-12-15' not in bank['detail']
    assert '2026-12-15 原收 11.50（同尺度 11.5000）首次跌破' in results[days[2]]['sh601939']['detail']
    assert '收盘跌破' in results[days[1]]['sh603578']['title']
    recovered = results[days[2]]['sh603578']['detail']
    assert '2026-12-16 跌破 7.4900，2026-12-17 收盘失效' in recovered
    assert '原价 8.14，同尺度 8.1400，收复原前低' in recovered
