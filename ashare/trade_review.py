"""本机影子预演复盘。只读已重放的事件和完整收盘档，输出匿名汇总。"""
from collections import Counter
from dataclasses import dataclass
from datetime import date, time, timedelta
from statistics import fmean

from . import evo_trials, exchange_calendar, paths, trade_risk, trading


_HORIZONS = (1, 3, 5, 10)
_SOURCE = 'data/trading/events'


@dataclass
class _Trade:
    order: dict
    base: dict
    shadow: dict
    reference: int | None
    basis: dict
    conflict: bool = False


def _orders(history):
    """提交时计划会被清空，先保留该版本封存的参考价。回报是累计全量。"""
    trades = {}
    sealed = current = None
    for event in history:
        changes = event['changes']
        order = changes.get('order')
        if order:
            key = order['id']
            if key not in trades:
                reference = None
                if sealed and key == f'S{sealed["version"]}' and sealed['quote']['code'] == order['code']:
                    reference = sealed['quote']['last']
                basis = (changes.get('source') or {}).get('basis', {})
                trades[key] = _Trade(order, changes['base'], changes['shadow'], reference, basis)
            current = trades[key]
            current.order, current.shadow = order, changes['shadow']
        if 'report_error' in changes and current:
            current.conflict = changes['report_error']
        if 'plan' in changes:
            sealed = changes['plan']
    return list(trades.values())


def _after(buys, now, scores, gaps):
    """按买单等权，逐日核对昨收。成交当天也要有正式行情作为连续性起点。"""
    cutoff = now.date() if now.time() >= time(15) else now.date() - timedelta(days=1)
    codes = {t.order['code'] for t in buys}
    quotes = {}
    samples = {n: [] for n in _HORIZONS}
    missing = Counter()
    for trade in buys:
        order = trade.order
        day = date.fromisoformat(order['fills'][0]['at'][:10])
        previous = None
        for n in range(11):
            if day is None or day > cutoff:
                missing['日历待核' if day is None else '未到期'] += 1
                break
            if day not in quotes:
                archive = evo_trials._load(paths.DAILY / str(day), None)
                quotes[day] = {c: archive.quotes[c] for c in codes if c in archive.quotes}
            bar = quotes[day].get(order['code'])
            if (not bar or not bar['down'] <= bar['open'] <= bar['up']
                    or not bar['down'] <= bar['close'] <= bar['up']
                    or previous is not None and abs(bar['pre'] - previous) > .005
                    or not n and any(not bar['down'] <= f['price']/100 <= bar['up'] for f in order['fills'])):
                missing['收盘档缺失、不完整或价格不连续'] += 1
                break
            previous = bar['close']
            if n in samples:
                value = round(previous * 100) * order['filled']
                cost = trade.shadow['gross'] + trade.shadow['fees']
                samples[n].append(value / cost - 1)
            if n < 10:
                day = exchange_calendar.next_session(day)
    for n, returns in samples.items():
        scores[f'影子买后 {n} 日'] = (f'可比 {len(returns)}/{len(buys)} 笔，平均 {fmean(returns):+.2%}，'
                                 f'最差 {min(returns):+.2%}' if returns else '待核')
        if len(returns) < len(buys):
            gaps.append(f'影子买后 {n} 个交易日可比 {len(returns)}/{len(buys)} 笔，缺口不计收益。')
    if missing:
        gaps.append('影子买后首次中断原因：' + '、'.join(f'{k} {v} 笔' for k, v in missing.items()) + '。')
    if not buys:
        gaps.append('尚无已终结且有成交的影子买单可作收盘对照。')


def summarize(journal) -> dict:
    """从 Journal.history 汇总独立预演，账户同步事件不产生影子交易。"""
    trades = _orders(journal.history)
    scores, findings, cases, gaps = {}, [], [], []
    counts = Counter()
    buys, realized, slippage = [], [], []
    for trade in trades:
        order, shadow = trade.order, trade.shadow
        status, qty = order['status'], order['filled']
        buy = order['side'] == 'buy'
        counts[order['side']] += 1
        if trade.conflict or status not in trading.FINAL:
            counts['pending'] += 1
            counts['conflict'] += trade.conflict
            counts['unknown'] += status == 'unknown'
            counts['pending_filled'] += qty
            counts['open'] += shadow['open_qty']
            continue
        if not qty:
            counts['empty'] += 1
            counts[status] += 1
            continue
        if status == 'filled':
            counts['full'] += 1
        else:
            counts['partial_' + status] += 1
            counts['unfilled'] += order['qty'] - qty
        counts['executed'] += 1
        counts['fills'] += len(order['fills'])
        counts['qty'] += qty
        counts['gross'] += shadow['gross']
        counts['fees'] += shadow['fees']
        counts['tax'] += sum(f['tax'] for f in order['fills'])
        if trade.reference is not None:
            slippage.append((shadow['gross'] - trade.reference * qty) * (1 if buy else -1))
        if buy:
            buys.append(trade)
            counts['locked'] += shadow['qty'] - shadow['sellable']
        else:
            counts['reduced' if shadow['qty'] else 'closed'] += 1
            pos = next((p for p in trade.base['positions'] if p['code'] == order['code']), None)
            if pos and pos['cost']:
                total = trade.basis.get(order['code'], pos['cost'] * pos['qty'])
                realized.append(shadow['gross'] - shadow['fees'] - trade_risk.sold_cost(total, pos['qty'], qty))

    c = counts
    scores['影子委托'] = (f'共 {len(trades)} 笔，买 {c["buy"]} / 卖 {c["sell"]}，全部成交 {c["full"]}，'
                      f'部分成交后撤余 {c["partial_cancelled"]} / 到期 {c["partial_expired"]}，'
                      f'部分成交余量 {c["unfilled"]} 股，未成交 {c["empty"]}，待核 {c["pending"]}')
    scores['影子未成交'] = f'终态零成交：已撤 {c["cancelled"]}，被拒 {c["rejected"]}，到期 {c["expired"]}'
    if not trades:
        gaps.append('暂无影子委托，未提交计划和账户回读不计为预演。')
    if c['pending']:
        gaps.append(f'影子待核 {c["pending"]} 笔，含状态未知 {c["unknown"]}、回报冲突 {c["conflict"]}。'
                    f'最后回读已成交 {c["pending_filled"]} 股，未结余量 {c["open"]} 股，整笔暂不纳入结算。')
    total = c['executed']
    scores['影子成交'] = (f'已结 {total} 笔委托，{c["fills"]} 笔成交，共 {c["qty"]} 股，'
                      f'成交额 {c["gross"]/100:.2f} 元，费用 {c["fees"]/100:.2f} 元（含税 {c["tax"]/100:.2f} 元）'
                      if total else '待核，暂无已结成交')
    scores['影子滑点'] = (f'可比 {len(slippage)}/{total} 笔，合计 {sum(slippage)/100:+.2f} 元'
                      if slippage else '待核')
    if len(slippage) < total:
        gaps.append(f'影子成交缺封存行情参考价 {total-len(slippage)} 笔，未计滑点。')
    scores['影子持仓'] = (f'新建 {len(buys)} 笔，买入当日不可卖 {c["locked"]} 股，'
                      f'减仓 {c["reduced"]} 笔，清仓 {c["closed"]} 笔' if total else '待核')
    sales = c['reduced'] + c['closed']
    scores['影子卖出已实现盈亏'] = (f'可核 {len(realized)}/{sales} 笔，扣费税后合计 {sum(realized)/100:+.2f} 元'
                               if realized else '待核')
    if not sales or len(realized) < sales:
        gaps.append('影子卖出尚无已结成交或缺封存持仓成本，未核部分不计盈亏。')
    for kind, amounts in [('成功', [x for x in realized if x > 0]), ('失败', [x for x in realized if x < 0])]:
        if amounts:
            cases.append(dict(kind=kind, title='影子卖出已实现' + ('盈利' if kind == '成功' else '亏损'),
                              detail=f'{len(amounts)} 笔，按封存持仓成本扣卖出费税后合计 {sum(amounts)/100:+.2f} 元。',
                              source=_SOURCE))
    _after(buys, journal.now, scores, gaps)
    findings.append(dict(area=9, title='核对影子委托与执行成本', priority=1 if c['pending'] else 2, source=_SOURCE,
                         detail=scores['影子委托'] + '。每单只取最后累计回报，按终态成交量结算。'
                                '滑点用封存时最新价作比较，买贵或卖低为正，已反映在成交价中。'))
    findings.append(dict(area=7, title='核对影子持仓变化与买后表现', priority=2, source=_SOURCE,
                          detail=scores['影子持仓'] + '。连续预演沿用上次结余，手工单按独立快照试算。'
                                '卖出按封存成本扣卖出费税。买后按含买入费税的成本至收盘等权比较，'
                                '未假定卖出成交，未扣卖出费用。仅为本机影子结果。'))
    return dict(scores=scores, findings=findings, cases=cases, gaps=gaps)
