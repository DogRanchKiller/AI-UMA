"""生成给人看的 Markdown：结论先行、白话、一屏能看完主体。"""
from __future__ import annotations

from datetime import date, datetime

import pandas as pd

from . import board, frozen, recap, relay, rules, track
from .patterns import PATTERNS

WEEK = '一二三四五六日'
LIST_TITLES = {'ladder': '连板', 'first': '首板', 'pullback': '涨停后回调', 'breakout': '放量突破'}
SHOW = 15


def _day(d: str) -> str:
    x = date.fromisoformat(d)
    return f'{x.month}月{x.day}日（周{WEEK[x.weekday()]}）'


def _num(v, fmt='{:.2f}', none='—'):
    return none if v is None or pd.isna(v) else fmt.format(v)


def _yi(v):
    """元 → 亿，带正负号。"""
    if v is None or pd.isna(v):
        return '—'
    if 0 < abs(v) < 5e5:
        return f'{v / 1e4:+.2f}万' if abs(v) >= 100 else f'{v:+g}元'
    return f'{v / 1e8:+.2f}亿'


def _amt(v):
    if pd.notna(v) and 0 < v < 5e6:
        return f'{v / 1e4:.2f}万' if v >= 1e4 else f'{v:g}元'
    return '—' if v is None or pd.isna(v) else f'{v / 1e8:.1f}亿'


def auction_amount(v):
    if pd.isna(v) or not 0 <= v < float('inf'):
        return '—'
    if v < 1e4:
        return f'{v:.0f}元'
    return f'{v / 1e4:.1f}万' if v < 1e8 else f'{v / 1e8:.2f}亿'


def _pctv(v, sign=True):
    return '—' if v is None or pd.isna(v) else (f'{v:+.2f}%' if sign else f'{v:.0f}%')


def _rate(v):
    return '—' if v is None or pd.isna(v) else f'{v * 100:.0f}%'


def _flow(r) -> str:
    if pd.isna(r.get('net_am')) and pd.isna(r.get('net_pm')):
        return '—'
    return f"{_yi(r.get('net_am'))} / {_yi(r.get('net_pm'))}"


def y_missing_note(s: dict) -> str:
    """昨天涨停、今天停牌或缺行情的不算进平均涨跌和晋级率，注明只数。"""
    return f"{s['y_missing']} 只今天停牌或缺行情，不算" if s.get('y_missing') else ''


def fate_note(s: dict) -> str:
    """去向表在跌停池、炸板池没取到时是怎么分的。"""
    out = []
    if s.get('fate_dt_source') == '按收盘价算':
        out.append('跌停池没取到，「跌停」是按收盘收在跌停价算的')
    if s.get('zb') is None:
        out.append('炸板池没取到，炸过板的算在「其他」里')
    return '；'.join(out) + '。' if out else ''


RELAY_HEAD = ('昨天', '只数', '摸到涨停', '收盘封住', '封住 / 只数', '封住 / 摸到', '近 5 日 封住 / 只数', '近 5 日 封住 / 摸到')
BROKEN_HEAD = ('名称', '代码', '昨天涨跌', '今早竞价', '今天收盘', '今天封住')
BROKEN_NOTE = '百分数都相对当天的昨收；没取到写「—」。'


def relay_parts(rel: dict | None) -> dict | None:
    """接力段 MD 和网页共用的表格行和说明。rel：relay.build 的结果。"""
    if not rel:
        return None
    rows, notes = [], []
    if rel['today']:
        for t, w in zip(rel['today'], rel['window']):
            if not t['n'] and not w['n']:
                continue
            touched = '—' if t['touched'] is None else str(t['touched'])
            rows.append((t['tier'], str(t['n']), touched, str(t['sealed']), relay.ratio(t['sealed'], t['n']),
                         '—' if t['touched'] is None else relay.ratio(t['sealed'], t['touched']),
                         relay.ratio(w['sealed'], w['n']), relay.ratio(w['touch_sealed'], w['touch_n'])))
        notes.append(relay.NOTE)
        halted = sum(t['halted'] or 0 for t in rel['today'])
        if halted:
            notes.append(f'昨天涨停的另有 {halted} 只今天停牌或缺行情，不算。')
        if any(t['halted'] is None for t in rel['today']):
            notes.append('今天的成交记录没取全，只数里可能含停牌的。')
        if any(t['touched'] is None for t in rel['today']):
            notes.append('今天炸板池或收盘快照没取到，「摸到涨停」核不了，写「—」。')
        if rel['days'] < relay.WINDOW:
            notes.append(f'近 5 个交易日里只有 {rel["days"]} 天前后两天的涨停池都在，按这 {rel["days"]} 天合计。')
        window = rel['window']
        if window:
            if all(w['touch_days'] == relay.WINDOW for w in window):
                notes.append(f'各档实际可核天数均为 {relay.WINDOW} 天。')
            else:
                coverage = '、'.join(f'{w["tier"]} {w["touch_days"]} 天' for w in window)
                notes.append(f'「近 5 日 封住 / 摸到」各档实际可核天数为{coverage}。')
    elif rel['today'] is None:
        notes.append('昨天或今天的涨停池没取到（或是按日线重建的），这一天不算接力只数。')
    facts = []
    r = rel.get('resealed')
    if r and r['n']:
        facts.append(f'按涨停池和炸板池的记录，今天炸开过的 {r["n"]} 只，收盘又封住 {r["sealed"]} 只（{r["sealed"] / r["n"]:.0%}）。')
    o = rel.get('opened')
    if o and o['n']:
        facts.append(f'今天开盘就在涨停价的 {o["n"]} 只，收盘封住 {o["sealed"]} 只，打开没封住 {o["broke"]} 只。')
    v = rel.get('versus')
    if v and v['sealed']['traded'] and v['broken']['traded']:
        def one(label, x):
            gone = x['n'] - x['traded']
            return (f'{label} {x["traded"]} 只今天平均 {_pctv(x["mean"])}，{x["up"]} 只收涨'
                    + (f'（另 {gone} 只今天收盘快照里没有可用涨幅，不算）' if gone else ''))
        facts.append(one('昨天收盘封住的', v['sealed']) + '；' + one('昨天炸开没封住的', v['broken']) + '。')
    gaps = rel.get('gaps')
    ladder = ''
    if gaps:
        empty = '、'.join(f'{k} 板' for k in gaps['empty'])
        ladder = (f'梯队：最高 {gaps["top"]} 板，下面 {empty}空着。' if empty
                  else f'梯队：最高 {gaps["top"]} 板，往下到 2 板每一层都有股票。')
    broken, broken_title, broken_note = [], '', ''
    b = rel.get('broken')
    if b:
        head = f'前天（{b["p"][5:]}）最高 {b["top"]} 板'
        if b['rows']:
            broken_title = f'{head}里，昨天（{b["d"][5:]}）没封住的 {len(b["rows"])} 只今天怎样'
            for r in b['rows']:
                sealed = '—' if r['sealed'] is None or pd.isna(r['sealed']) else ('封住' if r['sealed'] else '没有')
                broken.append((str(r['name'] or r['code']), r['code'][2:], _pctv(r['d_pct']), _pctv(r['auction']),
                               _pctv(r['close']), sealed))
        elif b['continued'] == b['n']:
            broken_title = f'{head}的 {b["n"]} 只，昨天（{b["d"][5:]}）都继续封住了。'
        if b['unknown']:
            broken_note = f'{head}里另有 {len(b["unknown"])} 只昨天停牌或缺行情，不算断板：{"、".join(b["unknown"])}。'
            broken_title = broken_title or f'{head}的 {b["n"]} 只里，昨天有成交的都继续封住了。'
    return dict(rows=rows, notes=notes, ladder=ladder, broken=broken, broken_title=broken_title, broken_note=broken_note,
                facts=facts)


def relay_section(rel: dict | None) -> str:
    parts = relay_parts(rel)
    if not parts or not (parts['rows'] or parts['ladder'] or parts['broken_title'] or parts['facts']):
        return ''
    out = [relay.MD_TITLE, '']
    if parts['rows']:
        out += ['| ' + ' | '.join(RELAY_HEAD) + ' |', '|' + '---|' * len(RELAY_HEAD)]
        out += ['| ' + ' | '.join(r) + ' |' for r in parts['rows']]
        out.append('')
    out += [''.join(parts['notes']), ''] if parts['notes'] else []
    out += [''.join(parts['facts']), ''] if parts['facts'] else []
    if parts['ladder']:
        out += [parts['ladder'], '']
    if parts['broken_title']:
        out += [parts['broken_title'] + ('：' if parts['broken'] else ''), '']
        if parts['broken']:
            out += ['| ' + ' | '.join(BROKEN_HEAD) + ' |', '|' + '---|' * len(BROKEN_HEAD)]
            out += ['| ' + ' | '.join(r) + ' |' for r in parts['broken']]
            out += ['', BROKEN_NOTE, '']
        if parts['broken_note']:
            out += [parts['broken_note'], '']
    return '\n'.join(out) + '\n'


def st_note(n: int) -> str:
    """竞价表：昨晚名单里今早名称带 ST 的不列。"""
    return f'昨晚名单里有 {n} 只今早名称带 ST，没有列。' if n else ''


def headline(s: dict) -> str:
    # 家数是 None = 那个池子没取到，和 0 家分开写
    parts = [f"涨停 {s['zt']} 家"] + [f'{label} {s[k]} 家' if s.get(k) is not None else f'{label}家数没取到'
                                      for k, label in (('dt', '跌停'), ('zb', '炸板'))]
    if s.get('zb_rate') is not None:
        parts.append(f"炸板率 {_rate(s['zb_rate'])}（摸到涨停又被砸开的比例）")
    line = '，'.join(parts) + '。'
    if s.get('y_zt'):
        miss = y_missing_note(s)
        line += (f"昨天涨停的 {s['y_zt']} 只今天平均 {_pctv(s.get('y_zt_avg'))}{f'（{miss}）' if miss else ''}，"
                 f"{_rate(s.get('y_promote'))} 继续涨停。")
    return f"**今天情绪：{s['mood']}**。{line}"


# summary 里没有 indices 这一键 = 那天还没开始存指数；值是 None = 当天取过、没取到
INDEX_OLD = '指数 —'
INDEX_MISSING = '指数没取到'


def indices_text(s: dict) -> str:
    if 'indices' not in s:
        return INDEX_OLD
    if not s['indices']:
        return INDEX_MISSING
    return ' · '.join(f"{x['name']} {x['pct']:+.2f}%" for x in s['indices'])


def market_amount(s):
    if s.get('partial_snapshot') or '快照只取到' in (s.get('source') or ''):
        return None
    return s.get('amount')


def amount_text(s: dict, trend: list[dict]) -> str:
    """主板成交，和上一交易日比。"""
    if market_amount(s) is None:
        return '主板成交 —'
    text = f"主板成交 {s['amount']:.0f} 亿"
    before = [r for r in trend if r['day'] < s['day']]
    want = s.get('previous_day')
    prev = next((r for r in before if r['day'] == want), None) if want else (before[-1] if before else None)
    if prev and market_amount(prev):
        change = round((s['amount'] / prev['amount'] - 1) * 100, 1)
        text += ('，和上一交易日持平' if change == 0 else
                 f"，比上一交易日{'多' if change > 0 else '少'} {abs(change):.1f}%")
    return text


def _trend(rows: list[dict]) -> list[str]:
    out = ['| 日期 | 情绪 | 涨停 | 跌停 | 炸板率 | 昨涨停今日 | 晋级率 | 首板晋级 | 最高板 | 主力净额 | 主板成交 |',
           '|---|---|---|---|---|---|---|---|---|---|---|']
    for s in rows:
        net = '—' if s.get('net_main') is None else f"{s['net_main']:+.0f}亿"
        out.append(f"| {s['day'][5:]} | {s['mood']} | {s['zt']} | {_num(s.get('dt'), '{:.0f}')} | {_rate(s.get('zb_rate'))} "
                   f"| {_pctv(s.get('y_zt_avg'))} | {_rate(s.get('y_promote'))} | {_rate(s.get('y_first_promote'))} "
                   f"| {s['top_boards']} | {net} | {_num(market_amount(s), '{:.0f}亿')} |")
    return out


def _ladder(df: pd.DataFrame) -> list[str]:
    """先一行各层几家，再逐只列（和首板同样的列，带封单和主力资金）。"""
    if df.empty:
        return ['今天没有连板股。']
    tiers = df['boards'].value_counts().sort_index(ascending=False)
    return ['、'.join(f'{int(b)} 板 {n} 家' for b, n in tiers.items()) + '。', '', *_table(df, LADDER_COLS)]


def _table(df: pd.DataFrame, cols: list[tuple[str, str, callable]]) -> list[str]:
    if TRIGGER_COL in cols and ('trigger_price' not in df or not df['trigger_price'].notna().any()):
        cols = [c for c in cols if c != TRIGGER_COL]
    out = ['| ' + ' | '.join(c[0] for c in cols) + ' |', '|' + '---|' * len(cols)]
    for _, r in df.head(SHOW).iterrows():
        out.append('| ' + ' | '.join(str(fn(r)) for _, _, fn in cols) + ' |')
    if len(df) > SHOW:
        out.append(f'\n（共 {len(df)} 只，这里列前 {SHOW} 只，全部见 data/daily/当天目录/picks.csv）')
    if TRIGGER_COL in cols:
        out += ['', TRIGGER_NOTE]
    return out


def _s(key):
    return lambda r: '—' if pd.isna(r[key]) or r[key] == '' else r[key]


FIRST_COLS = [('名称', 'name', _s('name')), ('代码', 'code', lambda r: r['code'][2:]),
              ('行业', 'industry', _s('industry')),
              ('涨停原因', 'reason', lambda r: r['reason'] if isinstance(r.get('reason'), str) else ''),
              ('最靠前概念', 'top_concept', lambda r: r['top_concept'] if isinstance(r.get('top_concept'), str) else ''),
              ('首封', 'first_seal', _s('first_seal')),
              ('炸板', 'breaks', lambda r: _num(r['breaks'], '{:.0f}')), ('封单', 'seal_fund', lambda r: _amt(r['seal_fund'])),
              ('成交额', 'amount', lambda r: _amt(r['amount'])), ('换手', 'turnover', lambda r: _num(r['turnover'], '{:.1f}%')),
              ('主力净额', 'net_main', lambda r: _yi(r['net_main'])), ('上午/下午', '', _flow)]
TRIGGER_COL = ('触发价 / 穿价', 'trigger_price', lambda r: '—' if pd.isna(r.get('trigger_price')) else
               f"{_num(r['trigger_price'])} / {_num(r.get('trigger_cut'))}")
TRIGGER_NOTE = ('触发价是次日回落 3% 的低吸挂单价（收盘价 × 0.97），穿价是触发价 × 0.997，都四舍五入到分；次日要是除权，按除权后的昨收重算。'
                '次日最低价到穿价或更低，或开盘就低于触发价，才算到。12-06 冻结的观察对象没通过保守检验，只记录到没到，不是买入信号。')
FIRST_COLS.append(TRIGGER_COL)
LADDER_COLS = [('几板', 'boards', lambda r: _num(r['boards'], '{:.0f}')), *FIRST_COLS]
PULLBACK_COLS = [('名称', 'name', _s('name')), ('代码', 'code', lambda r: r['code'][2:]),
                 ('行业', 'industry', _s('industry')), ('几天前涨停', 'since_zt', lambda r: _num(r['since_zt'], '{:.0f}')),
                 ('从高点回落', 'drawdown', lambda r: _pctv(r['drawdown'])), ('离10日线', 'ma10_gap', lambda r: _pctv(r['ma10_gap'])),
                 ('今日涨跌', 'pct', lambda r: _pctv(r['pct'])), ('主力净额', 'net_main', lambda r: _yi(r['net_main'])),
                 ('上午/下午', '', _flow)]
BREAKOUT_COLS = [('名称', 'name', _s('name')), ('代码', 'code', lambda r: r['code'][2:]),
                 ('行业', 'industry', _s('industry')), ('涨幅', 'pct', lambda r: _pctv(r['pct'])),
                 ('量是5日均量', 'vol_x', lambda r: _num(r['vol_x'], '{:.1f}倍')), ('成交额', 'amount', lambda r: _amt(r['amount'])),
                 ('主力净额', 'net_main', lambda r: _yi(r['net_main'])), ('上午/下午', '', _flow)]
# 「明天可以看的」三张名单：键、列、名字、怎么选出来的（网页 web.py 也用）
PULLBACK_COLS.append(TRIGGER_COL)
BREAKOUT_COLS.append(TRIGGER_COL)
LISTS = (('first', FIRST_COLS, '首板', '按行业涨停家数、首次封板早晚排序'),
         ('pullback', PULLBACK_COLS, '涨停后回调', '5 天内涨停过，缩量回落，还在 10 日线上'),
         ('breakout', BREAKOUT_COLS, '放量突破', '创 20 日新高，量翻倍，没有长上影'))
TRACK_NOTE = ('记账固定用一种做法，为了前后可比一直不变（不同做法的历史检验见规则页）：'
              '名单出来后的下一个交易日开盘买入；第 2 天起盘中跌到 -7% 止损，收盘涨停就继续拿，'
              '否则当天收盘卖。「买入当天收盘」是未扣成本的浮盈，其余收益已扣 0.3%。'
              '对照取名单出现日所有符合条件的主板股。只数按股次累计，收益和比例先按当天有结果的股票平均，再按天平均。')
SINA_NOTE = '今天的个股主力净额取自新浪。口径和东财不同，只能比较同一天的个股，不算主板和行业合计。'
NOTES = ['情绪只看昨日涨停股今天的平均涨跌幅和今天的炸板率。平均涨幅 ≥2% 且炸板率 ≤30% 记「偏强」；平均为负或炸板率 ≥45% 记「偏弱」；其余「一般」，缺数记「不明」。主板中长期走势另看市场宽度。',
         '「上午/下午」：上午取 11:35 那次快照的主力净额，下午 = 全天减上午。东财和新浪混用时不拆分。个股缺数记「—」，不当成 0；'
         '主板合计要九成八以上的票有午间数才拆（午间快照里没有的多半是上午停牌，按 0 算）。',
         '只看沪深主板（600/601/603/605/000/001/002/003），去掉 ST 和刚上市的新股。',
         '主板成交 = 沪深主板去掉 ST 的成交额，不含创业板、科创板，比新闻里的两市成交额小。'
         '三大指数的涨跌是收盘后从腾讯取的，只当大盘背景。',
         '这是行情整理，不是买卖建议；历史结果不代表以后。']


def track_rows(summary):
    if summary is None or summary.empty:
        return [{'list': track.BASELINE}]
    order = {k: i for i, k in enumerate(LIST_TITLES)}
    return summary.sort_values('list', key=lambda s: s.map(order)).to_dict('records')


def attribution(summary):
    """复盘两种格式共用同一组说明、表头与显示值。"""
    audit = summary.attrs.get('attribution') if summary is not None else None
    if not audit:
        return '', []
    lead, largest = '', 0
    weights, archives, fills, periods = [], [], [], []
    for key, name in LIST_TITLES.items():
        g = audit['groups'].get(key)
        if not g:
            continue
        row = g['all']
        if row['days'] and row['daily'] * row['trade'] < 0 and abs(row['daily'] - row['trade']) > largest:
            largest = abs(row['daily'] - row['trade'])
            peak = f"仅 1 笔（{row['single']}）" if 'single' in row else f"{row['peak_count']} 笔平均 "
            lead = (f"**{name}**按日 {_pctv(row['daily'])}，逐笔 {_pctv(row['trade'])}。"
                    f"{row['days']} 个已结名单日共 {row['count']} 笔。最好一天 {row['best']}（{row['origin']}），"
                    f"{peak}{_pctv(row['peak'])}。去掉这天，按日 {_pctv(row['trimmed'])}。")
        weights.append([name, f"{row['days']} / {row['count']}", _pctv(row['daily']), _pctv(row['trade']),
                        _pctv(row['trimmed']), row['best'] or '—', str(row['peak_count']), _pctv(row['peak'])])
        for sample, label in [('published', '有发布档'), ('sealed', '其中事前'), ('backfill', '补算或缺档')]:
            r = g[sample]
            archives.append([name, label, f"{r['days']} / {r['count']}", _pctv(r['daily']), _pctv(r['trade']), _pctv(r['trimmed'])])
        fills.append([name, str(row['count']), str(g['limit']), str(g['halt']), str(g['pending']), str(g['holding']),
                      str(g['missing']), str(g['delayed']), _pctv(g['cash'])])
        for label, values in g['periods'].items():
            periods.append([name, label, *(f'{_pctv(v)}（{n}）' for n, v in values)])
    stamps = audit['sealed']
    window = f"，最近 {stamps[-1]}" if stamps else ''
    gaps = '，另有待核 ' + '、'.join(audit['unchecked']) if audit['unchecked'] else ''
    return lead, [
        ('按日和逐笔差多少', '只看按规则已结的笔数。按日给每个名单日相同权重，逐笔给每笔相同权重。去掉日均最高的一天后重新按日平均，只有一天时留空。',
         ['名单', '已结日 / 笔', '按日', '逐笔', '去最好日', '最好日', '当天笔数', '当天均值'], weights),
        ('哪些名单在开盘前留了档', f"{audit['through']} 之前，行情、四榜和发布标记相符 {audit['published']} 天。"
         f"其中 {len(stamps)} 天可核事前封存{window}。补算或缺档 {audit['backfill']} 天{gaps}。"
         '事前只认收盘后、次日竞价前封存且与原榜一致的首页行业记录。当天名单等下一次复盘再核。',
         ['名单', '样本', '已结日 / 笔', '按日', '逐笔', '去最好日'], archives),
        ('哪些没买进或还没卖出', '开盘涨停和次日停牌不计入成交均值。留现金一列将这两类按零收益与已结逐笔平均。'
         '待开盘、待卖和缺行情不按零算。跌停顺延已包含在已结中。日线模拟不保证实际成交。',
         ['名单', '已结', '开盘涨停', '次日停牌', '待开盘', '待卖', '缺行情', '跌停顺延', '留现金'], fills),
        ('持有时间不同，结果怎样', '按可成交的每笔平均，括号内是已有结果的笔数。第 1 天是买入日浮盈，不能当天卖；第 2、3 天按收盘卖，跌停顺延，已扣 0.3%。'
         '趋势和盈利估值看「个股分析」里的 20、60、120、250 日首版对照，按收盘涨跌比较，不算成交收益。',
         ['名单', '样本', '第 1 天浮盈', '第 2 天', '第 3 天'], periods)]


def _track(summary: pd.DataFrame) -> list[str]:
    out = ['| 名单 | 天数 | 只数 | 买不进 | 买入当天收盘 | 第2天收盘卖 | 按规则卖 | 赚钱比例 | 止损比例 |',
           '|---|---|---|---|---|---|---|---|---|']
    for r in track_rows(summary):
        counts = ' | '.join(_num(r.get(k), '{:.0f}') for k in ('days', 'n', 'blocked'))
        out.append(f"| {LIST_TITLES.get(r['list'], r['list'])} | {counts} "
                   f"| {_pctv(r.get('day1'))} | {_pctv(r.get('d2'))} | {_pctv(r.get('rule'))} | {_pctv(r.get('win'), False)} "
                   f"| {_pctv(r.get('stop'), False)} |")
    out.append('\n' + sample_note(summary))
    lead, blocks = attribution(summary)
    if lead:
        out = [lead, ''] + out
    for title, note, headers, rows in blocks:
        out.extend(['', '### ' + title, '', note, '', '| ' + ' | '.join(headers) + ' |', '|' + '---|' * len(headers)])
        out.extend('| ' + ' | '.join(row) + ' |' for row in rows)
    return out


def sample_note(summary: pd.DataFrame) -> str:
    if summary is None or summary.empty:
        return '还没有可统计的名单。当前 0 个名单日，无法估计同日差的波动范围。'
    days = summary.attrs.get('signal_days')
    if days is None:
        days = int(summary.days.max())
    if not days:
        return '还没有可统计的名单。当前 0 个名单日，无法估计同日差的波动范围。'
    items = []
    intervals = []
    for r in track_rows(summary):
        if r['list'] == track.BASELINE:
            continue
        paired = r.get('paired', 0)
        difference, margin = r.get('difference'), r.get('margin')
        if pd.notna(difference) and pd.notna(margin):
            intervals.append(abs(difference) <= margin)
        delta = _num(difference, '{:+.2f}')
        width = _num(margin, '±{:.2f}', '天数不足，无法估计误差')
        items.append(f"{LIST_TITLES.get(r['list'], r['list'])} {int(paired) if pd.notna(paired) else 0} 天（{delta}，{width}）")
    if not items:
        return f'当前 {days} 个名单日，还没有双方都能算出收益的日期，无法估计同日差的波动范围。'
    if intervals and not all(intervals):
        conclusion = '有名单的平均差超过粗估误差，仍不能据此认定有稳定优势。'
    elif len(intervals) == len(items):
        conclusion = '平均差在误差范围内，仍难分清是不是运气。'
    else:
        conclusion = '配对天数不足的名单暂时无法判断。'
    return (f'当前 {days} 个名单日。只看双方都有「按规则卖」结果的日期，名单减同日对照的平均差和粗估误差'
            '（单位均为百分点）分别为' + '、'.join(items) + '。' + conclusion)


AUCTION_TIERS = (('昨首板', 1, 1), ('昨二板', 2, 2), ('昨三板及以上', 3, 99))
TIER_NOTE = ('分母是昨晚这一档的全部股票；没取到有效涨幅、名称缺失或不在统计范围的，不当成平开。'
             '「涨幅>0」只看竞价涨幅是不是正的；「开在涨停价」是竞价价等于按昨收算到分的涨停价，'
             '开在涨停价不等于全天一字。下面明细的分档另有界线：' + track.GAP_TEXT + '。只描述今早开得怎样，不说明能不能买。')


def at_limit_or_unknown(df: pd.DataFrame) -> pd.Series:
    """竞价价（close 列）是否正好等于按昨收算到分的涨停价（主板非 ST 都是 10%）。不用「涨幅 ≥ 10%」：+9.96% 也可能正好是
    涨停价。差不到半分才算，高过涨停价的是坏数不算；缺昨收或价格无效的是 None（不可核）。"""
    out = pd.Series(None, index=df.index, dtype=object)
    if not {'close', 'preclose'} <= set(df) or df.empty:
        return out
    pre, px = (pd.to_numeric(df[c], errors='coerce') for c in ('preclose', 'close'))
    ok = pre.between(0, float('inf'), inclusive='neither') & px.between(0, float('inf'), inclusive='neither')
    limit = pre.where(ok).map(lambda p: board.limit_up(p) if pd.notna(p) else float('nan'))
    out[ok] = (px[ok] - limit[ok]).abs().lt(.005)
    return out


def at_limit(df: pd.DataFrame) -> pd.Series:
    return at_limit_or_unknown(df).eq(True)


def auction_tiers(prev: pd.DataFrame, snap: pd.DataFrame) -> list[dict]:
    """昨晚首板、连板名单按板数分档，今早竞价开得怎样。prev：昨晚 picks 里 first、ladder 的行；snap：今早竞价快照。"""
    prev = prev[prev['list'].isin(['first', 'ladder'])].drop_duplicates('code')
    if prev.empty:
        return []
    boards = pd.to_numeric(prev['boards'], errors='coerce').where(prev['list'].eq('ladder'), 1)
    cols = [c for c in ('code', 'name', 'pct', 'close', 'preclose', '_saved_limit') if c in snap]
    today = prev[['code']].assign(boards=boards.values).merge(snap[cols], on='code', how='left')
    names = today['name'].fillna('')
    excluded = ~names.map(board.tradable_name)
    st = names.str.contains('ST', case=False, regex=False)
    valid = today['pct'].between(-float('inf'), float('inf'), inclusive='neither') & ~excluded
    hit = today['_saved_limit'] if '_saved_limit' in today else at_limit_or_unknown(today)
    checkable, at_lim = valid & hit.notna(), valid & hit.eq(True)
    out = []
    for label, lo, hi in AUCTION_TIERS:
        m = today['boards'].between(lo, hi)
        if not m.any():
            continue
        pct = today.loc[m & valid, 'pct']
        out.append(dict(tier=label, n=int(m.sum()), valid=int(len(pct)), st=int((m & st).sum()),
                        missing=int((m & ~valid & ~st).sum()), up=int((pct > 0).sum()),
                        limit=int((m & at_lim).sum()) if (m & checkable).any() else None,
                        limit_n=int((m & checkable).sum()),
                        median=float(pct.median()) if len(pct) else None))
    return out


def limit_cell(t: dict) -> str:
    """「开在涨停价」一格：这一档没有一只能核（缺昨收或价格无效）写「—」，只核了一部分写明几只。"""
    if t.get('limit') is None:
        return '—'
    return str(t['limit']) if t.get('limit_n', t['valid']) >= t['valid'] else f"{t['limit']}（{t['limit_n']} 只可核）"


def _tier_lines(tiers: list[dict]) -> list[str]:
    if not tiers:
        return []
    out = ['| 昨晚几板 | 只数 | 今早有竞价 | ST 排除 | 其余不可比 | 涨幅>0 | 开在涨停价 | 竞价涨幅中位数 |',
           '|---|---|---|---|---|---|---|---|']
    out += [f"| {t['tier']} | {t['n']} | {t['valid']} | {t['st']} | {t['missing']} | {t['up']} "
            f"| {limit_cell(t)} | {_pctv(t['median'])} |" for t in tiers]
    return out + ['', TIER_NOTE, '']


AUCTION_LISTS = ('ladder', 'first', 'pullback', 'breakout')


def cover_text(c: dict) -> str:
    """一张名单今早的覆盖：昨晚几只、今早列出几只；少了的分 ST 和没有可用报价（停牌或没取到）。"""
    gone = c['n'] - c['shown'] - c['st']
    extra = '、'.join(x for x in (f'ST {c["st"]}' if c['st'] else '', f'没有可用报价 {gone}' if gone > 0 else '') if x)
    return f'昨晚 {c["n"]} 只，今早列出 {c["shown"]} 只' + (f'（{extra}）' if extra else '')


def auction_section(day: str, rows: pd.DataFrame, hints: dict | None = None, total: int | None = None,
                    tiers: list[dict] | None = None, cover: dict | None = None) -> list[str]:
    """rows：昨晚名单在今早竞价的表现（list, name, code, pct, amount, ratio, label）；total：截断前一共几只；
    tiers：auction_tiers 的结果，昨晚首板、二板、三板以上各档今早开得怎样；cover：每张名单 n/shown/st。"""
    out = [f'## 今早竞价（{_day(day)} 9:25，昨晚名单）', '', *_tier_lines(tiers or [])]
    if cover:
        out += ['名单覆盖：' + '；'.join(f'{LIST_TITLES.get(k, k)} {cover_text(c)}' for k, c in cover.items())
                + '。没有可用报价的可能是停牌，也可能是没取到，不当成平开。', '']
    st = st_note(rows.attrs.get('excluded_st', 0))
    if rows.empty:
        return out + [st or '昨晚名单里的股票今早都没有竞价数据。', frozen.NO_PASS if not hints else '', '']
    out += ['| 名单 | 名称 | 代码 | 竞价涨幅 | 竞价成交 | 占昨日成交 | 涨幅分档 |', '|---|---|---|---|---|---|---|']
    for _, r in rows.iterrows():
        out.append(f"| {LIST_TITLES.get(r['list'], r['list'])} | {r['name']} | {r['code'][2:]} | {_pctv(r['pct'])} "
                   f"| {auction_amount(r['amount'])} | {_num(r['ratio'] * 100 if pd.notna(r['ratio']) else None, '{:.1f}%')} "
                   f"| {r['label'] or '—'}{' · 涨停价' if r.get('at_limit') == True else ''} |")  # noqa: E712（numpy 布尔）
    if total and total > len(rows):
        out += ['', f'（每张名单只列前 {SHOW} 只，顺序和昨晚报告一样；一共 {total} 只，全部见 data/daily/当天目录/auction_picks.csv）']
    if st:
        out += ['', st]
    if hints:
        out += ['', '符合昨晚名单与情绪的已通过做法：']
        out += [f'- {rules.TITLES.get(k, k)}：' + '；'.join(v) for k, v in hints.items()]
    else:
        out += ['', frozen.NO_PASS]
    return out + ['']


HISTORY_TITLES = {'top': '最高板', 'ladder': '连板', 'first': '首板', 'pullback': '回调', 'breakout': '突破',
                  'all': '随便买一只'}


def vs_random(h: pd.DataFrame) -> tuple[list[str], list[str]] | None:
    """h 以 list 为索引：按规则卖比「随便买一只」高 0.5 个百分点以上的名单、比它还差的名单；没有对照行时为 None。"""
    if 'all' not in h.index:
        return None
    base = h.loc['all', 'rule']
    names = {k: t for k, t in HISTORY_TITLES.items() if k in h.index and k != 'all'}
    return ([t for k, t in names.items() if h.loc[k, 'rule'] >= base + 0.5],
            [t for k, t in names.items() if h.loc[k, 'rule'] < base])


def _history(h: pd.DataFrame | None) -> list[str]:
    """体检的长期结果，一行。"""
    if h is None or h.empty:
        return ['长期结果还没算：运行一次 `python -m ashare checkup`。']
    h = h.set_index('list')
    parts = [f"{t} {_pctv(h.loc[k, 'rule'])}（赚钱 {_pctv(h.loc[k, 'win'], False)}）"
             for k, t in HISTORY_TITLES.items() if k in h.index]
    line = '2019 年以来按同样规则：' + '，'.join(parts) + '。'
    if (vs := vs_random(h)) is not None:
        better, worse = vs
        line += (f"按笔均值比随机对照高至少 0.5 个百分点的：{'、'.join(better)}。" if better else '没有名单的按笔均值比随机对照高出 0.5 个百分点。')
        if worse:
            line += f"均值低于对照的：{'、'.join(worse)}。"
        line += '两组信号日和笔数不同，0.5 个百分点是展示门槛，不是显著性检验。'
    return [line + '名单只是帮你缩小范围，本身不是买入理由；详见 复盘/体检.md。']


RULE_LISTS = {'top': '最高板', 'ladder': '连板', 'first': '首板', 'pullback': '涨停后回调', 'breakout': '放量突破',
              'hit_first': '明天盘中首板打板', 'hit_ladder': '明天盘中连板打板'}
NEXT_DAY = ('open', 'board', 'dip', 'hit')   # 盘后才看报告：当天尾盘已经过去


RULES_NOTE = (rules.VALIDATION_NOTE + '「待验证」只说明历史筛选能通过，还要冻结以后另外记账看实际结果。'
              '规则.md 里看着赚的尾盘排板要按涨停价排到才成立，而且盘后尾盘已经过了，这里不列。')
STAR_NOTE = '＊ = 要按涨停价成交，排不排得到没保证，结果偏乐观。'


def rules_for_mood(res: pd.DataFrame, mood: str) -> list[tuple[str, pd.DataFrame]]:
    """规则实验里，和今天同样情绪下每张名单待验证的做法：(名单, 最多两条)，成交有保证的排前面，没有就是空表。"""
    out = []
    for key, title in RULE_LISTS.items():
        part = res[(res['setup'] == key) & (res['kind'] == 'mood') & (res['cond'] == mood) & res['stable']
                   & res['entry'].isin(NEXT_DAY)]
        out.append((title, part.sort_values(['sure', 'score'], ascending=False).head(2)))
    return out


def _rules_today(res: pd.DataFrame | None, mood: str) -> list[str]:
    """有结果的名单逐条列，没有的并成一行。"""
    if res is None or res.empty:
        return ['还没算：运行一次 `python -m ashare checkup`。']
    groups = rules_for_mood(res, mood)
    found = [(title, part) for title, part in groups if len(part)]
    if not found:
        return [f'今天情绪「{mood}」。历史上同样情绪下，各名单（包括明天盘中打板）都没有待验证的做法。', '', RULES_NOTE]
    out = [f'今天情绪「{mood}」。历史上同样情绪下待验证的做法：', '']
    for title, part in found:
        out += [f'- **{title}**：', *[f'  - {rules.describe(r)}' for _, r in part.iterrows()]]
    none = [title for title, part in groups if part.empty]
    if none:
        out.append(f"- 其余（{'、'.join(none)}）：没有。")
    star = not all(part['sure'].all() for _, part in found)
    return out + ['', (STAR_NOTE if star else '') + RULES_NOTE]


def _fate_section(levels, fate, note=''):
    out = ['## 昨天涨停的今天去哪了', '']
    if not levels:
        return out + ['没有昨日涨停样本。', '']
    out += ['| 昨日梯队 | 只数 | ' + ' | '.join(recap.FATES) + ' | 今日涨跌中位数 |', '|' + '---|' * 8]
    for row in levels:
        level = {None: '板数未知', 1: '首板', 2: '2 板', 3: '3 板及以上'}[row['level']]
        values = ' | '.join(str(row[k]) for k in recap.FATES)
        out.append(f"| {level} | {row['n']} | {values} | {_pctv(row['median'])} |")
    if note:
        out += ['', note]
    if fate is not None and len(fate):
        out += ['', '| 名称 | 代码 | 行业 | 昨日几板 | 今天去向 | 今日几板 | 今日涨跌 | 主力净额 |', '|' + '---|' * 8]
        for r in fate.itertuples():
            out.append(f'| {r.name} | {r.code} | {r.industry or "—"} | {_num(r.y_boards, "{:.0f}")} | {r.fate} | '
                       f'{_num(r.boards, "{:.0f}")} | {_pctv(r.pct)} | {_yi(r.net_main)} |')
    return out + ['']


THEME_HOW = '同花顺每天涨停最多的 20 个概念里，按今天的主板涨停家数（不含创业板、科创板、ST）排'
THEME_NOTES = ('「—」= 那天没进前 20，不是 0 家。「并入」的概念，今天的主板涨停股八成以上已在这一行里，不单列。'
               '一只票常同时属于好几个概念，各行家数不能相加。只描述哪些题材涨停多，不参与名单排序。')
THEME_TODAY_MISSING = '今天的题材没取到。'
THEME_EMPTY = '今天前 20 的概念里没有主板涨停股。'


def theme_run(row: dict) -> str:
    """主概念连着几天在前 20；往前碰到没取到的一天、或者数满了窗口，只能说「至少」。"""
    if row['run_more']:
        if len(row['zt']) == 1:
            return '今天在前 20'
        return '今天在前 20，前一天的题材没取到' if row['run'] == 1 else f"至少连续 {row['run']} 天在前 20"
    return '今天刚进前 20' if row['run'] == 1 else f"连续 {row['run']} 天在前 20"


def theme_gaps(t5: dict) -> str:
    days = [d[5:] for d, ok in zip(t5['days'], t5['ok']) if not ok]
    return f"{'、'.join(days)} 的题材没取到" if days else ''


def _theme_section(t5):
    if not t5 or not t5.get('days'):
        return []
    out = ['## 题材近五日', '']
    if not t5['ok'][-1]:
        return out + [THEME_TODAY_MISSING, '']
    if not t5['rows']:
        return out + [THEME_EMPTY, '']
    columns = ['题材', *[d[5:] + ' 涨停' for d in t5['days']], '进前 20', '今天的主板涨停股']
    out += [THEME_HOW + '；各天的数也是主板涨停家数。', '',
            '| ' + ' | '.join(columns) + ' |', '|' + '---|' * len(columns)]
    for row in t5['rows']:
        name = row['block'] + (f"（并入 {'、'.join(row['also'])}）" if row['also'] else '')
        days = ['没取到' if not ok else '—' if n is None else str(n) for ok, n in zip(t5['ok'], row['zt'])]
        stocks = '、'.join(x['name'] + (f" {x['boards']}板" if (x.get('boards') or 0) >= 2 else '') for x in row['stocks'])
        if row['n'] > len(row['stocks']):
            stocks += f" 等 {row['n']} 只"
        out.append('| ' + ' | '.join([name, *days, theme_run(row), stocks]) + ' |')
    gaps = theme_gaps(t5)
    return out + ['', (gaps + '。' if gaps else '') + THEME_NOTES, '']


def _industry_section(ind5):
    out = ['## 行业近五日', '']
    if not ind5 or not ind5['rows']:
        return out + ['没有符合条件的行业。', '']
    dates = [day[5:] + ' 涨停' for day in ind5['days']]
    columns = ['行业', *dates, '今日首板', '今日连板', '今日炸板', '最高板', '主力净额', '名单股']
    out += ['| ' + ' | '.join(columns) + ' |', '|' + '---|' * len(columns)]
    for row in ind5['rows']:
        cells = [row['industry'], *row['zt'], row['first'], row['ladder'], row['zb'], row['top'],
                 _num(row['net'], '{:+.2f}亿'), row['picks']]
        out.append('| ' + ' | '.join('—' if v is None else str(v) for v in cells) + ' |')
    return out + ['']


def flow_note(s):
    count, total = s.get('flow_count'), s.get('flow_total')
    coverage = f'个股资金 {count}/{total} 只，' if count and total else ''
    if s.get('flow_source') == '新浪':
        return coverage + '新浪个股净额不算主板合计'
    return coverage + '未达主板合计覆盖要求' if coverage else '这天没有资金数据'


def list_changes(s, lists, prior, previous, pool):
    """按代码核对相邻两次完整收盘名单；盘口各字段独立计数，0 次开板也算有数。"""
    today = pd.concat([df.assign(list=k) for k, df in lists.items()], ignore_index=True)
    sealed = today[today['list'].isin(('first', 'ladder'))]['code'].drop_duplicates()
    n = len(sealed)
    coverage = '涨停池没取到，封板数据不可核对'
    if pool is not None and 'zt' not in s.get('pool_missing', []):
        z = pool.drop_duplicates('code').set_index('code').reindex(index=sealed,
            columns=['first_seal', 'last_seal', 'breaks', 'seal_fund'])
        first, last = (z[k].astype(str).str.fullmatch(r'(?:09|10|11|13|14|15):[0-5]\d').sum()
                       for k in ('first_seal', 'last_seal'))
        breaks, funds = (pd.to_numeric(z[k], errors='coerce') for k in ('breaks', 'seal_fund'))
        valid = breaks.ge(0) & breaks.mod(1).eq(0)
        coverage = (f'封板数据 · 首封 {first}/{n} · 末封 {last}/{n} · 炸板次数 {valid.sum()}/{n}'
                    f'（未开板 {breaks.eq(0).sum()} 只）· 封单额 {(funds.ge(0) & funds.lt(float("inf"))).sum()}/{n}'
                    if n else '当日没有涨停股')
    result = dict(coverage=coverage, caption='缺相邻交易日完整名单，变化不可比', groups={})
    if (previous is None or not prior or prior['day'] != s.get('previous_day')
            or not {'code', 'list', 'name'} <= set(previous)):
        return result
    for summary, frame in ((s, today), (prior, previous)):
        count = frame.loc[frame['list'].isin(('first', 'ladder')), 'code'].nunique()
        if ('zt' in summary.get('pool_missing', []) or summary.get('missing_bar_days')
                or count != summary.get('zt') or not frame['list'].isin(LIST_TITLES).all()):
            return result
    def membership(frame):
        return {code: '/'.join(LIST_TITLES[k] for k in LIST_TITLES if k in keys)
                for code, keys in frame.groupby('code', sort=False)['list'].agg(set).items()}

    old, new = membership(previous), membership(today)
    names = dict(zip(previous.code, previous.name)) | dict(zip(today.code, today.name))
    groups = {'新进': [], '换榜': [], '退出': []}
    for code in dict.fromkeys([*new, *old]):
        if new.get(code) == old.get(code):
            continue
        kind = '退出' if code not in new else '新进' if code not in old else '换榜'
        change = ' → '.join(v[code] for v in (old, new) if code in v)
        groups[kind].append((code, names[code] if pd.notna(names[code]) else code, change))
    result.update(caption=f'较 {prior["day"][5:]} · ' + ' · '.join(f'{k} {len(v)}' for k, v in groups.items()),
                  groups=groups)
    return result


def market_section(title, rows):
    lines = [f'## 市场诊断：{title}', ''] + [f'- **{key}**　{value}' for key, value in rows]
    return '\n'.join(lines) + '\n\n'


def daily(s: dict, trend: list[dict], lists: dict, track_summary, generated: datetime,
          auction: list[str] | None = None, history: pd.DataFrame | None = None,
          rule_res: pd.DataFrame | None = None, fate=None, ind5=None, theme5=None, changes=None) -> str:
    L = [f"# {_day(s['day'])} 主板复盘", '']
    if auction:
        L += auction
    L += [headline(s), '']
    if s['top_boards'] >= 2:
        top = lists['ladder'][lists['ladder']['boards'] == s['top_boards']]['name'].tolist()
        L += [f"最高 {s['top_boards']} 板：{'、'.join(top)}。"]
    L += [indices_text(s) + '。']
    amount = amount_text(s, trend)
    breadth = f"上涨 {_num(s.get('up'), '{:.0f}')} 家，下跌 {_num(s.get('down'), '{:.0f}')} 家"
    if s.get('net_main') is not None or s.get('net_am') is not None:
        line = '主板主力净额 ' + _num(s.get('net_main'), '{:+.0f} 亿')
        if s.get('net_am') is not None:
            line += f"（上午 {s['net_am']:+.0f} 亿，下午 {_num(s.get('net_pm'), '{:+.0f} 亿')}）"
        L += [f'{line}；{breadth}，{amount}。']
    else:
        note = flow_note(s)
        L += [f'{breadth}，{amount}。没有主板主力净额（{note}）。']
    if s.get('source'):
        L += [f"注意：{s['source']}。"]
    L += ['', '## 近几个交易日', ''] + _trend(trend) + ['']
    L += ['## 连板梯队', ''] + _ladder(lists['ladder']) + ['']
    L += _fate_section(s.get('fate'), fate, fate_note(s)) + _theme_section(theme5) + _industry_section(ind5)
    if s.get('hot'):
        L += ['## 热点（涨停 ≥2 家的行业）', '']
        L += [f"- **{h['industry']}** {h['zt']} 家：{'、'.join(h['names'])}" for h in s['hot']]
        L += ['']
    for key, title in (('flow_in', '主力净流入最多'), ('flow_out', '主力净流出最多')):
        if s.get(key):
            L += [title + '：' + '，'.join(f'{k} {v:+.1f}亿' for k, v in s[key]), '']
    L += ['## 明天可以看的', '']
    if changes:
        L += [changes['caption'], '', changes['coverage'], '']
        for key, items in changes['groups'].items():
            if items:
                L += [key + '：' + '、'.join(f'{name} {code[2:]}（{change}）' for code, name, change in items), '']
    if s.get('flow_source') == '新浪':
        L += [SINA_NOTE, '']
    for key, cols, name, how in LISTS:
        df = lists[key]
        L += [f'### {name}（{how}）：{len(df)} 只', '']
        L += (_table(df, cols) if len(df) else ['今天没有。']) + ['']
    hints = s.get('passed_hints', {})
    L += ['## 今天这种情绪下的做法', '']
    L += ([f"- {rules.TITLES[k]}：" + '；'.join(names) for k, names in hints.items()] if hints else [frozen.NO_PASS]) + ['']
    L += ['## 这些名单以前怎么样', '', TRACK_NOTE, ''] + _track(track_summary) + [''] + _history(history) + ['']
    L += ['## 说明', '', *[f'- {n}' for n in NOTES], f"- 生成时间 {generated:%m-%d %H:%M}。"]
    return '\n'.join(L) + '\n'
