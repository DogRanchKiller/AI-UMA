"""生成给人看的 Markdown：结论先行、白话、一屏能看完主体。"""
from __future__ import annotations

from datetime import date, datetime

import pandas as pd

from . import recap, rules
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
    return '—' if v is None or pd.isna(v) else f'{v / 1e8:+.2f}亿'


def _amt(v):
    return '—' if v is None or pd.isna(v) else f'{v / 1e8:.1f}亿'


def _pctv(v, sign=True):
    return '—' if v is None or pd.isna(v) else (f'{v:+.2f}%' if sign else f'{v:.0f}%')


def _rate(v):
    return '—' if v is None or pd.isna(v) else f'{v * 100:.0f}%'


def _flow(r) -> str:
    if pd.isna(r.get('net_am')) and pd.isna(r.get('net_pm')):
        return '—'
    return f"{_yi(r.get('net_am'))} / {_yi(r.get('net_pm'))}"


def headline(s: dict) -> str:
    parts = [f"涨停 {s['zt']} 家，跌停 {s['dt']} 家"]
    if s.get('zb') is not None:
        parts.append(f"炸板 {s['zb']} 家")
    if s.get('zb_rate') is not None:
        parts.append(f"炸板率 {_rate(s['zb_rate'])}（摸到涨停又被砸开的比例）")
    line = '，'.join(parts) + '。'
    if s.get('y_zt'):
        line += f"昨天涨停的 {s['y_zt']} 只今天平均 {_pctv(s.get('y_zt_avg'))}，{_rate(s.get('y_promote'))} 继续涨停。"
    return f"**今天情绪：{s['mood']}**。{line}"


def _trend(rows: list[dict]) -> list[str]:
    out = ['| 日期 | 情绪 | 涨停 | 跌停 | 炸板率 | 昨涨停今日 | 晋级率 | 首板晋级 | 最高板 | 主力净额 |',
           '|---|---|---|---|---|---|---|---|---|---|']
    for s in rows:
        net = '—' if s.get('net_main') is None else f"{s['net_main']:+.0f}亿"
        out.append(f"| {s['day'][5:]} | {s['mood']} | {s['zt']} | {s['dt']} | {_rate(s.get('zb_rate'))} "
                   f"| {_pctv(s.get('y_zt_avg'))} | {_rate(s.get('y_promote'))} | {_rate(s.get('y_first_promote'))} "
                   f"| {s['top_boards']} | {net} |")
    return out


def _ladder(df: pd.DataFrame) -> list[str]:
    """先一行各层几家，再逐只列（和首板同样的列，带封单和主力资金）。"""
    if df.empty:
        return ['今天没有连板股。']
    tiers = df['boards'].value_counts().sort_index(ascending=False)
    return ['、'.join(f'{int(b)} 板 {n} 家' for b, n in tiers.items()) + '。', '', *_table(df, LADDER_COLS)]


def _table(df: pd.DataFrame, cols: list[tuple[str, str, callable]]) -> list[str]:
    out = ['| ' + ' | '.join(c[0] for c in cols) + ' |', '|' + '---|' * len(cols)]
    for _, r in df.head(SHOW).iterrows():
        out.append('| ' + ' | '.join(str(fn(r)) for _, _, fn in cols) + ' |')
    if len(df) > SHOW:
        out.append(f'\n（共 {len(df)} 只，这里列前 {SHOW} 只，全部见 data/daily/当天目录/picks.csv）')
    return out


def _s(key):
    return lambda r: '—' if pd.isna(r[key]) or r[key] == '' else r[key]


FIRST_COLS = [('名称', 'name', _s('name')), ('代码', 'code', lambda r: r['code'][2:]),
              ('行业', 'industry', _s('industry')), ('首封', 'first_seal', _s('first_seal')),
              ('炸板', 'breaks', lambda r: _num(r['breaks'], '{:.0f}')), ('封单', 'seal_fund', lambda r: _amt(r['seal_fund'])),
              ('成交额', 'amount', lambda r: _amt(r['amount'])), ('换手', 'turnover', lambda r: _num(r['turnover'], '{:.1f}%')),
              ('主力净额', 'net_main', lambda r: _yi(r['net_main'])), ('上午/下午', '', _flow)]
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
LISTS = (('first', FIRST_COLS, '首板', '按行业涨停家数、首次封板早晚排序'),
         ('pullback', PULLBACK_COLS, '涨停后回调', '5 天内涨停过，缩量回落，还在 10 日线上'),
         ('breakout', BREAKOUT_COLS, '放量突破', '创 20 日新高，量翻倍，没有长上影'))
TRACK_NOTE = ('记账固定用一种做法，为了前后可比一直不变（不代表推荐这种做法，不同做法的比较见上一节）：'
              '名单出来后的下一个交易日开盘买入；第 2 天起盘中跌到 -7% 止损，收盘涨停就继续拿，'
              '否则当天收盘卖。已扣 0.2% 成本。')
NOTES = ['情绪：昨天涨停的今天平均涨 ≥2% 且炸板率 ≤30% 记「偏强」；平均为负或炸板率 ≥45% 记「偏弱」；其余「一般」。',
         '「上午/下午」：上午取 11:35 那次快照的主力净额，下午 = 全天减上午。个股缺数记「—」，不当成 0；'
         '主板合计要九成八以上的票有午间数才拆（午间快照里没有的多半是上午停牌，按 0 算）。',
         '只看沪深主板（600/601/603/605/000/001/002/003），去掉 ST 和刚上市的新股。',
         '这是行情整理，不是买卖建议；历史结果不代表以后。']


def _track(summary: pd.DataFrame) -> list[str]:
    if summary is None or summary.empty:
        return ['还没有可统计的名单（名单要等之后 2–3 个交易日的行情出来才有结果）。']
    out = ['| 名单 | 天数 | 只数 | 买不进 | 买入当天收盘 | 第2天收盘卖 | 按规则卖 | 赚钱比例 | 止损比例 |',
           '|---|---|---|---|---|---|---|---|---|']
    order = {k: i for i, k in enumerate(LIST_TITLES)}
    for _, r in summary.sort_values('list', key=lambda s: s.map(order)).iterrows():
        out.append(f"| {LIST_TITLES.get(r['list'], r['list'])} | {r['days']} | {r['n']} | {r['blocked']} "
                   f"| {_pctv(r['day1'])} | {_pctv(r['d2'])} | {_pctv(r['rule'])} | {_pctv(r['win'], False)} "
                   f"| {_pctv(r['stop'], False)} |")
    note = sample_note(summary)
    if note:
        out.append('\n' + note)
    return out


def sample_note(summary: pd.DataFrame) -> str:
    days = int(summary['days'].max())
    return f'只有 {days} 个交易日的样本，波动很大，先当参考；攒到 20 天以上再看。' if days < 20 else ''


def auction_section(day: str, rows: pd.DataFrame, hints: dict | None = None, total: int | None = None) -> list[str]:
    """rows：昨晚名单在今早竞价的表现（list, name, code, pct, amount, ratio, label）；total：截断前一共几只。"""
    out = [f'## 今早竞价（{_day(day)} 9:25，昨晚名单）', '']
    if rows.empty:
        return out + ['昨晚名单里的股票今早都没有竞价数据。', '']
    out += ['| 名单 | 名称 | 代码 | 竞价涨幅 | 竞价成交 | 占昨日成交 | 开盘 |', '|---|---|---|---|---|---|---|']
    for _, r in rows.iterrows():
        out.append(f"| {LIST_TITLES.get(r['list'], r['list'])} | {r['name']} | {r['code'][2:]} | {_pctv(r['pct'])} "
                   f"| {_amt(r['amount'])} | {_num(r['ratio'] * 100 if pd.notna(r['ratio']) else None, '{:.1f}%')} | {r['label']} |")
    if total and total > len(rows):
        out += ['', f'（每张名单只列前 {SHOW} 只，顺序和昨晚报告一样；一共 {total} 只，全部见 data/daily/当天目录/auction_picks.csv）']
    if hints:
        out += ['', '今早这几种开盘情况下，历史上站得住的做法（见 复盘/规则.md；＊ = 要按涨停价成交，排不排得到没保证）：']
        out += [f'- {LIST_TITLES.get(k, k)}：' + '；'.join(v) for k, v in hints.items()]
    return out + ['']


HISTORY_TITLES = {'top': '最高板', 'ladder': '连板', 'first': '首板', 'pullback': '回调', 'breakout': '突破',
                  'all': '随便买一只'}


def _history(h: pd.DataFrame | None) -> list[str]:
    """体检的长期结果，一行。"""
    if h is None or h.empty:
        return ['长期结果还没算：运行一次 `python -m ashare checkup`。']
    h = h.set_index('list')
    parts = [f"{t} {_pctv(h.loc[k, 'rule'])}（赚钱 {_pctv(h.loc[k, 'win'], False)}）"
             for k, t in HISTORY_TITLES.items() if k in h.index]
    line = '2019 年以来按同样规则：' + '，'.join(parts) + '。'
    if 'all' in h.index:
        base = h.loc['all', 'rule']
        names = {k: t for k, t in HISTORY_TITLES.items() if k in h.index and k != 'all'}
        better = [t for k, t in names.items() if h.loc[k, 'rule'] >= base + 0.5]
        worse = [t for k, t in names.items() if h.loc[k, 'rule'] <= base - 0.5]
        line += (f"明显好过「随便买一只」的：{'、'.join(better)}。" if better else '没有一个名单明显好过「随便买一只」。')
        if worse:
            line += f"比随便买还差的：{'、'.join(worse)}。"
    return [line + '名单只是帮你缩小范围，本身不是买入理由；详见 复盘/体检.md。']


RULE_LISTS = {'top': '最高板', 'ladder': '连板', 'first': '首板', 'pullback': '涨停后回调', 'breakout': '放量突破',
              'hit_first': '明天盘中首板打板', 'hit_ladder': '明天盘中连板打板'}
NEXT_DAY = ('open', 'board', 'dip', 'hit')   # 盘后才看报告：当天尾盘已经过去


RULES_NOTE = ('「站得住」：2019–22、2023–26 两段分开看都赚钱、都好过随便买一只，只说明历史上没被推翻，不是买入信号。'
              '规则.md 里看着赚的尾盘排板要按涨停价排到才成立，而且盘后尾盘已经过了，这里不列。')
STAR_NOTE = '＊ = 要按涨停价成交，排不排得到没保证，结果偏乐观。'


def rules_for_mood(res: pd.DataFrame, mood: str) -> list[tuple[str, pd.DataFrame]]:
    """规则实验里，和今天同样情绪下每张名单站得住的做法：(名单, 最多两条)，成交有保证的排前面，没有就是空表。"""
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
        return [f'今天情绪「{mood}」。历史上同样情绪下，各名单（包括明天盘中打板）都没有站得住的做法。', '', RULES_NOTE]
    out = [f'今天情绪「{mood}」。历史上同样情绪下站得住的做法：', '']
    for title, part in found:
        out += [f'- **{title}**：', *[f'  - {rules.describe(r)}' for _, r in part.iterrows()]]
    none = [title for title, part in groups if part.empty]
    if none:
        out.append(f"- 其余（{'、'.join(none)}）：没有。")
    star = not all(part['sure'].all() for _, part in found)
    return out + ['', (STAR_NOTE if star else '') + RULES_NOTE]


def _fate_section(levels, fate):
    out = ['## 昨天涨停的今天去哪了', '']
    if not levels:
        return out + ['没有昨日涨停样本。', '']
    out += ['| 昨日梯队 | 只数 | ' + ' | '.join(recap.FATES) + ' | 今日涨跌中位数 |', '|' + '---|' * 8]
    for row in levels:
        level = {None: '板数未知', 1: '首板', 2: '2 板', 3: '3 板及以上'}[row['level']]
        values = ' | '.join(str(row[k]) for k in recap.FATES)
        out.append(f"| {level} | {row['n']} | {values} | {_pctv(row['median'])} |")
    if fate is not None and len(fate):
        out += ['', '| 名称 | 代码 | 行业 | 昨日几板 | 今天去向 | 今日几板 | 今日涨跌 | 主力净额 |', '|' + '---|' * 8]
        for r in fate.itertuples():
            out.append(f'| {r.name} | {r.code} | {r.industry or "—"} | {_num(r.y_boards, "{:.0f}")} | {r.fate} | '
                       f'{_num(r.boards, "{:.0f}")} | {_pctv(r.pct)} | {_yi(r.net_main)} |')
    return out + ['']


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


def daily(s: dict, trend: list[dict], lists: dict, track_summary, generated: datetime,
          auction: list[str] | None = None, history: pd.DataFrame | None = None,
          rule_res: pd.DataFrame | None = None, fate=None, ind5=None) -> str:
    L = [f"# {_day(s['day'])} 主板复盘", '']
    if auction:
        L += auction
    L += [headline(s), '']
    if s['top_boards'] >= 2:
        top = lists['ladder'][lists['ladder']['boards'] == s['top_boards']]['name'].tolist()
        L += [f"最高 {s['top_boards']} 板：{'、'.join(top)}。"]
    if s.get('net_main') is not None or s.get('net_am') is not None:
        line = '主板主力净额 ' + _num(s.get('net_main'), '{:+.0f} 亿')
        if s.get('net_am') is not None:
            line += f"（上午 {s['net_am']:+.0f} 亿，下午 {_num(s.get('net_pm'), '{:+.0f} 亿')}）"
        L += [line + f"；上涨 {s['up']} 家，下跌 {s['down']} 家，成交 {s['amount']:.0f} 亿。"]
    elif s.get('up') is not None:
        L += [f"上涨 {s['up']} 家，下跌 {s['down']} 家，成交 {_num(s.get('amount'), '{:.0f}')} 亿（全天没有资金数据）。"]
    if s.get('source'):
        L += [f"注意：{s['source']}。"]
    L += ['', '## 近几个交易日', ''] + _trend(trend) + ['']
    L += ['## 连板梯队', ''] + _ladder(lists['ladder']) + ['']
    L += _fate_section(s.get('fate'), fate) + _industry_section(ind5)
    if s.get('hot'):
        L += ['## 热点（涨停 ≥2 家的行业）', '']
        L += [f"- **{h['industry']}** {h['zt']} 家：{'、'.join(h['names'])}" for h in s['hot']]
        L += ['']
    if s.get('flow_in'):
        L += ['主力净流入最多：' + '，'.join(f'{k} {v:+.1f}亿' for k, v in s['flow_in']),
              '', '主力净流出最多：' + '，'.join(f'{k} {v:+.1f}亿' for k, v in s['flow_out']), '']
    L += ['## 明天可以看的', '']
    for key, cols, name, how in LISTS:
        df = lists[key]
        L += [f'### {name}（{how}）：{len(df)} 只', '']
        L += (_table(df, cols) if len(df) else ['今天没有。']) + ['']
    L += ['## 今天这种情绪下，历史上站得住的做法', ''] + _rules_today(rule_res, s['mood']) + ['']
    L += ['## 这些名单以前怎么样', '', TRACK_NOTE, ''] + _track(track_summary) + [''] + _history(history) + ['']
    L += ['## 说明', '', *[f'- {n}' for n in NOTES], f"- 生成时间 {generated:%m-%d %H:%M}。"]
    return '\n'.join(L) + '\n'
