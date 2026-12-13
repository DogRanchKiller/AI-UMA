"""两万元组合逐笔核算。金额在汇总前用分；只对实际清仓亏损做事后配对。"""
from collections import Counter

from .. import board
from ..decision_auto import fees


FACTORS = {'selection': '选股', 'entry': '入场', 'position': '仓位', 'initial': '首仓',
           'add': '加仓', 'trim': '减仓', 'exit': '退出'}


def _round_trip(n, buy, sell):
    return n * (sell - buy) - fees(n * buy) - fees(n * sell, sell=True)


def _compare(code, p, days, end, runner, quote, buy_order, net):
    """以实际首仓整笔持至实际清仓开盘为锚。各对照不把差额再投入下一笔。"""
    _, _, n, buy, _ = p.fills[0]
    sell = p.fills[-1][3]
    delta, missing, ref = {}, {}, {}
    if not p.added:
        missing['add'] = '无加仓'
    if not p.reduced:
        missing['trim'] = '无减仓'
    if p.credits or p.stale or p.unverified:
        reason = '含除权折现' if p.credits else '持仓缺价或跨档未核'
        for key in FACTORS:
            missing.setdefault(key, reason)
        return delta, missing, ref

    anchor = _round_trip(n, buy, sell)
    ref['anchor_yuan'] = anchor / 100
    if p.fixed_qty:
        fixed = _round_trip(p.fixed_qty, buy, sell)
        delta['initial'] = anchor - fixed
        delta['position'] = net - fixed
    else:
        missing['initial'] = missing['position'] = '25%预算不足一手'
    # 先加不减，再按实际成交减仓；最终卖单合并计佣，不能给加仓虚扣一笔最低佣金。
    untrimmed = anchor
    if p.added:
        _, _, extra, price, fee = p.fills[1]
        untrimmed += extra * (sell - price) - fee + fees(n * sell, sell=True) - fees((n + extra) * sell, sell=True)
        delta['add'] = untrimmed - anchor
    if p.reduced:
        delta['trim'] = net - untrimmed

    first = p.start
    if runner is None:
        missing['selection'] = '没有第二名'
    else:
        other, close = runner
        ref['runner'] = other
        qty, ceiling, _ = buy_order(close, p.budget)
        prev = None
        for i in range(first, end + 1):
            bar = quote((days[i], other))
            if not bar or (i < end and not bar[2]):
                missing['selection'] = '第二名缺价'
                break
            op, pre, prev_close, _ = bar
            if i == first:
                if not qty or op > ceiling or op >= round(board.limit_up(pre / 100) * 100):
                    missing['selection'] = '第二名买不进或不足一手'
                    break
                opening = op
            elif abs(prev / pre - 1) >= .0001:
                missing['selection'] = '第二名除权'
                break
            if i == end:
                if op <= round(board.limit_down(pre / 100) * 100):
                    missing['selection'] = '第二名同日卖不出'
                else:
                    delta['selection'] = anchor - _round_trip(qty, opening, op)
                    ref.update(runner_qty=qty, runner_buy=opening / 100, runner_sell=op / 100)
            prev = prev_close

    if first + 1 >= end:
        missing['entry'] = '晚买后不足T+1'
    else:
        op, pre, _, _ = quote((days[first + 1], code))
        qty, ceiling, _ = buy_order(quote((days[first], code))[2], p.budget)
        if n > qty or op > ceiling or op >= round(board.limit_up(pre / 100) * 100):
            missing['entry'] = '晚买受限或原预算不足'
        else:
            delta['entry'] = anchor - _round_trip(n, op, sell)
            ref.update(late_day=days[first + 1], late_buy=op / 100)
    for day in days[first + 1:end + 1]:
        op, pre, _, _ = quote((day, code))
        if op > round(board.limit_down(pre / 100) * 100):
            delta['exit'] = anchor - _round_trip(n, buy, op)
            ref.update(early_day=day, early_sell=op / 100)
            break
    return delta, missing, ref


def review(ledger, days, runners, quote, buy_order, metrics, capital):
    dates = {day: i for i, day in enumerate(days)}
    trades, losing = [], []
    values = {key: [] for key in FACTORS}
    skipped = {key: Counter() for key in FACTORS}
    closed = closed_net = open_net = total_cost = loss_net = loss_cost = fee_only = 0
    for code, p in ledger:
        gross = p.shares * p.mark + sum(amount for _, amount in p.credits)
        cost = 0
        fills = []
        for day, action, n, price, fee in p.fills:
            gross += (1 if action in ('减仓', '清仓') else -1) * n * price
            cost += fee
            fills.append(dict(day=day, action=action, qty=n, price=price / 100, fee_yuan=fee / 100))
        net = gross - cost
        total_cost += cost
        signal = days[p.start - 1]
        last_fill = p.fills[-1][0]
        row = dict(code=code, signal=signal, entry=days[p.start], exit=None if p.shares else last_fill,
                   trigger=p.trigger, trigger_day=p.trigger_day, fills=fills, open_qty=p.shares,
                   mark_yuan=p.shares * p.mark / 100, stale_days=p.stale, unverified=p.unverified,
                   credits=[dict(day=d, yuan=v / 100) for d, v in p.credits],
                   gross_yuan=gross / 100, fees_yuan=cost / 100, net_yuan=net / 100)
        trades.append(row)
        if p.shares:
            open_net += net
            continue
        closed += 1
        closed_net += net
        if net >= 0:
            continue
        loss_net += net
        loss_cost += cost
        fee_only += int(gross >= 0)
        delta, missing, ref = _compare(code, p, days, dates[last_fill], runners.get(signal), quote, buy_order, net)
        for key, amount in delta.items():
            values[key].append(amount)
        for key, reason in missing.items():
            skipped[key][reason] += 1
        row.update(budget_yuan=p.budget / 100, fixed_qty=p.fixed_qty, reference=ref,
                   delta_yuan={k: v / 100 for k, v in delta.items()}, missing=missing)
        losing.append(row)

    factors = {}
    for key, amounts in values.items():
        factors[key] = dict(n=len(amounts), worse=sum(x < 0 for x in amounts), missing=dict(skipped[key]),
                            delta_yuan=sum(amounts) / 100 if amounts else None)
    examples = sorted(losing, key=lambda t: t['net_yuan'])[:2]
    return dict(closed=closed, losses=len(losing), gross_yuan=(loss_net + loss_cost) / 100,
                fees_yuan=loss_cost / 100, net_yuan=loss_net / 100, fee_only=fee_only,
                profit_yuan=(closed_net - loss_net) / 100, closed_net_yuan=closed_net / 100, open_net_yuan=open_net / 100,
                equity_diff_yuan=(round(metrics['equity'] * 100) - capital - closed_net - open_net) / 100,
                fees_diff_yuan=(round(metrics['fees'] * 100) - total_cost) / 100,
                factors=factors, examples=examples, trades=trades)


def report(reviews, cases):
    lines = ['### 已平仓亏损复盘（元）',
             '按实际模拟成交从建仓到清仓算一笔，含加减和除权折现。只分析扣费后亏损，毛额非负的列入「费用转亏」。'
             '对账用全部已平盈亏＋未平整笔盈亏（含已减仓和剩余市值）＝期末权益－2万元。',
             '| 方案 | 亏损/已平 | 亏笔毛额 | 亏笔费用 | 亏笔净额 | 费用转亏（笔） | 全部已平 | 未平 | 权益差/费用差 |',
             '|---|---:|---:|---:|---:|---:|---:|---:|---:|']
    for k, m in reviews.items():
        lines.append(f"| {cases[k]} | {m['losses']}/{m['closed']} | {m['gross_yuan']:+.2f} | {m['fees_yuan']:.2f} "
                     f"| {m['net_yuan']:+.2f} | {m['fee_only']} | {m['closed_net_yuan']:+.2f} | {m['open_net_yuan']:+.2f} "
                     f"| {m['equity_diff_yuan']:.2f}/{m['fees_diff_yuan']:.2f} |")
    fixed, combined = reviews['fixed'], reviews['combined']
    if fixed['closed'] and combined['closed']:
        lines.append(f"三项合用相对固定仓：亏笔净额差{combined['net_yuan'] - fixed['net_yuan']:+.2f}，"
                     f"盈利笔合计差{combined['profit_yuan'] - fixed['profit_yuan']:+.2f}，"
                     f"未平整笔差{combined['open_net_yuan'] - fixed['open_net_yuan']:+.2f}。"
                     '三项合计为期末权益差，两组实际成交名单和笔数可能不同。')
    lines.extend([
        '每格为扣费后差额合计（更差笔数/可比笔数），负值表示实际选择比参照差。只回看亏笔，有事后选择偏差，'
        '不能据此推断因果或替换策略。各列重叠，不能相加，也不能再扣一次费用。',
        '选股、入场和退出均按实际首仓不加减、持至实际清仓开盘作基准，依次比较：①同日量比第二名按相同预算整手买、'
        '同日进出；②原股原股数晚一市场日开盘买、同日卖，仍需满足备款和T+1；③原股自T+1起首个可卖开盘清仓。',
        '仓位差＝实际净额－按当时可用资金和25%预算首买、不加减、同日清仓的净额。仅该列可按首仓变化→加仓不减→实际减仓顺序拆解，'
        '加减仅计成交笔，只有同一批可比交易才能核加总。单笔对照不重放其他持仓和后续资金占用；缺价、除权及不可成交不补零。',
        '| 方案 | ' + ' | '.join(FACTORS.values()) + ' |', '|---|' + '---:|' * len(FACTORS),
    ])
    for k, m in reviews.items():
        cells = [f"{v['delta_yuan']:+.2f}（{v['worse']}/{v['n']}）" if v['n'] else '—'
                 for v in m['factors'].values()]
        lines.append(f"| {cases[k]} | " + ' | '.join(cells) + ' |')
    for k in ('fixed', 'combined'):
        m = reviews[k]
        skipped = Counter()
        for key in ('selection', 'entry', 'position', 'exit'):
            skipped.update(m['factors'][key]['missing'])
        if skipped:
            lines.append(f"{cases[k]}四项对照缺失（项次）：" + '、'.join(f'{r} {n}' for r, n in skipped.items()) + '。')
        for t in m['examples']:
            fills = '，'.join(f"{f['day']} {f['action']}{f['qty']}股×{f['price']:.2f}" for f in t['fills'])
            gaps = '、'.join(f'{FACTORS[key]}{v:+.2f}' for key, v in t['delta_yuan'].items() if v < 0)
            lines.append(f"- {cases[k]}大额亏笔 {t['code']}：{fills}（{t['trigger']}）；净额{t['net_yuan']:+.2f}，"
                         f"含费{t['fees_yuan']:.2f}。较差项：{gaps or '无可确认的负差'}。")
    lines.append('逐笔核对：本机 `data/research/model-lab/latest.json` → `stages.5.losses` → 方案键'
                 '（fixed / dynamic / scale / exit / combined / drawdown）→ `trades`，含成交、折现、未平估值和亏笔的对照及缺失原因。')
    return lines
