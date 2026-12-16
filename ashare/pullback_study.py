"""只读扩展回调账本与本地日线，比较四项事先固定的收盘条件。"""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

from . import checkup, entry_audit, paths, patterns


SOURCE = entry_audit.OUT / 'extended'
OUT = paths.DATA / 'research' / 'factor-study' / 'pullback'
END = '2026-12-11'
FEE = .003
GROUPS = {'all': '未筛回调', 'quiet': '低波动', 'liquid': '高成交额',
          'shallow': '浅回撤', 'dry': '深缩量'}
PERIODS = {'全期': ('2019', END), '2019–22': ('2019', '2022-12-31'),
           '2023–24': ('2023', '2024-12-31'), '2025–26': ('2025', END)}


def factors(bars, keys):
    """只取信号日及之前 20 个成交日，不接触结算结果。"""
    b = bars.sort_values(['code', 'date'], ignore_index=True)
    positions = keys.merge(b[['code', 'date']].assign(pos=b.index), how='left',
                           on=['code', 'date'], validate='1:1').pos
    if positions.isna().any():
        raise ValueError('回调信号缺少当日日线')
    window = positions.to_numpy()[:, None] + np.arange(-20, 1)
    if (window < 0).any() or not np.array_equal(b.code.to_numpy()[window[:, 0]], keys.code.to_numpy()):
        raise ValueError('回调信号不足 21 个成交日')
    adj = b.adj.to_numpy()[window]
    price = b.close.to_numpy()[window] * adj
    amount = b.amount.to_numpy()[window[:, 1:]]
    vol = b.volume.to_numpy()[window[:, -6:]]
    if patterns.volume_break(pd.Series((adj[:, -5:] / adj[:, -6:-1] - 1).ravel())).any():
        raise ValueError('原回调信号的量能窗口跨越除权断点')
    x = keys.copy()
    x['sigma20'] = (price[:, 1:] / price[:, :-1] - 1).std(axis=1, ddof=1)
    x['amount20'] = np.where(amount > 0, amount, np.nan).mean(axis=1)
    x['drawdown6'] = 1 - price[:, -1] / price[:, -6:].max(axis=1)
    x['volume_ratio'] = vol[:, -1] / vol[:, :-1].max(axis=1)
    if not (x.drawdown6.ge(.04 - 1e-12) & x.volume_ratio.lt(.60)).all():
        raise ValueError('日线与上轮回调账本的回撤或量比不一致')
    x['quiet'] = x.sigma20.le(.03)
    x['liquid'] = x.amount20.ge(200_000_000)
    x['shallow'] = x.drawdown6.le(.06 + 1e-12)
    x['dry'] = x.volume_ratio.le(.40)
    return x


def load():
    meta = json.loads((SOURCE / 'coverage.json').read_text(encoding='utf-8'))
    if (meta['mode'], meta['end'], meta['cost']) != ('extended', END, FEE):
        raise ValueError('上轮账本版本、截止日或费用不符')
    t = pd.read_csv(SOURCE / 'trades.csv.gz')
    t = t.loc[t.setup.eq('pullback')].reset_index(drop=True)
    base = pd.read_csv(SOURCE / 'benchmark.csv', index_col='date')
    if (base.index.max() != END or not t.date.between('2019', END).all()
            or t.exit_date.dropna().gt(END).any() or not t.date.isin(base.index).all()
            or not np.allclose(t.gross - FEE, t.rule, equal_nan=True)):
        raise ValueError('回调与主板日期或费用不符')
    b = checkup.history()
    b = entry_audit.enrich(b.loc[b.date.between('2019', END)], 'extended')
    if len(b) != meta['bars']:
        raise ValueError('扩展行情行数与账本不一致')
    cols = ['date', 'code', 'close', 'adj', 'amount', 'volume']
    x = factors(b[cols], t[['code', 'date']])
    return t.merge(x, on=['code', 'date'], validate='1:1'), base


def daily_results(t, base):
    """保留所有原始信号日。配对只用已结算，机会成本只用回调全部可核算的日期。"""
    ref = t.groupby('date').agg(total=('rule', 'size'), original=('rule', 'mean'),
                                known=('cash', 'count'), original_cash=('cash', 'mean'))
    ref = ref.join(base.net.rename('market'), validate='1:1')
    complete = ref.known.eq(ref.total)
    ref['original_cash'] = ref.original_cash.where(complete)
    parts = []
    for key in GROUPS:
        group = t if key == 'all' else t.loc[t[key]]
        selected = group.groupby('date').agg(signals=('rule', 'size'), settled=('rule', 'count'),
            blocked=('blocked', 'sum'), net=('rule', 'mean'), cash_sum=('cash', 'sum'))
        d = ref.join(selected)
        counts = ['signals', 'settled', 'blocked']
        d[counts] = d[counts].fillna(0).astype(int)
        d['pending'] = d.signals - d.settled - d.blocked
        d['vs_original'] = d.net - d.original
        d['vs_market'] = d.net - d.market
        # 仅在回调结果全部已知时，筛空日的空仓才进入可比均值。
        cash = d.pop('cash_sum').fillna(0).where(complete)
        d['reallocated'] = cash / d.signals.clip(lower=1)
        d['fixed_slots'] = cash / d.total
        parts.append(d.assign(group=key))
    return pd.concat(parts).reset_index()


def summarize(t, daily):
    rows = []
    for period, (start, end) in PERIODS.items():
        segment = t.loc[t.date.between(start, end)]
        for key, d in daily.loc[daily.date.between(start, end)].groupby('group', sort=False):
            g = segment if key == 'all' else segment.loc[segment[key]]
            pair = d.dropna(subset=['vs_original', 'vs_market']).sort_values(['net', 'date'])
            cut = len(pair) // 20
            trim = pair.iloc[:len(pair) - cut]
            both = trim.iloc[cut:]
            full = d.dropna(subset=['original_cash'])
            empty = full.loc[full.signals.eq(0)]
            rows.append(dict(period=period, group=key, signals=len(g), settled=g.rule.count(),
                blocked=g.blocked.sum(), pending=g.cash.isna().sum(), gross=g.gross.mean(),
                net=g.rule.mean(), double=g.rule.mean() - FEE, paired=len(pair),
                day_net=pair.net.mean(), day_double=pair.net.mean() - FEE,
                original=pair.original.mean(), market=pair.market.mean(),
                vs_original=pair.vs_original.mean(), vs_market=pair.vs_market.mean(),
                cut=cut, trim_net=trim.net.mean(), trim_diff=trim.vs_original.mean(),
                trim_market=trim.vs_market.mean(), both_net=both.net.mean(),
                both_diff=both.vs_original.mean(), both_market=both.vs_market.mean(),
                complete=len(full), empty_days=len(empty), missed=empty.original_cash.mean(),
                original_cash=full.original_cash.mean(), reallocated=full.reallocated.mean(),
                reallocated_diff=(full.reallocated - full.original_cash).mean(),
                fixed_slots=full.fixed_slots.mean(), fixed_diff=(full.fixed_slots - full.original_cash).mean()))
    return pd.DataFrame(rows)


def render(t, daily, summary):
    overall = summary.loc[summary.period.eq('全期')].set_index('group')
    ref = overall.loc['all']
    quiet = overall.loc['quiet']
    shallow = overall.loc['shallow']
    skipped = daily.loc[daily.group.eq('liquid') & daily.date.ge('2025') & daily.signals.eq(0)]
    missed = skipped.set_index('date').original_cash.dropna()
    peak = missed.idxmax()
    segments = summary.loc[summary.period.ne('全期') & summary.group.ne('all')]
    minimum = segments.groupby('group').min(numeric_only=True)
    better = minimum.vs_original.gt(0)
    positive = minimum.net.gt(0) & minimum.day_net.gt(0)
    passed = positive & better & minimum.vs_market.gt(0)
    stress = passed & minimum.double.gt(0) & minimum.day_double.gt(0)
    trim = (minimum[['trim_net', 'trim_diff', 'trim_market']] > 0).all(axis=1)
    lines = ['# 涨停后回调再筛一次，能覆盖成本吗？', '',
        f'**四种筛法在三段中共 {len(segments)} 组，扣除 0.30% 成本后，{segments.net.lt(0).sum()} 组每笔均值为负。** '
        f'有 {positive.sum()} 种在三段中按笔和按日都赚钱，{better.sum()} 种三段均超过同日未筛回调。'
        f'两项同时满足且均超过主板的有 {passed.sum()} 种。', '',
        f'未筛回调全期每笔毛收益 {ref.gross:+.3%}，扣费后 {ref.net:+.3%}。'
        f'费用加倍后仍满足上述全部条件的有 {stress.sum()} 项。'
        f'另按原费率去掉各段表现最好的 5% 配对日，{trim.sum()} 项三段的按日净收益均为正并超过两组对照。', '',
        f'- 浅回撤全期每笔净收益 {shallow.net:+.3%}，比未筛回调高 {(shallow.net-ref.net)*100:.3f} 个百分点。'
        f'改按相同信号日等权，两者之差为 {shallow.vs_original*100:+.3f} 个百分点。',
        f'- 低波动在 {quiet.paired:,} 个配对日领先未筛回调 {quiet.vs_original*100:.3f} 个百分点，'
        f'但自身按日净收益为 {quiet.day_net:+.3%}。在结果完整的日期中，低波动筛空 {quiet.empty_days} 天，'
        f'这些天未筛回调平均 {quiet.missed:+.3%}。把空仓日也计入，筛后重分相对未筛为 {quiet.reallocated_diff*100:+.3f} 个百分点。', '',
        f'信号日 {t.date.min()} 至 {END}，共 {t.date.nunique():,} 天、{len(t):,} 条回调。'
        f'已结算 {ref.settled:,} 笔，明确买不进 {ref.blocked} 笔，未到买日 {t.buy.isna().sum()} 笔，'
        f'已买未结 {ref.pending - t.buy.isna().sum()} 笔。历史已在上轮使用，三段均属回看。', '',
        '## 四项单独检验', '', '条件与理由见 [检验约定](检验约定.md)。每项只读截至信号收盘的本股成交日，不用次日跳空、退出结果或全期分位数筛股。', '',
        '- 低波动取近 20 个后复权日收益样本标准差 ≤ 3%。',
        f'- 高成交额取近 20 日日均成交额 ≥ 2 亿元。窗口内成交额缺失或无效的 {t.amount20.isna().sum()} 条不进此组。',
        '- 浅回撤取较近 6 日最高后复权收盘回撤 ≤ 6%。原回调已要求回撤至少 4%。',
        '- 深缩量取当日量 ≤ 前 5 日峰值的 40%。原回调已要求低于 60%。', '',
        '## 每笔能承担多少成本', '', '毛均值为固定往返费用的盈亏平衡点。每笔已结算交易等权。按日列只看三方均有结算的日子。', '',
        '|信号期|条件|信号|结算|毛均值|净均值|双费净均值|按日净均值|按日双费净均值|',
        '|---|---|---:|---:|---:|---:|---:|---:|---:|']
    for r in summary.itertuples():
        lines.append(f'|{r.period}|{GROUPS[r.group]}|{r.signals:,}|{r.settled:,}|{r.gross:+.3%}|{r.net:+.3%}|'
                     f'{r.double:+.3%}|{r.day_net:+.3%}|{r.day_double:+.3%}|')
    lines += ['', '## 同日比较和极端日影响', '',
        '同一信号日内先各自对已结算笔等权，再给各配对日相同权重。未筛回调包含筛中股票，主板包含名单股。'
        '差值均为筛后减对应对照，单位为百分点。三方同时加倍费用，已结算笔的相对差不变。', '',
        '各段和全期各自按筛后日净收益排序，去最好 5% 或两端各 5%，数量向下取整，对照同步删日。'
        '删日仅用于检查收益集中程度。', '',
        '|信号期|条件|配对日|未筛净|主板净|差未筛|差主板|去最好后净|差未筛|差主板|去两端后净|差未筛|差主板|',
        '|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
    for r in summary.itertuples():
        lines.append(f'|{r.period}|{GROUPS[r.group]}|{r.paired}|{r.original:+.3%}|{r.market:+.3%}|'
                     f'{100*r.vs_original:+.3f}|{100*r.vs_market:+.3f}|{r.trim_net:+.3%}|'
                     f'{100*r.trim_diff:+.3f}|{100*r.trim_market:+.3f}|{r.both_net:+.3%}|'
                     f'{100*r.both_diff:+.3f}|{100*r.both_market:+.3f}|')
    lines += ['', '## 少做交易的机会成本', '',
        f'为避免把未知结局当现金，统一排除 {t.date.nunique() - ref.complete} 个仍有待定回调的信号日。'
        '原名单每日等额分配，买不进的份额留现金。筛后重分把当日预算等分给筛中股票，筛空日全留现金。'
        '保留份额则把每只被筛掉的份额都留现金。差值均相对未筛，单位为百分点。筛空日未筛净值为正代表错过收益，为负代表避开损失。'
        '留现金可减少亏损，正差本身不能证明筛中的股票赚钱。', '',
        '|信号期|条件|完整日|筛空日|筛空日未筛净|未筛净|重分净|重分差|保留份额净|保留份额差|',
        '|---|---|---:|---:|---:|---:|---:|---:|---:|---:|']
    for r in summary.itertuples():
        skipped_return = f'{r.missed:+.3%}' if r.empty_days else '—'
        lines.append(f'|{r.period}|{GROUPS[r.group]}|{r.complete}|{r.empty_days}|{skipped_return}|{r.original_cash:+.3%}|'
                     f'{r.reallocated:+.3%}|{100*r.reallocated_diff:+.3f}|{r.fixed_slots:+.3%}|{100*r.fixed_diff:+.3f}|')
    lines += ['', f'读表时应注意小样本。2025–26 高成交额组仅有 {len(missed)} 个结果完整的筛空日，'
        f'未筛回调平均 {missed.mean():+.3%}。其中 {peak} 当日未筛回调 {missed.max():+.3%}，'
        f'其余日期平均 {missed.drop(peak).mean():+.3%}。这是读表后的集中度核对，主表保留该日。', '',
        '## 复算与限制', '',
        '读取 `long-audit/entries/extended` 逐笔账本与主板基准，沿用信号日满 30 个成交日、排除 ST 和身份未知的口径。'
        '次一市场日开盘买，停牌或开盘涨停跳过。买入后下一成交日起才可卖，触及 −7% 止损，低开穿线按开盘价。'
        '涨停续持，最迟买后第 10 个成交日收盘退出，卖不出可顺延。', '',
        '按信号日归段，退出可跨段。分段没有训练过程。退市、缺行情、历史身份标记以及尾部未结交易都可能造成偏差。'
        '以日线假定止损或收盘成交可能偏乐观，固定费用不能复原逐单滑点。重复信号和持仓会重叠，结果不能直接换算成账户回报。'
        '四项可能重叠，未做多重检验校正或独立样本验证，不能据此推断未来有效。', '',
        '在项目根目录运行 `python -B -X utf8 -m ashare.pullback_study`，使用 Python 3.12。'
        '`trades.csv.gz` 保留每条原始回调及四项指标和入组标记。`daily.csv` 列出每组每个原信号日。'
        '`summary.csv` 按信号期和条件汇总。收益和差值用小数，成交额用元，缺失结果留空。']
    return '\n'.join(lines) + '\n'


def run():
    t, base = load()
    daily = daily_results(t, base)
    summary = summarize(t, daily)
    report = render(t, daily, summary)
    OUT.mkdir(parents=True, exist_ok=True)
    t.to_csv(OUT / 'trades.csv.gz', index=False)
    daily.to_csv(OUT / 'daily.csv', index=False)
    summary.to_csv(OUT / 'summary.csv', index=False)
    (OUT / '报告.md').write_text(report, encoding='utf-8')
    print(report.splitlines()[2])


if __name__ == '__main__':
    run()
