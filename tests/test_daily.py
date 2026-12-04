from datetime import date, datetime

import pandas as pd
import pytest

from ashare import bars, board, daily, paths, sources
from helpers import make_bars, trading_days

DAYS = trading_days(41)
HIST, TODAY = DAYS[:-1], date.fromisoformat(DAYS[-1])
CODES = ['sz000001', 'sz000002', 'sh600001']


@pytest.fixture
def env(tmp_path, monkeypatch):
    for name, rel in (('DATA', 'data'), ('BARS', 'data/bars.csv.gz'), ('DAILY', 'data/daily'),
                      ('PICKS', 'data/picks.csv'), ('TRACK', 'data/track.csv'), ('LOG', 'data/run.log'),
                      ('REPORTS', '复盘')):
        monkeypatch.setattr(paths, name, tmp_path / rel)
    monkeypatch.setattr(daily, 'INFO', tmp_path / 'data/info.csv')
    monkeypatch.setattr(daily, 'RULES', tmp_path / 'data/rules.csv')
    monkeypatch.setattr(daily, 'CHECKUP_TOTAL', tmp_path / 'data/checkup_total.csv')
    monkeypatch.delenv('ASHARE_REPORT_COPY_DIR', raising=False)
    monkeypatch.setattr(daily, 'MIN_SNAPSHOT', 1)
    hist = pd.concat([make_bars(c, [10.0] * len(HIST), days=HIST) for c in CODES], ignore_index=True)
    bars.save(bars.upsert(bars.load(), hist))
    monkeypatch.setattr(sources, 'trade_days', lambda beg, end: [date.fromisoformat(d) for d in DAYS
                                                                if beg <= date.fromisoformat(d) <= end])
    monkeypatch.setattr(sources, 'pool', lambda kind, day: (None, pd.DataFrame()))
    monkeypatch.setattr(bars, 'fetch_days', lambda *a, **k: pd.DataFrame(columns=bars.COLS[:-1]))
    return tmp_path


def _snap(day=TODAY, pct=(10.0, 3.0, -1.0), net=(5e7, -1e7, 2e6)):
    pre = 10.0
    close = [board.limit_up(pre) if p == 10.0 else round(pre * (1 + p / 100), 2) for p in pct]
    return pd.DataFrame({'code': CODES, 'name': ['甲', '乙', '丙'], 'close': close, 'pct': list(pct),
                         'open': [pre] * 3, 'high': close, 'low': [min(pre, c) for c in close], 'preclose': pre,
                         'volume': [3000.0] * 3, 'amount': [3e7] * 3, 'turnover': [2.0] * 3, 'vol_ratio': 1.0,
                         'net_main': list(net), 'industry': ['电力', '电力', '银行'], 'trade_date': day})


def _use(monkeypatch, snap):
    monkeypatch.setattr(sources, 'snapshot', lambda secids=None: snap)


def test_close_waits_for_market_close(env, monkeypatch):
    _use(monkeypatch, _snap())
    with pytest.raises(daily.Skip):
        daily.close(now=datetime.combine(TODAY, datetime.min.time()).replace(hour=14, minute=50))


def test_close_end_to_end_then_skip_on_holiday(env, monkeypatch):
    _use(monkeypatch, _snap())
    assert daily.close(now=datetime.combine(TODAY, datetime.min.time()).replace(hour=15, minute=40)) == TODAY
    text = (env / '复盘' / '最新.md').read_text(encoding='utf-8')
    assert '主板复盘' in text and '甲' in text
    assert (env / '复盘' / f'{TODAY}.md').exists()
    picks = pd.read_csv(env / 'data' / 'picks.csv', dtype={'code': str}, encoding='utf-8-sig')
    assert picks[picks['list'] == 'first']['code'].tolist() == ['sz000001']
    b = bars.load()
    assert b['date'].max() == str(TODAY) and len(b) == len(CODES) * len(DAYS)
    # 第二天的快照还是这一天（休市）：已经整理过就跳过
    with pytest.raises(daily.Skip):
        daily.close(now=datetime(TODAY.year, TODAY.month, TODAY.day, 20) + pd.Timedelta(days=1))


def test_midday_split_shows_in_close(env, monkeypatch):
    noon = datetime.combine(TODAY, datetime.min.time()).replace(hour=11, minute=35)
    _use(monkeypatch, _snap(net=(8e7, 1e7, 0.0)))
    daily.midday(now=noon)
    assert (env / 'data' / 'daily' / str(TODAY) / 'midday.csv').exists()
    _use(monkeypatch, _snap())
    daily.close(now=noon.replace(hour=15, minute=40))
    text = (env / '复盘' / '最新.md').read_text(encoding='utf-8')
    assert '上午 +1 亿，下午 -0 亿' in text
    first = pd.read_csv(env / 'data' / 'daily' / str(TODAY) / 'picks.csv', encoding='utf-8-sig').iloc[0]
    assert first['net_am'] == 8e7 and first['net_pm'] == 5e7 - 8e7


def test_midday_and_auction_windows(env, monkeypatch):
    _use(monkeypatch, _snap())
    with pytest.raises(daily.Skip):
        daily.midday(now=datetime(2026, 3, 2, 10, 0))
    with pytest.raises(daily.Skip):
        daily.auction(now=datetime(2026, 3, 2, 9, 31))


def test_auction_prepends_section_to_latest(env, monkeypatch):
    _use(monkeypatch, _snap())
    daily.close(now=datetime.combine(TODAY, datetime.min.time()).replace(hour=15, minute=40))
    nxt = date.fromordinal(TODAY.toordinal() + 3 if TODAY.weekday() == 4 else TODAY.toordinal() + 1)
    _use(monkeypatch, _snap(day=nxt, pct=(4.0, 0.0, 0.0)).assign(amount=1.5e6))
    daily.auction(now=datetime.combine(nxt, datetime.min.time()).replace(hour=9, minute=26))
    text = (env / '复盘' / '最新.md').read_text(encoding='utf-8')
    assert text.index('今早竞价') < text.index('今天情绪')
    assert '+4.00%' in text and '高开' in text and '5.0%' in text   # 1.5e6 / 3e7


def test_tencent_fallback_when_eastmoney_down(env, monkeypatch):
    def down(secids=None):
        raise ConnectionError('blocked')
    monkeypatch.setattr(sources, 'snapshot', down)
    monkeypatch.setattr(sources, 'snapshot_qq', lambda codes: _snap().assign(net_main=float('nan'), industry=''))
    snap, src = daily.take_snapshot()
    assert src.startswith('腾讯') and len(snap) == 3
    with pytest.raises(daily.Skip):
        daily.midday(now=datetime.combine(TODAY, datetime.min.time()).replace(hour=11, minute=40))


def test_update_info_dedupes_codes(env):
    """多个涨停池拼起来会有重复代码；旧 info 里有重复也不能崩。"""
    daily._write_csv(pd.DataFrame({'code': ['sh600001', 'sh600001'], 'name': ['甲', '甲'],
                                   'industry': ['电力', '电力']}), daily.INFO)
    snap = pd.DataFrame({'code': ['sh600001', 'sh600001', 'sz000002'], 'name': ['甲', '甲', '乙'],
                         'industry': ['', '', '银行']})
    info = daily._update_info(snap)
    assert sorted(info['code']) == ['sh600001', 'sz000002']
    assert info.set_index('code').loc['sh600001', 'industry'] == '电力'


def _at(day, hour, minute=0):
    return datetime.combine(day, datetime.min.time()).replace(hour=hour, minute=minute)


def test_second_close_keeps_better_source(env, monkeypatch):
    """15:40 东财成功后，18:00 东财不可用时不能用腾讯（没有资金）覆盖；反过来腾讯的结果要被东财升级。"""
    def down(secids=None):
        raise ConnectionError('blocked')
    monkeypatch.setattr(sources, 'snapshot_qq', lambda codes: _snap().assign(net_main=float('nan'), industry=''))
    _use(monkeypatch, _snap())
    daily.close(now=_at(TODAY, 15, 40))
    monkeypatch.setattr(sources, 'snapshot', down)
    with pytest.raises(daily.Skip):
        daily.close(now=_at(TODAY, 18))
    market = pd.read_csv(env / 'data' / 'daily' / str(TODAY) / 'market.csv', encoding='utf-8-sig')
    assert market['net_main'].notna().all()

    daily.close(now=_at(TODAY, 18), force=True)                     # 强制重做：现在是腾讯的结果
    assert (env / 'data' / 'daily' / str(TODAY) / 'source.txt').read_text(encoding='utf-8').startswith('腾讯')
    _use(monkeypatch, _snap())
    assert daily.close(now=_at(TODAY, 19)) == TODAY                 # 东财恢复：重做
    assert (env / 'data' / 'daily' / str(TODAY) / 'source.txt').read_text(encoding='utf-8') == '东财'


def test_missed_days_are_caught_up(env, monkeypatch):
    """前一天盘后没跑（电脑没开）：第二天盘中运行时用历史补上，最新.md 就是前一天的复盘。"""
    prev = date.fromisoformat(DAYS[-2])
    _use(monkeypatch, _snap())
    with pytest.raises(daily.Skip):
        daily.close(now=_at(TODAY, 10))
    assert (env / 'data' / 'daily' / str(prev) / 'summary.json').exists()
    assert not (env / 'data' / 'daily' / str(TODAY) / 'summary.json').exists()
    assert (env / '复盘' / '最新.md').read_text(encoding='utf-8').startswith(f'# {prev.month}月{prev.day}日')


def test_gap_hints_from_rules(env):
    base = dict(kind='gap', exit='weak', stop=-0.07, stable=True, early=1.0, late=0.8, base_early=0.1,
                base_late=0.0, win=50.0, hold=1.2)
    res = pd.DataFrame([base | dict(setup='first', cond='高开', entry='open', sure=True, score=0.8),
                        base | dict(setup='first', cond='高开', entry='board', sure=False, score=2.0),
                        base | dict(setup='breakout', cond='低开', entry='board', sure=False, score=0.5)])
    daily._write_csv(res, daily.RULES)
    rows = pd.DataFrame({'list': ['first', 'first', 'breakout', 'ladder'], 'label': ['高开', '平开', '低开', '高开']})
    hints = daily.gap_hints(rows)
    assert hints['first'][0].startswith('平开：历史上没有') and '次日开盘买，' in hints['first'][1]
    assert '次日涨停时打板＊' in hints['breakout'][0]
    assert hints['ladder'] == ['高开：历史上没有站得住的做法']
