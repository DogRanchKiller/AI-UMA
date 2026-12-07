"""固定 252 个交易日的一次性检验。后续复用明细，不滚动扩大样本。"""
from itertools import product

import numpy as np
import pandas as pd

from . import paths, patterns, regime, rules, themes

START, END = '2025-11-21', '2026-12-04'
OUTSIDE, UNKNOWN = '不在前20', '不明'
BINS = {'概念排名': ('前5', '仅6–20', OUTSIDE), '主板涨停数': ('至少5家', '2–4家', OUTSIDE),
        '连续上榜': ('1天', '2–3天', '至少4天', OUTSIDE), '梯队位置': ('最高含并列', '非最高', OUTSIDE)}


def labels(day, previous):
    stocks, blocks, members = themes.members(day)
    streak = {code: previous.get(code, 0)+1 for code in blocks.block_code}
    strongest = members.drop_duplicates('code').set_index('code')
    bands = pd.DataFrame(index=stocks.index)
    rank = strongest['rank'].reindex(bands.index)
    breadth = members.groupby('code').up_main.max().reindex(bands.index)
    run = strongest.block_code.map(streak).reindex(bands.index)
    height = pd.to_numeric(stocks.high_days.replace('首板', '1天1板').str.extract(r'^\d+天(\d+)板$')[0])
    members = members.assign(height=members.code.map(height))
    maxima = members.groupby('block_code').height.agg(['max','count','size'])
    # 成分缺失板数时无法确认最高。不能把缺档的票当成首板。
    high = strongest.block_code.map(maxima['max'].where(maxima['count'] == maxima['size'])).reindex(bands.index)
    bands['概念排名'] = np.where(rank <= 5, '前5', '仅6–20')
    bands['主板涨停数'] = np.select([breadth >= 5, breadth >= 2], ['至少5家', '2–4家'], UNKNOWN)
    bands['连续上榜'] = np.select([run >= 4, run >= 2], ['至少4天', '2–3天'], '1天')
    bands['梯队位置'] = np.select([high.isna() | height.isna(), height == high], [UNKNOWN, '最高含并列'], '非最高')
    bands.loc[rank.isna(), :] = OUTSIDE
    return bands, streak


def compute(f):
    days = sorted(d for d in f.date.unique() if START <= d <= END)
    if len(days) != 252 or not all(themes.have(d) for d in days):
        raise ValueError('题材试验需要固定区间的全部252份双表')
    bands, streak = [], {}
    for day in days:
        current, streak = labels(day, streak)
        bands.append(current.assign(date=day).reset_index())
    groups = pd.concat(bands).set_index(['date','code'])
    sub = f[f.date.isin(days)]
    ok = regime.eligible(sub).to_numpy()
    keys = pd.MultiIndex.from_frame(sub[['date','code']])
    sealed = keys.isin(groups.index)
    random = pd.util.hash_pandas_object(sub[['code','date']], index=False).to_numpy() < int(rules.SAMPLE_ALL*2**64)
    selected = ok & (random | (sealed & (sub['first'] | sub.ladder).to_numpy()))
    sub = sub[selected]
    random, sealed = random[selected], sealed[selected]
    group = groups.reindex(keys[selected])
    rows = sub.index.to_numpy()
    matrix = rules.forward(f, rows)
    ledger = patterns.outcomes(f, rows)
    daynum = np.searchsorted(days, sub.date)
    last_market = sub.market_day.max()
    dayseq = f.market_day.to_numpy()
    sample = {s: sealed & sub[s].to_numpy() for s in ('first','ladder')}
    records = []
    for entry in ('open','dip','board','close'):
        offset, px = rules.buy(matrix, entry, through=0.)
        for exit, stop in product(rules.EXITS, rules.STOPS):
            case = entry, exit, stop
            if case == rules.CURRENT:
                ret, hold = ledger.rule.to_numpy(), ledger.hold.to_numpy()
            else:
                ret, hold = rules.sell(matrix, offset, px, exit, stop)
            # 冻结的题材试验即使从零重建也使用当时每笔0.2%的口径。
            ret = ret + patterns.COST - .002
            done = np.isfinite(ret) & np.isfinite(hold)
            done[done] &= dayseq[rows[done] + offset + hold[done].astype(int)] <= last_market
            def daily(mask):
                use = mask & done
                n = np.bincount(daynum[use], minlength=len(days))
                total = np.bincount(daynum[use], ret[use], minlength=len(days))
                pending = np.bincount(daynum[mask & np.isfinite(px) & ~done], minlength=len(days)) > 0
                return np.divide(total, n, out=np.full(len(days), np.nan), where=(n>0) & ~pending), n
            base, _ = daily(random)
            for setup, selected in sample.items():
                plain, _ = daily(selected)
                for field, tags in BINS.items():
                    for tag in (*tags, UNKNOWN):
                        mask = selected & group[field].eq(tag).to_numpy(bool)
                        own, count = daily(mask)
                        paired = np.isfinite(own) & np.isfinite(plain) & np.isfinite(base)
                        for half, take in [('前半', paired & (np.arange(len(days)) < 126)),
                                           ('后半', paired & (np.arange(len(days)) >= 126))]:
                            codes = sub.code.to_numpy()[mask & done & take[daynum]]
                            avgs = [v[take].mean()*100 if take.any() else np.nan for v in (own, own-plain, own-base)]
                            records.append((setup, *case, field, tag, half, take.sum(), len(set(codes)), count[take].sum(), *avgs))
    return pd.DataFrame(records, columns=['setup','entry','exit','stop','field','tag','half','days','stocks','trades','own','plain','base'])


def section(f):
    path = paths.DATA / 'theme_study_20261204.csv'
    if path.is_file():
        table = pd.read_csv(path)
    else:
        table = compute(f)
        tmp = path.with_suffix('.tmp')
        table.to_csv(tmp, index=False, encoding='utf-8-sig')
        tmp.replace(path)
    fixed = table[(table.entry == rules.CURRENT[0]) & (table.exit == rules.CURRENT[1]) & (table.stop == rules.CURRENT[2])]
    lines = ['## 题材分组（试验）', '', '冻结的上一轮试验，每笔成本0.2%，低吸按当时的触价口径。2025-11-21 至 2026-12-04 共252个交易日，按信号日期对半切开。连续上榜从第一份存档起算，最初几天可能低估。',
             '只对同花顺当天有名称可排除ST、日线也符合首板或连板定义的股票分组。档位来自当天主板概念成员。前20中仅1家涨停、缺成分板数等不能归入指定档的情况列不明。随机对照沿用主板3%抽样，早期缺完整历史ST名称。',
             '每种做法分别和同名单不分组、同日随机比较。三方都已整日结算才配对，按日等权。表中只数为去重股票数。两段均至少40个配对日且都领先不分组才记为两段领先，尾盘排涨停板只作对照。', '',
             '固定记账（次日开盘、不涨停收盘退出、止损7%），每格按前半 / 后半列出。', '',
             '| 名单 | 分组 / 档位 | 配对日 | 股票数 | 名单日均 | 对不分组 | 对随机 | 判断 |', '|---|---|---:|---:|---:|---:|---:|---|']
    for (s, field, tag), pair in fixed.groupby(['setup','field','tag'], sort=False):
        a,b = pair.set_index('half').loc[['前半','后半']].itertuples()
        verdict = '样本少' if min(a.days,b.days)<rules.MIN_DAYS else ('两段领先' if min(a.plain,b.plain)>0 else '未两段领先')
        def fmt(col):
            return ' / '.join(rules._p(getattr(r,col)) for r in (a,b))
        lines.append(f'| {rules.TITLES[s]} | {field}·{tag} | {a.days}/{b.days} | {a.stocks}/{b.stocks} | {fmt("own")} | {fmt("plain")} | {fmt("base")} | {verdict} |')
    both = table[table.entry.ne('close') & table.tag.ne(UNKNOWN)].groupby(['setup','entry','exit','stop','field','tag']).agg(days=('days','min'), gain=('plain','min'))
    lines += ['', '其余做法使用相同门槛。各项有多少「名单 × 档位 × 做法」在两段都领先不分组（分母为两段样本均够的组合，含固定记账）。', '']
    for field, part in both[both.days >= rules.MIN_DAYS].groupby(level='field'):
        lines.append(f'- {field}：{(part.gain>0).sum()} / {len(part)}。')
    return '\n'.join(lines) + f'\n\n全部80种做法的配对天数、股票数、收益及两种对照见 data/{path.name}。约一年样本，多档多做法并行比较，正差可能碰巧。\n'
