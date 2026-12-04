"""生成给人看的 Markdown：结论先行、白话、一屏能看完主体。"""
from __future__ import annotations

from datetime import date, datetime

import pandas as pd

from . import rules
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
    if pd.isna(r.get('net_am')) or pd.isna(r.get('net_pm')):
        return '—'
    return f"{_yi(r['net_am'])} / {_yi(r['net_pm'])}"


def headline(s: dict) -> str:
    parts = [f"涨停 {s['zt']} 家，跌停 {s['dt']} 家"]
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
    if df.empty:
        return ['今天没有连板股。']
    out = []
    for boards, g in df.groupby('boards', sort=False):
        items = []
        for _, r in g.iterrows():
            extra = [x for x in (r['industry'] if isinstance(r['industry'], str) else '',
                                 f"首封{r['first_seal']}" if isinstance(r['first_seal'], str) and r['first_seal'] else '',
                                 f"炸{int(r['breaks'])}次" if pd.notna(r['breaks']) and r['breaks'] else '') if x]
            items.append(f"{r['name']}（{'，'.join(extra)}）" if extra else str(r['name']))
        out.append(f"- **{int(boards)} 板**：" + '、'.join(items))
    return out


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
PULLBACK_COLS = [('名称', 'name', _s('name')), ('代码', 'code', lambda r: r['code'][2:]),
                 ('行业', 'industry', _s('industry')), ('几天前涨停', 'since_zt', lambda r: _num(r['since_zt'], '{:.0f}')),
                 ('从高点回落', 'drawdown', lambda r: _pctv(r['drawdown'])), ('离10日线', 'ma10_gap', lambda r: _pctv(r['ma10_gap'])),
                 ('今日涨跌', 'pct', lambda r: _pctv(r['pct'])), ('主力净额', 'net_main', lambda r: _yi(r['net_main'])),
                 ('上午/下午', '', _flow)]
BREAKOUT_COLS = [('名称', 'name', _s('name')), ('代码', 'code', lambda r: r['code'][2:]),
                 ('行业', 'industry', _s('industry')), ('涨幅', 'pct', lambda r: _pctv(r['pct'])),
                 ('量是5日均量', 'vol_x', lambda r: _num(r['vol_x'], '{:.1f}倍')), ('成交额', 'amount', lambda r: _amt(r['amount'])),
                 ('主力净额', 'net_main', lambda r: _yi(r['net_main'])), ('上午/下午', '', _flow)]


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
    days = int(summary['days'].max())
    if days < 20:
        out.append(f'\n只有 {days} 个交易日的样本，波动很大，先当参考；攒到 20 天以上再看。')
    return out


def auction_section(day: str, rows: pd.DataFrame, hints: dict | None = None) -> list[str]:
    """rows：昨晚名单在今早竞价的表现（list, name, code, pct, amount, ratio, label）。"""
    out = [f'## 今早竞价（{_day(day)} 9:25，昨晚名单）', '']
    if rows.empty:
        return out + ['昨晚名单里的股票今早都没有竞价数据。', '']
    out += ['| 名单 | 名称 | 代码 | 竞价涨幅 | 竞价成交 | 占昨日成交 | 开盘 |', '|---|---|---|---|---|---|---|']
    for _, r in rows.iterrows():
        out.append(f"| {LIST_TITLES.get(r['list'], r['list'])} | {r['name']} | {r['code'][2:]} | {_pctv(r['pct'])} "
                   f"| {_amt(r['amount'])} | {_num(r['ratio'] * 100 if pd.notna(r['ratio']) else None, '{:.1f}%')} | {r['label']} |")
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


def _rules_today(res: pd.DataFrame | None, mood: str) -> list[str]:
    """规则实验里，和今天同样情绪下各名单站得住的做法（每种最多两条，成交有保证的排前面）。"""
    if res is None or res.empty:
        return ['还没算：运行一次 `python -m ashare checkup`。']
    out = [f'今天情绪「{mood}」。历史上同样情绪下，两段（2019–22、2023–26）分开看都赚钱、都好过随便买一只的做法：', '']
    for key, title in RULE_LISTS.items():
        part = res[(res['setup'] == key) & (res['kind'] == 'mood') & (res['cond'] == mood) & res['stable']
                   & res['entry'].isin(NEXT_DAY)]
        part = part.sort_values(['sure', 'score'], ascending=False).head(2)
        if part.empty:
            out.append(f'- **{title}**：这种情况下历史上没有站得住的做法。')
        else:
            out.append(f'- **{title}**：')
            out += [f'  - {rules.describe(r)}' for _, r in part.iterrows()]
    out += ['', '＊ = 要按涨停价成交，排不排得到没保证，结果偏乐观。尾盘排板（按收盘价买涨停股）历史上看着赚，'
            '但把盘中碰到涨停、后来炸板的也算上就不赚了，所以这里不列；全部结果见 复盘/规则.md。'
            '站得住只是「历史上没被推翻」，不是买入信号。']
    return out


def daily(s: dict, trend: list[dict], lists: dict, track_summary, generated: datetime,
          auction: list[str] | None = None, history: pd.DataFrame | None = None,
          rule_res: pd.DataFrame | None = None) -> str:
    L = [f"# {_day(s['day'])} 主板复盘", '']
    if auction:
        L += auction
    L += [headline(s), '']
    if s['top_boards'] >= 2:
        top = lists['ladder'][lists['ladder']['boards'] == s['top_boards']]['name'].tolist()
        L += [f"最高 {s['top_boards']} 板：{'、'.join(top)}。"]
    if s.get('net_main') is not None:
        line = f"主板主力净额 {s['net_main']:+.0f} 亿"
        if s.get('net_am') is not None:
            line += f"（上午 {s['net_am']:+.0f} 亿，下午 {s['net_pm']:+.0f} 亿）"
        L += [line + f"；上涨 {s['up']} 家，下跌 {s['down']} 家，成交 {s['amount']:.0f} 亿。"]
    elif s.get('up') is not None:
        L += [f"上涨 {s['up']} 家，下跌 {s['down']} 家，成交 {_num(s.get('amount'), '{:.0f}')} 亿（这天没有资金数据）。"]
    if s.get('source'):
        L += [f"注意：{s['source']}。"]
    L += ['', '## 近几个交易日', ''] + _trend(trend) + ['']
    L += ['## 连板梯队', ''] + _ladder(lists['ladder']) + ['']
    if s.get('hot'):
        L += ['## 热点（涨停 ≥2 家的行业）', '']
        L += [f"- **{h['industry']}** {h['zt']} 家：{'、'.join(h['names'])}" for h in s['hot']]
        L += ['']
    if s.get('flow_in'):
        L += ['主力净流入最多：' + '，'.join(f'{k} {v:+.1f}亿' for k, v in s['flow_in']),
              '', '主力净流出最多：' + '，'.join(f'{k} {v:+.1f}亿' for k, v in s['flow_out']), '']
    L += ['## 明天可以看的', '']
    for key, cols, title in (('first', FIRST_COLS, '首板（按行业涨停家数、首次封板早晚排序）'),
                             ('pullback', PULLBACK_COLS, '涨停后回调（5 天内涨停过，缩量回落，还在 10 日线上）'),
                             ('breakout', BREAKOUT_COLS, '放量突破（创 20 日新高，量翻倍，没有长上影）')):
        df = lists[key]
        L += [f'### {title}：{len(df)} 只', '']
        L += (_table(df, cols) if len(df) else ['今天没有。']) + ['']
    L += ['## 今天这种情绪下，历史上站得住的做法', ''] + _rules_today(rule_res, s['mood']) + ['']
    L += ['## 这些名单以前怎么样', '',
          '记账固定用一种做法，为了前后可比一直不变（不代表推荐这种做法，不同做法的比较见上一节）：'
          '名单出来后的下一个交易日开盘买入；第 2 天起盘中跌到 -7% 止损，收盘涨停就继续拿，'
          '否则当天收盘卖。已扣 0.2% 成本。', ''] + _track(track_summary) + [''] + _history(history) + ['']
    L += ['## 说明', '',
          '- 情绪：昨天涨停的今天平均涨 ≥2% 且炸板率 ≤30% 记「偏强」；平均为负或炸板率 ≥45% 记「偏弱」；其余「一般」。',
          '- 「上午/下午」是主力净额拆成 11:30 前和 11:30 后两段，要当天 11:35 那次运行成功才有。',
          '- 只看沪深主板（600/601/603/605/000/001/002/003），去掉 ST 和刚上市的新股。',
          '- 这是行情整理，不是买卖建议；历史结果不代表以后。',
          f"- 生成时间 {generated:%m-%d %H:%M}。"]
    return '\n'.join(L) + '\n'
