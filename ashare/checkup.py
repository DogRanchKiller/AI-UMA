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

from . import bars, frozen, paths, patterns, regime, rules, theme_study, track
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
    ok = (f.n >= patterns.MIN_BARS) & regime.known_names_ok(f)
    masks = regime.setup_masks(f, ok)
    parts = []
    for key in KEYS:
        if key == 'all':
            pool = np.flatnonzero(ok)
            rows = np.sort(rng.choice(pool, int(len(pool) * SAMPLE_ALL), replace=False))
        else:
            rows = np.flatnonzero(masks[key])
        log(f'  {TITLES[key]}：{len(rows)} 个信号')
        if not len(rows):
            continue
        res = patterns.outcomes(f, rows.tolist())
        res['list'] = key
        parts.append(res)
    t = pd.concat(parts, ignore_index=True)
    # 止损那天收盘封在跌停价：按止损价卖出是理想成交，那天实际可能卖不掉（模拟账户 A1 按待卖处理）
    # 开盘就已经在止损线下面的，是按开盘价卖（A1 也是开盘止损），不算这一类
    stopped = t['exit'].eq('止损') & t['hold'].notna()
    exit_row = (t['row'] + 1 + t['hold'].fillna(0)).astype(int).clip(upper=len(f) - 1)
    buy_row = (t['row'] + 1).clip(upper=len(f) - 1)
    o = f['o'].to_numpy()
    same = f['code'].to_numpy()[exit_row] == f['code'].to_numpy()[t['row']]
    t['stop_open'] = stopped & same & (o[exit_row] <= o[buy_row] * (1 + patterns.STOP) * (1 + 1e-9))
    t['stop_dt'] = stopped & same & ~t['stop_open'] & f['dt'].to_numpy()[exit_row]
    t['date'] = f['date'].to_numpy()[t['row']]
    t['code'] = f['code'].to_numpy()[t['row']]
    t['year'] = t['date'].str[:4]
    t['gap_label'] = track.gap_labels(t['gap'])
    return t


def _summary(t: pd.DataFrame, by: str | None) -> pd.DataFrame:
    s = track.summarize(t.assign(exit=t['exit'].fillna('待定')), by)
    settled = t[t.buy.eq(1) & t['rule'].notna() & t.exit.ne('没有该日行情')]
    med = (settled.groupby(['list'] + ([by] if by else []))['rule'].median() * 100).round(2)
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
         '收盘卖按收盘集合竞价的收盘价算；「收盘涨停继续拿，否则收盘卖」要等收盘才知道封没封住，按同一个收盘价卖是事后判定的理想成交。'
         '当天一字跌停或收盘封在跌停价，收盘卖不出，等以后第一个开盘高于跌停价的交易日按开盘价卖；'
         '还没等到就留空。第 2、3 天收盘卖两栏也一样。2026-12-06 起每笔成本从 0.2% 改为 0.3%；'
         '「买入当天收盘」是买入那天收盘时的浮动盈亏，没扣成本。', '',
         '另见规则实验：尾盘买也按收盘集合竞价的收盘价估算；尾盘排涨停板不保证成交，只作事后对照。', '',
         f'买点由日线判断：收盘到涨停价就算涨停，上市不满 {patterns.MIN_BARS} 个交易日的不算。'
          '每日首板、连板优先取存档涨停池，不限上市满 30 日。部分收在涨停价的股票在存档中属于炸板，两个口径会有差异。', '',
          '## 同一天，名单与随机对照相差多少', '',
          '次日开盘买、按规则卖。只比较双方都有已结算交易的信号日，先各算当天每笔的平均收益，再给每天相同权重。差值为名单减对照，单位为百分点。', '',
          '| 名单 | 可比天数 | 名单均值 | 对照均值 | 差值（百分点） |', '|---|---|---|---|---|']
    settled = t[t.buy.eq(1) & t['rule'].notna() & t.exit.ne('没有该日行情')]
    daily = settled.groupby(['date', 'list'])['rule'].mean().unstack().reindex(columns=KEYS)
    for key in KEYS:
        if key == 'all' or key not in total.index:
            continue
        pair = daily[[key, 'all']].dropna() * 100
        diff = (pair[key] - pair['all']).mean()
        delta = f'{diff:+.2f}' if len(pair) else '—'
        L.append(f'| {TITLES[key]} | {len(pair)} | {_pctv(pair[key].mean())} | {_pctv(pair["all"].mean())} | {delta} |')
    L += ['', '对照从符合条件的主板个股交易日中随机抽取 3%。相对对照领先，仍可能亏损；差值没有检验统计显著性。', '',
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
    if 'stop_dt' in t:
        stops = t[t['exit'].eq('止损')]
        has_open = 'stop_open' in t
        parts = [f"{TITLES[k]} {int(g['stop_dt'].sum())}/{len(g)}"
                 + (f"（另有开盘就在线下的 {int(g['stop_open'].sum())} 笔）" if has_open else '') for k in KEYS
                 if len(g := stops[stops['list'].eq(k)]) and g['stop_dt'].any()]
        if parts:
            L += ['', '止损笔里，开盘还在止损线上面、盘中跌到 -7% 以后收盘又封在跌停价的有几笔：' + '、'.join(parts) + '。'
                  '这类按止损价算卖出，但那天封死在跌停时实际可能卖不掉、要等到以后开盘才卖，所以这部分结果偏乐观；'
                  '日线看不出盘中先后和排队，不知道真实能不能卖。模拟账户 A1 对盘中触发、收盘封跌停的按「待卖」处理。'
                  '开盘就已经在止损线下面的，这里和 A1 一样按开盘价卖，不在这一类里。']
    L += ['', '「对照」从符合条件的主板个股交易日中随机抽取 3%，按相同规则买卖。两组收益各按成交笔数平均，信号日期和每天的笔数不同；均值差不能归因于买点。',
          '', '## 2. 分年份（按规则卖的平均收益 / 赚钱比例）', '']
    ys = sorted(years['year'].unique())
    L += ['| 买点 | ' + ' | '.join(ys) + ' |', '|---|' + '---|' * len(ys)]
    for key in KEYS:
        part = years[years['list'] == key].set_index('year')
        cells = [f"{_pctv(part.loc[y, 'rule'])} / {_pctv(part.loc[y, 'win'], False)}" if y in part.index else '—'
                 for y in ys]
        L.append(f'| {TITLES[key]} | ' + ' | '.join(cells) + ' |')
    L += ['', '## 3. 次日开盘高低（就是集合竞价结果）之后的表现', '',
          track.GAP_TEXT + '（开盘直接涨停的算买不进）。这里是开盘买，单子要在竞价前挂，按最终竞价涨幅分组只是事后归组，'
          '不能当成看到竞价结果再下单的条件。', '',
          '| 买点 | ' + ' | '.join(track.GAP_ORDER) + ' |', '|---|' + '---|' * len(track.GAP_ORDER)]
    for key in KEYS:
        part = gaps[gaps['list'] == key].set_index('gap_label')
        days = settled[settled['list'].eq(key)].groupby('gap_label').date.nunique()
        cells = [f"{_pctv(part.loc[g, 'rule'])} / {_pctv(part.loc[g, 'win'], False)}"
                 f"（{int(part.loc[g, 'done'])}笔，{int(days[g])}天）"
                 if g in part.index and part.loc[g, 'done'] else '—' for g in track.GAP_ORDER]
        L.append(f'| {TITLES[key]} | ' + ' | '.join(cells) + ' |')
    L += ['', '每格是「按规则卖的平均收益 / 赚钱比例（笔数，分布在几个交易日）」。'
          '天数很少而笔数很多的格子，是少数几天信号扎堆，结果主要由那几天的行情决定'
          '（例如 2024-09-30 国庆前一天大量股票放量突破，节后高开后大跌）。', '',
          '## 4. 这份结果的局限', '',
          '- 开盘价买入是理想成交；热门股开盘几秒内价格变化很大，实际成交会差一些。',
          '- 有当日名称存档的交易日，名单和随机对照都按当日名称去 ST。没有存档的日子仍可能混入当时的 ST。',
          '- 起步数据只有现在还在交易的股票，已退市的一只都没有，所以结果会偏乐观（幸存者偏差），偏多少没算。',
          '- 每个信号单独算，不是账户收益；同一天信号很多时，实际只能买其中几只。',
          '- 「上午/下午资金」没有足够的同口径全期数据，本实验未检验；已存日期见「历史」的数据链路。']
    return '\n'.join(L) + '\n'


def main(log=print) -> str:
    regime.cleanup()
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
    costs = []
    result = rules.run(f, log, costs=costs)
    log('按信号日均线走势分组：默认记账和三种偏弱日做法……')
    sensitivity = rules.cost_table(costs) + '\n' + top_counts(f, t, result)
    text += '\n' + sensitivity
    (paths.REPORTS / '体检.md').write_text(text, encoding='utf-8')
    rule_text = rules.save(result, (f['date'].min(), f['date'].max()), log, study=rules.trend_study(f, t))
    (paths.REPORTS / '规则.md').write_text(rule_text + '\n' + sensitivity + '\n' + theme_study.section(f), encoding='utf-8')
    regime.rebuild(f, log)
    frozen.write_section(frozen.freeze(result, f.date.max()))
    return text


def top_counts(f, ledger, result):
    lines = ['## 每天只取名单前几只', '', '先按信号日收盘排序，再判断是否成交，未触发不递补。有存档按当天名单顺序；早期缺当日行业热度和首封时间，首板以成交额降序近似，连板和最高板先按板数降序、再按成交额。回调按距涨停天数和回撤，突破按成交额，并列按代码。', '',
             '| 名单 / 做法 | 前几只 | 结算日 | 结算笔 | 按天平均 | 按笔平均 |', '|---|---:|---:|---:|---:|---:|']
    saved = []
    archive_days = set()
    for path in paths.DAILY.glob('????-??-??/picks.csv'):
        archive_days.add(path.parent.name)
        part = pd.read_csv(path).assign(date=path.parent.name)
        ladder = part[part['list'] == 'ladder']
        if not ladder.empty:
            top = ladder[ladder.boards == ladder.boards.max()].assign(list='top')
            part = pd.concat([part, top], ignore_index=True)
        part['rank'] = part.groupby('list').cumcount()+1
        saved.append(part.loc[part['rank'] <= 3, ['date','list','code','rank']])
    archive = pd.concat(saved, ignore_index=True) if saved else pd.DataFrame()
    if not archive.empty:
        rows = f.loc[f.date.isin(archive_days), ['date','code']].rename_axis('row').reset_index()
        archive = archive.merge(rows, on=['date','code'])  # 缺行情不成交，保留其余原始名次。
        if not archive.empty:
            outcomes = patterns.outcomes(f, archive.row.unique().tolist())
            archive = archive.merge(outcomes[['row','rule','gap']], on='row')
            archive['gap_label'] = track.gap_labels(archive.gap)
            archive['boards'] = f.boards.to_numpy()[archive.row]
    moods = rules.day_moods(f)
    for setup in rules.SETUPS:
        trades = ledger[(ledger['list'] == setup) & ~ledger.date.isin(archive_days)].copy()
        x = f.loc[trades.row, ['since_zt','boards','amount','c','cmax6']].set_axis(trades.index)
        trades = trades.join(x).assign(drawdown=x.c/x.cmax6-1)
        sort = {'pullback':['since_zt','drawdown'],'breakout':['amount'],'first':['amount']}.get(setup,['boards','amount'])
        trades = trades.sort_values([*sort,'code'], ascending=[*[setup=='pullback']*len(sort),True])
        trades['rank'] = trades.groupby('date').cumcount()+1
        if not archive.empty:
            trades = pd.concat([trades, archive[archive['list'] == setup]], ignore_index=True)
        candidates = result[result.stable & result.setup.eq(setup)].to_dict('records')
        candidates.insert(0, dict(entry='open',exit='weak',stop=-.07,cond='全部',kind='all',sure=True))
        for r in candidates:
            part = trades[trades['rank'] <= 3].copy()
            if r['kind']=='mood':
                part = part[part.date.map(moods) == r['cond']]
            elif r['kind']=='gap':
                part = part[part.gap_label == r['cond']]
            elif r['kind']=='boards':
                part = part[part.boards.clip(upper=4) == int(r['cond'][0])]
            case = r['entry'],r['exit'],r['stop']
            if case != rules.CURRENT and len(part):
                m = rules.forward(f, part.row)
                b, px = rules.buy(m,case[0]); part['rule'], _ = rules.sell(m,b,px,*case[1:])
            for n in (1,3):
                sub = part[(part['rank']<=n) & part.rule.notna()]
                daily = sub.groupby('date').rule.mean()
                lines.append(f"| {rules.TITLES[setup]}·{r['cond']}，{rules.name(r)} | {n} | {len(daily)} | {len(sub)} | {rules._p(daily.mean()*100)} | {rules._p(sub.rule.mean()*100)} |")
    return '\n'.join(lines)+'\n'
