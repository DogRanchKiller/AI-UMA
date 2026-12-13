import json
import os
import re
from datetime import date, datetime, timedelta, timezone

import pandas as pd
import pytest

from ashare import __main__ as cli
from ashare import daily, paths, run_status, user_picks, web, web_history, web_paper
from helpers import trading_days
from test_board import store  # noqa: F401  同一套路径隔离

BJ = timezone(timedelta(hours=8))
DAYS = trading_days(16, date(2026, 11, 16))       # 11-16 … 12-07
A, B, C, D, E, X = 'sz000001', 'sz000002', 'sh600003', 'sz000004', 'sh600005', 'sz000009'


def _day(day, lists, summary=None):
    d = paths.day_dir(day)
    d.mkdir(parents=True, exist_ok=True)
    rows = [dict(list=k, code=c, name=f'名{c[-1]}') for k, codes in lists.items() for c in codes]
    pd.DataFrame(rows, columns=['list', 'code', 'name']).to_csv(d / 'picks.csv', index=False, encoding='utf-8-sig')
    if summary is not None:
        (d / 'summary.json').write_text(json.dumps(summary), encoding='utf-8')


def _lock(inbox, day, lists, picks, at, market=None, name=None, **change):
    rec = dict(schema=1, kind='ashare-picks', day=day, universe=dict(id=user_picks.universe_id(lists), lists=lists),
               picks=picks, none=not picks, market=market or {}, note='', locked_at=at)
    rec.update(change)
    name = name or f'ashare-picks-{day}-{at[11:19].replace(":", "")}.json'
    (inbox / name).write_text(json.dumps(rec, ensure_ascii=False), encoding='utf-8')
    return inbox / name


@pytest.fixture
def inbox(store, tmp_path):
    box = tmp_path / 'Downloads'
    box.mkdir()
    return box


def test_order_matches_page_tabs_and_id_ignores_order():
    assert tuple(web.TAGS) == user_picks.ORDER
    assert user_picks.universe_id({'first': [A, B], 'ladder': [E]}) == user_picks.universe_id({'ladder': [E], 'first': [B, A]})
    assert user_picks.universe_id({'first': [A]}) != user_picks.universe_id({'pullback': [A]})


def test_real_downloads_only_touched_with_real_data_dir(store):
    assert user_picks._downloads() is None      # store 改了 paths.DATA：测试碰不到真的下载文件夹


def test_collect_moves_valid_files_and_keeps_bad_ones_with_reason(inbox):
    lists = {'first': [A, B]}
    _day(DAYS[0], lists)
    ok = _lock(inbox, DAYS[0], lists, [A], f'{DAYS[0]}T21:14:05+08:00')
    again = inbox / f'ashare-picks-{DAYS[0]}-211405 (1).json'
    again.write_bytes(ok.read_bytes())
    bad_id = _lock(inbox, DAYS[0], lists, [A], f'{DAYS[0]}T21:20:00+08:00',
                   universe=dict(id=user_picks.universe_id(lists), lists={'first': [A, B, C]}))
    early = _lock(inbox, DAYS[0], lists, [B], f'{DAYS[0]}T14:59:00+08:00')
    stray = _lock(inbox, DAYS[0], lists, [X], f'{DAYS[0]}T21:30:00+08:00')
    unknown = _lock(inbox, DAYS[1], {'first': [A]}, [A], f'{DAYS[1]}T21:00:00+08:00')
    other = inbox / 'notes.json'
    other.write_text('{}', encoding='utf-8')
    logs = []
    now = datetime.fromisoformat(f'{DAYS[2]}T15:41:00+08:00')
    assert user_picks.collect(logs.append, inbox, now) == 1
    root = paths.DATA / 'user_picks'
    assert not ok.exists() and not again.exists() and (root / 'files' / ok.name).read_bytes()
    [receipt] = user_picks.receipts()
    assert receipt['picks'] == [A] and receipt['locked_at'] == f'{DAYS[0]}T21:14:05+08:00' and receipt['received_at'].startswith(DAYS[2])
    rejects = json.loads((root / 'rejects.json').read_text(encoding='utf-8'))
    assert '版本号' in rejects[bad_id.name] and '早于这天收盘' in rejects[early.name]
    assert '不在这晚的名单里' in rejects[stray.name] and '没有' in rejects[unknown.name]
    assert all(p.exists() for p in (bad_id, early, stray, unknown, other)) and other.name not in rejects
    assert any('没收的' in m for m in logs)
    # 同一份又下载了一次：原件收过了，删掉重复的，不再记第二次
    again.write_bytes((root / 'files' / ok.name).read_bytes())
    assert user_picks.collect(logs.append, inbox, now) == 0 and not again.exists() and len(user_picks.receipts()) == 1


def test_parse_rejects_future_lock_and_inconsistent_none():
    lists = {'first': [A]}
    base = dict(schema=1, kind='ashare-picks', day=DAYS[0], universe=dict(id=user_picks.universe_id(lists), lists=lists),
                picks=[A], none=False, market={'zt': 'up'}, note='', locked_at=f'{DAYS[0]}T21:00:00+08:00')
    now = datetime.fromisoformat(f'{DAYS[0]}T21:05:00+08:00')
    assert user_picks._parse(json.dumps(base).encode(), now)['market'] == {'zt': 'up'}
    for change, reason in [(dict(locked_at=f'{DAYS[0]}T22:00:00+08:00'), '比收到的时间还晚'),
                           (dict(none=True), '今晚不挑'), (dict(market={'zt': 'maybe'}), '明天市场'),
                           (dict(locked_at=f'{DAYS[0]}T21:00:00'), '时区'), (dict(day='2026-13-01'), '信号日')]:
        with pytest.raises(ValueError, match=reason):
            user_picks._parse(json.dumps(base | change).encode(), now)


def _market_days():
    """DAYS[0..15] 的 summary：涨停家数一升一降（12 对里 6 对升），炸板率前面不变、信号日那天跳一下，最高板一直 5。"""
    out = {}
    for i, day in enumerate(DAYS):
        out[day] = dict(day=day, previous_day=DAYS[i - 1] if i else None, zt=40 if i % 2 else 30, top_boards=5,
                        zb_rate=.2, y_first_promote=.1)
    out[DAYS[13]].update(zt=40, zb_rate=.29)
    out[DAYS[14]].update(zt=46, zb_rate=.34)      # 46-40=6 > 5 算升；.34-.29 正好 5 个百分点算平
    return out


def test_review_pairs_same_list_and_marks_late_none_mismatch_pending(inbox):
    sums = _market_days()
    lists = {'ladder': [E], 'first': [A, B, C, D]}
    for day in DAYS:
        _day(day, lists, sums[day])
    _day(DAYS[11], {'first': [A, B, X]}, sums[DAYS[11]])          # 这晚名单后来重出过
    signal = DAYS[13]
    _lock(inbox, signal, lists, [B], f'{signal}T20:00:00+08:00')
    _lock(inbox, signal, lists, [A], f'{signal}T21:00:00+08:00', market={'zt': 'up', 'zb_rate': 'flat', 'top': 'down'})
    _lock(inbox, DAYS[14], lists, [A], f'{DAYS[15]}T10:00:00+08:00')       # 下一个交易日开盘后才锁：补记
    _lock(inbox, DAYS[12], lists, [], f'{DAYS[12]}T22:00:00+08:00')        # 今晚不挑
    _lock(inbox, DAYS[11], {'first': [A, B]}, [A], f'{DAYS[11]}T21:00:00+08:00')
    _lock(inbox, DAYS[15], lists, [A], f'{DAYS[15]}T20:00:00+08:00')        # 最后一晚：还没结算
    assert user_picks.collect(lambda m: None, inbox, datetime.fromisoformat(f'{DAYS[15]}T20:30:00+08:00')) == 6
    track = pd.DataFrame([
        dict(date=signal, list='first', code=A, name='甲', buy=1, d2=.02, exit='收盘卖'),
        dict(date=signal, list='first', code=B, name='乙', buy=1, d2=-.01, exit='收盘卖'),
        dict(date=signal, list='first', code=C, name='丙', buy=0, d2=float('nan'), exit='开盘涨停，买不进'),
        dict(date=signal, list='first', code=D, name='丁', buy=1, d2=.02, exit='收盘卖'),
        dict(date=signal, list='ladder', code=E, name='戊', buy=1, d2=.05, exit='收盘卖'),
        dict(date=DAYS[15], list='first', code=A, name='甲', buy=float('nan'), d2=float('nan'), exit='待定')])
    m = user_picks.review(track)
    status = {n['day']: n['status'] for n in m['nights']}
    assert status == {DAYS[15]: 'pending', DAYS[14]: 'late', signal: 'paired', DAYS[12]: 'none', DAYS[11]: 'mismatch'}
    night = next(n for n in m['nights'] if n['day'] == signal)
    # 晚上锁了两次，按 9:15 前最后一次；买不进的丙算 0 留在没挑的里：(-1% + 0 + 2%) / 3
    assert night['relocks'] == 1 and [p['name'] for p in night['picks']] == ['甲']
    assert night['groups'] == [dict(key='first', title='首板', n=3, known=3, mean=pytest.approx(.01 / 3))]
    assert night['diff'] == pytest.approx(.02 - .01 / 3)
    # 常见程度：DAYS[0..13] 共 14 天、13 对相邻日；涨停家数升 7 对，炸板率只有最后一对在动
    calls = {c['key']: c for c in night['market']}
    assert calls['zt']['hit'] and calls['zt']['base'] == pytest.approx(7 / 13) and calls['zt']['text'] == '实际升（40 家 → 46 家）'
    assert calls['zb_rate']['hit'] and calls['zb_rate']['base'] == pytest.approx(12 / 13)
    assert calls['top']['hit'] is False and calls['top']['base'] == 0
    assert (m['paired'], m['picks'], m['diff'], m['late'], m['none']) == (1, 1, None, 1, 1)
    assert (m['calls'], m['judged'], m['hits']) == (3, 3, 2)
    page = web_history._mine(m)
    assert '还差 19 晚、49 只' in page and '甲 <span class="up">+2.00%</span>' in page and '补记，不进统计' in page
    assert '名单后来重出过' in page and '涨停家数 猜升 · 实际升（40 家 → 46 家） · 对 · 近 60 日升占 54%' in page
    # 12-07 以前的摘要没有 previous_day：按本地相邻的两天算，常见程度照样给
    for day in DAYS[:13]:
        sums[day].pop('previous_day')
        (paths.day_dir(day) / 'summary.json').write_text(json.dumps(sums[day]), encoding='utf-8')
    night = next(n for n in user_picks.review(track)['nights'] if n['day'] == signal)
    assert {c['key']: c['base'] for c in night['market']}['zt'] == pytest.approx(7 / 13)


def test_review_shows_average_difference_only_past_threshold(inbox, monkeypatch):
    lists = {'first': [A, B]}
    _day(DAYS[0], lists, dict(day=DAYS[0]))
    for day in DAYS[1:3]:
        _day(day, lists, dict(day=day))
    _lock(inbox, DAYS[0], lists, [A], f'{DAYS[0]}T21:00:00+08:00')
    user_picks.collect(lambda m: None, inbox, datetime.fromisoformat(f'{DAYS[2]}T16:00:00+08:00'))
    track = pd.DataFrame([dict(date=DAYS[0], list='first', code=A, name='甲', buy=0, d2=float('nan'), exit='开盘涨停，买不进'),
                          dict(date=DAYS[0], list='first', code=B, name='乙', buy=1, d2=-.03, exit='止损')])
    assert user_picks.review(track)['diff'] is None
    monkeypatch.setattr(user_picks, 'MIN_NIGHTS', 1)
    monkeypatch.setattr(user_picks, 'MIN_PICKS', 1)
    m = user_picks.review(track)
    assert m['diff'] == pytest.approx(.03) and m['above'] == 1
    assert '平均每晚 +3.00 个百分点' in web_history._mine(m) and '甲 买不进（算 0）' in web_history._mine(m)


def _touch(day, name, hm):
    path = paths.day_dir(day) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('x', encoding='utf-8')
    t = datetime.fromisoformat(f'{day}T{hm}:00').timestamp()
    os.utime(path, (t, t))


def test_day_slots_say_why_a_slot_is_missing(store):
    _touch('2026-12-04', 'summary.json', '15:41')                 # 计划任务开始前补的复盘，不进格子
    _touch('2026-12-07', 'auction.csv', '09:26')
    _touch('2026-12-07', 'summary.json', '15:41')
    _touch('2026-12-08', 'summary.json', '19:37')
    _touch('2026-12-09', 'auction.csv', '09:26')
    started = datetime(2026, 12, 8, 11, 35)
    run_status.append_run('midday', 'skip', '东财不可用，午间没有主力资金数据，跳过', started)
    run_status.append_run('auction', 'skip', '竞价结果只在 9:25–9:30 之间取', datetime(2026, 12, 8, 19, 36))
    run_status.append_run('close', 'ok', '完成', datetime(2026, 12, 8, 19, 36), date(2026, 12, 8))
    run_status.append_run('note', 'ok', '完成', datetime(2026, 12, 8, 19, 40))      # 不是这三档，不记
    slots = run_status.day_slots(datetime(2026, 12, 9, 10, 0))
    rows = {r['day']: r for r in slots['rows']}
    assert list(rows) == ['2026-12-09', '2026-12-08', '2026-12-07'] and slots['since'] == '2026-12-08'
    assert rows['2026-12-09']['auction'] == dict(state='ok', text='有', note='09:26')
    assert rows['2026-12-09']['midday']['text'] == rows['2026-12-09']['close']['text'] == '还没到'
    assert rows['2026-12-08']['auction'] == dict(state='err', text='没有', note='19:36 才跑，不在 9:25–9:30 之间，补不回')
    assert rows['2026-12-08']['midday'] == dict(state='err', text='没取到', note='东财不可用，午间没有主力资金数据，跳过')
    assert rows['2026-12-08']['close'] == dict(state='ok', text='有', note='19:36')
    assert rows['2026-12-07']['midday'] == dict(state='err', text='没有', note='')      # 运行记录开始前，只看文件
    page = web_history._slots(slots)
    assert '12-08 以前还没有运行记录' in page and '<span class="st err">没取到</span>' in page
    assert len(run_status.runs()) == 3


def test_cli_appends_run_line_for_tracked_commands(store, monkeypatch):
    def skip():
        raise daily.Skip('竞价结果只在 9:25–9:30 之间取')
    monkeypatch.setattr(daily, 'auction', skip)
    assert cli.main(['auction']) == 0
    [run] = run_status.runs()
    assert (run['cmd'], run['result'], run['day']) == ('auction', 'skip', None) and '9:25' in run['msg']


def test_card_shows_last_seal_after_first_seal_only():
    first = pd.DataFrame([dict(code=A, name='甲', industry='', first_seal='09:25', breaks=4, seal_fund=1e7, pct=10.0,
                               amount=1e8, net_main=1e6, turnover=3.0, boards=1, reason='', top_concept='')])
    lists = {'ladder': first.iloc[:0], 'first': first, 'pullback': first.iloc[:0], 'breakout': first.iloc[:0]}
    facts = web._card_data(lists, None, {}, {A: '14:34'})[A]['facts']
    titles = [f[0] for f in facts]
    assert titles[titles.index('首封') + 1] == '末封' and ['末封', '14:34', ''] in facts
    assert ['末封', '—', ''] in web._card_data(lists, None, {}, {})[A]['facts']
    assert '末封' not in [f[0] for f in web._card_data(lists, None, {})[A]['facts']]


def test_recap_page_embeds_universe_and_lock_panel():
    from ashare import patterns, recap
    from helpers import make_bars
    bars = make_bars('sz000001', [10.] * 39 + [11.])
    r = recap.build(bars.date.iloc[-1], patterns.signals(patterns.features(bars)), {})
    page = web.page(r['summary'], [r['summary']], r['lists'], None, datetime(2026, 3, 2, 18))
    uni = json.loads(re.search(r'<script type="application/json" id="universe">(.*?)</script>', page).group(1))
    assert uni['day'] == r['summary']['day'] and uni['id'] == user_picks.universe_id(user_picks.universe(r['lists']))
    assert 'id="lock"' in page and 'data-f="lock"' in page and 'name="mk-zt"' in page and '差 5 家以内算平' in page


def test_paper_orders_show_pack_and_missing_nights(store):
    inputs = paths.PAPER / 'inputs' / '2026-12-08'
    inputs.mkdir(parents=True)
    (inputs / 'manifest.json').write_text(json.dumps({'generated': '2026-12-08T18:20:13+08:00'}), encoding='utf-8')
    rejects = paths.PAPER / 'rejects'
    rejects.mkdir(parents=True)
    (rejects / '2026-12-08.csv').write_text('at,draft_sha256,errors\na,b,c\nd,e,f\n', encoding='utf-8')
    L = dict(account=dict(start='2026-12-08'), days=['2026-12-09', '2026-12-10'], missed=['2026-12-09'],
             orders=[dict(signal_day='2026-12-08', action='trade', n_buys=1, n_sells=0, pushed=True,
                          received_at='2026-12-08T18:20:49+08:00', commit='302eb4eb7')])
    html = web_paper._paper_orders(L, datetime(2026, 12, 10, 18, 30, tzinfo=BJ))
    rows = re.findall(r'<tr><td class="name">(\d\d-\d\d)<small>.*?</td><td class="code">(.*?)</td><td class="c">(.*?)</td>', html)
    assert [(d, pack) for d, pack, _ in rows] == [('12-10', '没封'), ('12-09', '没封'), ('12-08', '18:20 封')]
    assert '还没交' in rows[0][2] and '没交单' in rows[1][2] and '下单' in rows[2][2] and '被拒 2 次。' in html
    late = web_paper._paper_orders(L, datetime(2026, 12, 10, 19, 0, tzinfo=BJ))
    assert '没交单' in late.split('<tbody>')[1].split('</tr>')[0]


def _plan_rec(day, lists, picks, **change):
    rec = dict(schema=2, kind='ashare-picks', day=day, universe=dict(id=user_picks.universe_id(lists), lists=lists),
               picks=picks, none=not picks, market={}, note='', plans={}, locked_at=f'{day}T21:00:00+08:00')
    rec.update(change)
    return rec


def test_plan_fields_go_through_lock_receipt_and_review(inbox):
    lists = {'first': [A, B]}
    _day(DAYS[0], lists, dict(day=DAYS[0]))
    plan = dict(mood='flat', trigger='dip', price=10.0, giveup='one_word')
    _lock(inbox, DAYS[0], lists, [A], f'{DAYS[0]}T21:00:00+08:00', schema=2, plans={A: plan})
    now = datetime.fromisoformat(f'{DAYS[1]}T16:00:00+08:00')
    assert user_picks.collect(lambda m: None, inbox, now) == 1
    [rec] = user_picks.receipts()
    assert rec['plans'] == {A: plan}
    track = pd.DataFrame([dict(date=DAYS[0], list='first', code=A, name='甲', buy=1, d2=.01, exit='收盘卖')])
    night = user_picks.review(track)['nights'][0]
    assert night['picks'][0]['plan'] == plan
    assert '10.00 元' in web_history._mine(user_picks.review(track))


def test_auto_only_uses_signal_data_and_leaves_gaps_empty():
    rows = [dict(day=d, zt=50 if i < 4 else 40, previous_day=DAYS[i - 1]) for i, d in enumerate(DAYS[:5])]
    info = dict(day=DAYS[4], stocks={A: dict(c=10, b=2, t=['ladder', 'breakout'], lu=11, nm=3),
                                    B: dict(c=10, t=['pullback'], dp=9.7, d=DAYS[2]),
                                    C: dict(c=10, t=['breakout'], l=9, m5n=9.85, pm=-1)})
    auto = user_picks.auto_version(rows[-1], rows + [dict(day=DAYS[5], zt=0)], info)
    assert auto['market'] == {'zt': 'up'} and B not in auto['plans']
    assert auto['plans'][A] == dict(mood='flat', trigger='board', price=11, giveup='one_word')
    assert auto['plans'][C] == dict(mood='up', trigger='ma5', price=9.85, giveup='prevlow')
    assert '缺全天资金' in auto['reasons'][C]
    del info['stocks'][C]['l']
    assert C not in user_picks.auto_version(rows[-1], rows, info)['plans']
    assert not user_picks.auto_version(rows[-1], rows[1:], None)['market']


def test_plan_ignores_conflicting_or_impossible_bars_without_losing_other_codes(store):
    day = DAYS[0]
    paths.day_dir(day).mkdir(parents=True)
    q = dict(code=A, name='甲', trade_date=day, preclose=10, open=10, low=9.8, high=11, close=10.6, volume=500)
    for bad in ([q, dict(q, high=10.6)], [dict(q, high=10.6), q], [dict(q, close=18)], [dict(q, trade_date=DAYS[1])]):
        pd.DataFrame([*bad, dict(q, code=B, name='乙')]).to_csv(paths.day_dir(day) / 'market.csv', index=False)
        quotes = user_picks._quotes(day, {A, B})
        assert set(quotes) == {B}
        assert user_picks._check_plan(dict(trigger='board'), dict(close=10), quotes.get(A), '一般') == '缺行情'
        assert user_picks._check_plan(dict(trigger='board'), dict(close=10), quotes[B], '一般') == '触及涨停'


def test_both_versions_use_same_timely_receipt_and_verify_prices(inbox):
    lists = {'first': [A, B]}
    for i, d in enumerate(DAYS[:2]):
        _day(d, lists, dict(day=d, zt=45 + i * 10, mood='一般', previous_day=DAYS[i-1]))
        q = dict(code=A, name='甲', trade_date=d, preclose=10, volume=1000, open=10, high=10.8, low=9.8, close=10)
        if i:
            q.update(open=9.7, low=9.6, high=11, close=10.6)
        pd.DataFrame([q]).to_csv(paths.day_dir(d) / 'market.csv', index=False)
    auto = dict(primary='auto', market={'zt': 'up'}, reasons={A: '首板'},
                plans={A: dict(mood='up', trigger='board', price=11, giveup='one_word')})
    _lock(inbox, DAYS[0], lists, [A], f'{DAYS[0]}T22:00:00+08:00', schema=2, comparison=auto,
          plans={A: dict(trigger='dip', price=9.7, giveup='gap')}, market={'zt': 'down'}, note='仅本机')
    _lock(inbox, DAYS[0], lists, [B], f'{DAYS[1]}T09:15:00+08:00')
    assert user_picks.collect(lambda m: None, inbox, datetime.fromisoformat(f'{DAYS[1]}T16:00:00+08:00')) == 2
    review = user_picks.review(pd.DataFrame())
    night, = review['nights']
    pick, = night['picks']
    assert night['primary'] == 'auto' and pick['code'] == A
    assert pick['plan_check'] == '回落到价' and pick['auto_check'] == '触及涨停；收盘情绪未达标'
    assert (review['paired_calls'], review['mine_hits'], review['auto_hits']) == (1, 0, 1)
    page = web_history._mine(review)
    assert '自动（主）' in page and '9.70 元' in page and '自动命中 1' in page and '仅本机' not in page
    assert '先后不明' in user_picks._check_plan(dict(trigger='ma5', price=10.5, giveup='prevlow'),
        dict(close=10, low=9.65), q, '一般')

    # 仍然有甲，但重出的完整名单已变，不能借新资料给旧稿记命中。
    _day(DAYS[0], {'first': [A, X]})
    changed = user_picks.review(pd.DataFrame())
    revised, = changed['nights']
    assert revised['status'] == 'mismatch' and revised['on_time']
    assert (changed['counted'], changed['calls'], changed['paired_calls'], changed['auto_hits']) == (0, 0, 0, 0)
    page = web_history._mine(changed)
    assert '名单后来重出过' in page and '9.70 元' in page and '11.00 元' in page
    assert '触及涨停' not in page and '自动命中' not in page


@pytest.mark.parametrize('change', [
    dict(schema=3),
    dict(plans=[]), dict(plans=None), dict(market={'zt': []}), dict(plans={A: dict(trigger={})}),
    dict(comparison=dict(primary='auto', plans={B: {}}, market={})),
    dict(comparison=dict(primary='mine', plans={}, market={'zt': []})),
    dict(plans=[1]),
    dict(plans={B: dict(trigger='dip')}),            # 不是这晚挑的票
    dict(plans={A: dict(mood='high')}),              # 前提只有升平降
    dict(plans={A: dict(trigger='call')}),           # 触发方式不在表里
    dict(plans={A: dict(giveup='gap2')}),
    dict(plans={A: dict(price=0)}),
    dict(plans={A: dict(price='10')}),
    dict(plans={A: dict(kind='x')}),                 # 表定义外的字段
])
def test_parse_rejects_plan_outside_table(change):
    lists = {'first': [A, B]}
    raw = json.dumps(_plan_rec(DAYS[0], lists, [A], **change)).encode()
    with pytest.raises(ValueError):
        user_picks._parse(raw, datetime.fromisoformat(f'{DAYS[0]}T21:05:00+08:00'))
