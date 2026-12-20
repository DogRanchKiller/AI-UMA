"""R21 封存信号的独立单仓回放。金额为分，回撤为百分数。"""
from datetime import date, timedelta

from . import evo_r15, evo_r16, evo_r18, evo_r20
from .exchange_calendar import confirmed_sessions


def replay(px, book, a, b, name):
    """从空仓回放 [a, b)。决定只记当晚意向，后续成交和损益写入订单。"""
    if name not in evo_r20.MODES or not 0 <= a <= b <= len(px.days):
        raise ValueError((name, a, b))
    rules = evo_r18.MODES[evo_r20.trade_mode(name)]
    slip = 10
    cash = peak = equity = evo_r20.CAP
    value = streak = 0
    drawdown = 0.0
    pause = ''
    held = waiting = None
    orders, decisions, daily = [], [], []
    for t in range(a, b):
        day = px.days[t]
        if t > a:
            previous = date.fromisoformat(px.days[t - 1])
            current = date.fromisoformat(day)
            missing = next(confirmed_sessions(previous + timedelta(days=1), current - timedelta(days=1)), None)
            if missing or current <= previous:
                raise ValueError(f'缺交易日或日期错序 {missing or day}')

        if waiting:
            cost = evo_r15.enter(px, waiting, t, '', slip, None)
            if cost:
                cash -= cost
                held = waiting
            elif waiting['row']['reason'] == '缺价':
                raise ValueError((day, waiting['row']['code'], '缺价'))
            waiting = None
        if held:
            gain, value, _, _ = evo_r18.advance(px, t, held, slip, False)
            cash += gain
            if not value:
                streak = streak + 1 if held['row']['pnl'] < 0 else 0
                held = None
        equity = cash + value
        peak = max(peak, equity)
        drawdown = max(drawdown, 100 * (1 - equity / peak))
        if not pause and equity * 100 <= peak * 93:
            pause = day

        for s in book.get(t, ()):
            if s.i != t:
                raise ValueError((day, '信号确认日不符', s.i))
            code = px.codes[s.j]
            decision = dict(signal=day, code=code, key=s.key, limit=s.limit)
            if pause:
                reason = '回撤暂停'
            elif held:
                reason = '持仓占用'
            elif waiting:
                reason = '在途占用'
            else:
                row, reason = evo_r16.plan(s, rules, equity, peak, streak, slip)
                if not reason:
                    row.update(signal=day, code=code)
                    orders.append(row)
                    waiting = dict(s=s, original=s, row=row, start=t + 1)
                    decision.update(planned_qty=row['planned_qty'], budget=row['budget'], risk=row['risk'])
            decisions.append(dict(decision, action='放弃' if reason else '意向', reason=reason))

        daily.append(dict(day=day, equity=equity, cash=cash, value=value, held=int(bool(held)),
                          waiting=int(bool(waiting)), frozen=waiting['row']['budget'] if waiting else 0,
                          peak=peak, level=0, streak=streak,
                          reserved=held['row']['reserved'] if held else waiting['row']['risk'] if waiting else 0))

    issue = ''
    floating = 0
    if held:
        issue = '未结'
        row = held['row']
        floating = value - row['entry'] * row['qty'] + row['credit'] - row['buy_fee']
        row.update(reason=issue, pending=held['pending'], last_mark=held['mark'],
                   open_value=value, floating=floating)
    elif waiting:
        issue = '在途'
        waiting['row'].update(reason=issue)
    closed = [row for row in orders if 'pnl' in row]
    assert equity == evo_r20.CAP + sum(row['pnl'] for row in closed) + floating
    return dict(end=equity, cash=cash, value=value, drawdown=drawdown, n=len(closed),
                pause=pause, issue=issue, loss=sum(max(0, -row['pnl']) for row in closed),
                excess=sum(row['excess'] for row in closed), orders=orders, decisions=decisions, daily=daily)
