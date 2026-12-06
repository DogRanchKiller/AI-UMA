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
    assert s['flow_in'] == [('电力', 0.8), ('银行', -0.3)]
    assert s['flow_out'] == [('银行', -0.3), ('电力', 0.8)]


def test_bar_fallback_uses_known_names_and_keeps_unknown_codes():
    f = _market()
    f.loc[f['date'] == DAY, 'amount'] = 1e8
    f.loc[f['date'] == DAY, 'dt'] = f.loc[f['date'] == DAY, 'code'].isin(['sz000003', 'sz000004'])
    f.loc[f['date'] == DAYS[-2], 'zt'] = True
    info = INFO.iloc[:4]  # 第五只查不到名称，仍算成交和昨日涨停
    s = recap.build(DAY, f, {}, info=info)['summary']
    assert (s['zt'], s['dt'], s['up'], s['down'], s['amount']) == (2, 1, 2, 2, 4.0)
    assert (s['y_zt'], s['y_zt_avg'], s['y_promote']) == (4, 4.5, 0.5)

    snap = _snap().iloc[:2].assign(name=['*ST甲', '乙'])
    info = info.copy()
    info.loc[1, 'name'] = 'ST乙'   # 当天已摘帽，优先用当天快照
    r = recap.build(DAY, f, {}, snap, info=info)
    assert (r['summary']['zt'], r['summary']['dt'], r['summary']['y_zt']) == (1, 1, 3)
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
    prefix = '**今天情绪：一般**。涨停 32 家，跌停 2 家，'
    rate = '炸板率 44%（摸到涨停又被砸开的比例）。'
    assert report.headline(summary) == prefix + '炸板 25 家，' + rate
    assert report.headline({**summary, 'zb': None}) == prefix + rate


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
    assert '明显好过「随便买一只」的：最高板' in line and '比随便买还差的：连板' in line
    assert '首板' in line.split('。')[0]
    assert '没有一个名单明显好过' in report._history(h[h['list'] != 'top'])[0]


def _rule(**kw):
    r = dict(setup='pullback', kind='mood', cond='偏强', entry='dip', exit='weak', stop=-0.1, stable=True, sure=True,
             score=0.8, early=0.8, late=1.1, base_early=0.68, base_late=0.36, win=52.0, hold=1.1)
    return r | kw


def test_daily_report_lists_rules_for_todays_mood():
    res = pd.DataFrame([_rule(), _rule(setup='first', entry='board', sure=False, score=0.5),
                        _rule(setup='first', entry='close', sure=False, score=2.0),   # 尾盘排板：盘后已经过去，不列
                        _rule(setup='ladder', cond='偏弱')])
    out = '\n'.join(report._rules_today(res, '偏强'))
    assert '次日回落 3% 低吸，不涨停就收盘卖，止损 10%：2019–22 +0.80%' in out
    assert '次日涨停时打板＊' in out and '当天尾盘买' not in out and '＊ = 要按涨停价成交' in out
    assert '- 其余（最高板、连板、放量突破、' in out and '**连板**' not in out
    none = report._rules_today(res, '一般')                              # 都没有：一行带过，不逐张列「没有」
    assert '各名单（包括明天盘中打板）都没有站得住的做法' in none[0] and len(none) == 3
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
    assert '<td class="up" data-v="3e+07">+0.30亿</td>' in page   # 首板主力净额，红；排序用原值
    assert '<span class="down">-0.3亿</span>' in page       # 银行主力净流出，绿
    assert '今天没有。' in page and '还没算' in page          # 空名单、还没跑过 checkup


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
    assert out.count('rowspan="2"') == 1 and '涨停后回调' in out          # 同一名单并成一格
    assert '<span class="up">+3.20%</span>' in out and '<span class="down">-2.50%</span>' in out
    assert '乙&amp;' in out and '一共 5 只' in out and '高开：次日开盘买' in out
    assert '都没有竞价数据' in web.auction_section('2026-03-02', rows.iloc[:0])


def test_live_page_is_self_contained_and_main_board_only():
    note = {'slot': '午休', 'at': '11:40', 'text': '</script><b>'}
    page = live.page({'day': '2026-12-04', 'lists': [], 'days': [], 'notes': {'day': '2026-12-04', 'items': [note]}})
    assert '<title>盘中</title>' in page and 'href="最新.html"' in page and '不是买卖信号' in page
    assert '<script src' not in page and '<link' not in page          # 单个文件，浏览器自己去取数
    assert '</script><b>' not in page and r'\u003c/script>\u003cb>' in page   # 点评里的 </script> 不会提前结束脚本
    # 只连东财的分时资金、涨停池和腾讯行情；线上版另外只读同目录的 data.json 和 pages.json（都走 fetchBox）
    hosts = {'push2.eastmoney.com', 'push2ex.eastmoney.com', 'qt.gtimg.cn'}
    assert set(re.findall(r"https://([^/'\"]+)", page)) == hosts and live.SCRIPT.count('fetch(') == 2
    # 两市（上证 + 深证成指）减去科创板（科创综指）、创业板（创业板综）
    assert "const ALL = ['1.000001', '0.399001']" in page and "const GROWTH = ['1.000680', '0.399102']" in page
    # 池子只留主板、情绪阈值和复盘一样：都从 Python 那边的同一份常量写进页面
    assert json.dumps([[p, lo, hi] for p, _, lo, hi in board.RANGES]) in page
    assert json.dumps({'strong': list(recap.MOOD_STRONG), 'weak': list(recap.MOOD_WEAK)}) in page
    site = live.page(online=True)
    assert 'id="gate"' in site and 'id="page-data"' not in site and '最新.html' not in site and 'noindex' in site
    # 线上版的栏目在同一页里切换，其余栏目放进 iframe；本机版的栏目直接链到文件
    assert 'href="#v=复盘"' in site and 'id="view-f"' in site and "fetchBox('pages.json')" in site
    assert 'href="历史.html"' in page and 'aria-current=page>盘中' in page and 'id="view"' not in page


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
