import json
import re
from datetime import datetime

import numpy as np
import pandas as pd

from ashare import board, live, patterns, recap, report, track, web
from helpers import make_bars, trading_days

DAYS = trading_days(40)
DAY = DAYS[-1]


def _market():
    """sz000001 首板、sz000002 两连板、sz000003 *ST 涨停、其余平。"""
    frames = []
    for code, tail in (('sz000001', [1]), ('sz000002', [1, 1]), ('sz000003', [1]), ('sz000004', [0]),
                       ('sz000005', [0])):
        closes = [10.0] * (40 - len(tail))
        for up in tail:
            closes.append(board.limit_up(closes[-1]) if up else closes[-1] * 0.99)
        frames.append(make_bars(code, closes, days=DAYS))
    return patterns.signals(patterns.features(pd.concat(frames, ignore_index=True)))


INFO = pd.DataFrame({'code': ['sz000001', 'sz000002', 'sz000003', 'sz000004', 'sz000005'],
                     'name': ['甲', '乙', '*ST丙', '丁', '戊'], 'industry': ['电力', '电力', '电力', '银行', '银行']})


def _snap():
    return pd.DataFrame({'code': INFO['code'], 'name': INFO['name'], 'industry': INFO['industry'],
                         'pct': [10.0, 10.0, 10.0, -1.0, -1.0], 'amount': [1e8] * 5, 'turnover': [5.0] * 5,
                         'net_main': [3e7, 5e7, 1e7, -2e7, -1e7]})


def test_build_without_pools_falls_back_to_bars():
    r = recap.build(DAY, _market(), {}, _snap(), None, INFO)
    s = r['summary']
    assert s['zt'] == 2 and 'source' in s
    assert s['top_boards'] == 2
    assert r['lists']['first']['code'].tolist() == ['sz000001']       # *ST 去掉
    assert r['lists']['ladder']['code'].tolist() == ['sz000002']
    assert r['lists']['first']['net_main'].iloc[0] == 3e7
    assert s['up'] == 2 and s['down'] == 2                              # *ST 不算
    assert s['net_main'] == round((3e7 + 5e7 - 2e7 - 1e7) / 1e8, 2)
    assert s['flow_in'] == [('电力', 0.8)]
    assert s['flow_out'] == [('银行', -0.3)]


def test_outflows_only_are_still_shown_in_both_reports():
    snap = _snap().assign(net_main=[-1e7, -1e7, 0., 0., 0.])
    r = recap.build(DAY, _market(), {}, snap, info=INFO)
    s = r['summary']
    assert s['flow_in'] == [] and s['flow_out'] == [('电力', -.2)]
    for render in (report.daily, web.page):
        text = render(s, [s], r['lists'], None, datetime(2026, 3, 2))
        assert '主力净流出最多' in text and '主力净流入最多' not in text


def test_pool_totals_ladder_and_lists_use_same_day_names():
    pool = INFO.iloc[:3].assign(boards=[7, 2, 1])
    empty = pool.iloc[:0]
    # 第 1 只今天戴帽；第 3 只池中还是 ST 旧名，当天快照已摘帽。
    snap = _snap().assign(name=['*ST甲', '乙', '丙', '丁', '戊'])
    r = recap.build(DAY, _market(), dict(zt=pool, zb=pool.iloc[:1], dt=empty), snap, info=INFO)
    s = r['summary']
    assert (s['zt'], s['zb'], s['dt'], s['top_boards'], s['ladder']) == (2, 0, 0, 2, {1: 1, 2: 1})
    assert r['lists']['first'].name.tolist() == ['丙'] and r['lists']['ladder'].name.tolist() == ['乙']


def test_bar_fallback_uses_known_names_and_keeps_unknown_codes():
    f = _market()
    f.loc[f['date'] == DAY, 'amount'] = 1e8
    f.loc[f['date'] == DAY, 'dt'] = f.loc[f['date'] == DAY, 'code'].isin(['sz000003', 'sz000004'])
    f.loc[f['date'] == DAYS[-2], 'zt'] = True
    info = INFO.iloc[:4]  # 第五只查不到名称，仍算成交和昨日涨停
    s = recap.build(DAY, f, {}, info=info)['summary']
    assert (s['zt'], s['dt'], s['up'], s['down'], s['amount']) == (2, None, 2, 2, 4.0)
    assert (s['y_zt'], s['y_zt_avg'], s['y_promote']) == (4, 4.5, 0.5)

    snap = _snap().iloc[:2].assign(name=['*ST甲', '乙'])
    info = info.copy()
    info.loc[1, 'name'] = 'ST乙'   # 当天已摘帽，优先用当天快照
    r = recap.build(DAY, f, {}, snap, info=info)
    assert (r['summary']['zt'], r['summary']['dt'], r['summary']['y_zt']) == (1, None, 3)
    assert r['lists']['ladder']['name'].tolist() == ['乙']


def test_yesterday_pool_excludes_codes_without_previous_session_bars():
    f = _market()
    f = f[~((f['date'] == DAYS[-2]) & (f['code'] == 'sz000001'))]
    y = pd.DataFrame({'code': ['sz000001', 'sz000002', 'sz000004'], 'pct': [-10., 10., -2.], 'y_boards': [1, 2, 1]})
    s = recap.build(DAY, f, {'yzt': y}, info=INFO)['summary']
    assert (s['y_zt'], s['y_zt_avg'], s['y_promote'], s['y_first_promote']) == (2, 4.0, 0.5, 0.0)
    s = recap.build(DAY, f, {'yzt': y.iloc[:1]}, info=INFO)['summary']
    assert (s['y_zt'], s['y_zt_avg'], s['y_promote'], s['y_first_promote']) == (0, None, None, None)


def test_build_with_pools_and_midday_split():
    zt = pd.DataFrame({'code': ['sz000001', 'sz000002'], 'name': ['甲', '乙'], 'boards': [1, 2],
                       'first_seal': ['09:31', '10:05'], 'breaks': [0, 1], 'seal_fund': [1e7, 2e7],
                       'pct': [10.0, 10.0], 'close': [11.0, 12.1], 'amount': [1e8, 2e8], 'turnover': [3.0, 4.0],
                       'industry': ['电力', '电力']})
    zb = pd.DataFrame({'code': ['sz000004'], 'name': ['丁']})
    yzt = pd.DataFrame({'code': ['sz000002', 'sz000005'], 'pct': [10.0, -3.0], 'y_boards': [1, 1]})
    mid = pd.DataFrame({'code': INFO['code'], 'net_main': [4e7, 1e7, 0.0, 0.0, 0.0]})
    r = recap.build(DAY, _market(), {'zt': zt, 'zb': zb, 'dt': None, 'yzt': yzt}, _snap(), mid, INFO)
    s = r['summary']
    assert 'source' not in s and s['zt'] == 2 and s['zb_rate'] == round(1 / 3, 3)
    assert s['y_zt_avg'] == 3.5 and s['y_promote'] == 0.5 and s['y_first_promote'] == 0.5
    assert s['mood'] == '一般'          # 炸板率 33% 超过 30%
    first = r['lists']['first'].iloc[0]
    assert first['net_am'] == 4e7 and first['net_pm'] == 3e7 - 4e7
    assert track.flow_label(first['net_am'], first['net_pm']) == '上午进下午出'


def test_tencent_snapshot_has_no_fake_zero_flow():
    snap = _snap().assign(net_main=np.nan, industry='')
    s = recap.build(DAY, _market(), {}, snap, None, INFO)['summary']
    assert s['net_main'] is None and not s.get('flow_in')
    text = report.daily(s, [s], recap.build(DAY, _market(), {}, snap, None, INFO)['lists'], None, datetime(2026, 3, 2))
    assert '没有资金数据' in text


def test_midday_missing_flow_is_not_counted_as_zero():
    f, snap = _market(), _snap()
    mid = snap[['code', 'net_main']].assign(net_main=np.nan)
    r = recap.build(DAY, f, {}, snap, mid, INFO)
    assert (r['summary']['net_am'], r['summary']['net_pm']) == (None, None)
    assert r['lists']['first'][['net_am', 'net_pm']].isna().all().all()

    mid = mid.iloc[[3, 1, 0]].copy()   # 乱序，第一只缺净额，第五只没有行
    mid['net_main'] = [0., 1e8, np.nan]
    r = recap.build(DAY, f, {}, snap, mid, INFO)
    assert (r['summary']['net_am'], r['summary']['net_pm']) == (None, None)
    assert r['lists']['first'][['net_am', 'net_pm']].isna().all().all()
    assert r['lists']['ladder'][['net_am', 'net_pm']].iloc[0].tolist() == [1e8, -5e7]


def test_midday_total_counts_halted_stock_as_zero_when_coverage_is_enough(monkeypatch):
    monkeypatch.setattr(recap, 'MID_COVER', 0.75)
    mid = pd.DataFrame({'code': ['sz000001', 'sz000002', 'sz000004'], 'net_main': [2e7, 1e7, -1e7]})  # 000005 上午停牌
    s = recap.build(DAY, _market(), {}, _snap(), mid, INFO)['summary']
    assert (s['net_am'], s['net_pm']) == (0.2, 0.3)


def test_morning_flow_survives_missing_close_flow_in_markdown():
    mid = _snap().assign(net_main=[2e8, 1e8, 9e8, 0., -1e8]).iloc[::-1]
    snap = _snap().assign(net_main=np.nan)
    r = recap.build(DAY, _market(), {}, snap, mid, INFO)
    s, first = r['summary'], r['lists']['first'].iloc[0]
    assert (s['net_main'], s['net_am'], s['net_pm']) == (None, 2.0, None)
    assert first['net_am'] == 2e8 and pd.isna(first['net_pm'])
    text = report.daily(s, [s], r['lists'], None, datetime(2026, 3, 2))
    assert '上午 +2 亿，下午 —' in text and '+2.00亿 / —' in text and '没有资金数据' not in text
    page = web.page(s, [s], r['lists'], None, datetime(2026, 3, 2))
    assert '上午 +2 亿，下午 —' in page and '没有资金数据' not in page


def test_mood_thresholds():
    assert recap.mood({'y_zt_avg': 2.5, 'zb_rate': 0.2}) == '偏强'
    assert recap.mood({'y_zt_avg': -0.5, 'zb_rate': 0.2}) == '偏弱'
    assert recap.mood({'y_zt_avg': 1.0, 'zb_rate': 0.5}) == '偏弱'
    assert recap.mood({'y_zt_avg': 1.0, 'zb_rate': 0.35}) == '一般'
    assert recap.mood({'y_zt_avg': None, 'zb_rate': 0.35}) == '不明'


def test_headline_with_and_without_zb_count():
    summary = dict(zt=32, dt=2, zb=25, zb_rate=0.44, mood='一般')
    prefix = '**今天情绪：一般**。涨停 32 家，'
    rate = '炸板率 44%（摸到涨停又被砸开的比例）。'
    assert report.headline(summary) == prefix + '跌停 2 家，炸板 25 家，' + rate
    # None 是池子没取到，和 0 家分开写
    assert report.headline({**summary, 'zb': None, 'zb_rate': None}) == prefix + '跌停 2 家，炸板家数没取到。'
    assert report.headline({**summary, 'dt': None}) == prefix + '跌停家数没取到，炸板 25 家，' + rate
    assert report.headline({**summary, 'dt': 0}) == prefix + '跌停 0 家，炸板 25 家，' + rate
    y = {**summary, 'y_zt': 62, 'y_zt_avg': 5.53, 'y_promote': 0.4, 'y_missing': 2}
    assert report.headline(y).endswith('昨天涨停的 62 只今天平均 +5.53%（2 只今天停牌或缺行情，不算），40% 继续涨停。')


def test_missing_pools_and_st_on_pages():
    zt = pd.DataFrame({'code': ['sz000001', 'sz000002'], 'name': ['甲', '乙'], 'boards': [1, 2],
                       'first_seal': ['09:31', '10:05'], 'breaks': [0, 1], 'seal_fund': [1e7, 2e7],
                       'pct': [10.0, 10.0], 'close': [11.0, 12.1], 'amount': [1e8, 2e8], 'turnover': [3.0, 4.0],
                       'industry': ['电力', '电力']})
    yzt = pd.DataFrame({'code': ['sz000002', 'sz000005'], 'pct': [10.0, -3.0], 'y_boards': [1, 1]})
    r = recap.build(DAY, _market(), {'zt': zt, 'zb': None, 'dt': None, 'yzt': yzt}, _snap(), None, INFO)
    s = r['summary']
    assert (s['dt'], s['zb'], s['mood']) == (None, None, '不明')
    note = '跌停池没取到，「跌停」是按收盘收在跌停价算的；炸板池没取到，炸过板的算在「其他」里。'
    md = report.daily(s, [s], r['lists'], None, datetime(2026, 3, 2), fate=r['fate'])
    page = web.page(s, [s], r['lists'], None, datetime(2026, 3, 2), fate=r['fate'])
    assert '跌停家数没取到，炸板家数没取到' in md and note in md and f'| {DAY[5:]} | 不明 | 2 | — | — |' in md
    assert f'<p class="note">{note}</p>' in page and '炸板家数没取到' in page and '<dd>没取到</dd>' in page
    assert '<span class="down">None</span>' not in page

    rows = pd.DataFrame({'list': ['first'], 'code': ['sz000001'], 'name': ['甲'], 'pct': [3.2], 'amount': [2e7],
                         'ratio': [0.05], 'label': ['高开']})
    rows.attrs['excluded_st'] = 2
    st = '昨晚名单里有 2 只今早名称带 ST，没有列。'
    assert st in report.auction_section(DAY, rows) and f'<p class="note">{st}</p>' in web.auction_section(DAY, rows)
    empty = rows.iloc[:0].copy()
    empty.attrs['excluded_st'] = 1
    assert '有 1 只今早名称带 ST' in web.auction_section(DAY, empty)
    assert 'ST' not in '\n'.join(report.auction_section(DAY, pd.DataFrame(columns=rows.columns)))


def test_daily_report_renders_all_sections():
    r = recap.build(DAY, _market(), {}, _snap(), None, INFO)
    picks = pd.concat([df.assign(date=DAY, list=k) for k, df in r['lists'].items() if len(df)])
    t = track.evaluate(picks[track.PICK_COLS], _market())
    text = report.daily(r['summary'], [r['summary']], r['lists'], track.summarize(t), datetime(2026, 3, 2, 18))
    for part in ('主板复盘', '今天情绪', '近几个交易日', '连板梯队', '明天可以看的', '这些名单以前怎么样', '说明'):
        assert part in text
    assert '甲' in text and '*ST丙' not in text


def test_auction_section_and_gap_labels():
    assert [track.gap_label(g) for g in (-0.03, 0.0, 0.03, 0.06)] == track.GAP_ORDER
    assert track.gap_label(float('nan')) == ''
    rows = pd.DataFrame({'list': ['first'], 'code': ['sz000001'], 'name': ['甲'], 'pct': [3.2], 'amount': [2e7],
                         'ratio': [0.05], 'label': ['高开']})
    out = '\n'.join(report.auction_section('2026-03-02', rows, {'first': ['高开后平均 +1.00%（赚钱 55%）']}))
    assert '首板' in out and '+3.20%' in out and '5.0%' in out and '高开后平均' in out


def test_summarize_counts_blocked_and_stops():
    t = pd.DataFrame({'date': ['d1'] * 4, 'list': ['first'] * 4, 'buy': [1, 1, 0, 1],
                      'day1': [0.01, -0.02, np.nan, 0.0], 'd2': [0.02, -0.07, np.nan, np.nan],
                      'd3': [np.nan] * 4, 'rule': [0.02, -0.072, np.nan, np.nan],
                      'exit': ['收盘卖', '止损', '开盘涨停，买不进', '待定']})
    s = track.summarize(t).iloc[0]
    assert s['n'] == 4 and s['blocked'] == 1 and s['done'] == 2
    assert s['win'] == 50.0 and s['stop'] == 50.0


def test_history_line_compares_with_random():
    h = pd.DataFrame({'list': ['top', 'ladder', 'first', 'all'], 'n': [10, 10, 10, 10], 'done': [9, 9, 9, 9],
                      'rule': [0.8, -1.12, -0.3, -0.02], 'win': [42, 37, 42, 46]})
    line = report._history(h)[0]
    assert '高至少 0.5 个百分点的：最高板' in line and '均值低于对照的：连板、首板。' in line
    assert '不是显著性检验' in line
    assert '首板' in line.split('。')[0]
    assert '没有名单的按笔均值比随机对照高出 0.5 个百分点' in report._history(h[h['list'] != 'top'])[0]


def _rule(**kw):
    r = dict(setup='pullback', kind='mood', cond='偏强', entry='dip', exit='weak', stop=-0.1, stable=True, sure=True,
             score=0.8, early=0.8, late=1.1, paired_early=0.74, paired_late=1.06,
             base_early=0.68, base_late=0.36, win=52.0, hold=1.1)
    return r | kw


def test_daily_report_lists_rules_for_todays_mood():
    res = pd.DataFrame([_rule(), _rule(setup='first', entry='board', sure=False, score=0.5),
                        _rule(setup='first', entry='close', sure=False, score=2.0),   # 尾盘排板：盘后已经过去，不列
                        _rule(setup='ladder', cond='偏弱')])
    out = '\n'.join(report._rules_today(res, '偏强'))
    assert '次日回落 3% 低吸，不涨停就收盘卖，止损 10%：同日配对，2019–22 +0.74%、2023–26 +1.06%' in out
    assert '次日涨停时打板＊' in out and '当天尾盘买' not in out and '＊ = 要按涨停价成交' in out
    assert '- 其余（最高板、连板、放量突破、' in out and '**连板**' not in out
    none = report._rules_today(res, '一般')                              # 都没有：一行带过，不逐张列「没有」
    assert '各名单（包括明天盘中打板）都没有待验证的做法' in none[0] and len(none) == 3
    assert '还没算' in report._rules_today(None, '偏强')[0]


def test_ladder_table_has_seal_and_flow():
    zt = pd.DataFrame({'code': ['sz000001', 'sz000002'], 'name': ['甲', '乙'], 'boards': [1, 2],
                       'first_seal': ['09:31', '10:05'], 'breaks': [0, 1], 'seal_fund': [1e7, 2e7],
                       'pct': [10.0, 10.0], 'close': [11.0, 12.1], 'amount': [1e8, 2e8], 'turnover': [3.0, 4.0],
                       'industry': ['电力', '电力']})
    mid = pd.DataFrame({'code': INFO['code'], 'net_main': [4e7, 1e7, 0.0, 0.0, 0.0]})
    r = recap.build(DAY, _market(), {'zt': zt}, _snap(), mid, INFO)
    out = report._ladder(r['lists']['ladder'])
    assert out[0] == '2 板 1 家。'
    row = next(line for line in out if line.startswith('| 2 | 乙 |'))
    assert '0.2亿' in row and '+0.50亿' in row and '+0.10亿 / +0.40亿' in row   # 封单、主力净额、上午/下午


def test_first_board_same_heat_orders_by_earliest_seal_not_industry_name():
    """12-04：只有一只涨停的行业之间按行业名排，09:25 封板的被 13:51 的挤出前 15 只。"""
    zt = pd.DataFrame({'code': ['sz000001', 'sz000002', 'sz000004', 'sz000005'], 'name': ['甲', '乙', '丁', '戊'],
                       'boards': [1, 1, 1, 1], 'first_seal': ['13:51', '09:25', '10:30', '09:40'],
                       'pct': [10.0] * 4, 'close': [11.0] * 4, 'industry': ['', '', '', '']})
    info = INFO.assign(industry=['一般零售', '黑色家电', '电力', '通用设备', '通用设备'])
    r = recap.build(DAY, _market(), {'zt': zt}, _snap(), None, info)
    assert r['lists']['first']['name'].tolist() == ['戊', '丁', '乙', '甲']
    assert not {'_heat', '_early'} & set(r['lists']['first'].columns)
    rebuilt = zt.drop(columns='first_seal')                              # 重建的涨停池没有首封时间
    names = recap.build(DAY, _market(), {'zt': rebuilt}, _snap(), None, info)['lists']['first']['name'].tolist()
    assert set(names[:2]) == {'丁', '戊'} and names[2:] == ['甲', '乙']    # 没有首封就退回按行业名


def test_pool_industry_uses_full_name_from_info():
    """涨停池的行业名被截成 4 个字（「计算机设」）；info 里有快照给的全称就用全称，热点按全称数。"""
    zt = pd.DataFrame({'code': ['sz000001', 'sz000002'], 'name': ['甲', '乙'], 'boards': [1, 2],
                       'first_seal': ['09:31', '10:05'], 'pct': [10.0, 10.0], 'close': [11.0, 12.1],
                       'industry': ['计算机设', '计算机设']})
    info = INFO.assign(industry=['计算机设备', '计算机设备', '电力', '银行', '银行'])
    r = recap.build(DAY, _market(), {'zt': zt}, _snap(), None, info)
    assert r['lists']['first']['industry'].tolist() == ['计算机设备']
    assert r['summary']['hot'][0]['industry'] == '计算机设备' and r['summary']['hot'][0]['zt'] == 2
    r = recap.build(DAY, _market(), {'zt': zt}, _snap(), None, info.assign(industry=''))
    assert r['lists']['ladder']['industry'].tolist() == ['计算机设']      # info 没有就用涨停池的


def test_web_page_sections_escaped_and_colored():
    r = recap.build(DAY, _market(), {}, _snap(), None, INFO)
    r['lists']['first'] = r['lists']['first'].assign(name='甲<i>')
    picks = pd.concat([df.assign(date=DAY, list=k) for k, df in r['lists'].items() if len(df)])
    t = track.evaluate(picks[track.PICK_COLS], _market())
    page = web.page(r['summary'], [r['summary']], r['lists'], track.summarize(t), datetime(2026, 3, 2, 18))
    for sid in ('mood', 'ladder', 'hot', 'lists', 'trend', 'rules', 'track', 'notes'):
        assert f'id="{sid}"' in page
    assert page.count(web.AUCTION_SLOT) == 1 and page.index('href="盘中.html"') < page.index(web.AUCTION_SLOT)
    assert '甲&lt;i&gt;' in page and '甲<i>' not in page and '*ST丙' not in page
    # 首板主力净额，红；排序用原值；手机上是右边第二项，标「主力」
    assert '<td class="up" data-k="net_main" data-m="2" data-l="主力" data-v="3e+07">+0.30亿</td>' in page
    assert '<span class="down">-0.3亿</span>' in page       # 银行主力净流出，绿
    # 空名单；没有通过检验的做法时只有一句话，规则页是链接
    assert '今天没有。' in page and '没有通过检验的做法' in page and 'data-v="规则">规则页</a>' in page
    # 侧边栏：栏目和本页小节都在正文前面；名单里一只都没有触发价，就不出触发价这一列
    assert '<a href="#ladder">连板梯队</a>' in page and page.index('id="side-toc"') < page.index('<main')
    assert '触发价' not in page and web.NAV_SCRIPT in page
    # 过期提示先藏着，由页面脚本按北京时间判断复盘有没有过期；在竞价表的位置前面
    stale = f'<p class="warn" id="stale" data-day="{r["summary"]["day"]}" hidden></p>'
    assert stale in page and page.index(stale) < page.index(web.AUCTION_SLOT)
    # 12-09：名单紧跟情绪；情绪块里有名单入口，只数和标签一样；名单行能勾选，梯队行不勾
    assert page.index('id="mood"') < page.index('id="lists"') < page.index('id="ladder"')
    n_first = len(r['lists']['first'])
    assert f'<button type="button" data-jump="first">首板<b>{n_first}</b></button>' in page
    assert f'data-tab="first" aria-controls="l-first" aria-selected="false">首板<b>{n_first}</b>' in page
    ladder = page[page.index('<section id="ladder"'):page.index('<section id="fate"')]
    assert 'class="pick-cb"' in page and 'class="pick-cb"' not in ladder and 'data-f="copy-picked"' in page


def test_every_section_has_a_nav_icon():
    # 手机标签栏和宽屏侧栏的图标按栏目名配；漏配的栏目在标签栏上会显示成一个实心方块
    assert set(web.NAV_ICONS) == {name for name, _ in web.PAGES}
    for name in web.NAV_ICONS:
        assert f'.views a[data-v="{name}"]{{--ico:url("data:image/svg+xml,%3Csvg%20xmlns' in web.CSS
        # 电脑上的侧栏是彩色方块里放白色图标（site-mac.css），漏配的栏目会是灰方块
        assert f'.views a[data-v="{name}"]{{--tile:#' in web.CSS


def test_web_list_columns_reason_and_trigger():
    r = recap.build(DAY, _market(), {}, _snap(), None, INFO)
    first = r['lists']['first'].assign(reason='芯片+卫星通信', top_concept='量子科技')
    out = web._list_table(first, report.FIRST_COLS, 'x')
    assert ('<td class="why" data-k="reason" data-v="芯片+卫星通信"><span>芯片+</span><wbr><span>卫星通信</span></td>' in out
            and '<span class="tag">量子科技</span>' in out)
    assert '触发价' not in out and report.TRIGGER_NOTE not in out
    pull = pd.concat([first, first], ignore_index=True).assign(trigger_price=[15.67, np.nan], trigger_cut=[15.62, np.nan])
    out = web._list_table(pull.drop(columns=['reason', 'top_concept']), report.FIRST_COLS, 'y')   # 旧存档没有这两列
    assert '触发价 / 穿价' in out and '<td class="trig" data-k="trigger_price" data-v="15.67">15.67<small> / 15.62</small></td>' in out
    assert '<td class="trig" data-k="trigger_price" data-v="">—</td>' in out and out.count(report.TRIGGER_NOTE) == 1
    # 超过两段的涨停原因只露前两段，其余收起、title 留全文
    out = web._list_table(first.assign(reason='芯片+卫星通信+国企+军工'), report.FIRST_COLS, 'z')
    assert ('<td class="why" title="芯片+卫星通信+国企+军工" data-k="reason" data-v="芯片+卫星通信+国企+军工"><span>芯片+</span><wbr>'
            '<span>卫星通信+</span><span class="why-rest"><span>国企+</span><span>军工</span></span><small class="why-n">+2</small></td>') in out


def test_web_page_without_flow_data():
    snap = _snap().assign(net_main=np.nan, industry='')
    r = recap.build(DAY, _market(), {}, snap, None, INFO)
    page = web.page(r['summary'], [r['summary']], r['lists'], None, datetime(2026, 3, 2))
    assert '这天没有资金数据' in page and '主力净流入最多' not in page
    assert '<p class="warn">注意：' in page and '还没有可统计的名单' in page


def test_web_long_table_folds_rest(monkeypatch):
    monkeypatch.setattr(report, 'SHOW', 1)
    first = recap.build(DAY, _market(), {}, _snap(), None, INFO)['lists']['first']
    out = web._list_table(pd.concat([first] * 3, ignore_index=True), report.FIRST_COLS, 'x')
    rows = re.findall(r'<tr data-code="sz000001"[^>]*>', out)
    assert [' hidden' in row for row in rows] == [False, True, True]
    assert 'data-rows="x">展开其余 2 只</button>' in out


def test_web_auction_section():
    rows = pd.DataFrame({'list': ['first', 'first', 'pullback'], 'code': ['sz000001', 'sz000002', 'sz000004'],
                         'name': ['甲', '乙&', '丁'], 'pct': [3.2, -2.5, 0.0], 'amount': [2e7, 1e7, 5e6],
                         'ratio': [0.05, np.nan, 0.01], 'label': ['高开', '低开', '平开']})
    out = web.auction_section('2026-03-02', rows, {'first': ['高开：次日开盘买']}, total=5)
    assert out.count('class="auction-group"') == 2 and '<h3>首板<small>2 只' in out and '涨停后回调' in out
    assert '<span class="up">+3.20%</span>' in out and '<span class="down">-2.50%</span>' in out
    assert '乙&amp;' in out and '一共 5 只' in out and '高开：次日开盘买' in out
    assert '都没有竞价数据' in web.auction_section('2026-03-02', rows.iloc[:0])


def test_changes_deduplicate_switches_and_distinguish_missing_from_zero():
    old = pd.DataFrame([dict(code='sz000001', name='甲', list='first'), dict(code='sz000002', name='乙', list='breakout')])
    prior, today = dict(day='2026-12-10', zt=1), dict(previous_day='2026-12-10', zt=2)
    lists = {'ladder': old.iloc[:1], 'first': pd.DataFrame([dict(code='sh600003', name='丙')])}
    pool = pd.DataFrame([dict(code='sz000001', first_seal='09:25', breaks=0), dict(code='sh600003', breaks=np.nan)])
    res = report.list_changes(today, lists, prior, old, pool)
    assert '新进 1 · 换榜 1 · 退出 1' in res['caption']
    assert '炸板次数 1/2（未开板 1 只）' in res['coverage']
    assert '首板 → 连板' in web._changes(res) and '#stock-sz000002' not in web._changes(res)
    assert not report.list_changes(today, lists, dict(prior, pool_missing=['zt']), old, pool)['groups']
    assert '1/50' in report.flow_note(dict(flow_count=1, flow_total=50))


def test_auction_rows_carry_plan_mark_slots():
    # 9:26 的预案标记只读竞价价、涨幅、是否开在涨停价；没有竞价价的旧存档不写 0
    rows = pd.DataFrame({'list': ['first', 'first'], 'code': ['sz000001', 'sz000002'], 'name': ['甲', '乙'],
                         'pct': [3.2, np.nan], 'amount': [2e7, 1e7], 'ratio': [0.05, np.nan],
                         'label': ['高开', None], 'close': [10.5, np.nan], 'at_limit': [True, np.nan]})
    out = web.auction_section('2026-03-02', rows)
    assert 'data-p="10.50"' in out and 'data-pct="3.20"' in out and 'data-limit="1"' in out
    assert 'data-p=""' in out and 'data-plan-code="sz000001"' in out
    assert 'data-day="2026-03-02"' in out and 'data-limit=""' in out
    assert out.count('class="auc-plan"') == 2


def test_lock_dialog_has_plan_editor():
    out = web._lock({'day': '2026-03-02'})
    assert 'id="lock-plans"' in out and '建仓预案' in out
    raw = re.search(r'<script type="application/json" id="plan-enums">(.*?)</script>', out, re.S).group(1)
    enums = json.loads(raw)
    assert set(enums) == {'mood', 'trigger', 'giveup'}
    assert enums['trigger']['dip'] == '回落 3% 低吸' and enums['giveup']['one_word'] == '一字板就放弃'


def test_auction_tiers_use_whole_last_night_list():
    # 昨晚：首板 3 只（1 只今早没数据）、二板 1 只（今早戴帽）、四板 1 只；回调名单不分档，同一代码只算一次
    prev = pd.DataFrame({'list': ['first', 'first', 'first', 'ladder', 'ladder', 'pullback', 'ladder'],
                         'code': ['a1', 'a2', 'a3', 'b1', 'c1', 'd1', 'c1'],
                         'boards': [None, None, None, 2, 4, None, 4]})
    snap = pd.DataFrame({'code': ['a1', 'a2', 'b1', 'c1', 'd1'], 'name': ['甲', '乙', '*ST丙', '丁', '戊'],
                         'pct': [3.0, -1.0, 5.0, 0.0, 2.0], 'amount': [1e7] * 5})
    tiers = report.auction_tiers(prev, snap)
    assert [(t['tier'], t['n'], t['valid'], t['st'], t['missing'], t['up'], t['median']) for t in tiers] == [
        ('昨首板', 3, 2, 0, 1, 1, 1.0), ('昨二板', 1, 0, 1, 0, 0, None), ('昨三板及以上', 1, 1, 0, 0, 0, 0.0)]
    rows = pd.DataFrame(columns=['list', 'code', 'name', 'pct', 'amount', 'ratio', 'label'])
    md, html = '\n'.join(report.auction_section(DAY, rows, tiers=tiers)), web.auction_section(DAY, rows, tiers=tiers)
    assert '| 昨首板 | 3 | 2 | 0 | 1 | 1 | — | +1.00% |' in md and '| 昨二板 | 1 | 0 | 1 | 0 | 0 | — | — |' in md
    assert '竞价涨幅中位数' in html and html.startswith('<section id="auction"') and report.TIER_NOTE in md
    assert '涨幅>0' in md and '涨幅&gt;0' in html and '开在涨停价' in html
    assert '竞价涨幅中位数' not in '\n'.join(report.auction_section(DAY, rows))


def test_auction_tier_counts_limit_price_open_by_cent_not_by_ten_percent():
    # 昨收 7.73 的涨停价是 8.50（+9.96%）；8.49 差一分不算；ST 不进分档
    prev = pd.DataFrame({'list': ['first'] * 3, 'code': list('abc'), 'boards': [1] * 3})
    snap = pd.DataFrame({'code': list('abc'), 'name': ['甲', '乙', '*ST丙'], 'pct': [9.96, 9.83, 5.0],
                         'close': [8.50, 8.49, 8.12], 'preclose': [7.73, 7.73, 7.73]})
    [tier] = report.auction_tiers(prev, snap)
    assert (tier['valid'], tier['up'], tier['limit']) == (2, 2, 1)
    assert '| 昨首板 | 3 | 2 | 1 | 0 | 2 | 1 | +9.89% |' in '\n'.join(report.auction_section(DAY, pd.DataFrame(
        columns=['list', 'code', 'name', 'pct', 'amount', 'ratio', 'label']), tiers=[tier]))
    # 高过涨停价一分的是坏数不算；缺昨收、昨收无穷的不可核，不报 0、也不让整份竞价失败
    snap = pd.DataFrame({'code': list('abc'), 'name': ['甲', '乙', '丙'], 'pct': [10.09, 10.0, 10.0],
                         'close': [8.51, 8.50, np.inf], 'preclose': [7.73, np.nan, np.inf]})
    [tier] = report.auction_tiers(prev, snap)
    assert (tier['valid'], tier['limit'], tier['limit_n'], report.limit_cell(tier)) == (3, 0, 1, '0（1 只可核）')
    [tier] = report.auction_tiers(prev, snap.assign(preclose=np.nan))
    assert tier['limit'] is None and report.limit_cell(tier) == '—'


def test_phone_ladder_chips_skip_missing_seal_and_fold_after_show():
    n = report.SHOW + 5
    df = pd.DataFrame({'code': [f'sh60{i:04d}' for i in range(n)], 'name': [f'股{i}' for i in range(n)],
                       'boards': [3] * 2 + [2] * (n - 2), 'first_seal': ['09:25', np.nan] + ['10:00'] * (n - 2),
                       'breaks': [1, np.nan] + [0] * (n - 2)})
    chips = web._ladder_chips(df, 3)
    assert 'nan' not in chips and '09:25 · 回封' in chips and chips.count('class="chip"') == n
    # 3 板 2 只先列，2 板那层不拆开整层先列（凑满 SHOW 以前开始的层）；这里 2 板一层就超过 SHOW，所以不收起
    assert 'ladder-chips-more' not in chips
    df2 = pd.concat([df, df.assign(code=df.code + 'x', boards=1)], ignore_index=True)
    chips2 = web._ladder_chips(df2, 3)
    shown, hidden = chips2.split('<div id="ladder-chips-more" hidden>')
    assert shown.count('class="chip"') == n and f'展开其余 {n} 只' in hidden


def test_auction_tier_does_not_call_delisting_st_or_count_infinity():
    prev = pd.DataFrame({'list': ['first']*5, 'code': list('abcde'), 'boards': [1]*5})
    snap = pd.DataFrame({'code': list('abcde'), 'name': ['*ST甲', '乙退', None, '丁', '戊'],
                         'pct': [1, 2, 3, np.inf, 0]})
    assert report.auction_tiers(prev, snap) == [dict(tier='昨首板', n=5, valid=1, st=1, missing=3, up=0, limit=None,
                                                     limit_n=0, median=0)]


def test_live_page_is_self_contained_and_main_board_only():
    note = {'slot': '午休', 'at': '11:40', 'text': '</script><b>'}
    page = live.page({'day': '2026-12-04', 'lists': [], 'days': [], 'notes': {'day': '2026-12-04', 'items': [note]}})
    assert '<title>盘中</title>' in page and 'href="最新.html"' in page and '不是买卖信号' in page
    assert '<script src' not in page and '<link' not in page          # 单个文件，浏览器自己去取数
    assert '</script><b>' not in page and r'\u003c/script>\u003cb>' in page   # 点评里的 </script> 不会提前结束脚本
    # 只连东财的分时资金、涨停池和腾讯行情、腾讯指数分时；线上版另外只读同目录的 data.json、栏目索引和分栏（都走 fetchBox）
    hosts = {'push2.eastmoney.com', 'push2ex.eastmoney.com', 'qt.gtimg.cn', 'web.ifzq.gtimg.cn'}
    assert set(re.findall(r"https://([^/'\"]+)", page)) == hosts and live.SCRIPT.count('fetch(') == 2
    # 两市（上证 + 深证成指）减去科创板（科创综指）、创业板（创业板综）
    assert "const ALL = ['1.000001', '0.399001']" in page and "const GROWTH = ['1.000680', '0.399102']" in page
    # 池子只留主板、情绪阈值和复盘一样：都从 Python 那边的同一份常量写进页面
    assert json.dumps([[p, lo, hi] for p, _, lo, hi in board.RANGES]) in page
    assert json.dumps({'strong': list(recap.MOOD_STRONG), 'weak': list(recap.MOOD_WEAK)}) in page
    site = live.page(online=True)
    assert 'id="gate"' in site and 'id="page-data"' not in site and '最新.html' not in site and 'noindex' in site
    # 线上版的栏目在同一页里切换，其余栏目放进 iframe；本机版的栏目直接链到文件
    assert 'href="#v=复盘"' in site and 'id="view-f"' in site and "fetchBox('pages-index.json')" in site and 'pages.json' not in site
    # 12-08 起模拟页也放进线上版，和其他栏目一样按索引取分栏
    assert 'href="#v=模拟"' in site and '模拟.html' not in site
    assert 'href="历史.html"' in page and 'aria-current=page>盘中' in page and 'id="view"' not in page
    # 侧边栏的本页小节；名单表的触发价用腾讯行情里已有的开盘、最低（字段 5、34）判断，不加请求
    assert '<a href="#flow">主板主力资金</a>' in page and web.NAV_SCRIPT in site and 'low: n(34)' in page


def test_doc_page_converts_checkup_markdown():
    md = ('# 规则实验\n\n数据：2019 到 2026。\n\n## 怎么算的\n\n- 买法：**尾盘**买\n  续行\n- `rules.csv`\n\n'
          '| 名单 | 两段 |\n|---|---:|\n| 首板 <b> | +0.78% / -0.14% |\n| 对照 | -0.00% |\n')
    title, html, toc = web.md_html(md)
    assert title == '规则实验' and toc == [('s1', '怎么算的')]
    assert '<li>买法：<b>尾盘</b>买 续行</li>' in html and '<code>rules.csv</code>' in html
    assert '首板 &lt;b&gt;' in html and '<th scope="col" class=name>名单</th>' in html
    assert '<span class="up">+0.78%</span> / <span class="down">-0.14%</span>' in html and '>-0.00%<' in html
    page = web.doc_page('规则', md, datetime(2026, 12, 6, 6))
    assert '<h1>规则实验</h1>' in page and 'aria-current=page>规则' in page and web.EMBED in page


def test_card_json_survives_bad_values():
    """坏数（NaN、Infinity、板数不明）不能让整批个股卡在浏览器里解析失败。"""
    fate = pd.DataFrame({'code': ['sz000001'], 'name': ['甲</script>'], 'industry': [np.nan], 'y_boards': [np.nan],
                         'fate': ['其他'], 'boards': [np.nan], 'pct': [np.inf], 'net_main': [np.nan]})
    out = web._json(web._card_data({}, fate, {'sz000001': {'c': [1.0, float('nan')], 'pct': [float('-inf'), 0.0]}}))
    data = json.loads(out)['sz000001']
    assert '</script>' not in out and data['name'] == '甲</script>'
    assert data['k'] == {'c': [1.0, None], 'pct': [None, 0.0]} and ['昨天', '涨停（板数不明）', ''] in data['facts']


def test_history_page_status_and_days():
    rows = [{'day': '2026-12-03', 'mood': '一般', 'zt': 40, 'dt': 5, 'lists': {'ladder': 2}, 'page': False, 'snap': ''},
            {'day': '2026-12-04', 'mood': '偏弱', 'zt': 32, 'dt': 57, 'lists': {'ladder': 9, 'first': 23},
             'page': True, 'snap': '东财', 'source': '涨停池重建'}]
    status = {'close': {'at': '2026-12-04 15:41', 'result': 'error', 'msg': '取不到<池子>'},
              'note': {'at': '2026-12-04 15:51', 'result': '<b>'}}
    rows[0]['mood'] = '<i>'
    page = web.history_page(rows, status, datetime(2026, 12, 6, 6))
    assert '<span class="st err">出错</span>' in page and '取不到&lt;池子&gt;' in page and '还没记录' in page
    assert '<b>' not in page and '<i>' not in page and '不明' in page
    assert '<td title="连板/首板/回调/突破">9/23/0/0</td>' in page and 'href="2026-12-04.html"' in page
    assert page.index('>12-04<small>') < page.index('>12-03<small>')          # 表里新的在上
    assert '2 个交易日' in page and '竞价对照' in page and '重出盘中页' not in page
