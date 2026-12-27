import json
import os
from contextlib import nullcontext
from datetime import date, datetime, timedelta

import pandas as pd
import pytest

from ashare import __main__ as cli
from ashare import bars, board, daily, paths, report, sources, themes, web
from helpers import make_bars, trading_days

DAYS = trading_days(41)
HIST, TODAY = DAYS[:-1], date.fromisoformat(DAYS[-1])
CODES = ['sz000001', 'sz000002', 'sh600001']


@pytest.fixture
def env(tmp_path, monkeypatch):
    for name, rel in (('DATA', 'data'), ('BARS', 'data/bars.csv.gz'), ('DAILY', 'data/daily'),
                      ('PICKS', 'data/picks.csv'), ('TRACK', 'data/track.csv'), ('LOG', 'data/run.log'),
                      ('NOTES', 'data/notes.json'), ('SITE', 'data/site'), ('SITE_KEY', 'data/site_key.json'),
                      ('REPORTS', '复盘'), ('PAPER', 'data/paper')):
        monkeypatch.setattr(paths, name, tmp_path / rel)
    monkeypatch.setattr(daily, 'INFO', tmp_path / 'data/info.csv')
    monkeypatch.setattr(daily, 'RULES', tmp_path / 'data/rules.csv')
    monkeypatch.setattr(daily, 'CHECKUP_TOTAL', tmp_path / 'data/checkup_total.csv')
    monkeypatch.delenv('ASHARE_REPORT_COPY_DIR', raising=False)
    monkeypatch.setattr(daily, 'MIN_SNAPSHOT', 1)
    monkeypatch.setattr(daily.regime, 'stale', lambda *_: False)
    hist = pd.concat([make_bars(c, [10.0] * len(HIST), days=HIST) for c in CODES], ignore_index=True)
    bars.save(bars.upsert(bars.load(), hist))
    monkeypatch.setattr(sources, 'trade_days', lambda beg, end: [date.fromisoformat(d) for d in DAYS
                                                                if beg <= date.fromisoformat(d) <= end])
    monkeypatch.setattr(sources, 'pool', lambda kind, day: (None, pd.DataFrame()))
    monkeypatch.setattr(themes.net, 'get_json', lambda *args: {'status_code': 1, 'status_msg': '离线夹具'})
    monkeypatch.setattr(sources, 'index_quotes', lambda day: None)
    monkeypatch.setattr(sources, 'sina_flow', lambda: sources.parse_sina_flow([]))
    monkeypatch.setattr(bars, 'fetch_days', lambda *a, **k: pd.DataFrame(columns=bars.COLS[:-1]))
    monkeypatch.setattr(themes, 'fetch', lambda day: None)
    return tmp_path


def _snap(day=TODAY, pct=(10.0, 3.0, -1.0), net=(5e7, -1e7, 2e6)):
    pre = 10.0
    close = [board.limit_up(pre) if p == 10.0 else round(pre * (1 + p / 100), 2) for p in pct]
    return pd.DataFrame({'code': CODES, 'name': ['甲', '乙', '丙'], 'close': close, 'pct': list(pct),
                         'open': [pre] * 3, 'high': [max(pre, c) for c in close], 'low': [min(pre, c) for c in close], 'preclose': pre,
                         'volume': [3000.0] * 3, 'amount': [3e7] * 3, 'turnover': [2.0] * 3, 'vol_ratio': 1.0,
                         'net_main': list(net), 'industry': ['电力', '电力', '银行'], 'trade_date': day})


def _use(monkeypatch, snap):
    monkeypatch.setattr(sources, 'snapshot', lambda secids=None: snap)


def _pool_has(monkeypatch, day, snap):
    """day 的东财涨停池取得到：snap 里涨停的票，都是首板、09:35 封板。别的池子、别的日子照旧取不到。"""
    zt = snap[snap['pct'] >= 10.0][['code', 'name', 'close', 'pct', 'amount', 'industry']].assign(
        boards=1, first_seal='09:35', last_seal='09:35', seal_fund=1e7, breaks=0, turnover=2.0, float_mv=1e9)
    empty = zt.iloc[:0].assign(y_boards=1)
    empty.attrs['empty_pool'] = True
    monkeypatch.setattr(sources, 'pool', lambda kind, d: (d, zt) if kind == 'zt' and d == day else (None, empty))


def _summary(day):
    return json.loads((paths.day_dir(day) / 'summary.json').read_text(encoding='utf-8'))


def test_picks_and_md_show_order_and_cut_prices(env, monkeypatch):
    snap = _snap()
    b = bars.upsert(bars.load(), bars.from_snapshot(snap, TODAY))
    rule = dict(setup='first', kind='all', cond='全部', entry='dip', exit='weak', stop=-.07, status='observe')
    cfg = dict(date=str(TODAY), dip=.97, through=.003, rules=[rule])
    monkeypatch.setattr(daily.frozen, 'load', lambda: cfg)
    r = daily.process_day(TODAY, daily._features(b), snap, pools={})
    picks = daily._read_csv(paths.day_dir(TODAY) / 'picks.csv')
    first = picks[picks['list'] == 'first']
    assert first[['trigger_price', 'trigger_cut']].iloc[0].tolist() == [10.67, 10.64]
    mixed = pd.concat([first, first.assign(trigger_price=None, trigger_cut=None)])
    table = report._table(mixed, report.FIRST_COLS)
    assert '触发价 / 穿价' in table[0] and '10.67 / 10.64' in table[2] and table[3].endswith('— |')
    assert table.count(report.TRIGGER_NOTE) == 1
    empty = report._table(r['lists']['first'].assign(trigger_price=None, trigger_cut=None), report.FIRST_COLS)
    assert '触发价' not in empty[0] and report.TRIGGER_NOTE not in empty


@pytest.mark.parametrize('problem', ['gbk', 'date', 'side', 'locked'])
def test_ledger_error_does_not_block_process_day(env, monkeypatch, problem):
    if problem == 'locked' and os.name != 'nt':
        pytest.skip('此用例验证 Windows 打开文件时不允许替换')
    snap = _snap()
    f = daily._features(bars.upsert(bars.load(), bars.from_snapshot(snap, TODAY)))
    cfg = dict(date=HIST[0], rules=[], seed=0, sample=0.)
    monkeypatch.setattr(daily.frozen, 'load', lambda: cfg)
    ledger = paths.DATA/'frozen_track.csv'
    row = dict(date='2026/12/7' if problem == 'date' else HIST[-1], id=0,
               side='其他' if problem == 'side' else 'calendar', status='已观察')
    pd.DataFrame([row]).to_csv(ledger, encoding='gbk' if problem == 'gbk' else 'utf-8-sig', index=False)
    original = ledger.read_bytes()
    with ledger.open('rb') if problem == 'locked' else nullcontext():
        daily.process_day(TODAY, f, snap, pools={})
    error = _summary(TODAY)['frozen_error']
    if problem in ('date', 'side'):
        assert 'frozen_track.csv 格式不对' in error and '没有改动账本' in error
    elif problem == 'locked':
        assert 'PermissionError' in error
    else:
        assert 'UnicodeDecodeError' in error
    picks = pd.read_csv(paths.day_dir(TODAY)/'picks.csv')
    assert picks.loc[picks['list'] == 'first', 'code'].tolist() == [CODES[0]]
    assert '冻结账出错' in paths.LOG.read_text(encoding='utf-8')
    assert ledger.read_bytes() == original


@pytest.mark.parametrize('net', [(5e7, -1e7, 2e6), (5e7, None, 2e6)])
def test_close_retries_frozen_error_from_saved_snapshot(env, monkeypatch, net):
    snap = _snap(net=net)
    _use(monkeypatch, snap)
    _pool_has(monkeypatch, TODAY, snap)
    monkeypatch.setattr(daily, '_catch_up', lambda *args, **kwargs: None)
    daily.close(now=_at(TODAY, 15, 40))
    directory = paths.day_dir(TODAY)
    previous = _summary(TODAY)
    previous['frozen_error'] = 'PermissionError：账本被占用'
    daily._write_text(json.dumps(previous), directory/'summary.json')
    if None not in net:
        monkeypatch.setattr(daily, 'take_snapshot', lambda *a: pytest.fail('快照完整时不应重取'))
    assert daily.close(now=_at(TODAY, 18)) == TODAY
    assert '冻结账没记上' in paths.LOG.read_text(encoding='utf-8')
    assert 'frozen_error' not in _summary(TODAY)


def test_old_header_ledger_migrates_with_observation_context(env, monkeypatch):
    ledger = paths.DATA/'frozen_track.csv'
    original = 'date,id,side,code,target,status,entry_price,sold,ret\r\n'.encode('utf-8-sig')
    assert len(original) == 57
    ledger.write_bytes(original)
    cfg = dict(date=HIST[-3], evaluation=dict(start=HIST[-2], window_days=60), rules=[], seed=0, sample=0.)
    monkeypatch.setattr(daily.frozen, 'load', lambda: cfg)
    snap = _snap()
    f = daily._features(bars.upsert(bars.load(), bars.from_snapshot(snap, TODAY)))
    for _ in range(2):
        summary = daily.process_day(TODAY, f, snap, pools={})['summary']
    table = pd.read_csv(ledger)
    assert table.columns.tolist() == daily.frozen.FIELDS and table.columns[-2:].tolist() == ['mood', 'note']
    assert not table.duplicated(['date', 'id', 'side', 'code']).any()
    observed = table[table.status == '已观察'].iloc[0]
    assert observed.date == str(TODAY) and observed.mood == summary['mood']
    assert summary['source'] in observed.note and '涨停池、炸板池、跌停池、昨日涨停池' in observed.note
    skipped = table[table.status == '仅有行情']
    assert len(skipped) == 2 and skipped[['mood', 'note']].isna().all().all()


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
    archive = (env / '复盘' / f'{TODAY}.html').read_text(encoding='utf-8')
    extra_md, extra_html = daily._read_extra(TODAY)
    diagnosis, separator, relay_html = extra_html.partition(daily.relay.MARKET_SLOT)
    assert '主板复盘' in page and '甲' in page and '依据与轮动' in diagnosis
    assert separator and not relay_html and page == archive.replace(separator, diagnosis, 1)
    assert extra_md.startswith('## 市场诊断') and extra_md in text
    assert (env / '手机' / '最新.md').read_text(encoding='utf-8') == text
    for name in ('最新.html', '盘中.html', '历史.html', f'{TODAY}.html'):
        copied = (env / '手机' / name).read_text(encoding='utf-8')
        local = (env / '复盘' / name).read_text(encoding='utf-8')
        nav = copied.split('<div class="views">')[1].split('</div>')[0]
        assert nav.count('href=') == 3 and all(f'href="{p}.html"' in nav for p in ('最新', '盘中', '历史'))
        assert 'href="明日.html"' in local and 'href="明日.html"' not in copied
        if name != '历史.html':
            assert copied.split('</nav>', 1)[1] == local.split('</nav>', 1)[1]
    picks = pd.read_csv(env / 'data' / 'picks.csv', dtype={'code': str}, encoding='utf-8-sig')
    assert picks[picks['list'] == 'first']['code'].tolist() == ['sz000001']
    b = bars.load()
    assert b['date'].max() == str(TODAY) and len(b) == len(CODES) * len(DAYS)
    # 第二天的快照还是这一天（休市）：已经整理过、涨停池也存下了，就跳过
    monkeypatch.setattr(sources, 'snapshot_qq', lambda codes: _snap().assign(net_main=float('nan'), industry=''))
    with pytest.raises(daily.Skip):
        daily.close(now=datetime(TODAY.year, TODAY.month, TODAY.day, 20) + pd.Timedelta(days=1))


def test_close_survives_theme_errors(env, monkeypatch):
    def broken(day):
        raise ConnectionError('同花顺连不上')
    monkeypatch.setattr(themes, 'fetch', broken)
    _use(monkeypatch, _snap())
    _pool_has(monkeypatch, TODAY, _snap())
    assert daily.close(now=_at(TODAY, 15, 40)) == TODAY
    assert (env / '复盘' / '最新.html').exists()
    assert '同花顺连不上' in (env / 'data' / 'run.log').read_text(encoding='utf-8')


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
    assert next(r for r in data['lists'] if r['list'] == 'first')['amount'] == 3e7
    assert items[0]['seen']['zt'] == 1 and 'seen' not in items[1]
    pending = paths.day_dir(str(TODAY))/'rebuild_snapshot.pending'
    pending.touch()
    with pytest.raises(daily.Skip, match='重算待核'):
        daily.add_note('close', '重算中', now=at.replace(hour=18))
    assert daily._notes()['items'] == items
    pending.unlink()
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
    daily.midday(clock=lambda:noon)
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
    monkeypatch.setattr(sources, 'trade_days', lambda beg, end: sources.TradeDays([date(2026, 12, 4)],day))
    assert cli.main(['note', 'noon', str(text)]) == 0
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
    monkeypatch.setattr(daily, 'load_info', lambda: pd.DataFrame({'code': CODES}))
    _use(monkeypatch, snap)
    daily.midday(clock=lambda:_at(TODAY, 11, 35))
    assert '主板主力净额 +3.0 亿' in paths.LOG.read_text(encoding='utf-8')


def test_midday_partial_eastmoney_is_not_reported_as_main_board_total(env, monkeypatch):
    info = pd.DataFrame({'code': [*CODES, 'sh600002', 'sh600003']})
    monkeypatch.setattr(daily, 'load_info', lambda: info)
    _use(monkeypatch, _snap(net=(2e8, 2e8, 2e8)))
    monkeypatch.setattr(sources, 'snapshot_qq', lambda codes: (_ for _ in ()).throw(ConnectionError('腾讯也断了')))
    daily.midday(clock=lambda: _at(TODAY, 11, 35))
    log = paths.LOG.read_text(encoding='utf-8')
    assert '主板主力净额 —' in log and '+6.0 亿' not in log
    monkeypatch.setattr(daily, 'load_info', lambda: pd.DataFrame(columns=['code']))   # 没有资料表：不知道平常多少只
    paths.LOG.unlink()
    daily.midday(clock=lambda: _at(TODAY, 11, 36))
    assert '主板主力净额 —' in paths.LOG.read_text(encoding='utf-8')


def test_auction_prepends_section_to_latest(env, monkeypatch):
    _use(monkeypatch, _snap())
    published = []
    monkeypatch.setattr(daily.online, 'publish', lambda data, log, pages: published.append((data, pages)) or True)
    daily.close(now=datetime.combine(TODAY, datetime.min.time()).replace(hour=15, minute=40))
    nxt = date.fromordinal(TODAY.toordinal() + 3 if TODAY.weekday() == 4 else TODAY.toordinal() + 1)
    _use(monkeypatch, _snap(day=nxt, pct=(4.0, 0.0, 0.0)).assign(amount=1.5e6))
    daily.auction(clock=lambda: _at(nxt, 9, 26))
    text = (env / '复盘' / '最新.md').read_text(encoding='utf-8')
    assert text.index('今早竞价') < text.index('今天情绪')
    assert '+4.00%' in text and '高开' in text and '5.0%' in text   # 1.5e6 / 3e7
    page = (env / '复盘' / '最新.html').read_text(encoding='utf-8')
    assert published[-1][0]['day'] == str(TODAY) and published[-1][1]['复盘'] == page
    assert page.index('id="auction"') < page.index('id="mood"') and '<span class="up">+4.00%</span>' in page
    assert web.AUCTION_SLOT in (env / '复盘' / f'{TODAY}.html').read_text(encoding='utf-8')   # 前一天的网页不动


def test_auction_restore_uses_saved_quotes_without_recollecting(env, monkeypatch):
    from ashare import automation
    _use(monkeypatch, _snap())
    published = []
    monkeypatch.setattr(daily.online,'publish',lambda data,log,pages: published.append(pages['复盘']) or True)
    daily.close(now=_at(TODAY,15,40))
    nxt = TODAY + timedelta(days=3 if TODAY.weekday()==4 else 1)
    snap = _snap(day=nxt,pct=(4.0,0.0,0.0))
    saved = paths.day_dir(nxt)/'auction.csv'
    daily._write_csv(snap[['code','name','pct','close','amount']],saved)
    before = saved.read_bytes()
    monkeypatch.setattr(daily,'take_snapshot',lambda *a,**kw:pytest.fail('开盘后不能重取竞价'))
    published.clear()
    automation._auction_check(str(nxt),False)
    automation._auction_check(str(nxt),False)
    assert saved.read_bytes()==before and len(published)==1
    assert f'data-day="{nxt}"' in published[0] and '+4.00%' in published[0]
    assert (saved.parent/'auction_picks.csv').is_file()


@pytest.mark.parametrize('changed', [False, True])
def test_auction_page_recovery_keeps_only_matching_limit_flags(env, monkeypatch, changed):
    from ashare import automation
    _use(monkeypatch, _snap())
    _pool_has(monkeypatch, TODAY, _snap())
    monkeypatch.setattr(daily.online, 'publish', lambda *a, **kw: True)
    daily.close(now=_at(TODAY, 15, 40))
    nxt = TODAY + timedelta(days=3 if TODAY.weekday() == 4 else 1)
    _use(monkeypatch, _snap(day=nxt))
    daily.auction(clock=lambda: _at(nxt, 9, 26))
    target = paths.day_dir(nxt)/'auction_picks.csv'
    original = {ext: (paths.REPORTS/f'最新.{ext}').read_bytes() for ext in ('md', 'html')}
    assert b'data-limit="1"' in original['html']
    if changed:
        saved = daily._read_csv(target)
        saved.loc[0, 'amount'] += 10
        daily._write_csv(saved, target)
    (paths.REPORTS/'最新.html').unlink()
    assert automation._auction_check(str(nxt), False)[0] == 'ok'
    if changed:
        assert daily._read_csv(target).at_limit.isna().all()
        assert b'data-limit=""' in (paths.REPORTS/'最新.html').read_bytes()
    else:
        assert daily._read_csv(target).at_limit.iloc[0]
        for ext, content in original.items():
            assert (paths.REPORTS/f'最新.{ext}').read_bytes() == content


def test_relay_goes_into_latest_only_and_survives_auction(env, monkeypatch):
    prev = date.fromisoformat(HIST[-1])
    paths.day_dir(prev).mkdir(parents=True, exist_ok=True)
    pd.DataFrame({'code': CODES[:2], 'name': ['甲', '乙'], 'boards': [1, 1], 'first_seal': ['09:30'] * 2}).to_csv(
        paths.day_dir(prev) / 'zt.csv', index=False)
    snap = _snap()
    zt = snap.iloc[:1][['code', 'name', 'close', 'pct', 'amount', 'industry']].assign(
        boards=2, first_seal='09:35', last_seal='09:35', seal_fund=1e7, breaks=0, turnover=2.0, float_mv=1e9)
    zb = snap.iloc[1:2][['code', 'name', 'close', 'pct', 'amount', 'industry']].assign(
        first_seal='09:40', breaks=1, turnover=2.0, float_mv=1e9, amplitude=5.0)
    empty = zt.iloc[:0].assign(y_boards=1)
    empty.attrs['empty_pool'] = True
    pools = {'zt': zt, 'zb': zb}
    monkeypatch.setattr(sources, 'pool', lambda kind, d: (d, pools[kind]) if d == TODAY and kind in pools else (None, empty))
    _use(monkeypatch, snap)
    published = []
    monkeypatch.setattr(daily.online, 'publish', lambda data, log, pages: published.append(pages) or True)
    daily.close(now=_at(TODAY, 15, 40))
    latest, dated = ((paths.REPORTS / f'{n}.md').read_text(encoding='utf-8') for n in ('最新', TODAY))
    assert '## 接力' in latest and '| 首板 | 2 | 2 | 1 | 1/2（50%） | 1/2（50%） |' in latest
    assert '接力' not in dated and latest.index('## 昨天涨停的今天去哪了') < latest.index('## 接力')
    assert '## 市场诊断' not in dated and latest.index('## 市场诊断') < latest.index('## 近几个交易日')
    page, archive = ((paths.REPORTS / f'{n}.html').read_text(encoding='utf-8') for n in ('最新', TODAY))
    assert 'id="relay"' in page and 'id="relay"' not in archive and archive.count(daily.relay.SLOT) == 1
    assert page.count('依据与轮动') == 1 and '依据与轮动' not in archive
    assert '行业涨跌与五日资金' in latest and '行业涨跌与五日资金' not in dated
    assert 'class="sector-flow"' in page and 'sector-flow' not in archive
    nxt = date.fromordinal(TODAY.toordinal() + 3 if TODAY.weekday() == 4 else TODAY.toordinal() + 1)
    _use(monkeypatch, _snap(day=nxt, pct=(4.0, 0.0, 0.0)))
    daily.auction(clock=lambda: _at(nxt, 9, 26))
    latest = (paths.REPORTS / '最新.md').read_text(encoding='utf-8')
    page = (paths.REPORTS / '最新.html').read_text(encoding='utf-8')
    assert latest.index('今早竞价') < latest.index('## 接力') and 'id="relay"' in page and 'id="auction"' in page
    assert latest.count('## 市场诊断') == page.count('依据与轮动') == 1
    assert latest.count('行业涨跌与五日资金') == page.count('class="sector-flow"') == 1
    assert published[-1]['复盘'] == page       # 打包核对认得「日期版 + 接力段 + 竞价段」
    # 只丢了 extra.md：已发布的网页没变，单独补推照样认得同一批（Onyx 12-10）
    (paths.day_dir(TODAY) / 'extra.md').unlink()
    assert daily.refresh_live() and published[-1]['复盘'] == page
    # 补充段缓存丢了一份：最新版是「日期版 + 竞价段」时仍认得同一批，不会一直拒绝打包
    (paths.day_dir(TODAY) / 'extra.html').unlink()
    daily.auction(clock=lambda: _at(nxt, 9, 27))
    page = (paths.REPORTS / '最新.html').read_text(encoding='utf-8')
    latest = (paths.REPORTS / '最新.md').read_text(encoding='utf-8')
    assert 'id="relay"' not in page and '## 接力' not in latest and published[-1]['复盘'] == page


def test_extra_write_failure_still_publishes_plain_latest(env, monkeypatch):
    _use(monkeypatch, _snap())
    monkeypatch.setattr(daily.online, 'publish', lambda data, log, pages: True)
    monkeypatch.setattr(daily.relay, 'build', lambda *a, **k: (_ for _ in ()).throw(OSError('写不进去')))
    daily.close(now=_at(TODAY, 15, 40))
    assert (paths.day_dir(TODAY) / 'published.txt').read_text(encoding='utf-8') == '已发布'
    assert '接力段没生成' in paths.LOG.read_text(encoding='utf-8')
    assert not (paths.day_dir(TODAY) / 'extra.md').exists()


def test_auction_ratio_uses_picks_fallback(env, monkeypatch):
    prev = date.fromisoformat(HIST[-1])
    _pool_has(monkeypatch, prev, _snap(day=prev, pct=(10.0, 10.0, -1.0)))  # 两只首板昨成交各 3000 万
    _use(monkeypatch, _snap().assign(amount=1.5e6))
    daily._reprocess([prev])  # 盘后补出的名单没有 market.csv
    daily.auction(clock=lambda: _at(TODAY, 9, 26))
    market = paths.day_dir(prev) / 'market.csv'
    assert not market.exists()
    out = paths.day_dir(TODAY) / 'auction_picks.csv'
    rows = pd.read_csv(out)
    assert rows.columns.tolist() == ['list', 'code', 'name', 'pct', 'amount', 'ratio', 'label', 'at_limit']
    assert rows.set_index('code')['ratio'].to_dict() == {CODES[0]: 0.05, CODES[1]: 0.05}

    daily._write_csv(pd.DataFrame({'code': [CODES[0]], 'amount': [1.5e7]}), market)
    daily.auction(clock=lambda: _at(TODAY, 9, 26))
    assert pd.read_csv(out).set_index('code')['ratio'].to_dict() == {CODES[0]: 0.1, CODES[1]: 0.05}
    for bad in (_snap(TODAY), pd.concat([_snap(prev), _snap(prev)])):
        daily._write_csv(bad.assign(amount=1.5e7), market)
        daily.auction(clock=lambda: _at(TODAY, 9, 26))
        assert pd.read_csv(out).set_index('code')['ratio'].to_dict() == {CODES[0]: 0.05, CODES[1]: 0.05}
    picks = market.with_name('picks.csv')
    daily._write_csv(daily._read_csv(picks).iloc[:1], picks)
    with pytest.raises(daily.Skip, match='不属同一批'):
        daily.auction(clock=lambda: _at(TODAY, 9, 26))
    assert len(pd.read_csv(out)) == 2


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


@pytest.mark.parametrize('slots', [0, 2])
def test_auction_requires_one_slot_before_replacing_latest(env, monkeypatch, slots):
    prev = date.fromisoformat(HIST[-1])
    d = paths.day_dir(prev)
    daily._write_text('{}', d / 'summary.json')
    daily._write_text('list,code,name,amount,boards', d / 'picks.csv')
    daily._write_text('# 复盘\n正文', paths.REPORTS / f'{prev}.md')
    daily._write_text('<html>' + web.AUCTION_SLOT * slots + '</html>', paths.REPORTS / f'{prev}.html')
    for ext in ('md', 'html'):
        daily._write_text('上一版', paths.REPORTS / f'最新.{ext}')
    _use(monkeypatch, _snap())
    with pytest.raises(ValueError, match='竞价插入位置'):
        daily.auction(clock=lambda: _at(TODAY, 9, 26))
    assert (paths.day_dir(TODAY) / 'auction.csv').is_file() and not (paths.day_dir(TODAY) / 'auction_picks.csv').exists()
    assert all((paths.REPORTS / f'最新.{ext}').read_text(encoding='utf8') == '上一版' for ext in ('md', 'html'))


def test_auction_does_not_use_older_report_when_previous_day_cannot_be_rebuilt(env, monkeypatch):
    prev, older = date.fromisoformat(HIST[-1]), date.fromisoformat(HIST[-2])
    _use(monkeypatch, _snap(day=older))
    daily.close(now=_at(older, 15, 40))
    b = bars.load()
    bars.save(b[b['date'] != str(prev)])
    _use(monkeypatch, _snap())
    monkeypatch.setattr(daily, '_reprocess', lambda *a, **kw: pytest.fail('竞价不补历史'))
    with pytest.raises(daily.Skip, match=f'上一个交易日 {prev} 的复盘没生成'):
        daily.auction(clock=lambda: _at(TODAY, 9, 26))
    assert (paths.REPORTS / f'{older}.html').is_file()
    assert (paths.day_dir(TODAY) / 'auction.csv').is_file()
    assert not (paths.day_dir(TODAY) / 'auction_picks.csv').exists()


def test_auction_tuesday_with_only_friday_and_broken_calendar(env, monkeypatch):
    tue, fri = date(2026, 12, 8), date(2026, 12, 4)
    daily._write_text('{}', paths.day_dir(fri) / 'summary.json')
    _use(monkeypatch, _snap(tue))
    monkeypatch.setattr(sources, 'trade_days', lambda *_: sources.TradeDays([fri], fri))
    monkeypatch.setattr(daily, '_reprocess', lambda *a, **kw: pytest.fail('竞价不补历史'))
    with pytest.raises(daily.Skip, match='无法确认相邻'):
        daily.auction(clock=lambda: _at(tue, 9, 26))
    assert (paths.day_dir(tue) / 'auction.csv').is_file()
    assert not (paths.day_dir(tue) / 'auction_picks.csv').exists()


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
    """Markdown 截断，HTML 折叠；两者和 CSV 都保持原来的顺序。"""
    monkeypatch.setattr(report, 'SHOW', 1)
    _use(monkeypatch, _snap(pct=(10.0, 10.0, -1.0)))                 # 两只首板
    daily.close(now=_at(TODAY, 15, 40))
    nxt = date.fromordinal(TODAY.toordinal() + 3 if TODAY.weekday() == 4 else TODAY.toordinal() + 1)
    _use(monkeypatch, _snap(day=nxt, pct=(4.0, -3.0, 0.0)))
    daily.auction(clock=lambda: _at(nxt, 9, 26))
    head = (env / '复盘' / '最新.md').read_text(encoding='utf-8').split('**今天情绪')[0]
    assert sum(line.startswith('| 首板 |') for line in head.splitlines()) == 1
    assert '一共 2 只' in head
    assert '| 昨首板 | 2 | 2 | 0 | 0 | 1 | 0 | +0.50% |' in head        # 分档按昨晚全部首板算，不受 SHOW 截断
    assert len(pd.read_csv(env / 'data' / 'daily' / str(nxt) / 'auction_picks.csv')) == 2
    html = (paths.REPORTS / '最新.html').read_text(encoding='utf-8')
    auction = html.split('<section id="auction"', 1)[1].split('</section>', 1)[0]
    visible, hidden = auction.split('<tbody id="auction-more-first" hidden>')
    assert f'data-auction-code="{CODES[0]}"' in visible and f'data-auction-code="{CODES[1]}"' in hidden
    assert 'aria-controls="auction-more-first" aria-expanded="false"' in hidden and '展开其余 1 只' in hidden


def test_auction_invalid_denominator_and_missing_name(env, monkeypatch):
    prev = date.fromisoformat(HIST[-1])
    _pool_has(monkeypatch, prev, _snap(day=prev, pct=(10., 10., -1.)))
    daily._reprocess([prev])
    p = paths.day_dir(prev) / 'picks.csv'
    daily._write_csv(daily._read_csv(p).assign(amount=0.), p)
    _use(monkeypatch, _snap().assign(name=['甲', None, '丙'], amount=4256838., pct=[float('inf'), 9., 1.]))
    daily.auction(clock=lambda: _at(TODAY, 9, 26))
    rows = daily._read_csv(paths.day_dir(TODAY) / 'auction_picks.csv')
    assert rows.code.tolist() == CODES[:1] and rows[['ratio', 'pct', 'label']].isna().all().all()
    for ext in ('md', 'html'):
        text = (paths.REPORTS / f'最新.{ext}').read_text(encoding='utf8')
        assert '425.7万' in text and 'inf%' not in text


def test_auction_zero_amount_with_volume_is_unknown_not_zero(env, monkeypatch):
    prev = date.fromisoformat(HIST[-1])
    _pool_has(monkeypatch, prev, _snap(day=prev, pct=(10., 10., -1.)))
    daily._reprocess([prev])
    _use(monkeypatch, _snap(pct=(4., 2., 1.)).assign(amount=[0., 1.5e6, 1.5e6]))
    daily.auction(clock=lambda: _at(TODAY, 9, 26))
    rows = daily._read_csv(paths.day_dir(TODAY) / 'auction_picks.csv').set_index('code')
    assert pd.isna(rows.at[CODES[0], 'amount']) and pd.isna(rows.at[CODES[0], 'ratio'])
    assert rows.at[CODES[0], 'pct'] == 4. and rows.at[CODES[1], 'ratio'] == .05


def test_auction_shows_how_many_of_each_list_got_a_quote(env, monkeypatch):
    prev = date.fromisoformat(HIST[-1])
    _pool_has(monkeypatch, prev, _snap(day=prev, pct=(10., 10., -1.)))
    daily._reprocess([prev])
    # 今早一只停牌没报价、一只戴帽
    _use(monkeypatch, _snap(pct=(4., 2., 1.)).iloc[1:].assign(name=['*ST乙', '丙']))
    daily.auction(clock=lambda: _at(TODAY, 9, 26))
    md = (paths.REPORTS / '最新.md').read_text(encoding='utf-8')
    page = (paths.REPORTS / '最新.html').read_text(encoding='utf-8')
    assert '首板 昨晚 2 只，今早列出 0 只（ST 1、没有可用报价 1）' in md
    assert '首板 昨晚 2 只，今早列出 0 只（ST 1、没有可用报价 1）' in page and '不当成平开' in page


def test_auction_rows_mark_limit_price_by_cent(env, monkeypatch):
    prev = date.fromisoformat(HIST[-1])
    _pool_has(monkeypatch, prev, _snap(day=prev, pct=(10., 10., -1.)))
    daily._reprocess([prev])
    # 昨收 7.73：8.50 是涨停价（+9.96%），8.49 差一分
    _use(monkeypatch, _snap(pct=(9.96, 9.83, 1.)).assign(close=[8.50, 8.49, 7.80], preclose=7.73))
    daily.auction(clock=lambda: _at(TODAY, 9, 26))
    rows = daily._read_csv(paths.day_dir(TODAY) / 'auction_picks.csv').set_index('code')
    assert rows['at_limit'].astype(str).tolist()[:2] == ['True', 'False']
    page = (paths.REPORTS / '最新.html').read_text(encoding='utf-8')
    assert page.count('class="auc-limit"') == 1 and '大幅高开 · 涨停价' in (paths.REPORTS / '最新.md').read_text(encoding='utf-8')
    assert 'data-p="8.50"' in page and 'data-limit="1"' in page      # 竞价价只在网页里给预案标记，不写进 CSV


def test_tencent_fallback_when_eastmoney_down(env, monkeypatch):
    def down(secids=None):
        raise ConnectionError('blocked')
    monkeypatch.setattr(sources, 'snapshot', down)
    monkeypatch.setattr(sources, 'snapshot_qq', lambda codes: _snap().assign(net_main=float('nan'), industry=''))
    snap, src = daily.take_snapshot()
    assert src.startswith('腾讯') and len(snap) == 3
    with pytest.raises(daily.Skip):
        daily.midday(now=datetime.combine(TODAY, datetime.min.time()).replace(hour=11, minute=40))


def test_snapshot_partial_keeps_only_same_day_eastmoney_flow(env, monkeypatch):
    qq = _snap()
    em = qq.iloc[:1].copy()
    em.attrs['partial'] = True
    monkeypatch.setattr(daily, 'load_info', lambda: qq[['code']])
    monkeypatch.setattr(sources, 'snapshot', lambda: em)
    monkeypatch.setattr(sources, 'snapshot_qq', lambda codes: qq)
    snap, src = daily.take_snapshot(TODAY, with_flow=False)
    assert src == '东财' and snap.attrs['qq_extra'] == 2
    assert snap.loc[snap.code != em.code.iloc[0], 'net_main'].isna().all()
    assert snap.set_index('code').at[em.code.iloc[0], 'net_main'] == em.net_main.iloc[0]
    em = qq.assign(trade_date=TODAY - timedelta(days=1))
    snap, src = daily.take_snapshot(TODAY, with_flow=False)
    assert src == sources.QQ_SOURCE and daily._data_day(snap) == TODAY


def test_snapshot_ignores_future_rows(env, monkeypatch):
    valid = _snap(day=date(2026, 12, 4))
    future = valid.iloc[:1].assign(code='sh600002', trade_date=date(2027, 1, 1))
    info = pd.DataFrame({'code': [*CODES, 'sh600002', 'sh600003', 'sh600004']})
    monkeypatch.setattr(daily, 'load_info', lambda: info)
    monkeypatch.setattr(sources, 'snapshot', lambda: future)
    monkeypatch.setattr(sources, 'snapshot_qq', lambda codes: pd.concat([valid, future], ignore_index=True))
    snap, src = daily.take_snapshot(today=date(2026, 12, 7))
    assert src.startswith('腾讯')
    pd.testing.assert_frame_equal(snap, valid)


def test_snapshot_rejects_sparse_tencent(env, monkeypatch):
    info = pd.DataFrame({'code': CODES})
    monkeypatch.setattr(daily, 'load_info', lambda: info)
    monkeypatch.setattr(sources, 'snapshot', lambda: pd.DataFrame())
    monkeypatch.setattr(sources, 'snapshot_qq', lambda codes: _snap(day=date(2026, 12, 4)).iloc[:1])
    with pytest.raises(ValueError, match=r'腾讯.*只有 1 只，平时约 3 只'):
        daily.take_snapshot(today=date(2026, 12, 7))


def test_snapshot_uses_eastmoney_at_95_percent(monkeypatch):
    info = pd.DataFrame({'code': [f'sh{600000 + i}' for i in range(20)]})
    valid = info.iloc[:19].assign(trade_date=date(2026, 12, 7))
    future = info.iloc[19:].assign(trade_date=date(2027, 1, 1))
    monkeypatch.setattr(daily, 'load_info', lambda: info)
    monkeypatch.setattr(sources, 'snapshot', lambda: pd.concat([valid, future]))
    monkeypatch.setattr(sources, 'snapshot_qq', lambda codes: pytest.fail('东财已够数，不应取腾讯'))
    snap, src = daily.take_snapshot(today=date(2026, 12, 7))
    assert src == '东财'
    pd.testing.assert_frame_equal(snap, valid)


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

    daily.close(now=_at(TODAY, 18), force=True)
    assert (env / 'data' / 'daily' / str(TODAY) / 'source.txt').read_text(encoding='utf-8') == '东财'
    _use(monkeypatch, _snap())
    with pytest.raises(daily.Skip):
        daily.close(now=_at(TODAY, 19))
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


def test_close_does_not_compute_daily_regime(env, monkeypatch):
    monkeypatch.setattr(daily.regime.Picker, 'choose', lambda *a: pytest.fail('盘后不挑做法'))
    _use(monkeypatch, _snap())
    _pool_has(monkeypatch, TODAY, _snap())
    daily.close(force=True, now=_at(TODAY, 15, 40))
    assert 'regime' not in json.loads((paths.day_dir(TODAY)/'summary.json').read_text(encoding='utf-8'))


def test_skipped_close_retries_existing_commit(env, monkeypatch):
    from subprocess import CompletedProcess
    from ashare import online, run_status
    monkeypatch.setattr(daily, 'close', lambda **kw: (_ for _ in ()).throw(daily.Skip('已经整理过')))
    (paths.SITE / '.git').mkdir(parents=True)
    paths.SITE_KEY.touch()
    pushed = []
    def git(*args, **kw):
        if args[0] == 'push':
            pushed.append(args)
            return CompletedProcess(args, 1, '', 'Authentication failed')
        if args[0] == 'remote':
            return CompletedProcess(args, 0, online._remote(), '')
        return CompletedProcess(args, 0, 'abc', '')
    monkeypatch.setattr(online, '_git', git)
    assert cli.main(['close']) == 0 and len(pushed) == 1
    assert run_status.status()['online']['result'] == 'error'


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
            empty = pd.DataFrame(columns=['code']); empty.attrs['empty_pool'] = True
            return None, empty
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
    assert asked == [str(TODAY), window[0]]
    assert (env / '复盘' / '最新.md').read_text(encoding='utf-8').startswith(f'# {TODAY.month}月{TODAY.day}日')
