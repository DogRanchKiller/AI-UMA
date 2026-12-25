"""离线重放 S478 的同批信号，独立计量止损和仓位的影响。"""
import csv
import json
from math import ceil, floor, prod
from statistics import fmean

from . import evo_history, evo_screen, evo_store, evo_trials, paths


ROOT = paths.DATA / 'research'
SOURCE = ROOT / '20261224-pullback-screen.json'
OUT = ROOT / 's478-risk'
MODES = ('原仓', '限额', '动态', '动态择时')
BUDGETS = {'低': (.005, .02), '中': (.01, .035), '高': (.015, .05)}


def prepare():
    batch = json.loads(SOURCE.read_bytes())
    if evo_store.digest(batch) != '4fe66d14c522efbe0b1810a4f22f43af291b4a383bd5af68beac5dd870a9d4fe':
        raise ValueError('S478 筛选原件有变化')
    row, = [r for r in batch['rows'].values() if r['spec']['id'] == 'S478']
    for name, sha in batch['sources'].items():
        if json.loads((evo_history.ROOT / f'{name}.receipt.json').read_bytes())['digest'] != sha:
            raise ValueError('历史数据已换版')
    frame, suspended = evo_history.load_bars(evo_history.ROOT)
    prices = evo_history.Prices(frame, suspended)
    days = prices.days
    selected = evo_screen.selections(frame, days, {'S478': row['spec']})['S478']
    lows = frame.loc[frame.code.isin({c for codes, _ in selected.values() for c in codes}),
                     ['date', 'code', 'low']].set_index(['date', 'code']).low
    split = days.index(batch['split'])
    indices = {d: i for i, d in enumerate(days)}
    windows = {}
    for part, start, stop in [('history', 0, split), ('holdout', split, len(days)), ('all', 0, len(days))]:
        stats, trials = evo_history.replay(prices, selected, 3, start, stop)
        if stats['partial'] or stats['unresolved']:
            raise ValueError(f'{part} 信号缺档或存在未结算批次')
        if part != 'all' and any(stats[k] != row[part][k] for k in ('n', 'filled', 'net', 'drawdown', 'stress', 'trimmed')):
            raise ValueError('未复现原始分段成绩')
        for trial in trials:
            i = indices[trial['start']]
            trial['dates'] = days[i+1:indices[trial['end']]+1]
            bars = trial['bars'] = {}
            for c in trial['codes']:
                if c in trial['cash_codes']:
                    continue
                bars[c] = []
                for q in prices.quotes(c, i+1, indices[trial['end']]+1):
                    bar = q.quotes[c]
                    bar['low'] = float(lows.at[q.day, c]) if not prices.halt[indices[q.day], prices.index[c]] else None
                    bars[c].append(bar)
        windows[part] = dict(stats=stats, trials=trials)
    return windows


def path(bars, stop, slow=False):
    """买入日只在收盘检查止损。其后触线按跳空价或向下取整至分，封死时保留卖单。"""
    marks = []
    pending = stopped = False
    value = 1.
    for day, bar in enumerate(bars):
        if bar['low'] is None:
            marks.append(value)
            continue
        units = value / (bar['pre'] if day else bar['open'])
        value = units * bar['close']
        if day and (pending or day > 3) and bar['open'] > bar['down']:
            return marks + [units * bar['open']], stopped
        if stop and not pending and day <= 3:
            test = units * bar['low'] if day else value
            if test <= 1 - stop + 1e-12:
                pending = stopped = True
                if day and not slow:
                    price = min(bar['open'], floor((1 - stop) / units * 100 + 1e-8) / 100)
                    if price > bar['down']:
                        return marks + [units * price], True
        marks.append(value)
        if day == 3 and bar['close'] > bar['down']:
            return marks, stopped
    raise ValueError('持仓尚未结清')


def allocation(count, mode, stop, drawdown, recent, budget='低'):
    if mode == '原仓':
        return 1 / count
    # 预留压力成本。无止损对照用 10% 估算，不保证损失上限。
    single, portfolio = BUDGETS[budget]
    cap = min(single, portfolio / count) / ((stop or .10) + .009)
    if mode == '限额':
        return cap
    if mode == '动态择时' and (len(recent) < 20 or prod(recent[-20:]) <= 1):
        return 0.
    return cap * max(0., 1 - drawdown / .07)


def replay(trials, mode, stop, *, lots=False, stress=False, slow=False, budget='低'):
    wealth = peak = 20000.
    worst = 0.
    pause = None
    recent, ledger = [], []
    filled = stopped = skipped = 0
    cost = (evo_trials._FEE + (6 if stress else 2) * evo_trials._SLIP) / 100
    for t in trials:
        weight = 0. if pause else allocation(len(t['codes']), mode, stop, 1 - wealth / peak, recent, budget)
        recent.append(t['stress'] if stress else t['net'])
        invested = 0.
        base = wealth
        nav = [base] * len(t['dates'])
        for bars in t['bars'].values():
            if not weight:
                continue
            amount = base * weight
            if lots:
                lot = 100 * bars[0]['open']
                n = floor(amount / lot)
                # 按模拟双边最低佣金补足小单成本。压力损失超预算就再减一手。
                risk = (stop or .10) + .009
                while n and mode != '原仓' and n*lot*risk + max(0, 10-n*lot*.003) > amount*risk + 1e-8:
                    n -= 1
                if not n:
                    skipped += 1
                    continue
                amount = n * lot
            fees = amount * cost + (max(0., 10 - amount*.003) if lots else 0.)
            marks, hit = path(bars, stop, slow)
            invested += amount
            filled += 1
            stopped += hit
            for j in range(len(nav)):
                nav[j] += amount * (marks[min(j, len(marks)-1)] - 1) - fees
        for date, wealth in zip(t['dates'], nav):
            peak = max(peak, wealth)
            dd = 1 - wealth / peak
            worst = max(worst, dd)
            if not pause and mode.startswith('动态') and dd >= .07 - 1e-12:
                pause = date
        ledger.append(dict(signal=t['start'], end=t['end'], exposure=100*invested/base,
                           net=wealth/base, equity=wealth, worst=100*worst))
    returns = sorted(x['net'] for x in ledger if x['exposure'])
    drop = min(ceil(len(returns)/20), sum(r > 1 for r in returns))
    return dict(active=len(returns), filled=filled, stops=stopped, skipped=skipped, pause=pause,
                exposure=fmean(x['exposure'] for x in ledger), net=100*(wealth/20000 - 1),
                drawdown=100*worst, trimmed=100*(prod(returns[:len(returns)-drop])-1), ledger=ledger)


def study(windows):
    results = []
    with (OUT / 'ledger.csv').open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(['区间','仓位','止损%','整手','预算','情景','信号日','批次结束','开仓占比%','收益倍数','期末净值元','截至该批最大回撤%'])
        for part, window in windows.items():
            for mode in MODES:
                for stop in (0, 7, 10):
                    settings = [(False, '低'), (True, '低')]
                    if mode.startswith('动态'):
                        settings.extend([(True, '中'), (True, '高')])
                    for lots, budget in settings:
                        row = dict(part=part, mode=mode, stop=stop, lots=lots, budget=budget)
                        for case, stress, slow in [('normal',False,False), ('stress',True,False), ('delay',True,True)]:
                            stats = replay(window['trials'], mode, stop/100, lots=lots, stress=stress,
                                           slow=slow, budget=budget)
                            for item in stats.pop('ledger'):
                                writer.writerow([part, mode, stop, lots, budget, case, *item.values()])
                            row[case] = stats
                        if not lots and mode == '原仓' and not stop:
                            for k in ('net', 'drawdown', 'trimmed'):
                                if round(row['normal'][k], 6) != window['stats'][k]:
                                    raise ValueError(f'{part} 原仓 {k} 与 S478 不一致')
                        results.append(row)
    (OUT / 'summary.json').write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding='utf8')
    return results


if __name__ == '__main__':
    OUT.mkdir(exist_ok=True)
    inputs = prepare()
    (OUT / 'baskets.json').write_text(json.dumps(inputs, ensure_ascii=False), encoding='utf8')
    print('对照组数', len(study(inputs)))
