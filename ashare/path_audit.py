"""九条进出路径的离线复核。运行 python -B -m ashare.path_audit。"""
from __future__ import annotations

import argparse
import csv
import json
from collections import Counter, defaultdict
from functools import lru_cache
from statistics import mean

import numpy as np
import pandas as pd

from . import bars, board, decision_auto, lens_methods as lens, paths, patterns
from .lab import history

END = '2026-12-11'
OUT = paths.DATA / 'research' / 'long-audit' / 'paths'
BASE, MARKET = '一次建仓', '同日主板一次建仓'
STEP, CONTROL_SIZE = 10, 128
FEE = lru_cache(maxsize=16384)(decision_auto.fees)
MISSING, SHORT, DELAY = '缺行情或除权', '观察期未满', '延卖未结或缺档'


def schedule(days):
    return days[patterns.MIN_BARS - 1:-9:STEP]


def archive():
    saved = defaultdict(set)
    with paths.PICKS.open(encoding='utf-8-sig', newline='') as f:
        for r in csv.DictReader(f):
            if (r['date'] <= END and r['list'] in patterns.PATTERNS
                    and board.is_main(r['code']) and board.tradable_name(r['name'])):
                saved[r['date']].add(r['code'])
    return {d: saved[d] for d in sorted(saved)[-20:]}


def rebuild(frame, dates, breaks):
    flags = history.st_flags(paths.DATA, frame)
    known = set(flags.index)
    bad = set(flags[flags.eq(1)].index)
    for d in dates:
        file = paths.DAILY / d / 'market.csv'
        if file.exists():
            with file.open(encoding='utf-8-sig', newline='') as f:
                for row in csv.DictReader(f):
                    if row['trade_date'] == d and row['name']:
                        known.add((d, row['code']))
                        if not board.tradable_name(row['name']):
                            bad.add((d, row['code']))

    # 按整只股票分块，保留完整历史。四榜不使用依赖跨股排名的 top 列。
    candidates = []
    starts = frame.index[~frame.code.duplicated()].tolist()[::200] + [len(frame)]
    for a, b in zip(starts, starts[1:]):
        part = frame.iloc[a:b]
        f = patterns.signals(patterns.features(part))
        eligible = f.date.isin(dates) & f.n.ge(patterns.MIN_BARS)
        if 'st' in f:
            eligible &= f.st.eq(0).fillna(False)
        pool = f.loc[eligible]
        candidates.append(pool[['date', 'code']].assign(chosen=pool[list(patterns.PATTERNS)].any(axis=1)))
        del f, pool
    picks, market = {}, {}
    for d, pool in pd.concat(candidates).groupby('date'):
        eligible = [r for r in pool.itertuples() if (d, r.code) not in bad and d < breaks.get(r.code, '9999')]
        picks[d] = {r.code for r in eligible if r.chosen}
        # 固定日期种子，先抽样再核行情，缺数不递补。
        rng = np.random.default_rng(int(d.replace('-', '')))
        codes = sorted(r.code for r in eligible)
        market[d] = set(rng.choice(codes, min(CONTROL_SIZE, len(codes)), replace=False).tolist())
    return picks, market, known


def evaluate(window, i, size):
    """window 的键为相对信号日的交易日偏移，值依次为开高低收昨收（分）。"""
    if i < 13:
        return MISSING
    if i + 6 >= size:
        return SHORT
    prev, ranges, future = None, [], []
    for offset in range(-13, min(10, size - i)):
        bar = window.get(offset)
        if bar is None or (prev is not None and bar[4] != prev):
            if offset <= 6:
                return MISSING
            future.append(None)
            break
        op, high, low, prev, pre = bar
        if offset <= 0:
            ranges.append(max(high, pre) - min(low, pre))
        else:
            future.append((op, low, prev, (pre * 110 + 50) // 100, (pre * 90 + 50) // 100))
    atr = mean(ranges)
    result = {m: lens._run_path(m, future, window[0][3], atr, FEE) for m in lens.PATH_RULES}
    return DELAY if None in result.values() else result


def run_paths(frame, days, *groups):
    """每只股票只保留当次用到的窗口，同一信号在多个对照间共享结果。"""
    index = {d: i for i, d in enumerate(days)}
    wanted = defaultdict(set)
    for group in groups:
        for d, codes in group.items():
            for c in codes:
                wanted[c].add(d)
    outcomes = {(d, c): MISSING for c, dates in wanted.items() for d in dates}
    for code, part in frame.groupby('code', sort=False):
        if code not in wanted:
            continue
        pos = np.array([index[d] for d in part.date])
        raw = part[['open', 'high', 'low', 'close', 'preclose', 'volume']].to_numpy(float)
        op, high, low, close, pre, volume = raw.T
        valid = ((low > 0) & (pre > 0) & (volume > 0) & (low <= op) & (op <= high)
                 & (low <= close) & (close <= high))
        cents = np.rint(raw[valid, :5] * 100).astype('int64')
        quotes = dict(zip(pos[valid].tolist(), cents.tolist()))
        for d in wanted[code]:
            i = index[d]
            outcomes[d, code] = evaluate({k: quotes.get(i+k) for k in range(-13, 10)}, i, len(days))
    return outcomes


def summarize(group, outcomes, known=None, modes=None):
    excluded, daily = Counter(), []
    samples = {m: [] for m in modes or lens.PATH_RULES}
    unknown = 0
    for d, codes in sorted(group.items()):
        matched = []
        for code in sorted(codes):
            result = outcomes[d, code]
            if isinstance(result, str):
                excluded[result] += 1
            else:
                matched.append(result)
                unknown += known is not None and (d, code) not in known
        if not matched:
            continue
        row = dict(day=d, n=len(matched), net={})
        for mode, items in samples.items():
            values = [r[mode] for r in matched]
            items.extend(values)
            row['net'][mode] = mean(v[0] for v in values)
        daily.append(row)
    stats = {}
    for mode, values in samples.items():
        if not values:
            continue
        stats[mode] = dict(filled=sum(r[2] > 0 for r in values), stock=mean(r[0] for r in values),
                           loss=sum(r[0] < 0 for r in values) / len(values),
                           mean_dd=mean(r[1] for r in values), worst_dd=min(r[1] for r in values),
                           day=mean(r['net'][mode] for r in daily))
    return dict(raw=sum(map(len, group.values())), excluded=dict(excluded), paired=sum(r['n'] for r in daily),
                unknown=unknown if known is not None else None, days=len(daily), stats=stats, daily=daily)


def verify_archive(summary, table):
    rows = []
    stats = summary['stats']
    for m, s in stats.items():
        rows.append([m, lens.PATH_RULES[m], summary['paired'], s['filled'], lens._pct(s['stock']),
                     f"{s['stock'] - stats[BASE]['stock']:+.2f}", f"{s['loss']:.1%}",
                     lens._pct(s['mean_dd']), lens._pct(s['worst_dd'])])
    counts = [f"去重 {summary['raw']} 笔", f"配对 {summary['days']} 日"]
    counts += [f"{k} {summary['excluded'].get(k, 0)} 笔" for k in (SHORT, MISSING, DELAY)]
    if rows != table['rows'] or not all(text in table['note'] for text in counts):
        raise ValueError(f'原表复核未通过，复算 {rows}，原表 {table}')


def compound(returns):
    nav = peak = 1.
    dd = 0.
    for ret in returns:
        nav *= 1 + ret / 100
        peak = max(peak, nav)
        dd = min(dd, nav / peak - 1)
    return dict(net=100 * (nav - 1), dd=100 * dd)


def study(group, market, outcomes, known):
    results = {}
    for year in ['全部', *sorted({d[:4] for d in group})]:
        dates = sorted(d for d in group if year == '全部' or d.startswith(year))
        report = summarize({d: group[d] for d in dates}, outcomes, known)
        control = summarize({d: market[d] for d in dates}, outcomes, known)
        if not (report['days'] == control['days'] == len(dates)):
            raise ValueError(f'{year} 有整日缺失，须检查日期覆盖')
        report['market'] = {k: v for k, v in control.items() if k not in ('daily', 'stats')}
        report['matched'] = control['stats']
        for mode, sample in report['matched'].items():
            sample.update(compound(r['net'][mode] for r in control['daily']))
            sample['gap'] = report['stats'][mode]['day'] - sample['day']
        report['stats'][MARKET] = control['stats'][BASE]
        for row, ref in zip(report['daily'], control['daily']):
            row['net'][MARKET] = ref['net'][BASE]
            row['market_n'] = ref['n']
        for m, s in report['stats'].items():
            s.update(compound(row['net'][m] for row in report['daily']))
            s['day_gap'] = s['day'] - report['stats'][BASE]['day']
        if year != '全部':
            report.pop('daily')
        results[year] = report
    years = [v['stats'] for k, v in results.items() if k != '全部']
    for m, s in results['全部']['stats'].items():
        s['wins'] = {ref: sum(y[m]['net'] > y[ref]['net'] for y in years) for ref in (BASE, MARKET, '空仓')}
    return results


def offsets(mode='original'):
    """把起始日依次后移，检查原抽样日是否特殊。每组内部不重叠，组间不合并复利。"""
    frame, days, _, breaks = history.load(paths.DATA, through=END)
    if mode != 'original':
        from .entry_audit import enrich
        frame = enrich(frame, mode)
    dates = days[patterns.MIN_BARS - 1:-9]
    picks, market, known = rebuild(frame, set(dates), breaks)
    outcomes = run_paths(frame, days, picks, market)
    rows = []
    for shift in range(STEP):
        group = {d: picks[d] for d in dates[shift::STEP]}
        sample = summarize(group, outcomes, known)
        control = summarize({d: market[d] for d in group}, outcomes, known)
        paired = {r['day']: r for r in control['daily']}
        for row in sample['daily']:
            ref = paired[row['day']]
            for method, ret in row['net'].items():
                rows.append((shift, row['day'], method, row['n'], ref['n'], ret, ref['net'][method], ret - ref['net'][method]))
    folder = OUT if mode == 'original' else OUT / mode
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / '错峰逐日.csv').open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(['起点偏移','信号日','路径','四榜股次','主板股次','四榜净均','主板净均','差值'])
        writer.writerows(rows)
    offset_report(folder, mode)


def offset_report(folder, mode):
    df = pd.read_csv(folder / '错峰逐日.csv')
    base = df[df.路径.eq(BASE)]
    lines = ['# 十个不同起点的同路径对照', '',
             f'{base.信号日.min()} 至 {base.信号日.max()}，{len(base):,} 个可配对信号日。'
             f'四榜 {base.四榜股次.sum():,} 股次，主板 {base.主板股次.sum():,} 股次。每个起点间隔十个交易日，'
             '各起点之间的持仓时间重叠。每个信号日等权，跨起点不复利。', '',
             {'original':'沿用原始日线，信号日缺少历史身份的保留。',
              'identity':'原库日线，双方都要求信号日逐日 ST 标记为 0。',
              'extended':'追加整只缺失的历史股票和两只已有股票的前段行情，双方都要求信号日逐日 ST 标记为 0。'}[mode], '',
             '同日主板按日期固定随机种子抽至多 128 只。每笔 2 万元，费用和下单条件沿用原九条路径。'
             '只在九条路径都能核算时纳入，可能低估退市等尾部亏损。未成交保留现金。'
             '各组差为四榜减主板，单位为百分点。胜出组数按每组信号日均值比较。', '',
             '|路径|四榜每轮信号|主板每轮信号|差|十组差的范围|胜出组数|', '|---|---:|---:|---:|---:|---:|']
    for name, sample in df.groupby('路径', sort=False):
        by_start = sample.groupby('起点偏移').差值.mean()
        lines.append(f'|{name}|{sample.四榜净均.mean():+.3f}%|{sample.主板净均.mean():+.3f}%|{sample.差值.mean():+.3f}|'
                     f'{by_start.min():+.3f} 至 {by_start.max():+.3f}|{(by_start>0).sum()}/{len(by_start)}|')
    lines += ['', f'复算运行 `python -m ashare.path_audit --offsets {mode}`。同目录保留错峰逐日 CSV，收益列为百分数。']
    (folder / '错峰对照.md').write_text('\n'.join(lines)+'\n', encoding='utf8')


def audit():
    saved = archive()
    frame, days, meta, breaks = history.load(paths.DATA, through=END)
    dates = schedule(days)
    rebuilt, market, known = rebuild(frame, set(dates) | set(saved), breaks)
    signals = {d: rebuilt[d] for d in dates}
    controls = {d: market[d] for d in dates}
    outcomes = run_paths(frame, days, signals, controls)
    results = study(signals, controls, outcomes, known)
    del frame, outcomes

    # 核对两个名单时固定行情源，避免把起步库的不同昨收算作名单差异。
    overlap = {d: rebuilt[d] for d in saved}
    recent = bars.load().sort_values(['code', 'date'])
    recent = recent[recent.date <= END]
    actual = run_paths(recent, days, saved, overlap)
    original = summarize(saved, actual)
    table = lens._path_table(END)
    verify_archive(original, table)
    differences = {d: dict(common=len(saved[d] & overlap[d]), saved_only=sorted(saved[d] - overlap[d]),
                           rebuilt_only=sorted(overlap[d] - saved[d])) for d in saved}
    return dict(through=END, history=meta, first=days[0], last=days[-1], step=STEP, control_size=CONTROL_SIZE,
                rules=lens.PATH_RULES, fees=decision_auto.paper.FEES, original_table=table, verified=True,
                archive=original, reconstructed=summarize(overlap, actual, known), differences=differences,
                results=results)


def markdown(data):
    years = data['results']
    full = years['全部']
    stats, daily = full['stats'], full['daily']
    old, new = data['archive'], data['reconstructed']
    common = sum(r['common'] for r in data['differences'].values())
    base, market = stats[BASE], stats[MARKET]
    pull = stats['回踩确认']
    lines = [
        '# 九条进出路径的多年离线对照', '',
        f"{daily[0]['day']} 至 {daily[-1]['day']}，{full['days']} 个不重叠信号日，"
        f"{full['paired']:,} 个配对股次。一次建仓按信号日平均 {base['day']:+.3f}%，"
        f"同日主板对照 {market['day']:+.3f}%，现金 0%。"
        f"一次建仓在 {len(years)-1} 个年份中有 {base['wins'][MARKET]} 年组合收益超过主板对照。",
        '', f"回踩确认按股次平均 {pull['stock']:+.3f}%，按信号日平均 {pull['day']:+.3f}%。"
        f"其模拟组合累计 {pull['net']:+.2f}%，有 {pull['wins'][BASE]} 年跑赢一次建仓，"
        f"有 {pull['wins'][MARKET]} 年跑赢同日主板。该路径只在 {pull['filled'] / full['paired']:.1%} 的股次成交，"
        '与一次建仓的差异也包含持有现金的影响。',
        '', f"四榜配对股次中 {full['unknown'] / full['paired']:.1%} 缺少信号日 ST 身份证据，退市股覆盖不完整。"
        '以下结果只描述这一组历史重建样本。',
        '', '## 多年结果', '',
        '股次均值给每个代码日期相同权重。信号日均值先在同日等权，再对各轮等权。差值以同日一次建仓为基准，单位为百分点。', '',
        '|路径|有成交股次|股次净均值|信号日净均值|日均差|单笔平均最大回撤|单笔最差回撤|',
        '|---|---:|---:|---:|---:|---:|---:|']
    for name, s in stats.items():
        lines.append(f"|{name}|{s['filled']}|{s['stock']:+.3f}%|{s['day']:+.3f}%|{s['day_gap']:+.3f}|"
                     f"{s['mean_dd']:.2f}%|{s['worst_dd']:.2f}%|")
    lines += ['', '### 主板也按同样路径交易', '',
              '双方在同一批日期使用相同进出规则，未成交的资金保留现金。前两列按信号日等权，差为四榜减主板。胜年比较各年复合收益，首尾年份不完整。', '',
              '|路径|四榜日均|主板日均|差（百分点）|四榜成交率|主板成交率|四榜胜年|', '|---|---:|---:|---:|---:|---:|---:|']
    for mode, ref in full['matched'].items():
        wins = sum(r['stats'][mode]['net'] > r['matched'][mode]['net'] for y, r in years.items() if y != '全部')
        lines.append(f"|{mode}|{stats[mode]['day']:+.3f}%|{ref['day']:+.3f}%|{ref['gap']:+.3f}|"
                     f"{stats[mode]['filled']/full['paired']:.1%}|{ref['filled']/full['market']['paired']:.1%}|{wins}/{len(years)-1}|")
    lines += ['', '### 每轮信号等权的模拟组合', '',
              '用每轮信号日净均值连乘，现金零息。组合每轮按配对股票重新等权，允许按比例缩放独立 2 万元子账户。'
              '这是理论净值，无法用单个 2 万元账户同时按原手数执行。组合最大回撤只看每轮结算点和初始本金，'
              '会漏掉轮内波动。单笔回撤按原函数用初始现金与逐日收盘权益计算。', '',
              f'各列按信号日归年，逐年重置本金，严格大于才计跑赢，分母 {len(years)-1} 年。首尾年份不完整。', '',
              '|路径|累计净收益|结算点最大回撤|胜一次建仓年数|胜主板年数|胜现金年数|',
              '|---|---:|---:|---:|---:|---:|']
    for name, s in stats.items():
        wins = '|'.join('—' if name == ref else str(n) for ref, n in s['wins'].items())
        lines.append(f"|{name}|{s['net']:+.2f}%|{s['dd']:.2f}%|{wins}|")
    lines += ['', '### 逐年组合净收益', '',
              '|年份|日数|四榜配对股次|主板配对股次|' + '|'.join(stats) + '|',
              '|---|' + '---:|' * (len(stats) + 3)]
    for y, v in years.items():
        if y != '全部':
            row = '|'.join(f"{s['net']:+.2f}%" for s in v['stats'].values())
            lines.append(f"|{y}|{v['days']}|{v['paired']}|{v['market']['paired']}|{row}|")
    lines += ['', '## 与上一轮存档核对', '',
              f"{data['original_table']['note']}", '',
              '直接调用 `lens_methods._path_table` 对照，九行全部展示字段和剔除计数一致。'
              '固定同一份 `bars.csv.gz` 行情，换成日线重建的同日期名单，按代码和日期核对。'
              f"两边共有 {common} 股次，仅存档 {old['raw']-common}，仅重建 {new['raw']-common}。"
              f"存档配对 {old['paired']} 股次。重建共 {new['raw']} 股次，配对 {new['days']} 日、{new['paired']} 股次。"
              '存档可能含历史补录，首板和连板会受涨停池与日线判定差异影响。', '',
              '|路径|存档股次均值|重建股次均值|存档信号日均值|重建信号日均值|', '|---|---:|---:|---:|---:|']
    for mode, a in old['stats'].items():
        b = new['stats'][mode]
        lines.append(f"|{mode}|{a['stock']:+.3f}%|{b['stock']:+.3f}%|{a['day']:+.3f}%|{b['day']:+.3f}%|")
    lines += ['', '## 抽样、成交和局限', '',
              f"- 用 `lab.history.load` 接续本地起步库和增量日线，截止 {data['through']}。"
              f"日历从 {data['first']} 开始，合并主板行情日期、本地上证指数和已核实交易日。"
              f"第 30 个交易日起每隔 {STEP} 个交易日取一次，跨年不重置，末尾留足 9 日。仅考察这一个固定起点。",
              '- `patterns.features` 和 `patterns.signals` 重建上市满 30 个成交日的四榜并集，同股同日去重。'
              '剔除接续失败股票从断点起的信号。主板对照从同日同龄门槛的合资格主板按代码排序后，'
              f'以 YYYYMMDD 整数为 NumPy default_rng 种子，不放回抽至多 {CONTROL_SIZE} 只，可包含四榜股，缺数不补。',
              '- 信号当日按已存名称及逐日 isST 排除已知 ST、退市整理等，未知保留。早年无完整历史身份，'
              '可能混入 ST 且统一 10% 涨跌幅可能错误。起步库缺部分退市股，有幸存者偏差。',
              '- 两组都逐股直接调用 `lens_methods._run_path`，全九条能结算才配对。因停牌缺价、昨收断链或延卖超时剔除，'
              '会利用事后可结算性筛样，可能低估尾部亏损。未成交留现金。',
              '- 全期沿用 `decision_auto.fees`，佣金万二点五、最低 5 元，过户费十万分之一，卖出印花税万五。'
              '未还原历年税费变动、滑点或盘口成交量。历史对照未做独立样本外验证。']
    for name, group in [('四榜', full), ('主板', full['market'])]:
        detail = '，'.join(f'{k} {n}' for k, n in group['excluded'].items()) or '无剔除'
        lines.append(f"- {name}原始 {group['raw']} 股次，{detail}，配对 {group['paired']} 股次，"
                     f"其中 {group['unknown']} 股次缺当日身份。")
    lines += ['', '## 复算', '', '在项目根目录用 PowerShell 和本机 Python 3.12 运行。', '', '```powershell',
              r'& "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe" -B -m ashare.path_audit',
              r'& "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe" -B -m pytest -q tests/test_path_audit.py',
              '```', '', '同目录 `results.json` 含原表、逐日名单差异、各年和全期统计及每轮组合收益。'
              '收益与回撤用百分数，loss 为 0 至 1 的亏损占比。', '']
    return '\n'.join(lines)


def main():
    result = audit()
    text = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)
    report = markdown(result)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / 'results.json').write_text(text, encoding='utf-8')
    (OUT / '报告.md').write_text(report, encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--offsets', choices=('original', 'identity', 'extended'))
    selected = parser.parse_args().offsets
    if selected:
        offsets(selected)
    else:
        main()
