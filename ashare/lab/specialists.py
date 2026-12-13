"""同一候选池、同一信号日，拆开特征、买点和资金约束的影响。"""
from statistics import fmean

import numpy as np

from . import challengers, position
from .adaptive import BASE, EXTRA, WAIT, _scores, pct


def _paired(rows, choices, reference, size):
    pairs = []
    for i, k in choices.items():
        if i + WAIT >= size:
            continue
        a, b = rows.y3.iat[k], rows.y3.iat[reference[i]]
        if np.isfinite(a) and np.isfinite(b):
            pairs.append((a, b))
    return dict(days=len(pairs), net=fmean(a for a,b in pairs) if pairs else None,
                delta=fmean(a-b for a,b in pairs) if pairs else None)


def _rank(rows, tape, records):
    dates = rows.i.to_numpy()
    starts = dates.searchsorted(np.arange(len(tape.days)+1))
    x = rows[BASE + EXTRA].to_numpy(dtype=float)
    y = rows.y3.to_numpy()
    prior = tape.index[dates-1, rows.j.to_numpy()]
    yesterday = (prior >= 0) & (tape.close[prior] >= tape.upper[prior]-.001) & (tape.high[prior] <= tape.upper[prior]+.001)
    groups = {'首板': rows.is_limit.to_numpy() & ~yesterday, '连板': rows.is_limit.to_numpy() & yesterday,
              **{g: rows[g].to_numpy() for g in ('突破','回调','修复')}}
    omit = {k: {} for k in EXTRA}
    models, peers = ({k: {} for k in groups} for _ in range(2))
    # 到期窗口与主模型一致。每次重训先算一段预测，后续各日只对本日截面排序。
    refit = 0
    for i in records:
        if i >= refit:
            refit = i+20
            train = np.arange(starts[max(0,i-WAIT-240)], starts[i-WAIT])
            train = train[np.isfinite(y[train])]
            origin = starts[i]
            test = x[origin:starts[min(refit,len(tape.days))]]
            full = _scores(x[train], test, y[train])
            removed = {}
            for col, name in enumerate(EXTRA, len(BASE)):
                keep = np.arange(x.shape[1]) != col
                removed[name] = _scores(x[train][:,keep], test[:,keep], y[train])
            trained = {}
            for g, mask in groups.items():
                sub = train[mask[train]]
                if len(np.unique(dates[sub])) >= 60:
                    trained[g] = _scores(x[sub], test, y[sub])
        left,right = starts[i:i+2]
        sl = slice(left-origin,right-origin)
        for name, scores in removed.items():
            omit[name][i] = int(left + np.argmax(scores[sl]))
        for g, scores in trained.items():
            pool = np.flatnonzero(groups[g][left:right])
            if pool.size:
                models[g][i] = int(left + pool[np.argmax(scores[sl][pool])])
                peers[g][i] = int(left + pool[np.argmax(full[sl][pool])])
    return omit, models, peers


def _accounts(ctx, rows, records, models):
    days = ctx['calendar'][min(records):]
    pools = {label: {i: r[key] for i,r in records.items() if r[key] is not None}
             for label,key in [('原四项','base'),('扩充','rich'),('过滤','filter'),('环境','adaptive')]}
    pools.update(models)
    codes = {rows.code.iat[k] for picks in pools.values() for k in picks.values()}
    quote = position._quotes(ctx['bars'], days, codes)
    accounts = {}
    for name, picks in pools.items():
        if not picks:
            continue
        signals = {ctx['calendar'][i]: (rows.code.iat[k],round(rows.close.iat[k]*100),25) for i,k in picks.items()}
        # 只有次日可以买入的报价才允许开仓，原持仓的退出始终按真实报价处理。
        blocked = {(ctx['calendar'][i+1],rows.code.iat[k]) for i,k in picks.items()
                   if i+1 < len(ctx['calendar']) and not rows.next_eligible.iat[k]}
        for case in ('fixed','exit'):
            stats, ledger = position._simulate(days, signals, quote, case, blocked=blocked)
            balance = position.CAPITAL
            for _, hold in ledger:
                balance += sum(amount for _,amount in hold.credits)
                for _, action, n, price, fee in hold.fills:
                    balance += (-n if action == '建仓' else n)*price-fee
            if balance != round(stats['cash']*100) or balance + sum(h.shares*h.mark for _,h in ledger) != round(stats['equity']*100):
                raise ValueError(f'{name} 组合账本与期末资产不符')
            accounts[name + ('·固定' if case == 'fixed' else '·跟踪')] = stats
    return accounts


def compare(ctx, rows, tape, records):
    if not records:
        return dict(lines=['暂无可分组训练的样本。'], features={}, models={}, accounts={})
    with challengers.blas_limit():
        omitted, models, peers = _rank(rows, tape, records)
    full = {i:r['rich'] for i,r in records.items()}
    size = len(tape.days)
    features = {k:_paired(rows,v,full,size) for k,v in omitted.items()}
    results = {k:_paired(rows,v,peers[k],size) for k,v in models.items()}
    accounts = _accounts(ctx, rows, records, models)
    labels = dict(zip(EXTRA, ('60日涨幅','均线斜率代理','价格位置','波幅','上影','市场宽度','涨停占比','同行相对强度',
                              '上方压力','收盘资金','三日流入','跟踪资金','跟踪三日流入','突破','涨停','回调','修复'), strict=True))
    lines = ['保留原四项，每次去掉一个新增输入重训。差值为去掉后减去完整模型，仅比较同日均有收益的首选。',
             '|去掉的输入|配对日|三日净均|差（点）|','|---|---:|---:|---:|']
    for stats in (features, results):
        if stats is results:
            lines.extend(['涨停候选按前一交易日是否封板分首板与连板。每组独立训练，基准为全池模型在同组内的首选。',
                          '|买点|配对日|三日净均|差（点）|','|---|---:|---:|---:|'])
        for key,r in stats.items():
            gap = '—' if r['delta'] is None else f"{r['delta']:+.4f}"
            lines.append(f"|{labels.get(key,key)}|{r['days']}|{pct(r['net'])}|{gap}|")
    lines.extend(['各组独立两万元，从首次样本外信号开始。首仓上限25%，按涨停价预留一手及费用，无法买入不补位。'
                  '按模拟费率逐笔扣费，收盘跌7%触发退出，固定持有三日，跟踪组盈利最长六日、收盘从峰值回撤5%退出，均次日开盘尝试卖出。',
                  '|组合|建仓|不足预算|净收益|最大回撤|费用（元）|期末（元）|','|---|---:|---:|---:|---:|---:|---:|'])
    for name,r in accounts.items():
        lines.append(f"|{name}|{r['entries']}|{r['budget_skips']}|{pct(r['net_pct'])}|{r['max_drawdown_pct']:.2f}%|{r['fees']:.2f}|{r['equity']:.2f}|")
    lines.append('这些对照复用同一段历史，多个比较中的领先可能来自偶然，未参与正式模拟和晋级。')
    return dict(features=features, models=results, accounts=accounts, lines=lines)
