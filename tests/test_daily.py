import json
from datetime import date, datetime, timedelta

import pandas as pd
import pytest

from ashare import __main__ as cli
from ashare import bars, board, daily, paths, report, sources, web
from helpers import make_bars, trading_days

DAYS = trading_days(41)
HIST, TODAY = DAYS[:-1], date.fromisoformat(DAYS[-1])
CODES = ['sz000001', 'sz000002', 'sh600001']


@pytest.fixture
def env(tmp_path, monkeypatch):
    for name, rel in (('DATA', 'data'), ('BARS', 'data/bars.csv.gz'), ('DAILY', 'data/daily'),
                      ('PICKS', 'data/picks.csv'), ('TRACK', 'data/track.csv'), ('LOG', 'data/run.log'),
                      ('NOTES', 'data/notes.json'), ('SITE', 'data/site'), ('SITE_KEY', 'data/site_key.json'),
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


def _pool_has(monkeypatch, day, snap):
    """day 的东财涨停池取得到：snap 里涨停的票，都是首板、09:35 封板。别的池子、别的日子照旧取不到。"""
    zt = snap[snap['pct'] >= 10.0][['code', 'name', 'close', 'pct', 'amount', 'industry']].assign(
        boards=1, first_seal='09:35', last_seal='09:35', seal_fund=1e7, breaks=0, turnover=2.0, float_mv=1e9)
    monkeypatch.setattr(sources, 'pool', lambda kind, d: (d, zt) if kind == 'zt' and d == day else (None, pd.DataFrame()))


def _summary(day):
    return json.loads((paths.day_dir(day) / 'summary.json').read_text(encoding='utf-8'))


def test_close_waits_for_market_close(env, monkeypatch):
    _use(monkeypatch, _snap())
    with pytest.raises(daily.Skip):
        daily.close(now=datetime.combine(TODAY, datetime.min.time()).replace(hour=14, minute=50))


def test_close_end_to_end_then_skip_on_holiday(env, monkeypatch):
    monkeypatch.setenv('ASHARE_REPORT_COPY_DIR', str(env / '手机'))
    _use(monkeypatch, _snap())
    _pool_has(monkeypatch, TODAY, _snap())
    assert daily.close(now=datetime.combine(TODAY, datetime.min.time()).replace(hour=15, minute=40)) == TODAY
    text = (env / '复盘' / '最新.md').read_text(encoding='utf-8')
    assert '主板复盘' in text and '甲' in text
    assert (env / '复盘' / f'{TODAY}.md').exists()
    page = (env / '复盘' / '最新.html').read_text(encoding='utf-8')
    assert '主板复盘' in page and '甲' in page and page == (env / '复盘' / f'{TODAY}.html').read_text(encoding='utf-8')
    assert (env / '手机' / '最新.md').read_text(encoding='utf-8') == text
    assert (env / '手机' / '最新.html').read_text(encoding='utf-8') == page
    assert (env / '手机' / '盘中.html').read_text(encoding='utf-8') == (env / '复盘' / '盘中.html').read_text(encoding='utf-8')
    picks = pd.read_csv(env / 'data' / 'picks.csv', dtype={'code': str}, encoding='utf-8-sig')
    assert picks[picks['list'] == 'first']['code'].tolist() == ['sz000001']
    b = bars.load()
    assert b['date'].max() == str(TODAY) and len(b) == len(CODES) * len(DAYS)
    # 第二天的快照还是这一天（休市）：已经整理过、涨停池也存下了，就跳过
    with pytest.raises(daily.Skip):
        daily.close(now=datetime(TODAY.year, TODAY.month, TODAY.day, 20) + pd.Timedelta(days=1))


@pytest.fixture
def unpublished_day(env, monkeypatch):
    _use(monkeypatch, _snap())
    _pool_has(monkeypatch, TODAY, _snap())
    # 只复现当天的发布失败，不补跑历史日。
    monkeypatch.setattr(sources, 'trade_days', lambda beg, end: [])

    def locked(t):
        raise PermissionError('track.csv')

    with monkeypatch.context() as m:
        m.setattr(daily.track, 'save_track', locked)
        with pytest.raises(PermissionError, match='track.csv'):
            daily.close(now=_at(TODAY, 15, 40))
    assert (paths.day_dir(TODAY) / 'summary.json').exists()
    assert not (paths.REPORTS / f'{TODAY}.html').exists()
    return paths.day_dir(TODAY)


def test_close_retries_unpublished_day(unpublished_day):
    assert daily.close(now=_at(TODAY, 18)) == TODAY
    assert all((paths.REPORTS / f'{TODAY}.{ext}').is_file() for ext in ('md', 'html'))


def test_close_retry_keeps_eastmoney_snapshot(unpublished_day, monkeypatch):
    market = unpublished_day / 'market.csv'
    saved = market.read_bytes()

    def down(secids=None):
        raise ConnectionError('blocked')

    monkeypatch.setattr(sources, 'snapshot', down)
    monkeypatch.setattr(sources, 'snapshot_qq', lambda codes: _snap().assign(net_main=float('nan'), industry=''))
    monkeypatch.setattr(sources, 'trade_days', lambda beg, end: [TODAY] if beg <= TODAY <= end else [])
    monkeypatch.setattr(bars, 'fetch_days', lambda *args: pytest.fail('已保存当天日线，不应重取'))
    assert daily.close(now=_at(TODAY, 18)) == TODAY
    assert all((paths.REPORTS / f'{TODAY}.{ext}').is_file() for ext in ('md', 'html'))
    assert (unpublished_day / 'source.txt').read_text(encoding='utf-8') == '东财'
    assert market.read_bytes() == saved


def _page_data():
    html = (paths.REPORTS / '盘中.html').read_text(encoding='utf-8')
    raw = html.split('<script type="application/json" id="page-data">', 1)[1].split('</script>', 1)[0]
    return json.loads(raw, parse_constant=lambda c: pytest.fail(f'页面数据里有 {c}，浏览器解析不了'))


def test_live_page_carries_list_and_notes(env, monkeypatch):
    _use(monkeypatch, _snap())
    _pool_has(monkeypatch, TODAY, _snap())
    at = datetime.combine(TODAY, datetime.min.time())
    daily.close(now=at.replace(hour=15, minute=40))
    data = _page_data()
    assert data['day'] == str(TODAY) and [r['code'] for r in data['lists'] if r['list'] == 'first'] == ['sz000001']
    assert data['days'][-1]['day'] == str(TODAY) and data['notes']['items'] == []
    assert '线上页没设密码' in paths.LOG.read_text(encoding='utf-8')       # 没设密码：只记一笔，不推送
    daily.add_note('noon', '上午 </script> 偏弱\n', now=at.replace(hour=11, minute=40))
    assert '上午 \\u003c/script> 偏弱' in (env / '复盘' / '盘中.html').read_text(encoding='utf-8')
    daily.add_note('close', '收盘', now=at.replace(hour=15, minute=55))
    daily.add_note('noon', '改过的午休', now=at.replace(hour=11, minute=45))       # 同一时段再写：换掉
    items = _page_data()['notes']['items']
    assert [(i['slot'], i['at'], i['text']) for i in items] == [('收盘后', '15:55', '收盘'), ('午休', '11:45', '改过的午休')]
    monkeypatch.setattr(sources, 'trade_days', lambda beg, end: [TODAY, TODAY + timedelta(days=1)])
    daily.add_note('noon', '第二天', now=at.replace(hour=11, minute=40) + timedelta(days=1))
    notes = _page_data()['notes']
    assert notes['day'] == str(TODAY + timedelta(days=1)) and [i['text'] for i in notes['items']] == ['第二天']
    with pytest.raises(ValueError):
        daily.add_note('close', '  \n')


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


def test_note_rejected_on_holiday_or_without_evidence(env, monkeypatch):
    class OnHoliday(datetime):
        @classmethod
        def now(cls):
            return cls(2026, 12, 6, 11, 35)

    monkeypatch.setattr(daily, 'datetime', OnHoliday)
    day = OnHoliday.now().date()
    evidence = paths.day_dir(day) / 'market.csv'
    daily._write_text('code', evidence)
    daily._write_text('{"day":"2026-12-04","items":[]}', paths.NOTES)
    saved = paths.NOTES.read_bytes()
    text = env / 'note.txt'
    text.write_text('点评', encoding='utf-8')
    monkeypatch.setattr(sources, 'trade_days', lambda beg, end: [date(2026, 12, 4)])
    assert cli.main(['note', 'noon', str(text)]) == 1
    assert '不是交易日，不写点评' in paths.LOG.read_text(encoding='utf-8')
    assert paths.NOTES.read_bytes() == saved

    evidence.unlink()
    monkeypatch.setattr(sources, 'trade_days', lambda beg, end: [])
    assert cli.main(['note', 'noon', str(text)]) == 1
    assert '交易日历不可用' in paths.LOG.read_text(encoding='utf-8')
    assert paths.NOTES.read_bytes() == saved


@pytest.mark.parametrize('file', ['auction.csv', 'midday.csv', 'market.csv', 'summary.json'])
def test_note_accepts_local_data_when_calendar_unavailable(env, monkeypatch, file):
    def unavailable(beg, end):
        raise ConnectionError('calendar unavailable')

    monkeypatch.setattr(sources, 'trade_days', unavailable)
    daily._write_text(json.dumps({'day': str(TODAY)}) if file.endswith('.json') else 'code', paths.day_dir(TODAY) / file)
    daily.add_note('noon', '午间点评', now=_at(TODAY, 11, 35))
    assert daily._notes() == {'day': str(TODAY), 'items': [{'slot': '午休', 'at': '11:35', 'text': '午间点评'}]}


def test_midday_and_auction_windows(env, monkeypatch):
    _use(monkeypatch, _snap())
    with pytest.raises(daily.Skip):
        daily.midday(now=datetime(2026, 3, 2, 10, 0))
    with pytest.raises(daily.Skip):
        daily.auction(now=datetime(2026, 3, 2, 9, 31))


def test_midday_log_excludes_st(env, monkeypatch):
    snap = _snap(net=(2e8, 1e8, -7e8)).assign(name=['甲', '乙', '*ST丙'])
    _use(monkeypatch, snap)
    daily.midday(now=_at(TODAY, 11, 35))
    assert '主板主力净额 +3.0 亿' in paths.LOG.read_text(encoding='utf-8')


def test_auction_prepends_section_to_latest(env, monkeypatch):
    _use(monkeypatch, _snap())
    daily.close(now=datetime.combine(TODAY, datetime.min.time()).replace(hour=15, minute=40))
    nxt = date.fromordinal(TODAY.toordinal() + 3 if TODAY.weekday() == 4 else TODAY.toordinal() + 1)
    _use(monkeypatch, _snap(day=nxt, pct=(4.0, 0.0, 0.0)).assign(amount=1.5e6))
    daily.auction(clock=lambda: _at(nxt, 9, 26))
    text = (env / '复盘' / '最新.md').read_text(encoding='utf-8')
    assert text.index('今早竞价') < text.index('今天情绪')
    assert '+4.00%' in text and '高开' in text and '5.0%' in text   # 1.5e6 / 3e7
    page = (env / '复盘' / '最新.html').read_text(encoding='utf-8')
    assert page.index('id="auction"') < page.index('id="mood"') and '<span class="up">+4.00%</span>' in page
    assert web.AUCTION_SLOT in (env / '复盘' / f'{TODAY}.html').read_text(encoding='utf-8')   # 前一天的网页不动


def test_auction_ratio_uses_picks_fallback(env, monkeypatch):
    prev = date.fromisoformat(HIST[-1])
    _pool_has(monkeypatch, prev, _snap(day=prev, pct=(10.0, 10.0, -1.0)))  # 两只首板昨成交各 3000 万
    _use(monkeypatch, _snap().assign(amount=1.5e6))
    daily.auction(clock=lambda: _at(TODAY, 9, 26))  # 昨天没跑，竞价先补出昨天名单
    market = paths.day_dir(prev) / 'market.csv'
    assert not market.exists()
    out = paths.day_dir(TODAY) / 'auction_picks.csv'
    rows = pd.read_csv(out)
    assert rows.columns.tolist() == ['list', 'code', 'name', 'pct', 'amount', 'ratio', 'label']
    assert rows.set_index('code')['ratio'].to_dict() == {CODES[0]: 0.05, CODES[1]: 0.05}

    daily._write_csv(pd.DataFrame({'code': [CODES[0]], 'amount': [1.5e7]}), market)
    daily.auction(clock=lambda: _at(TODAY, 9, 26))
    assert pd.read_csv(out).set_index('code')['ratio'].to_dict() == {CODES[0]: 0.1, CODES[1]: 0.05}


@pytest.mark.parametrize('missing', ['md', 'html'])
def test_auction_skips_missing_report(env, monkeypatch, missing):
    prev = date.fromisoformat(HIST[-1])
    _use(monkeypatch, _snap(day=prev))
    daily.close(now=_at(prev, 15, 40))
    (paths.REPORTS / f'{prev}.{missing}').unlink()
    _use(monkeypatch, _snap())
    monkeypatch.setattr(sources, 'pool', lambda *args: pytest.fail('竞价不应补取历史池'))
    with pytest.raises(daily.Skip, match=f'{prev} 的复盘没生成'):
        daily.auction(clock=lambda: _at(TODAY, 9, 26))


def test_auction_does_not_use_older_report_when_previous_day_cannot_be_rebuilt(env, monkeypatch):
    prev, older = date.fromisoformat(HIST[-1]), date.fromisoformat(HIST[-2])
    _use(monkeypatch, _snap(day=older))
    daily.close(now=_at(older, 15, 40))
    b = bars.load()
    bars.save(b[b['date'] != str(prev)])
    _use(monkeypatch, _snap())
    with pytest.raises(daily.Skip, match=f'上一个交易日 {prev} 的复盘没生成'):
        daily.auction(clock=lambda: _at(TODAY, 9, 26))
    assert (paths.REPORTS / f'{older}.html').is_file()
    assert not (paths.day_dir(TODAY) / 'auction_picks.csv').exists()


def test_auction_at_open_skips_before_any_output(env, monkeypatch):
    snap = _snap()
    times = iter([_at(TODAY, 9, 29).replace(second=59), _at(TODAY, 9, 30)])
    original = daily.auction

    def auction():
        return original(clock=lambda: next(times))

    _use(monkeypatch, snap)
    monkeypatch.setattr(daily, 'auction', auction)
    for ext in ('md', 'html'):
        daily._write_text('昨日报告', paths.REPORTS / f'最新.{ext}')
    assert cli.main(['auction']) == 0
    assert '竞价数据 9:30 以后才取完' in paths.LOG.read_text(encoding='utf-8')
    assert not paths.day_dir(TODAY).exists()
    for ext in ('md', 'html'):
        assert (paths.REPORTS / f'最新.{ext}').read_text(encoding='utf-8') == '昨日报告'


def test_auction_table_capped_per_list(env, monkeypatch):
    """名单很长时（11-30 连板 122 只），9:26 的竞价表每张名单只列前几只，全部留在 auction_picks.csv。"""
    monkeypatch.setattr(report, 'SHOW', 1)
    _use(monkeypatch, _snap(pct=(10.0, 10.0, -1.0)))                 # 两只首板
    daily.close(now=_at(TODAY, 15, 40))
    nxt = date.fromordinal(TODAY.toordinal() + 3 if TODAY.weekday() == 4 else TODAY.toordinal() + 1)
    _use(monkeypatch, _snap(day=nxt, pct=(4.0, -3.0, 0.0)))
    daily.auction(clock=lambda: _at(nxt, 9, 26))
    head = (env / '复盘' / '最新.md').read_text(encoding='utf-8').split('**今天情绪')[0]
    assert sum(line.startswith('| 首板 |') for line in head.splitlines()) == 1
    assert '一共 2 只' in head
    assert len(pd.read_csv(env / 'data' / 'daily' / str(nxt) / 'auction_picks.csv')) == 2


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


def test_pool_industry_only_fills_blanks(env):
    """涨停池的行业名被截成 4 个字，不能覆盖快照给的全称；info 里没有的才用它。"""
    daily._update_info(pd.DataFrame({'code': ['sh600001', 'sz000002'], 'name': ['甲', '乙'],
                                     'industry': ['计算机设备', '']}))
    info = daily._update_info(pd.DataFrame({'code': ['sh600001', 'sz000002'], 'name': ['甲', '乙'],
                                            'industry': ['计算机设', '电力']}), overwrite=False)
    ind = info.set_index('code')['industry']
    assert ind['sh600001'] == '计算机设备' and ind['sz000002'] == '电力'


def _at(day, hour, minute=0):
    return datetime.combine(day, datetime.min.time()).replace(hour=hour, minute=minute)


def test_second_close_keeps_better_source(env, monkeypatch):
    """15:40 东财成功后，18:00 东财不可用时不能用腾讯（没有资金）覆盖；反过来腾讯的结果要被东财升级。"""
    def down(secids=None):
        raise ConnectionError('blocked')
    monkeypatch.setattr(sources, 'snapshot_qq', lambda codes: _snap().assign(net_main=float('nan'), industry=''))
    _use(monkeypatch, _snap())
    _pool_has(monkeypatch, TODAY, _snap())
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


def test_bad_zt_pool_rebuilt_from_next_day(env, monkeypatch):
    """过去某天的涨停池一直取不到干净的：用下一个交易日的昨日涨停池重建，价格取日线，摘要里注明。
    当天停牌的票（之前有日线、当天没有）去掉；日线里根本没有的票留着。"""
    day, nxt = date.fromisoformat(HIST[-2]), date.fromisoformat(HIST[-1])
    b = bars.load()
    b.loc[(b['code'] == 'sz000001') & (b['date'] == str(day)), ['close', 'high']] = board.limit_up(10.0)
    bars.save(b[~((b['code'] == 'sh600001') & (b['date'] == str(day)))])
    yzt = pd.DataFrame({'code': ['sz000001', 'sh600001', 'sh600002'], 'name': ['甲', '丙', '丁'],
                        'industry': ['电力', '银行', '银行'], 'y_boards': [1, 2, 1]})

    def pool(kind, d):
        if kind == 'zt':
            raise sources.PoolError('zt 池回包不完整')
        return (nxt, yzt) if kind == 'yzt' and d == nxt else (None, pd.DataFrame())
    monkeypatch.setattr(sources, 'pool', pool)
    r = daily.process_day(day, daily._features(bars.load()))
    saved = pd.read_csv(env / 'data' / 'daily' / str(day) / 'zt.csv', dtype={'code': str}, encoding='utf-8-sig')
    assert saved['code'].tolist() == ['sz000001', 'sh600002']
    assert r['summary']['zt'] == 2 and r['summary']['source'] == daily.ZT_REBUILT
    first = r['lists']['first'].set_index('code')
    assert first.loc['sz000001', 'close'] == board.limit_up(10.0)
    assert first.loc['sz000001', 'pct'] == pytest.approx(10.0) and pd.isna(first.loc['sh600002', 'close'])


def test_close_rerun_refetches_missing_zt_pool(env, monkeypatch):
    """15:40 涨停池不完整、改用日线推算：18:00 再跑时只重取池子重做，快照用存下的（这时东财取不到也照做）；
    取到以后再跑就跳过。"""
    def dirty(kind, day):
        if kind == 'zt':
            raise sources.PoolError('zt 池回包不完整')
        return None, pd.DataFrame()

    def down(secids=None):
        raise ConnectionError('blocked')
    monkeypatch.setattr(sources, 'pool', dirty)
    _use(monkeypatch, _snap())
    daily.close(now=_at(TODAY, 15, 40))
    d = paths.day_dir(TODAY)
    assert not (d / 'zt.csv').exists() and _summary(TODAY)['source'].startswith('日线推算')

    _pool_has(monkeypatch, TODAY, _snap())
    monkeypatch.setattr(sources, 'snapshot', down)
    monkeypatch.setattr(sources, 'snapshot_qq', lambda codes: _snap().assign(net_main=float('nan'), industry=''))
    assert daily.close(now=_at(TODAY, 18)) == TODAY
    s = _summary(TODAY)
    assert 'source' not in s and s['zt'] == 1
    picks = pd.read_csv(d / 'picks.csv', dtype={'code': str}, encoding='utf-8-sig')
    assert picks.loc[picks['list'] == 'first', 'first_seal'].tolist() == ['09:35']      # 名单来自涨停池
    assert (d / 'source.txt').read_text(encoding='utf-8') == '东财'
    assert pd.read_csv(d / 'market.csv', encoding='utf-8-sig')['net_main'].notna().all()
    with pytest.raises(daily.Skip):
        daily.close(now=_at(TODAY, 18, 30))


def test_close_retries_missing_zb(env, monkeypatch):
    snap = _snap()
    _use(monkeypatch, snap)
    _pool_has(monkeypatch, TODAY, snap)
    pool = sources.pool

    def with_yzt(kind, day):
        if day == TODAY and kind == 'yzt':
            return day, snap.iloc[:1].assign(y_boards=1)
        if day == TODAY and kind == 'zb':
            return None, pd.DataFrame(columns=['code'])
        return pool(kind, day)

    def missing_zb(kind, day):
        if day == TODAY and kind == 'zb':
            raise sources.PoolError('zb 池回包不完整')
        return with_yzt(kind, day)

    monkeypatch.setattr(sources, 'pool', missing_zb)
    daily.close(now=_at(TODAY, 15, 40))
    d = paths.day_dir(TODAY)
    assert (d / 'zt.csv').exists() and not (d / 'zb.csv').exists()
    assert _summary(TODAY)['mood'] == '不明'

    monkeypatch.setattr(sources, 'pool', with_yzt)
    assert daily.close(now=_at(TODAY, 18)) == TODAY
    assert pd.read_csv(d / 'zb.csv').empty
    summary = _summary(TODAY)
    assert summary['zb'] == 0 and summary['mood'] == '偏强'


def test_next_close_rebuilds_day_without_zt_pool(env, monkeypatch):
    """前一天的涨停池一直不完整：今早竞价不重做（9:26 到开盘只有几分钟），今天收盘时重做那天，
    还是不完整就按今天的昨日涨停池重建。最新.md 仍是今天的复盘。"""
    prev = date.fromisoformat(DAYS[-2])
    yzt = pd.DataFrame({'code': ['sz000001'], 'name': ['甲'], 'industry': ['电力'], 'y_boards': [1], 'pct': [10.0]})
    none_up = pd.DataFrame({'code': pd.Series(dtype=str), 'name': pd.Series(dtype=str), 'boards': pd.Series(dtype=int)})
    ready = {'yzt': False}      # 今天的昨日涨停池今天才有；假的交易日历里却一直有今天

    def pool(kind, day):
        if kind == 'zt' and day == prev:
            raise sources.PoolError('zt 池回包不完整')
        if kind == 'zt':
            return day, none_up     # 别的日子涨停池都取到了（这里当作没有涨停）
        if kind == 'yzt' and day == TODAY and ready['yzt']:
            return TODAY, yzt
        return None, pd.DataFrame()
    monkeypatch.setattr(sources, 'pool', pool)
    _use(monkeypatch, _snap(day=prev))
    daily.close(now=_at(prev, 15, 40))
    assert not (paths.day_dir(prev) / 'zt.csv').exists()

    ready['yzt'] = True
    _use(monkeypatch, _snap(pct=(4.0, 0.0, 0.0)))
    daily.auction(clock=lambda: _at(TODAY, 9, 26))
    assert not (paths.day_dir(prev) / 'zt.csv').exists()

    _use(monkeypatch, _snap())
    daily.close(now=_at(TODAY, 15, 40))
    zt = pd.read_csv(paths.day_dir(prev) / 'zt.csv', dtype={'code': str}, encoding='utf-8-sig')
    assert zt['code'].tolist() == ['sz000001'] and _summary(prev)['source'] == daily.ZT_REBUILT
    assert (env / '复盘' / '最新.md').read_text(encoding='utf-8').startswith(f'# {TODAY.month}月{TODAY.day}日')


def test_redo_tries_one_day_while_pool_is_down(env, monkeypatch):
    """涨停池接口一直取不到：盘后只重试缺涨停池的最早一天，其余留到下次（请求超时时一天要几分钟）。
    没整理过的日子照样整理，当天复盘照做。"""
    prev = date.fromisoformat(DAYS[-2])
    window = [d for d in HIST if d >= str(TODAY - timedelta(days=14))]
    _use(monkeypatch, _snap(day=prev))
    daily.close(now=_at(prev, 15, 40))
    assert all((paths.day_dir(d) / 'summary.json').exists() and not (paths.day_dir(d) / 'zt.csv').exists()
               for d in window)

    asked = []

    def pool(kind, day):
        if kind == 'zt':
            asked.append(str(day))
        return None, pd.DataFrame()
    monkeypatch.setattr(sources, 'pool', pool)
    _use(monkeypatch, _snap())
    daily.close(now=_at(TODAY, 15, 40))
    assert asked == [window[0], str(TODAY)]
    assert (env / '复盘' / '最新.md').read_text(encoding='utf-8').startswith(f'# {TODAY.month}月{TODAY.day}日')
