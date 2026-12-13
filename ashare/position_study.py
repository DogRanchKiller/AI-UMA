"""仓位退出对照实验，只读本地历史，每笔独立成交。"""
from __future__ import annotations

import argparse
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

from . import board, checkup, paper, paths, patterns, regime

SPEC = paths.ROOT / 'docs' / '仓位退出对照实验规格.md'
LISTS = ['合并样本', *checkup.KEYS]
CASES = ['主比较', 'E1 追踪3天', 'E1 追踪10天', 'E2 加仓']
PERIODS = ['形成期', '已看过', '前向']
RATE = Decimal('.93')
TARGET = Decimal('1.07')
NAN = float('nan')


@lru_cache(maxsize=32768)
def shares_for(price):
    stop = paper._money(price * RATE)
    lo, hi = 0, int(20000 // (100 * price))
    while lo < hi:
        mid = (lo + hi + 1) // 2
        n = mid * 100
        amount = price * n
        if (amount + paper._fee(amount, paper.FEES) <= 20000
                and paper._risk(price, stop, n, paper.FEES) <= 400):
            lo = mid
        else:
            hi = mid - 1
    return lo * 100


@dataclass
class Exit:
    status: str
    trigger: int | None = None  # 收盘触发的市场日
    pnl: Decimal = Decimal(0)
    fees: Decimal = Decimal(0)
    days: int = 0
    add_blocked: bool = False


def simulate(quotes, last_day, j, price, n, mode, horizon=3):
    """quotes 以市场日编号为键。E2 的 n 始终是总预算股数。"""
    half = n // 200 * 100
    first = half if mode in ('add', 'half') else n
    stop = paper._money(price * RATE)
    lots = [dict(stop=stop, pending_sell=False, held_days=0, max_days=horizon, shares=first)]
    amount = price * first
    fees = paper._fee(amount, paper.FEES)
    cash = -amount - fees
    target = paper._money(price * TARGET)
    trigger = None
    add_blocked = False
    for day in range(j, last_day + 1):
        bar = quotes.get(day)
        if not bar:
            return Exit('缺行情', trigger, add_blocked=add_blocked)
        if day > j and bar['ex']:
            return Exit('除权', trigger, add_blocked=add_blocked)
        scheduled = trigger == day - 1
        advance = None
        new_lot = None
        if scheduled and mode == 'split' and half:
            advance = dict(lots[0], shares=half)
            lots[0]['shares'] -= half
            lots.append(advance)
        if scheduled and mode == 'add' and day < j + horizon:
            op = paper._money(bar['open'])
            add_blocked = op >= paper._money(board.limit_up(bar['preclose']))
            if not add_blocked:
                amount = op * (n - first)
                fee = paper._fee(amount, paper.FEES)
                cash -= amount + fee
                fees += fee
                lots[0]['stop'] = max(stop, price)
                # 新批当天不可卖，首次可卖日的到期计数要与首笔对齐。
                new_lot = dict(lots[0], shares=n-first, held_days=day-j)
        if day > j:
            keep = []
            for lot in lots:
                order = {'mode': 'open'} if lot is advance else {}
                fill, _ = paper._sell(lot, bar, order)
                if fill is None:
                    keep.append(lot)
                else:
                    amount = fill * lot['shares']
                    fee = paper._fee(amount, paper.FEES, sell=True)
                    cash += amount - fee
                    fees += fee
            lots = keep
            if new_lot is not None:
                lots.append(new_lot)
            if not lots:
                return Exit('结算', trigger, cash, fees, day-j, add_blocked)
        close = paper._money(bar['close'])
        if trigger is None and day < j + 3 and not lots[0]['pending_sell'] and close >= target:
            trigger = day
        if mode == 'trail':
            lots[0]['stop'] = max(lots[0]['stop'], paper._money(close * RATE))
    return Exit('待定', trigger, add_blocked=add_blocked)


FIELDS = ['状态', '买进', '不足两手', '触发', '加仓买不进', '对照收益', '实验收益', '对照费用', '实验费用', '对照持有', '实验持有', '差']


def compare(quotes, last_day, t):
    j = t + 1
    bar = quotes.get(j)
    status = None
    if j > last_day:
        status = '待定'
    elif not bar:
        status = '次日缺行情'
    else:
        price = paper._money(bar['open'])
        if price >= paper._money(board.limit_up(bar['preclose'])):
            status = '开盘涨停'
        else:
            n = shares_for(price)
            if not n:
                status = '买不起一手'
    if status:
        return [(status, False, False, False, False, *([NAN] * 7))] * len(CASES)

    budget = price * n + paper._fee(price * n, paper.FEES)
    fixed = simulate(quotes, last_day, j, price, n, 'fixed')
    split = fixed
    if fixed.trigger is not None and n >= 200:
        split = simulate(quotes, last_day, j, price, n, 'split')
    pairs = [(fixed, split)]
    for h in (3, 10):
        control = fixed if h == 3 else simulate(quotes, last_day, j, price, n, 'fixed', h)
        pairs.append((control, simulate(quotes, last_day, j, price, n, 'trail', h)))
    if n >= 200:
        half = simulate(quotes, last_day, j, price, n, 'half')
        add = half
        if half.trigger is not None and half.trigger < j + 2:
            add = simulate(quotes, last_day, j, price, n, 'add')
        pairs.append((half, add))
    results = []
    for control, experiment in pairs:
        status = control.status if control.status != '结算' else experiment.status
        common = (status, True, n < 200, fixed.trigger is not None, experiment.add_blocked)
        if status == '结算':
            results.append((*common, float(control.pnl / budget), float(experiment.pnl / budget),
                            float(control.fees), float(experiment.fees), control.days, experiment.days,
                            float((experiment.pnl - control.pnl) / budget)))
        else:
            results.append((*common, *([NAN] * 7)))
    if n < 200:
        results.append(('不足两手', False, True, False, False, *([NAN] * 7)))
    return results


def day_stats(daily):
    x = daily.sort_index().to_numpy(float)
    n = len(x)
    if not n:
        return NAN, NAN, NAN, NAN
    remain = n - (n + 19) // 20
    trimmed = np.sort(x)[:remain].mean() if remain else NAN
    if n < 5:
        return x.mean(), trimmed, NAN, NAN
    # 非循环移动块。最后一个块只取凑满 n 日所需的前缀。
    rng = np.random.default_rng(20261211)
    i = rng.integers(0, n-4, size=(2000, (n+4)//5))
    sums = np.r_[0., np.cumsum(x)]
    samples = (sums[i[:, :-1]+5] - sums[i[:, :-1]]).sum(axis=1)
    end = i[:, -1]
    samples += sums[end+(n-1)%5+1] - sums[end]
    low, high = np.quantile(samples / n, [.025, .975])
    return x.mean(), trimmed, low, high


def summarize(frame):
    status = frame['状态'].value_counts()
    done = frame[frame['状态'].eq('结算')]
    daily = done.groupby('信号日')['差'].mean()
    mean, trimmed, lo, hi = day_stats(daily)
    counts = {k: int(status.get(k, 0)) for k in ('次日缺行情', '开盘涨停', '买不起一手', '待定', '除权', '缺行情', '结算')}
    return dict(信号数=len(frame), 买进=int(frame['买进'].sum()), 买不进=counts['次日缺行情']+counts['开盘涨停'],
                **counts, 不足两手=int(frame['不足两手'].sum()), 加仓买不进=int(frame['加仓买不进'].sum()),
                触发比例=done['触发'].mean(), **{k: done[k].mean() for k in FIELDS[5:-1]},
                按笔平均=done['差'].mean(), 按笔中位数=done['差'].median(), 信号日数=len(daily),
                按天平均=mean, 去最好百分之五日后按天平均=trimmed, 区间下限=lo, 区间上限=hi)


def study(f, registered):
    dates = sorted(f.date.unique())
    cutoff = registered or dates[-1]
    forward = [d for d in dates if d > cutoff][:120]
    periods = PERIODS if registered else PERIODS[:2]
    ok = (f.n >= patterns.MIN_BARS) & regime.known_names_ok(f)
    masks = regime.setup_masks(f, ok)
    pool = np.flatnonzero(ok)
    sample = np.random.default_rng(0).choice(pool, int(len(pool) * checkup.SAMPLE_ALL), replace=False)
    masks['all'] = np.zeros(len(f), dtype=bool)
    masks['all'][sample] = True
    masks['合并样本'] = masks['first'] | masks['ladder'] | masks['pullback'] | masks['breakout']
    bits = np.zeros(len(f), dtype='uint8')
    for i, key in enumerate(LISTS):
        bits |= np.asarray(masks[key], dtype='uint8') << i
    meta = []
    records = [[] for _ in CASES]
    cols = ['market_day', 'open', 'high', 'low', 'close', 'preclose']
    for _, g in f[['code', *cols]].groupby('code', sort=False):
        indices = g.index.to_numpy()
        selected = np.flatnonzero(bits[indices])
        if not len(selected):
            continue
        quotes = {}
        prev = None
        for day, op, hi, lo, cl, pre in g[cols].itertuples(index=False, name=None):
            if min(op, hi, lo, cl, pre) > 0 and np.isfinite(op+hi+lo+cl+pre):
                quotes[day] = dict(open=op, high=hi, low=lo, close=cl, preclose=pre,
                                   ex=prev is not None and abs(pre-prev) >= .005-1e-12)
            prev = cl
        market_days = g.market_day.to_numpy()
        for offset in selected:
            t = int(market_days[offset])
            date = dates[t]
            if date < '2019-01-01' or date > (forward[-1] if forward else cutoff):
                continue
            period = '形成期' if date < '2023-01-01' else ('已看过' if date <= cutoff else '前向')
            meta.append((date, period, bits[indices[offset]]))
            for store, result in zip(records, compare(quotes, len(dates)-1, t)):
                store.append(result)
    labels = pd.DataFrame(meta, columns=['信号日', '时段', '名单位'])
    rows = []
    for case, store in zip(CASES, records):
        frame = pd.concat([labels, pd.DataFrame(store, columns=FIELDS)], axis=1)
        for period in periods:
            part = frame[frame['时段'].eq(period)]
            for i, key in enumerate(LISTS):
                sub = part[(part['名单位'].astype(int) & (1 << i)) != 0]
                rows.append(dict(时段=period, 名单=key, 比较=case, **summarize(sub)))
    return pd.DataFrame(rows), len(forward)


def registration(out, latest, spec=SPEC, source=Path(__file__)):
    path = out / 'registration.json'
    # 换行先统一成 LF：本机 git 是 autocrlf=true，重新检出会改换行，只差换行不算改过。
    hashes = {k: hashlib.sha256(p.read_bytes().replace(b'\r\n', b'\n')).hexdigest()
              for k, p in [('规格', spec), ('代码', source)]}
    record = dict(登记日=latest, 写入时刻=datetime.now().astimezone().isoformat(), **hashes)
    try:
        with path.open('x', encoding='utf-8') as file:
            json.dump(record, file, ensure_ascii=False, indent=2)
    except FileExistsError:
        record = json.loads(path.read_text(encoding='utf-8'))
    changed = [k for k in hashes if hashes[k] != record[k]]
    return record['登记日'], changed


def render(summary, registered, n_forward, changed):
    lines = ['登记后规格或代码改过（' + '、'.join(changed) + '）', ''] if changed else []
    lines += ['# 仓位退出对照实验', '', '## 合并样本 × 主比较', '']
    primary = summary[(summary['名单'] == '合并样本') & (summary['比较'] == '主比较')]
    def pct(v):
        return '—' if pd.isna(v) else f'{v:.4%}'
    for r in primary.to_dict('records'):
        lines.append(f"{r['时段']}：{r['结算']} 笔 / {r['信号日数']} 个信号日，按天平均 {pct(r['按天平均'])}，"
                     f"95% 区间 [{pct(r['区间下限'])}, {pct(r['区间上限'])}]。")
    if not registered:
        lines.append('前向：未登记。')
    else:
        row = primary[primary['时段'].eq('前向')].iloc[0]
        if n_forward < 120 or row['待定'] or pd.isna(row['区间下限']):
            verdict = '不下结论'
        elif row['区间下限'] > 0:
            verdict = '分卖好过整仓'
        elif row['区间上限'] < 0:
            verdict = '整仓好过分卖'
        else:
            verdict = '分不出'
        lines.append(f'登记日 {registered}，前向第 {n_forward} / 120 个市场日，{verdict}。')
    def cell(r, key, share=False):
        v = r.get(key)
        if v is None or pd.isna(v):
            return '—'
        return f'{v:.1%}' if share else f'{v:+.3%}'

    def span(r):
        return '—' if pd.isna(r.get('区间下限', NAN)) else f"{cell(r, '区间下限')} ～ {cell(r, '区间上限')}"

    merged = summary[summary['名单'].eq('合并样本')].to_dict('records')
    lines += ['', '## 各项比较（合并样本）', '',
              '| 时段 | 比较 | 结算笔数 | 触发 +7% | 对照收益 | 实验收益 | 按天平均差 | 去掉最好 5% 日 | 95% 区间 |',
              '|---|---|---:|---:|---:|---:|---:|---:|---|']
    lines += [f"| {r['时段']} | {r['比较']} | {r.get('结算', '—')} | {cell(r, '触发比例', True)} | {cell(r, '对照收益')} "
              f"| {cell(r, '实验收益')} | {cell(r, '按天平均')} | {cell(r, '去最好百分之五日后按天平均')} | {span(r)} |"
              for r in merged]
    titles = dict(checkup.TITLES, 合并样本='合并样本')
    by_list = summary[summary['比较'].eq('主比较')].to_dict('records')
    lines += ['', '## 主比较按名单', '',
              '| 时段 | 名单 | 结算笔数 | 不足两手 | 触发 +7% | 按天平均差 | 去掉最好 5% 日 | 95% 区间 |',
              '|---|---|---:|---:|---:|---:|---:|---|']
    lines += [f"| {r['时段']} | {titles.get(r['名单'], r['名单'])} | {r.get('结算', '—')} | {r.get('不足两手', '—')} "
              f"| {cell(r, '触发比例', True)} | {cell(r, '按天平均')} | {cell(r, '去最好百分之五日后按天平均')} | {span(r)} |"
              for r in by_list]
    lines += ['', '收益是每笔扣费后的收益率；差 = 实验组 − 对照组。只有前向段的合并样本主比较下结论，其余只作描述。',
              '各时段、名单和比较的全部计数及均值见同目录 summary.csv。', '',
              '按天平均先对同一信号日内的配对收益差取平均，再对信号日等权。区间按连续 5 个信号日抽块 2000 次，不足 5 日留空。',
              '收益和差在 CSV 中以小数表示。触发比例以该比较已结算配对为分母，按整仓 3 天的 +7% 收盘条件计。',
              '持有天数为首笔入场到最后一批卖出的市场日差。买进和不足两手可重叠，E2 不足两手未开仓。',
              '开盘成交按日线估算。历史样本有幸存者偏差，缺名称存档的日期可能含 ST。各笔独立，未模拟组合。']
    return '\n'.join(lines) + '\n'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--no-register', action='store_true')
    parser.add_argument('--out', type=Path, default=paths.DATA / 'position_study')
    args = parser.parse_args(argv)
    f = checkup.load()
    args.out.mkdir(parents=True, exist_ok=True)
    registered, changed = (None, []) if args.no_register else registration(args.out, f.date.max())
    summary, n = study(f, registered)
    summary.to_csv(args.out / 'summary.csv', index=False, encoding='utf-8-sig')
    report = args.out / '报告.md'
    report.write_text(render(summary, registered, n, changed), encoding='utf-8')
    print(report)


if __name__ == '__main__':
    main()
