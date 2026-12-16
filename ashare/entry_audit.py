"""只读本地主板日线，逐股重建体检四类信号，按同日全主板拆解收益。"""
from __future__ import annotations

import argparse
import json

import numpy as np
import pandas as pd

from . import checkup, paths, patterns, regime


END = '2026-12-11'
OUT = paths.DATA / 'research' / 'long-audit' / 'entries'
KEYS = list(patterns.PATTERNS)


def evaluate(f, ok):
    """同一笔结果用于基准和信号。调用方按股票分块，保留完整市场日历。"""
    outcomes = patterns.outcomes(f, np.flatnonzero(ok).tolist()).set_index('row')
    outcomes['date'] = f.date
    done = outcomes.rule.notna()
    outcomes['blocked'] = outcomes.buy.eq(0)
    outcomes['cash'] = outcomes.rule.mask(outcomes.blocked, 0.)
    outcomes['intraday'] = outcomes.day1.where(done)
    market = outcomes.groupby('date').agg(
        eligible=('buy', 'size'), blocked=('blocked', 'sum'), settled=('rule', 'count'),
        net_sum=('rule', 'sum'), intraday_sum=('intraday', 'sum'))

    # top 属于连板子集。分块不计算全市场最高板，也不把它重复计作第五类。
    hits = f.loc[ok, KEYS].rename_axis('row').reset_index().melt(
        id_vars='row', var_name='setup', value_name='hit')
    hits = hits.loc[hits.hit, ['row', 'setup']].join(outcomes, on='row')
    hits['code'] = f.code.to_numpy()[hits.row]
    dates = f.date.to_numpy()
    bought = hits.buy.eq(1)
    hits.loc[bought, 'buy_date'] = dates[hits.loc[bought, 'row'] + 1]
    settled = hits.rule.notna()
    entry = hits.loc[settled, 'row'].to_numpy() + 1
    exit_row = entry + hits.loc[settled, 'hold'].to_numpy(int)
    hits.loc[settled, 'exit_date'] = dates[exit_row]
    opens = f.o.to_numpy()
    stopped = hits.loc[settled, 'exit'].eq('止损').to_numpy()
    open_stop = stopped & (opens[exit_row] <= opens[entry] * (1 + patterns.STOP) * (1 + 1e-9))
    hits.loc[settled, 'stop_open'] = open_stop
    hits.loc[settled, 'stop_dt'] = stopped & ~open_stop & f.dt.to_numpy()[exit_row]
    hits['gross'] = hits.rule + patterns.COST
    hits['after_close'] = hits.gross - hits.intraday
    return market, hits.drop(columns=['row', 'd2', 'd3', 'day1'])


def extend_history(frame, root):
    from .archive_identity import BAR_COLUMNS

    extra = pd.read_csv(root / 'extra_bars.csv.gz')
    if set(extra.code) & set(frame.code) or extra.duplicated(['date', 'code']).any():
        raise ValueError('增补日线与原库或自身重复')
    # 这两只股票在原库只从 2026-05-06 起有记录，保留本机行情，用重叠日核对接缝。
    source = pd.read_csv(root / 'prefix_bao.csv.gz').sort_values(['code', 'date'], ignore_index=True)
    if (source.duplicated(['code', 'date']).any() or not np.isfinite(source[BAR_COLUMNS[2:]]).all().all()
            or not source[BAR_COLUMNS[2:]].gt(0).all().all()):
        raise ValueError('前段行情重复或字段无效')
    parts = [frame, extra]
    for code, group in source.groupby('code'):
        first = frame.loc[frame.code.eq(code)].sort_values('date').iloc[0]
        anchor = group.iloc[-1]
        if (first.date != anchor.date or first.close != anchor.close or first.preclose != anchor.preclose
                or group.close.iloc[-2] != first.preclose):
            raise ValueError(f'{code} 前段日线无法接续')
        factors = (group.close.shift() / group.preclose).fillna(1.).cumprod()
        parts.append(group.assign(adj=factors * (first.adj / factors.iloc[-1])).iloc[:-1])
    dates = frame.date.unique()
    if set(source.code) != {'sh600185', 'sh600567'} or not source.date.isin(dates).all() or not extra.date.isin(dates).all():
        raise ValueError('增补日线代码或日期不符')
    return pd.concat(parts, ignore_index=True).sort_values(['code', 'date'], ignore_index=True)


def enrich(frame, mode):
    root = paths.DATA / 'research' / 'long-audit' / 'identity'
    if mode == 'extended':
        frame = extend_history(frame, root)
    identity = pd.read_csv(root / 'identity.csv.gz', dtype={'st':'Int8'})
    frame = frame.merge(identity, how='left', on=['date', 'code'], validate='1:1')
    return frame.sort_values(['code', 'date'], ignore_index=True)


def rebuild(mode='original'):
    b = checkup.history()
    b = b.loc[b.date.between('2019-01-01', END)]
    if mode != 'original':
        b = enrich(b, mode)
    days = sorted(b.date.unique())
    if days[-1] != END:
        raise ValueError(f'行情只到 {days[-1]}')
    names = sorted(p.parent.name for p in paths.DAILY.glob('????-??-??/market.csv')
                   if p.parent.name in days)
    # 已存日期只查一次全市场名称，和体检使用同一筛选函数。
    known = b.date.isin(names)
    b['name_ok'] = True
    b.loc[known, 'name_ok'] = regime.known_names_ok(b.loc[known, ['code', 'date']])
    meta = dict(start=days[0], end=days[-1], market_days=len(days), stocks=b.code.nunique(),
                bars=len(b), name_days=names, name_exclusions=int((~b.name_ok).sum()), cost=patterns.COST, mode=mode)
    if mode != 'original':
        meta.update(st_rows=int(b.st.eq(1).sum()), unknown=int(b.st.isna().sum()))
        b['name_ok'] &= b.st.eq(0).fillna(False).astype(bool)
    markets, trades = [], []
    # 整只股票放在同一块，保留跨年特征、除权链和跌停顺延，避免建立全市场宽表。
    for _, block in b.groupby(b.groupby('code', sort=True).ngroup() % 50):
        if sorted(block.date.unique()) != days:
            raise ValueError('分块缺少市场交易日，无法按全市场日历确认次日停牌')
        f = patterns.signals(patterns.features(block))
        market, hits = evaluate(f, f.name_ok & (f.n >= patterns.MIN_BARS))
        markets.append(market)
        trades.append(hits)
    base = pd.concat(markets).groupby(level=0).sum()
    n = base.settled.replace(0, np.nan)
    base['net'] = base.net_sum / n
    base['intraday'] = base.intraday_sum / n
    base['cash'] = base.net_sum / (base.settled + base.blocked).replace(0, np.nan)
    return meta, base, pd.concat(trades, ignore_index=True).sort_values(['date', 'setup', 'code'])


def compare_archive(t):
    files = sorted(p for p in paths.DAILY.glob('????-??-??/picks.csv') if p.parent.name <= END)
    keys = ['date', 'setup', 'code']
    saved = pd.concat([pd.read_csv(p, usecols=['list', 'code']).assign(date=p.parent.name)
                       for p in files], ignore_index=True).rename(columns={'list': 'setup'})
    rebuilt = t.loc[t.date.isin([p.parent.name for p in files]), keys]
    comparison = saved.merge(rebuilt, how='outer', on=keys, indicator='origin', validate='1:1')
    comparison['origin'] = comparison.origin.cat.rename_categories(
        {'left_only': 'archive_only', 'right_only': 'rebuilt_only'})
    return comparison


def export_ledger(mode='original'):
    meta, base, t = rebuild(mode)
    archive = compare_archive(t)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / 'coverage.json').write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding='utf-8')
    base.to_csv(OUT / 'benchmark.csv')
    t.to_csv(OUT / 'trades.csv.gz', index=False, compression={'method': 'gzip', 'compresslevel': 1})
    archive.to_csv(OUT / 'archive.csv', index=False)
    return meta, base, t, archive


def summarize(base, t):
    daily = t.groupby(['setup', 'date']).agg(signals=('rule', 'size'), settled=('rule', 'count'),
        net=('rule', 'mean'), intraday=('intraday', 'mean'), cash=('cash', 'mean')).reset_index()
    daily = daily.join(base[['net', 'intraday', 'cash']].add_prefix('base_'), on='date')
    daily['excess'] = daily.net - daily.base_net
    daily['intraday_excess'] = daily.intraday - daily.base_intraday
    daily['cash_excess'] = daily.cash - daily.base_cash
    # 每次剔除一个信号日，检查按笔结果是否集中在同一天。
    daily['net_sum'] = daily.net.fillna(0) * daily.settled
    total = daily.groupby('setup')[['net_sum', 'settled']].transform('sum')
    daily['net_without_day'] = (total.net_sum - daily.net_sum) / (total.settled - daily.settled).replace(0, np.nan)
    rows = []
    for key in KEYS:
        group = t[t.setup.eq(key)]
        dates = daily[daily.setup.eq(key)]
        for year in ['all', *sorted(group.date.str[:4].unique())]:
            g = group if year == 'all' else group[group.date.str.startswith(year)]
            days = dates if year == 'all' else dates[dates.date.str.startswith(year)]
            pair = days.dropna(subset=['excess'])
            done = g[g.rule.notna()]
            stop = done.exit.eq('止损')
            cap = g.blocked & g.gap.notna()
            rows.append(dict(setup=key, year=year, signals=len(g), signal_days=len(days),
                first_signal=g.date.min(), last_signal=g.date.max(), last_settled=done.date.max(),
                no_open=int((g.blocked & g.gap.isna()).sum()), cap=int(cap.sum()),
                one_word=int(g.exit.str.startswith('一字').sum()), cap_gap=g.loc[cap, 'gap'].mean(),
                unknown_buy=int(g.buy.isna().sum()), pending=int((g.buy.eq(1) & g.rule.isna()).sum()),
                settled=len(done), gap=done.gap.mean(), intraday=done.intraday.mean(),
                after_close=done.after_close.mean(), gross=done.gross.mean(), fee=patterns.COST,
                net=done.rule.mean(), cash=g.cash.mean(), stops=int(stop.sum()),
                stop_open=int(done.stop_open.sum()), stop_dt=int(done.stop_dt.sum()),
                delay=int(done.exit.str.contains('顺延').sum()), stop_net=done.loc[stop, 'rule'].mean(),
                other_net=done.loc[~stop, 'rule'].mean(), stop_contribution=done.rule.where(stop, 0).mean(),
                other_contribution=done.rule.where(~stop, 0).mean(), paired=len(pair),
                daily_net=pair.net.mean(), daily_base=pair.base_net.mean(), excess=pair.excess.mean(),
                intraday_excess=pair.intraday_excess.mean(), cash_days=days.cash_excess.count(),
                cash_excess=days.cash_excess.mean()))
    return pd.DataFrame(rows), daily


def render(meta, base, t, archive, summary, daily):
    names = patterns.PATTERNS
    totals = summary[summary.year.eq('all')].set_index('setup')
    years = summary[summary.year.ne('all')]
    counts = pd.crosstab(archive.setup, archive.origin).reindex(
        index=KEYS, columns=['both', 'archive_only', 'rebuilt_only'], fill_value=0)
    first, ladder, pullback, breakout = (totals.loc[k] for k in KEYS)
    breaks = t[t.setup.eq('breakout') & t.rule.notna()]
    crowded = breaks.date.value_counts().idxmax()
    cluster = breaks[breaks.date.eq(crowded)]
    rest = breaks[breaks.date.ne(crowded)]
    lines = ['# 四类买点的收益从哪里来', '',
        f"{meta['start']} 至 {meta['end']}，{meta['market_days']:,} 个市场日，"
        f"{meta['stocks']:,} 只沪深主板股票，{meta['bars']:,} 行日线。"
        f"信号从 {t.date.min()} 到 {t.date.max()}，最后有结算结果的信号日为 {t.loc[t.rule.notna(), 'date'].max()}。"
        f"四类共 {len(t):,} 个重建信号，{t.rule.count():,} 笔已结算。", '',
        f"**按笔净均值最高的是{names[totals.net.idxmax()]}，每笔 {totals.net.max():+.3%}。**", '',
        f'- 首板和连板的跳空发生在买入前。开盘买入后，首板当天平均回落 {abs(first.intraday):.3%}。'
        f'连板从买入日收盘到退出又损失买价的 {abs(ladder.after_close):.3%}，占持仓毛亏损的 {ladder.after_close/ladder.gross:.1%}。'
        f'连板有 {ladder.cap/ladder.signals:.1%} 的信号遇到次日开盘涨停，无法按规则买入。',
        f'- 回调每笔毛收益 {pullback.gross:+.3%}，往返成本 {pullback.fee:.2%}。按天相对同日主板 {pullback.excess*100:+.3f} 个百分点，'
        f'从买入日收盘到退出的相对贡献为 {(pullback.excess-pullback.intraday_excess)*100:+.3f} 个百分点。',
        f'- 突破的按笔均值受集中交易影响很大。结算最密集的信号日是 {crowded}，{len(cluster):,} 笔在 {cluster.buy_date.min()} 开盘买入，'
        f'买前跳空 {cluster.gap.mean():+.2%}，买入当日 {cluster.intraday.mean():+.2%}，最终净收益 {cluster.rule.mean():+.2%}。'
        f'仅剔除这个信号日，按笔净收益从 {breakout.net:+.3%} 变为 {rest.rule.mean():+.3%}。这只是敏感性检查，主表保留该日。', '',
        '## 开盘前和持仓期分开看', '',
        '| 买点 | 已结算 | 买前跳空 | 买入当日 | 收盘后至退出 | 持仓毛收益 | 往返费用 | 净收益 |',
        '|---|---:|---:|---:|---:|---:|---:|---:|']
    for k, r in totals.iterrows():
        lines.append(f'| {names[k]} | {r.settled:,} | {r.gap:+.3%} | {r.intraday:+.3%} | '
                     f'{r.after_close:+.3%} | {r.gross:+.3%} | {-r.fee:.3%} | {r.net:+.3%} |')
    lines += ['', '每列取相同已结算样本，逐笔等权。跳空是信号收盘到次日开盘的复权涨跌，开盘买入拿不到这段。'
              '买入当天只能看浮盈。后段按（退出价 − 买入日收盘价）÷ 买价计，两段相加等于毛收益，再减往返费用。', '',
              '## 成交与退出', '',
              '| 买点 | 信号 | 次日缺行情 | 开盘涨停（含一字） | 其中一字 | 未到买日 | 已买未结 | 未买留现金均值 |',
              '|---|---:|---:|---:|---:|---:|---:|---:|']
    for k, r in totals.iterrows():
        lines.append(f'| {names[k]} | {r.signals:,} | {r.no_open} | {r.cap:,} | {r.one_word:,} | '
                     f'{r.unknown_buy} | {r.pending} | {r.cash:+.3%} |')
    lines += ['', '分母为已结算加明确未买。次日没有该股成交行按停牌处理，可能含缺数。开盘涨停即使后来打开也不买。'
              '两类均按现金零收益计，未到买日或已买未结从分母剔除。', '',
              '| 买点 | 止损笔数（占比） | 开盘已破线 | 盘中止损后收跌停 | 跌停顺延卖出 | 止损贡献 | 其余贡献 |',
              '|---|---:|---:|---:|---:|---:|---:|']
    for k, r in totals.iterrows():
        lines.append(f'| {names[k]} | {r.stops:,}（{r.stops/r.settled:.1%}） | {r.stop_open:,} | '
                     f'{r.stop_dt:,} | {r.delay} | {r.stop_contribution:+.3%} | {r.other_contribution:+.3%} |')
    lines += ['', '两项贡献均用全体已结算笔数作分母，合计等于净收益。分组按退出结果事后划分，不能据此推断取消止损会改善收益。', '',
              '## 同一天能否跑赢主板', '',
              f'对照取全部合格主板股，包含名单股，合计 {base.eligible.sum():,} 股次，结算 {base.settled.sum():,} 笔。'
              '双方用同一买卖规则与费率。各自先算信号日内均值，再将双方都已结算的日期等权，差值为买点减主板，单位为百分点。'
              '留现金差单独按双方有已结算或明确未买的日期配对。', '',
              '| 买点 | 配对日 | 买点净收益 | 主板净收益 | 差 | 其中买入日差 | 其中后段差 | 留现金差 | 领先年份 |',
              '|---|---:|---:|---:|---:|---:|---:|---:|---:|']
    for k, r in totals.iterrows():
        annual = years[years.setup.eq(k)]
        lines.append(f'| {names[k]} | {r.paired:,} | {r.daily_net:+.3%} | {r.daily_base:+.3%} | '
                     f'{100*r.excess:+.3f} | {100*r.intraday_excess:+.3f} | {100*(r.excess-r.intraday_excess):+.3f} | '
                     f'{100*r.cash_excess:+.3f} | {annual.excess.gt(0).sum()}/{len(annual)} |')
    lines += ['', '### 换一批月份还领先吗', '',
              '每月先把可配对信号日等权平均，再按月等权有放回抽样 10,000 次。下表列第 2.5 与 97.5 百分位。'
              '整月抽样保留月内信号聚集，未处理跨月相关或多重比较。后两列按天等权，按 2023 年切分历史，单位为百分点。', '',
              '|买点|月数|净均值区间|相对主板区间（百分点）|2019–22 相对主板|2023 起相对主板|',
              '|---|---:|---:|---:|---:|---:|']
    for key, group in daily.dropna(subset=['net', 'excess']).groupby('setup'):
        monthly = group.groupby(group.date.str[:7])[['net', 'excess']].mean().to_numpy()
        indices = np.random.default_rng(20261211).integers(0, len(monthly), size=(10000, len(monthly)))
        low, high = np.quantile(monthly[indices].mean(axis=1), [.025, .975], axis=0)
        early = group.loc[group.date < '2023', 'excess'].mean()
        late = group.loc[group.date >= '2023', 'excess'].mean()
        lines.append(f'|{patterns.PATTERNS[key]}|{len(monthly)}|{low[0]:+.3%} 至 {high[0]:+.3%}|'
                     f'{low[1]*100:+.3f} 至 {high[1]*100:+.3f}|{early*100:+.3f}|{late*100:+.3f}|')
    lines += ['', '### 按信号年拆开', '', '每格依次为配对天数、按天净收益、较同日主板差（百分点）。2026 年截至样本末日。', '',
              '| 年份 | ' + ' | '.join(names.values()) + ' |', '|---|---:|---:|---:|---:|']
    for year, group in years.groupby('year'):
        cells = [f'{r.paired} / {r.daily_net:+.2%} / {r.excess*100:+.2f}' for r in group.itertuples()]
        lines.append(f'| {year} | ' + ' | '.join(cells) + ' |')
    lines += ['', '## 重建与原存名单', '',
              f'逐日核对 {archive.date.min()} 至 {archive.date.max()} 的 {archive.date.nunique()} 份 picks.csv，按日期、买点、代码匹配。'
              '存档包括历史补建，无法证明当时已发出。上表全部用日线重建，未用存档替换。', '',
              '| 买点 | 双方都有 | 仅原存 | 仅重建 |', '|---|---:|---:|---:|']
    for k in KEYS:
        lines.append(f'| {names[k]} | {counts.at[k, "both"]} | {counts.at[k, "archive_only"]} | {counts.at[k, "rebuilt_only"]} |')
    if meta['mode'] != 'original':
        lines += ['', f"按 GitHub 镜像的逐日 isST 核对，在信号日对两组同时排除 ST 及身份未知。全部日线中 ST {meta['st_rows']:,} 行、未知 {meta['unknown']:,} 行。"
                  '上游可能把原始空标记写成 0。退市整理、持有中变为 ST 以及非标准涨跌幅仍未完整还原。',
                  '已追加整只缺失的股票和两只现有股票缺少的早期行情。' if meta['mode'] == 'extended' else '本组使用原库行情。']
    lines += ['', '日线取 checkup.history，起步与追加重叠时沿用起步记录。以 patterns.features、signals 重建满 30 个成交日的首板、连续至少两板、涨停后缩量回调、放量突破。'
              '最高板已包含在连板内。同一股各信号独立计算。首板和连板用日线收在涨停价判断，原存优先用涨停池，上市天数限制也可能不同。', '',
              f"只有 {len(meta['name_days'])} 天有市场名称快照（{meta['name_days'][0]} 至 {meta['name_days'][-1]}），"
              f"按体检规则对信号与对照同时过滤已知不合格名称，共排除 {meta['name_exclusions']:,} 行。"
              '未用最新名称倒推。行情缺失和退市时未结算的交易仍会影响结果。', '',
              '原函数 patterns.outcomes 用不复权昨收判涨跌停，跨日收益、止损用后复权价格。次一市场日开盘买，买入后下一成交日起可卖。'
              '触及 −7% 止损，开盘已破线按更低开盘价。否则涨停续持，到买后第 10 个成交日或不再涨停收盘卖。'
              '一字跌停或收盘卖遇跌停顺延到首个开盘高于跌停价的成交日。非一字盘中止损后收跌停仍假定止损成交，收盘判定并按收盘价卖也偏理想。', '',
              '上一轮 lens_methods 的九条路径用近期原存四榜、14 个配对日、每笔两万元整手和逐项费用。本次扩展四类信号的原体检规则，'
              '用固定往返成本、每笔独立计算。跨日持仓重叠，不能当作账户收益或九条路径的多年验证。历史已看过，年度对照未检验统计显著性。', '',
              '## 复算', '', '在项目根目录用 PowerShell 执行', '', '```powershell',
              '& "$env:LOCALAPPDATA\\Programs\\Python\\Python312\\python.exe" -B -X utf8 -m ashare.entry_audit --mode ' + meta['mode'], '```', '',
              '同目录 `coverage.json` 记录数据范围，`trades.csv.gz` 为逐笔重建，'
              '`archive.csv` 为存档核对，`benchmark.csv` 为主板日汇总，`daily.csv` 为逐日配对，`summary.csv` 为全期和逐年统计。'
              '收益和差值均存小数，空值表示尚无结果。']
    return '\n'.join(lines) + '\n'


def report(meta, base, t, archive):
    summary, daily = summarize(base, t)
    text = render(meta, base, t, archive, summary, daily)
    summary.to_csv(OUT / 'summary.csv', index=False)
    daily.to_csv(OUT / 'daily.csv', index=False)
    (OUT / '报告.md').write_text(text, encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mode', choices=('original', 'identity', 'extended'), default='original')
    mode = parser.parse_args().mode
    if mode != 'original':
        OUT = OUT / mode
    report(*export_ledger(mode))
