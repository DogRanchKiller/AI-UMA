"""按失败条件生成 R1 研究候选。只写隔离目录，每次运行保留独立回执。"""
from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from datetime import datetime
from math import ceil, prod
from pathlib import Path

import numpy as np
import pandas as pd

from . import evo_history as history, paths, patterns


ROOT = history.ROOT.parent / 'evo-r1'
SPEC = paths.ROOT / 'docs' / '失败案例驱动策略实验R1.md'
CAPITAL = 2_000_000  # 分
PARENTS = {'A': '7cd584', 'B': 'ed99bd', 'C': 'ead3ce'}
NAMES = {'A': '连板冷却', 'B': '突破回踩', 'C': '缩量低吸'}
MODES = ('原信号首名', '新买点', '趋势退出', '动态降仓', '分批进退')
STRESS = ('三倍滑点', '半量成交', '买入晚一天', '止损晚卖')


def digest(file):
    with file.open('rb') as src:
        return hashlib.file_digest(src, 'sha256').hexdigest()


def save(file, data):
    with file.open('x', encoding='utf8') as out:
        json.dump(data, out, ensure_ascii=False, indent=2, allow_nan=False)


def proposals(frame, old):
    train = frame[frame.part.eq('history')]
    selected = {}
    for key, prefix in PARENTS.items():
        version, = [v for v in old if v.startswith(prefix)]
        sample = train[train.version.eq(version)]
        if len(sample) < 60 or sample.net.prod() >= 1:
            continue
        blocked = sample.delayed.gt(0)
        if not {'A': blocked.mean() >= .1, 'B': sample.loc[~blocked, 'net'].mean() < 1,
                'C': sample.gross.prod() > 1}[key]:
            continue
        selected[key] = dict(name=NAMES[key], parent=version, source=old[version]['name'], n=len(sample),
                             delayed=int(blocked.sum()), delayed_mean=100*(sample.loc[blocked, 'net'].mean()-1)
                             if blocked.any() else None, ordinary_mean=100*(sample.loc[~blocked, 'net'].mean()-1)
                             if not blocked.all() else None, gross=100*(sample.gross.prod()-1),
                             net=100*(sample.net.prod()-1), worst=sample.nsmallest(3, 'net')[
                                 ['start', 'end', 'codes', 'net', 'delayed']].to_dict('records'))
    return selected


def registration():
    source = history.ROOT
    files = [SPEC, *(source / n for n in ('daily_bs.parquet', 'meta.csv', 'trials.csv', 'results.json'))]
    old = json.loads((source / 'results.json').read_bytes())
    rows = pd.read_csv(source / 'trials.csv', float_precision='round_trip')
    return dict(inputs={f.name: digest(f) for f in files}, split=old['meta']['split'],
                proposals=proposals(rows, old['strategies']))


def register():
    ROOT.mkdir(parents=True, exist_ok=True)
    target = ROOT / 'registration.json'
    data = registration()
    if target.exists():
        if json.loads(target.read_bytes())['study'] != data:
            raise ValueError('R1 输入或候选变更，须另起版本')
    else:
        save(target, dict(created=datetime.now().astimezone().isoformat(), study=data))
    return target


class Panel(history.Prices):
    def __init__(self, frame, suspended):
        super().__init__(frame, suspended)
        self.codes = list(self.index)
        rows = pd.Index(self.days).get_indexer(frame.date), frame.code.map(self.index).to_numpy()
        for field in ('low', 'high', 'volume', 'amount', 'boards', 'pullback', 'breakout'):
            a = np.zeros(self.market.shape, frame[field].dtype)
            a[rows] = frame[field]
            setattr(self, field, a)
        self.breadth = (self.market & (self.close > self.preclose)).sum(1) / self.market.sum(1).clip(min=1)
        self.ma5 = np.zeros_like(self.close)
        self.signals = self._signals()
        for name in ('open', 'high', 'low', 'close', 'preclose', 'lu', 'ld'):
            setattr(self, name, np.rint(np.nan_to_num(getattr(self, name)) * 100).astype('int32'))
        self.ma5 *= 100

    def _signals(self):
        # 停牌打断入选资格，已持有的均线仍按有成交的日线计算。
        out = {k: {} for k in NAMES}
        window = np.zeros((20, len(self.codes)))
        continuous = np.zeros(len(self.codes), int)
        for i in range(len(self.days)):
            traded = np.isfinite(self.close[i])
            ratio = np.divide(self.preclose[i], window[0], out=np.ones(len(self.codes)),
                              where=traded & (window[0] > 0))
            window[1:, traded] = window[:-1, traded]*ratio[traded]
            window[0, traded] = self.close[i, traded]
            continuous = (continuous+1) * self.market[i]
            self.ma5[i] = window[:5].mean(0)
            if i < 19 or self.breadth[i] < .35:
                continue
            eligible = (continuous >= 20) & (self.amount[i] >= 2e8)
            ma20 = window.mean(0)
            c = self.close[i]
            yesterday = self.boards[i-1]
            a = ((yesterday >= 2) & (self.boards[i] == 0) & (self.volume[i] < self.volume[i-1])
                 & (c >= self.open[i]) & (c >= self.ma5[i]) & (np.abs(1/ratio-1) <= .20+1e-12))
            b = np.zeros(len(c), bool)
            score = np.zeros(len(c))
            comparable = np.ones(len(c), bool)
            seen = np.zeros(len(c), bool)
            for j in range(1, 4):
                t = i-j
                comparable &= np.abs(self.close[t]/self.preclose[t+1]-1) <= .20+1e-12
                latest = self.breakout[t] & ~seen & comparable
                seen |= self.breakout[t]
                b |= (latest & (self.volume[i] < self.volume[t]) & (self.low[i] <= window[j])
                      & (c >= .97*window[j]) & (c <= 1.03*window[j]) & (c >= ma20))
                score[latest] = self.close[t, latest]/self.preclose[t, latest]
            dip = self.pullback[i] & (self.ma5[i] > ma20) & (2*c >= self.low[i]+self.high[i])
            for key, candidates, rank in [('A', a, yesterday), ('B', b, score), ('C', dip, self.amount[i])]:
                choices = np.flatnonzero(eligible & candidates)
                if len(choices):
                    out[key][i] = int(choices[rank[choices].argmax()])
        return out


def fee(value, slip):
    return max(500, (value*15+5000)//10000) + (value*slip+5000)//10000


def order(budget, limit, slip):
    shares = budget // (100*limit) * 100
    while shares and shares*limit + fee(shares*limit, slip) > budget:
        shares -= 100
    return shares


def buy(px, signal, day, j, key, budget, stress='', adding=False):
    slip = 30 if stress == '三倍滑点' else 10
    ref = int(px.close[signal, j])
    ceiling = (ref * {'A': 100, 'B': 101, 'C': 97, 'old': 110}[key]+50)//100
    shares = order(budget, ceiling, slip)
    if not shares:
        return 0, 0, '不足一手'
    if stress == '半量成交' and not adding:
        shares = shares//200*100
        if not shares:
            return 0, 0, '半量不足一手'
    for t in range(signal+1, day+1):
        if px.halt[t, j] or px.st[t, j]:
            return 0, 0, '停牌或ST'
        if not px.open[t, j]:
            return 0, 0, '缺价'
        if px.preclose[t, j] != px.close[t-1, j]:
            return 0, 0, '除权换价'
    op = int(px.open[day, j])
    if op >= px.lu[day, j]:
        return 0, 0, '涨停'
    if op > ceiling:
        if key != 'C' or px.low[day, j] >= ceiling or ceiling <= px.ld[day, j]:
            return 0, 0, '超价或未穿价'
        op = ceiling
    return shares, op, ''


def cycle(px, signal, j, key, mode, stress, balance, budget, end):
    """一次独占资金的周期。只处理上一收盘决定的指令和事先有效的保护价。"""
    start = signal + 1 + int(stress == '买入晚一天')
    shares, entry, reject = buy(px, signal, start, j, 'old' if mode == 0 else key,
                                budget*6//10 if mode == 4 else budget, stress)
    if reject:
        return start, reject, [], [], []
    slip = 30 if stress == '三倍滑点' else 10
    events, marks, lots = [], [], []
    cash = balance

    def fill(action, qty, price):
        nonlocal cash
        amount = qty * price
        cost = fee(abs(amount), slip)
        cash -= amount + cost
        events.append(dict(day=px.days[i], action=action, qty=qty, price=price, fee=cost, cash=cash))

    def sell(qty, price, reason):
        fill(reason, -qty, price)
        while qty:
            lot = lots[0]
            assert lot[0] < i
            take = min(qty, lot[1])
            lot[1] -= take
            qty -= take
            if not lot[1]:
                lots.pop(0)

    pending = ''
    added = trimmed = False
    waits = []
    peak = 0
    for i in range(start, end):
        if px.halt[i, j]:
            waits.append((px.days[i], '停牌'))
            if mode < 2 or i-start >= 9:
                pending = '到期延卖'
            elif pending == '加仓':
                pending = ''
            marks.append(marks[-1])
            continue
        op, close, pre, down, low, high = (int(a[i, j]) for a in
                                           (px.open, px.close, px.preclose, px.ld, px.low, px.high))
        if not op:
            return i, '持有缺价', events, marks, waits
        if i == start:
            fill('买入', shares, entry)
            lots.append([i, shares, entry])
            reserve = budget - (balance-cash)
        elif pre != mark:
            credit = (mark-pre)*sum(lot[1] for lot in lots)
            cash += credit
            events.append(dict(day=px.days[i], action='除权折现', qty=0, price=0, fee=0, cash=cash, credit=credit))
            for lot in lots:
                lot[2] = round(lot[2]*pre/mark)
            peak, entry = round(peak*pre/mark), round(entry*pre/mark)
        mark = close
        qty = sum(lot[1] for lot in lots)
        if pending == '加仓':
            n, price, reason = buy(px, i-1, i, j, 'B', reserve, stress, adding=True)
            if n and price > entry:
                fill('加仓', n, price)
                lots.append([i, n, price])
            else:
                waits.append((px.days[i], '未加仓：'+(reason or '回落至成本')))
            pending = ''
        elif pending:
            if op <= down:
                waits.append((px.days[i], '跌停延卖'))
                if pending == '减仓':
                    pending = '保护退出'
            else:
                sell(qty//200*100 if pending == '减仓' else qty, op, pending)
                pending = ''
        elif mode < 2 and i > start:
            if close <= down:
                pending = '到期延卖'
                waits.append((px.days[i], '跌停延卖'))
            else:
                sell(qty, close, '固定退出')

        if mode >= 2 and lots and not pending:
            # 先执行各批预设止损，今天新增的份额只能从明天起卖出。
            for lot in list(lots):
                stop = (lot[2]*93+50)//100
                if lot[0] == i or (op > stop and low >= stop):
                    continue
                if stress == '止损晚卖' or op <= down or close <= down:
                    pending = '止损延卖'
                    waits.append((px.days[i], pending))
                    break
                # 减仓按先进先出；止损只处置触发的那批。
                fill('止损', -lot[1], min(stop, op))
                lots.remove(lot)
                added = True
        held = sum(lot[1] for lot in lots)
        marks.append((cash, held*close))
        if not held:
            return i, '', events, marks, waits
        if mode < 2 or pending:
            continue
        peak = max(peak, close)
        if any(close <= (lot[2]*93+50)//100 for lot in lots):
            pending = '收盘止损'
        elif px.st[i, j]:
            pending = '转ST'
        elif close < px.ma5[i, j]:
            pending = '破五日线'
        elif close*100 <= peak*95:
            pending = '回撤保护'
        elif (high-max(op, close))*100 >= 3*pre:
            pending = '长上影'
        elif px.volume[i-1, j] > 0 and px.volume[i, j] >= 1.5*px.volume[i-1, j] and close*100 <= pre*101:
            pending = '放量滞涨'
        elif i-start >= 9:
            pending = '到期退出'
        elif mode == 4:
            if not trimmed and peak > entry and close*100 <= peak*97 and held >= 200:
                pending, trimmed, added = '减仓', True, True
            elif not added and close*100 >= entry*103 and close >= px.ma5[i, j]:
                pending, added = '加仓', True
    return end-1, '期末未结', events, marks, waits


def simulate(px, picks, key, mode, start, end, stress=''):
    balance = peak = CAPITAL
    streak = longest = 0
    nav = np.full(end-start, CAPITAL, dtype=np.int64)
    invested = np.zeros(end-start, dtype=np.int64)
    cursor = start
    ledger, ratios, problems = [], [], []
    counts = Counter()
    for i in range(start, end-15):
        if i not in picks:
            continue
        if i < cursor:
            counts['资金占用'] += 1
            continue
        j = picks[i]
        reduce = mode >= 3 and (px.breadth[i] < .5 or balance*100 <= peak*95 or streak >= 2)
        budget = balance//(10 if reduce else 5)
        last, issue, fills, marks, waits = cycle(px, i, j, key, mode, stress, balance, budget, end)
        row = dict(signal=px.days[i], code=px.codes[j], budget=budget, before=balance, end=px.days[last],
                   status=issue or '结算', fills=fills, waits=waits)
        ledger.append(row)
        if not fills:
            nav[cursor-start:last-start] = balance
            counts[issue] += 1
            if issue == '缺价':
                problems.append(px.days[i]+issue)
            cursor = last
            continue
        if reduce:
            counts['降仓成交'] += 1
        for event in fills:
            counts[event['action']] += 1
        for _, why in waits:
            counts[why] += 1
        first = i+1+int(stress == '买入晚一天')
        nav[cursor-start:first-start] = balance
        for t, (money, value) in enumerate(marks, first-start):
            nav[t] = money+value
            invested[t] = value
            peak = max(peak, money+value)
        if issue:
            problems.append(px.days[i]+issue)
            cursor = first+len(marks)
            balance = sum(marks[-1])
            break
        cursor = last+1
        after = marks[-1][0]
        row.update(after=after, pnl=after-balance, days=len(marks))
        ratios.append(after/balance)
        streak = streak+1 if after < balance else 0
        longest = max(streak, longest)
        balance = after
    nav[cursor-start:] = balance
    # 未成交期间仍按上次结算后的余额计价。
    path = np.r_[CAPITAL, nav]
    kept = sorted(ratios)
    remove = min(ceil(len(kept)/20), sum(x > 1 for x in kept))
    kept = kept[:len(kept)-remove]
    annual = {}
    for year in sorted(set(d[:4] for d in px.days[start:end])):
        ix = [i for i,d in enumerate(px.days[start:end]) if d.startswith(year)]
        annual[year] = float(100*(nav[ix[-1]]/path[ix[0]]-1))
    stats = dict(n=len(ratios), wins=sum(v > 1 for v in ratios), net=100*(int(nav[-1])/CAPITAL-1),
                 drawdown=float(100*(1-path/np.maximum.accumulate(path)).max()), streak=longest,
                 trimmed=100*(prod(kept)-1) if kept else None, worst=100*(min(ratios)-1) if ratios else None,
                 exposure=float(100*(invested/nav).mean()), counts=dict(counts), issues=problems, annual=annual)
    return stats, ledger, nav, invested


def evaluate(group, minimum):
    main = group[MODES[-1]]
    failures = []
    if main['n'] < minimum:
        failures.append(f"仅{main['n']}/{minimum}期")
    if main['issues'] or group[MODES[0]]['issues']:
        failures.append('报价或结算待核')
    if main['net'] <= 0:
        failures.append('净收益非正')
    if main['drawdown'] > 10:
        failures.append('回撤超限')
    if main['net'] <= group[MODES[0]]['net']:
        failures.append('未超旧信号首名')
    for name in ('四榜', '主板'):
        if group[name]['missing']:
            failures.append(name+'对照待核')
        elif main['net'] <= group[name]['p90']:
            failures.append('未超'+name+'P90')
    if not main['trimmed'] or main['trimmed'] < 0:
        failures.append('剔除后非正或无样本')
    for case in STRESS:
        if group[case]['issues'] or not group[case]['n'] or group[case]['net'] <= 0:
            failures.append(case+'未通过')
    return failures


def study(px, parents, split, directory):
    rng = np.random.default_rng(20261220)
    results, ledger, curves = {}, [], []
    for key, original in parents.items():
        picks = px.signals[key]
        results[key] = {}
        for part, a, b, minimum in [('前段', 0, split, 60), ('后段', split, len(px.days), 20)]:
            group = {}
            for mode, case in enumerate(MODES+STRESS):
                stats, trades, nav, invested = simulate(px, picks if mode else original, key, min(mode, 4),
                                                       a, b, case if case in STRESS else '')
                group[case] = stats
                ledger.extend(dict(key=key, part=part, case=case, **t) for t in trades)
                curves.append(pd.DataFrame(dict(key=key, part=part, case=case, day=px.days[a:b],
                                                equity=nav, invested=invested)))
            for label, pool in [('四榜', px.picks), ('主板', px.market)]:
                dates = [i for i in picks if a <= i < b-15]
                choices = {i: rng.choice(np.flatnonzero(pool[i]), 20) for i in dates if pool[i].any()}
                samples = []
                for j in range(20):
                    sampled = {i: int(row[j]) for i, row in choices.items()}
                    stats = simulate(px, sampled, key, 4, a, b)[0]
                    samples.append({k: stats[k] for k in ('net', 'n', 'issues')})
                med, p90 = np.percentile([s['net'] for s in samples], [50, 90])
                group[label] = dict(median=float(med), p90=float(p90), samples=samples,
                                    missing=len(dates)-len(choices)+sum(bool(s['issues']) for s in samples))
            group['failed'] = evaluate(group, minimum)
            results[key][part] = group
    save(directory/'ledger.json', ledger)
    pd.concat(curves).to_csv(directory/'daily.csv', encoding='utf-8-sig', index=False)
    save(directory/'results.json', results)
    return results, ledger


def report(plan, results, ledger, old):
    def pct(x):
        return '—' if x is None else f'{x:+.2f}%'

    passed = sum(all(not g['failed'] for g in pair.values()) for pair in results.values())
    lines = ['# 失败案例驱动的新策略实验 R1', '',
             f'**{len(results)} 个主版本，{passed} 个通过两段全部检验。** 每段以 2 万元重新起算。'
             '收益是整段扣费后的账户收益，包含空仓。以前看过后段历史，不能算登记后的独立验证。', '',
             '前段 2018-01-02 至 2023-12-20，后段 2023-12-21 至 2026-12-18。'
             '保留所有失败版本，只检验事先指定的分批进退版，其他列用来解释变化。', '',
             '## 失败案例与新假设', '']
    for k, item in plan['proposals'].items():
        worst = item['worst'][0]
        lines.append(f"- **{k} {item['name']}**：原{item['source']}前段 {item['n']} 期，延卖 {item['delayed']} 期，"
                     f"延卖/正常单期均值 {pct(item['delayed_mean'])} / {pct(item['ordinary_mean'])}，"
                     f"累计毛收益 {pct(item['gross'])}，净收益 {pct(item['net'])}。最差信号日 {worst['start']}，"
                     f"该篮子 {pct((worst['net']-1)*100)}。原全篮子后段 {pct(old[item['parent']]['holdout']['net'])}。")
    lines += ['', '延卖是事后标签，不能拿来提前过滤。A 等连板打开、缩量企稳；B 等突破后缩量回踩；C 在涨停回调时限价低吸。', '',
              '## 分步对照', '', '同一行从左到右依次更换一个环节。各自独立管理资金，占用和错过的信号会不同。原信号首名也按整手和 20% 预算重跑，不能与上轮满额篮子直接比。', '',
              '|策略|分段|原信号首名|新买点|再改退出|再降仓|再分批（主版）|盈利/结算|最大回撤|平均收盘仓位|最长连亏|',
              '|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
    for k, pair in results.items():
        for part, g in pair.items():
            m = g[MODES[-1]]
            steps = '|'.join(pct(g[x]['net']) for x in MODES)
            lines.append(f"|{k} {NAMES[k]}|{part}|{steps}|{m['wins']}/{m['n']}|{m['drawdown']:.2f}%|{m['exposure']:.2f}%|{m['streak']}|")
    lines += ['', '## 压力和抽样对照', '', '同信号日分别抽四榜、主板各 20 个账户，列中位数 / 第 90 百分位。对照缺失阻断通过。半量按整手向下取整，余单取消。', '',
              '|策略|分段|三倍滑点|半量成交|晚一天买|止损晚卖|剔除最高 5%|四榜|主板|',
              '|---|---|---:|---:|---:|---:|---:|---:|---:|']
    for k, pair in results.items():
        for part, g in pair.items():
            stress = '|'.join(pct(g[x]['net']) for x in STRESS)
            refs = '|'.join(pct(g[x]['median'])+' / '+pct(g[x]['p90']) for x in ('四榜', '主板'))
            lines.append(f"|{k}|{part}|{stress}|{pct(g[MODES[-1]]['trimmed'])}|{refs}|")
    lines += ['', '## 未通过原因、执行与反例', '']
    for k, pair in results.items():
        for part, g in pair.items():
            m = g[MODES[-1]]
            counts = m['counts']
            trades = [t for t in ledger if t['key']==k and t['part']==part and t['case']==MODES[-1] and 'pnl' in t]
            lines += [f"### {k} {NAMES[k]} · {part}", '', '、'.join(g['failed']) or '仅历史数值通过', '',
                      '；'.join(f'{a} {counts.get(a,0)}' for a in ('降仓成交','加仓','减仓','不足一手','超价或未穿价','资金占用','跌停延卖'))+'。', '',
                      '年度净收益：'+'，'.join(f'{y} {pct(v)}' for y,v in m['annual'].items())+'。', '']
            if trades:
                for title, fn in [('最差', min), ('最好', max)]:
                    t = fn(trades, key=lambda x: x['pnl'])
                    lines.append(f"- {title}金额：{t['code']}，信号 {t['signal']}，{t['fills'][0]['day']} 买入，"
                                 f"{t['end']} {t['fills'][-1]['action']}，净额 {t['pnl']/100:+.2f} 元。")
                lines.append('')
    lines += ['## 使用限制与证据', '', '单股、整数手、T+1，收盘决策次日执行，保护单预设。双边每边费用 0.15% 最低 5 元、滑点 0.10%。'
              '低吸须开盘可买或盘中严格穿价。停牌保持估值，封跌停延卖，除权差额按参考价折现。7% 是触发线，不保证成交价。', '',
              '日线不能验证真实排队、分钟级延迟和成交量分配。没有多年同口径资金、事件和竞价资料，不推断这些条件的效果。'
              '均为隔离研究，不改进化账。金额明细单位为分，股数为股，负数表示卖出。', '',
              '[研究登记](../registration.json) · [规格](../../../../docs/失败案例驱动策略实验R1.md) · [逐笔及未成交](ledger.json) · [每日权益](daily.csv) · [分段检验](results.json) · [版本回执](run.json)']
    return '\n'.join(lines)+'\n'


def run():
    registration_file = register()
    plan = json.loads(registration_file.read_bytes())['study']
    now = datetime.now().astimezone()
    directory = ROOT / now.strftime('%Y%m%d-%H%M%S-%f')
    directory.mkdir()
    files = [Path(__file__), Path(history.__file__), Path(history.engine.__file__), Path(patterns.__file__)]
    save(directory/'run.json', dict(started=now.isoformat(), registration=digest(registration_file),
                                    implementation={f.name: digest(f) for f in files}))
    old = json.loads((history.ROOT/'results.json').read_bytes())['strategies']
    frame, halted = history.load_bars(history.ROOT)
    px = Panel(frame, halted)
    specs = {p['parent']: {'spec': {'rule': old[p['parent']]['rule']}} for p in plan['proposals'].values()}
    chosen, _ = history.signals(history.ROOT, frame, specs, px.days)
    parents = {k: {i: px.index[codes[0]] for i,(codes,_) in chosen[v['parent']].items() if codes}
               for k,v in plan['proposals'].items()}
    results, ledger = study(px, parents, px.days.index(plan['split']), directory)
    out = directory / '策略实验.md'
    out.write_text(report(plan, results, ledger, old), encoding='utf8')
    return out


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--register', action='store_true')
    print(register() if parser.parse_args().register else run())
