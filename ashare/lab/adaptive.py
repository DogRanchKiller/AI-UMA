"""三日短线实验。每次只用此前已经完整到期的交易训练和选择形态。"""
from collections import Counter, defaultdict, deque
from statistics import fmean

import numpy as np

from . import challengers, learning, shortlist


WAIT = 7  # 次日入场、持有三日、卖出最多等三日
GROUPS = ('突破', '涨停', '回调', '修复')
BASE = ['r1', 'r5', 'r20', 'vx']
EXTRA = ['r60', 'slope', 'location', 'range_pct', 'wick', 'breadth', 'limit_share',
         'relative', 'pressure', 'flow', 'inflow_days', 'tracked_flow', 'tracked_three', *GROUPS]
CASES = {'base': '原四特征', 'rich': '扩充特征', 'filter': '再过滤失败', 'adaptive': '按环境选择'}


def _failures(rows, tape):
    # 标签只在训练窗及事后审计中使用，未成交或未到期没有失败标签。
    i, j = rows.i.to_numpy(), rows.j.to_numpy()
    labels = np.zeros((len(rows), 5), dtype=bool)
    valid = np.isfinite(rows.y3.to_numpy()) & (i + 3 < len(tape.days))
    for n in (1, 2, 3):
        valid[valid] = tape.index[i[valid] + n, j[valid]] >= 0
    a, b, c = [tape.index[i[valid] + n, j[valid]] for n in (1, 2, 3)]
    price, adj = tape.close, tape.adj
    labels[valid, 0] = tape.open[a] <= tape.preclose[a] * .98
    labels[valid, 1] = (tape.high[a] >= tape.open[a] * 1.03) & (price[a] < tape.open[a])
    labels[valid, 2] = rows['突破'][valid] & (price[a] * adj[a] < rows.high20[valid] * tape.adj[tape.index[i[valid], j[valid]]])
    labels[valid, 3] = ((price[b] * adj[b] < price[a] * adj[a])
                        & (price[c] * adj[c] < price[b] * adj[b]))
    labels[valid, 4] = rows.y3[valid] <= -3
    return labels, valid


def _scores(train, test, target):
    # 稀疏数据仅按训练窗口均值补齐。缺失项在标准化后贡献为零。
    seen = np.isfinite(train)
    means = np.nansum(train, axis=0) / np.maximum(seen.sum(axis=0), 1)
    x = np.where(seen, train, means)
    design = np.column_stack((np.ones(len(x)), x, target))
    center, inv, weights = learning._fit(design.T @ design)
    return ((np.where(np.isfinite(test), test, means) - center) * inv) @ weights


def _walk(rows, failures, complete, days, market):
    x = rows[BASE + EXTRA].to_numpy(dtype=float)
    y = rows.y3.to_numpy(dtype=float)
    end = rows.end3.to_numpy(dtype=object, na_value='')
    dates = rows.i.to_numpy()
    valid = (np.isfinite(y) & (end > rows.date.to_numpy())
             & (end <= np.asarray(days)[np.minimum(dates + WAIT, len(days)-1)]))
    failed = failures.any(axis=1).astype(float)
    membership = rows[list(GROUPS)].to_numpy(dtype=bool)
    records, past = {}, defaultdict(deque)
    start = dates.searchsorted(np.arange(len(days)+1))
    refit = 0
    for i, day in enumerate(days):
        matured = i - WAIT - 1
        if matured in records:
            prev = records[matured]
            for group, k in prev['choices'].items():
                if valid[k] and np.isfinite(market[matured]):
                    past[prev['state'], group].append((matured, y[k], y[k] - market[matured]))
        left, right = start[i:i+2]
        if left == right or i <= WAIT:
            continue
        if i >= refit:
            train = np.arange(start[max(0, i-WAIT-240)], start[i-WAIT])
            train = train[valid[train]]
            if len(np.unique(dates[train])) < 60:
                continue
            refit = i + 20
            window = slice(left, start[min(refit, len(days))])
            basic = _scores(x[train, :4], x[window, :4], y[train])
            rich = _scores(x[train], x[window], y[train])
            observed = train[complete[train]]
            if len(np.unique(dates[observed])) < 60:
                refit = i + 1
                continue
            risk = _scores(x[observed], x[window], failed[observed])
            origin = left
        sl = slice(left-origin, right-origin)
        base = left + int(np.argmax(basic[sl]))
        best = left + int(np.argmax(rich[sl]))
        safe = risk[sl] <= 0  # 岭回归去截距，零点为训练窗失败率
        state = rows.state.iat[left]
        choices, scores = {}, {}
        for n, group in enumerate(GROUPS):
            pool = np.flatnonzero(membership[left:right, n] & safe)
            if not len(pool):
                continue
            choices[group] = left + int(pool[np.argmax(rich[sl][pool])])
            history = past[state, group]
            while history and history[0][0] < i - 500:
                history.popleft()
            if len(history) >= 20 and fmean(r[1] for r in history) > 0:
                edge = fmean(r[2] for r in history)
                if edge > 0:
                    scores[group] = edge
        group = max(scores, key=scores.get, default=None)
        records[i] = dict(day=day, state=state, choices=choices, group=group,
                          base=base, rich=best, filter=best if safe[best-left] else None,
                          adaptive=choices.get(group))
    return records


def _summary(samples):
    # 只将事前主动空仓计为零，持仓结果缺失则从比较中排除。
    active = [v for v in samples if v is not None]
    return dict(days=len(samples), trades=len(active), cash=len(samples)-len(active),
                mean_pct=sum(active)/len(samples) if samples else None,
                trade_pct=fmean(active) if active else None,
                losses=sum(v < 0 for v in active), gains=sum(v > 0 for v in active))


def study(ctx, tape):
    rows, coverage = shortlist.build(ctx, tape)
    failures, complete = _failures(rows, tape)
    days, panel = tape.days, ctx['panel']
    market = panel.y3.groupby(panel.date).mean().reindex(days).to_numpy()
    with challengers.blas_limit():
        records = _walk(rows, failures, complete, days, market)
    samples = {key: [] for key in CASES}
    samples['market'] = []
    rejected, states = [], defaultdict(Counter)
    reasons, orders, filled = Counter(), Counter(), Counter()
    groups = defaultdict(list)
    flags = ('低开≥2%', '冲高回落', '跌回突破位下', '连续两天下跌', '三日净亏≥3%')
    pairs, excluded = [], 0
    for i, r in records.items():
        if i+WAIT >= len(days):
            continue
        states[r['state']][r['group'] or '空仓'] += 1
        for group, k in r['choices'].items():
            outcome = rows.y3.iat[k]
            if np.isfinite(outcome) and np.isfinite(market[i]):
                groups[r['state'], group].append((float(outcome), float(outcome - market[i])))
        for key in CASES:
            k = r[key]
            if k is not None:
                orders[key] += 1
                a = tape.index[i+1, rows.j.iat[k]]
                if rows.next_eligible.iat[k] and tape.open[a] < tape.upper[a]:
                    filled[key] += 1
        values = {key: float(rows.y3.iat[r[key]]) if r[key] is not None else None for key in CASES}
        if values['filter'] is None and np.isfinite(values['rich']):
            rejected.append(values['rich'])
            if complete[r['rich']]:
                reasons.update(name for name, flag in zip(flags, failures[r['rich']]) if flag)
            else:
                reasons['标签缺档'] += 1
        if not np.isfinite(market[i]) or any(v is not None and not np.isfinite(v) for v in values.values()):
            excluded += 1
            continue
        values['market'] = float(market[i])
        for key, v in values.items():
            samples[key].append(v)
        pairs.append(dict(date=r['day'], end=days[i+WAIT], model=values['adaptive'], **values))
    metrics = {k: _summary(v) for k, v in samples.items()}
    for key in CASES:
        metrics[key].update(orders=orders[key], filled=filled[key], cash_all=len(pairs) + excluded - orders[key])
    metrics['environments'] = [dict(state=s, group=g, n=len(v), selected=states[s][g],
                                    net=fmean(a for a,b in v), excess=fmean(b for a,b in v))
                               for (s,g),v in sorted(groups.items())]
    metrics['years'] = {year: {key: _summary([p[key] for p in pairs if p['date'].startswith(year)])
                               for key in samples} for year in sorted({p['date'][:4] for p in pairs})}
    metrics.update(excluded=excluded, rejected=_summary(rejected), failures=dict(reasons),
                   states={k: dict(v) for k,v in states.items()}, coverage=coverage)
    return rows, records, pairs, metrics


def pct(v):
    return '—' if v is None else f'{v:+.3f}%'


def run(ctx):
    from . import promotion, specialists, timing

    tape = shortlist.Tape(ctx)
    rows, records, pairs, m = study(ctx, tape)
    split = specialists.compare(ctx, rows, tape, records)
    times = timing.compare(ctx, tape, rows, records, WAIT)
    gate = promotion.evaluate(ctx, rows, records, pairs, WAIT)
    c, rejected = m['coverage'], m['rejected']
    summary = (f"{len(pairs):,} 个共同信号日，原四特征 {pct(m['base']['mean_pct'])}，"
               f"扩充后 {pct(m['rich']['mean_pct'])}，过滤后 {pct(m['filter']['mean_pct'])}，"
               f"按环境选择 {pct(m['adaptive']['mean_pct'])}，同日全样本 {pct(m['market']['mean_pct'])}。"
               if pairs else '尚无留足训练和结算时间的共同样本。')
    audit = (f"过滤掉的首选中，{rejected['days']} 笔可核，避开 {rejected['losses']} 笔亏损，"
             f"错过 {rejected['gains']} 笔盈利，原本平均 {pct(rejected['trade_pct'])}。")
    lines = [summary, '共同日按日等权，空仓记零。仅成交列只看有完整收益的交易。持有期重叠，不能累加。',
             '|方法|空仓日|三日净均|仅成交|', '|---|---:|---:|---:|']
    for k, name in CASES.items():
        v = m[k]
        lines.append(f"|{name}|{v['cash']}|{pct(v['mean_pct'])}|{pct(v['trade_pct'])}|")
    lines.extend([f"全部到期信号中 {m['excluded']} 日因未成交或缺结果排除。以下为配对前按日线估算的开盘成交。",
                  '|方法|主动空仓|成交/委托|', '|---|---:|---:|'])
    for k, name in CASES.items():
        lines.append(f"|{name}|{m[k]['cash_all']}|{m[k]['filled']}/{m[k]['orders']}|")
    lines.extend([audit, '失败事件可重叠。' + '、'.join(f'{k} {n} 笔' for k,n in m['failures'].items()),
                  '逐年三日净均按信号年分组。', '|年份|原四项|扩充|过滤|环境|全样本|', '|---|---:|---:|---:|---:|---:|'])
    for year, groups in m['years'].items():
        lines.append(f'|{year}|' + '|'.join(pct(v['mean_pct']) for v in groups.values()) + '|')
    lines.extend(['各环境中每种形态通过过滤的首选，按各自可核结果统计。采用次数按全部到期决策统计。',
                  '|环境与形态|可核|净均|较全样本（点）|采用|', '|---|---:|---:|---:|---:|'])
    for v in m['environments']:
        lines.append(f"|{v['state']}·{v['group']}|{v['n']}|{pct(v['net'])}|{v['excess']:+.3f}|{v['selected']}|")
    lines.extend([
        f"突破、涨停、回调、修复按量比各取前十，去重后 {c['rows']:,} 个股票日，身份可核 {c['identities']:,}。",
        '突破要求收过前20日高且量比至少1.5。回调要求收盘在20日线上、20日线高于60日线、五日下跌。修复要求在20日线下、当日涨且五日跌。',
        '用近240个市场日内至少60个有效信号日，每20日重训。训练与形态选择均隔开7个交易日。原四项为1、5、20日涨幅及量比。',
        f"另加60日趋势、均线、波幅、上影、市场宽度、涨停占比与形态。同行五日相对强度可核 {c['relative']:,} 次，"
        f"前60日高于现价的成交量占比 {c['pressure']:,} 次，仅近似上方压力。收盘资金占比 {c['flow']} 次，连续三日同源可核 {c['inflow_days']} 次。"
        f"新浪回补跟踪组另列，单日 {c['tracked_flow']} 次、连续三日 {c['tracked_three']} 次。资金覆盖有限，缺值用训练均值，训练期全缺则不赋权。",
        '另用岭回归拟合任一失败事件，高于训练期平均风险则跳过首选。低开对次日参考价，冲高回落要求首日最高较开盘涨至少3%且收阴，连续下跌看买入后两日复权收盘。',
        '环境方案从各形态通过过滤的股票里各选一只，再看过去500日同环境同形态已成熟结果。至少20笔且净均、超额均为正，取超额最高的形态，否则空仓。',
        '### 入场和退出', *times['lines'], '### 分买点和组合验证', *split['lines'], '### 三日模型晋级', *gate['lines']])
    return dict(title='三日选股、成交与晋级', summary=summary + gate['verdict'], lines=lines,
                metrics=m, timing=times, split=split, gate=gate, audit=audit)
