"""体检：四种买点在 2019 年以来主板上的历史表现。

用的是 patterns 里的买点判定和每天记账的那一种卖出规则，回答「这套做法过去到底赚不赚钱」，
以及「次日高开 / 低开（集合竞价结果）之后哪种更好」。结果写到 复盘/体检.md。
同一份历史顺带跑规则实验（rules）：多种买法、卖法在不同情况下的表现，写到 复盘/规则.md。

不是组合回测：每个信号单独算一笔，不考虑资金够不够、同一天能买几只。
"""
from __future__ import annotations

import os
from datetime import datetime

import numpy as np
import pandas as pd

from . import bars, paths, patterns, rules, track
from .report import _pctv

KEYS = ['first', 'top', 'ladder', 'pullback', 'breakout', 'all']
TITLES = {'first': '首板次日', 'top': '最高板（龙头）', 'ladder': '连板（2 板及以上）',
          'pullback': '涨停后回调', 'breakout': '放量突破', 'all': '对照：主板随便买一只'}
SAMPLE_ALL = 0.03


def history(log=print) -> pd.DataFrame:
    log('读取 2019 年以来主板日线……')
    old = bars.seed('2019-01-01')
    new = bars.load()
    return pd.concat([old, new], ignore_index=True).drop_duplicates(['code', 'date'], ignore_index=True)


def load(log=print) -> pd.DataFrame:
    b = history(log)
    log(f'{len(b)} 行，{b["code"].nunique()} 只，{b["date"].min()} 到 {b["date"].max()}；计算形态……')
    return patterns.signals(patterns.features(b))


def run(f: pd.DataFrame, log=print, seed: int = 0) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    parts = []
    for key in KEYS:
        if key == 'all':
            pool = np.flatnonzero((f['n'] >= patterns.MIN_BARS).to_numpy())
            rows = np.sort(rng.choice(pool, int(len(pool) * SAMPLE_ALL), replace=False))
        else:
            rows = np.flatnonzero(f[key].to_numpy())
        log(f'  {TITLES[key]}：{len(rows)} 个信号')
        if not len(rows):
            continue
        res = patterns.outcomes(f, rows.tolist())
        res['list'] = key
        parts.append(res)
    t = pd.concat(parts, ignore_index=True)
    t['date'] = f['date'].to_numpy()[t['row']]
    t['code'] = f['code'].to_numpy()[t['row']]
    t['year'] = t['date'].str[:4]
    t['gap_label'] = track.gap_labels(t['gap'])
    return t


def _summary(t: pd.DataFrame, by: str | None) -> pd.DataFrame:
    s = track.summarize(t.assign(exit=t['exit'].fillna('待定')), by)
    med = (t[t['rule'].notna()].groupby(['list'] + ([by] if by else []))['rule'].median() * 100).round(2)
    s['median'] = [med.get(tuple(r[k] for k in ['list'] + ([by] if by else [])) if by else r['list'])
                   for _, r in s.iterrows()]
    return s


def render(t: pd.DataFrame, generated: datetime) -> str:
    total = _summary(t, None).set_index('list')
    years = _summary(t, 'year')
    gaps = _summary(t, 'gap_label')
    L = ['# 体检：四种买点的历史表现（沪深主板）', '',
         f"数据：{t['date'].min()} 到 {t['date'].max()} 的日线（BaoStock 起步，之后每天收盘追加）。"
         f" 生成于 {generated:%Y-%m-%d %H:%M}。", '',
         '买卖规则和每天给名单记账的一样：信号日的下一个市场交易日开盘买入，次日停牌或开盘涨停的不买。'
         '买入后的下一个交易日起，盘中跌到 -7% 止损；收盘涨停继续拿，否则收盘卖，买入后第 10 个交易日到期卖。'
         '收盘卖按收盘集合竞价的收盘价算。当天一字跌停或收盘封在跌停价，收盘卖不出，等以后第一个开盘高于跌停价的交易日按开盘价卖；'
         '还没等到就留空。第 2、3 天收盘卖两栏也一样。每笔扣 0.2% 成本。', '',
         '另见规则实验：尾盘买也按收盘集合竞价的收盘价估算；尾盘排涨停板不保证成交，只作事后对照。', '',
         f'买点由日线判断：收盘到涨停价就算涨停，上市不满 {patterns.MIN_BARS} 个交易日的不算。'
         '每天的首板、连板名单取自东财涨停池，和这里差几只：东财把少数收在涨停价的票算作炸板，名单也不看上市天数。', '',
         '## 1. 总表', '',
         '| 买点 | 信号数 | 买不进 | 买入当天收盘 | 第2天收盘卖 | 第3天收盘卖 | 按规则卖 | 中位数 | 赚钱比例 | 止损比例 |',
         '|---|---|---|---|---|---|---|---|---|---|']
    for key in KEYS:
        if key not in total.index:
            continue
        r = total.loc[key]
        L.append(f"| {TITLES[key]} | {int(r['n'])} | {r['blocked'] / r['n'] * 100:.0f}% | {_pctv(r['day1'])} | {_pctv(r['d2'])} "
                 f"| {_pctv(r['d3'])} | {_pctv(r['rule'])} | {_pctv(r['median'])} | {_pctv(r['win'], False)} "
                 f"| {_pctv(r['stop'], False)} |")
    L += ['', '「对照」是从所有主板股票里随机抽 3% 的交易日，用同样规则买卖。买点比对照好多少，才是这个买点本身的作用。',
          '', '## 2. 分年份（按规则卖的平均收益 / 赚钱比例）', '']
    ys = sorted(years['year'].unique())
    L += ['| 买点 | ' + ' | '.join(ys) + ' |', '|---|' + '---|' * len(ys)]
    for key in KEYS:
        part = years[years['list'] == key].set_index('year')
        cells = [f"{_pctv(part.loc[y, 'rule'])} / {_pctv(part.loc[y, 'win'], False)}" if y in part.index else '—'
                 for y in ys]
        L.append(f'| {TITLES[key]} | ' + ' | '.join(cells) + ' |')
    L += ['', '## 3. 次日开盘高低（就是集合竞价结果）之后的表现', '',
          track.GAP_TEXT + '（开盘直接涨停的算买不进）。', '',
          '| 买点 | ' + ' | '.join(track.GAP_ORDER) + ' |', '|---|' + '---|' * len(track.GAP_ORDER)]
    for key in KEYS:
        part = gaps[gaps['list'] == key].set_index('gap_label')
        cells = [f"{_pctv(part.loc[g, 'rule'])} / {_pctv(part.loc[g, 'win'], False)}"
                 f"（{int(part.loc[g, 'done'])}笔，{int(part.loc[g, 'days'])}天）"
                 if g in part.index and part.loc[g, 'done'] else '—' for g in track.GAP_ORDER]
        L.append(f'| {TITLES[key]} | ' + ' | '.join(cells) + ' |')
    L += ['', '每格是「按规则卖的平均收益 / 赚钱比例（笔数，分布在几个交易日）」。'
          '天数很少而笔数很多的格子，是少数几天信号扎堆，结果主要由那几天的行情决定'
          '（例如 2024-09-30 国庆前一天大量股票放量突破，节后高开后大跌）。', '',
          '## 4. 这份结果的局限', '',
          '- 开盘价买入是理想成交；热门股开盘几秒内价格变化很大，实际成交会差一些。',
          '- 没有历史 ST 名单，排除不了 ST 股。主板 ST 股从 2026-07 起也按 10% 涨跌（从行情推断），'
          '之后的 ST 涨停会被算成首板、连板（按现在的 ST 名单数，占全部信号不到 1%）；在那之前按 5%，'
          '可能混进「放量突破」和「对照」。',
          '- 起步数据只有现在还在交易的股票，已退市的一只都没有，所以结果会偏乐观（幸存者偏差），偏多少没算。',
          '- 每个信号单独算，不是账户收益；同一天信号很多时，实际只能买其中几只。',
          '- 「上午/下午资金」没有历史数据，没法在这里检验，只能从现在起每天积累（见每日复盘最后一节）。']
    return '\n'.join(L) + '\n'


def main(log=print) -> str:
    f = load(log)
    t = run(f, log)
    out = paths.DATA / 'checkup_trades.csv.gz'
    t.drop(columns='row').to_csv(out, index=False, compression='gzip')
    total = _summary(t, None)[['list', 'n', 'done', 'rule', 'win']]
    tmp = paths.DATA / 'checkup_total.csv.tmp'
    total.to_csv(tmp, index=False, encoding='utf-8-sig')
    os.replace(tmp, paths.DATA / 'checkup_total.csv')
    text = render(t, datetime.now())
    paths.REPORTS.mkdir(parents=True, exist_ok=True)
    (paths.REPORTS / '体检.md').write_text(text, encoding='utf-8')
    log(f'体检完成：{paths.REPORTS / "体检.md"}')
    log(f'规则实验：{len(rules.ENTRIES)} 种买法 × {len(rules.EXITS)} 种卖法 × {len(rules.STOPS)} 档止损……')
    result = rules.run(f, log)
    log('按信号日均线走势分组：默认记账和三种偏弱日做法……')
    rules.save(result, (f['date'].min(), f['date'].max()), log, study=rules.trend_study(f, t))
    return text
