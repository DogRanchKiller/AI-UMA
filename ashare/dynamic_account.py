"""R2/R6 离线逐日试算。价格和金额用分，风险和额外摩擦用基点。"""
from collections import Counter
from dataclasses import dataclass
from datetime import date
from fractions import Fraction

from . import board, strategy_policy, trade_risk


@dataclass(frozen=True)
class Idea:
    code: str
    limit: int
    capacity: int
    distance_bp: int = 700
    reviewed: bool = False
    confirmed: bool = False

    def __post_init__(self):
        if (not self.code.isascii() or not board.is_main(self.code)
                or any(type(v) is not int for v in (self.limit, self.capacity, self.distance_bp))
                or self.limit < 2 or self.capacity < 0 or not 0 < self.distance_bp < 10000
                or type(self.reviewed) is not bool or type(self.confirmed) is not bool):
            raise ValueError('主板代码、限价、容量、保护距离或复核标志无效')


@dataclass(frozen=True)
class Bar:
    open: int
    close: int
    pre: int
    up: int
    down: int
    st: bool = False
    low: int | None = None

    def __post_init__(self):
        if (any(type(v) is not int or v <= 0 for v in (self.open, self.close, self.pre, self.up, self.down))
                or self.up <= self.down or type(self.st) is not bool
                or (self.low is not None and (type(self.low) is not int or not 0 < self.low <= min(self.open, self.close)))):
            raise ValueError('日线字段无效，停牌须明确传 None')


def limits(equity, peak):
    loss = (peak - equity) * 100
    if loss >= 5 * peak:
        return {k: low for k, (low, _) in strategy_policy.RISK_BP.items()}
    if loss >= 3 * peak:
        return dict(single=100, stock=200, portfolio=350)
    return {k: high for k, (_, high) in strategy_policy.RISK_BP.items()}


def _stop(price, bp):
    return price * (10000 - bp) // 10000


class Account:
    """按完整交易日序列调用 step。每笔独立记账，暂停状态随账户保留。"""

    def __init__(self, capital, *, friction_bp=0):
        if type(capital) is not int or capital <= 0 or type(friction_bp) is not int or friction_bp < 0:
            raise ValueError('试算本金须为正整数分，单边摩擦须为非负整数基点')
        self.capital = self.cash = self.peak = self.equity = capital
        self.friction_bp = friction_bp
        self.paused = False
        self.pending = []
        self.held = []
        self.orders = []
        self.daily = []

    def _extra(self, gross, day, sell=False):
        extra = (gross * self.friction_bp + 5000) // 10000
        # 逐项替换原费率，按实际交易日四舍五入到分。
        if day < '2022-04-29':
            extra += (gross + 25000) // 50000 - (gross + 50000) // 100000
        if sell and day < '2023-08-28':
            extra += (gross + 500) // 1000 - (gross + 1000) // 2000
        return extra

    def _plan(self, day, ideas, available, bp):
        stock = Counter()
        value = Counter()
        for lot in self.held:
            # 保留原风险，浮盈计入回吐风险。已经被锁住时至少按市值再跌一成估算。
            gross = lot['mark']
            value[lot['code']] += gross
            stock[lot['code']] += max(lot['risk'] + max(0, gross - lot['gross']),
                                      gross // 10 if lot['blocked'] else 0)
        cash = min(available, self.cash)
        for idea in ideas:
            code, price = idea.code, idea.limit
            concentrated = idea.reviewed and idea.confirmed and bp['single'] == 150 and len(ideas) == 1
            row = dict(signal=day, code=code, limit=price, capacity=idea.capacity, qty=0,
                       distance_bp=idea.distance_bp, concentrated=concentrated, equity=self.equity,
                       available=cash, stock_before=stock[code], portfolio_before=sum(stock.values()),
                       reviewed=idea.reviewed, confirmed=idea.confirmed, blocked=0, **bp)
            self.orders.append(row)
            if self.paused:
                row['reason'] = '暂停'
                continue
            unit = price * 100
            ceiling = (self.equity if concentrated else self.equity // max(2, len(ideas))) - value[code]
            stop = _stop(price, idea.distance_bp)
            if not stop or unit > min(ceiling, idea.capacity):
                row['reason'] = ('保护价无效' if not stop else '容量不足一手' if unit > idea.capacity
                                 else '分配不足一手')
                continue
            account = dict(capital=self.capital, equity=self.equity, peak=self.peak, paused=self.paused,
                           cash=self.cash, available=cash, price=price, stop=stop, limits_bp=bp,
                           stock_risk=stock[code], portfolio_risk=sum(stock.values()))
            # 只用信号日的限价、余额、成交额和风险定量，不按次日开盘反推股数。
            lo, hi = 1, max(1, min(ceiling, cash, idea.capacity) // unit)
            while lo <= hi:
                lots = (lo + hi) // 2
                qty = lots * 100
                fit = strategy_policy.account_fit(dict(account, qty=qty))
                extra = self._extra(price * qty, day)
                reserve = fit['required'] + extra
                friction = extra + self._extra(stop * qty, day, True)
                why = ''
                if reserve > cash:
                    why = '含费现金不足'
                elif reserve > ceiling:
                    why = '分配不足一手'
                else:
                    for k, label in [('single', '单笔'), ('stock', '单股累计'), ('portfolio', '组合')]:
                        if fit['used'][k] + friction > fit['budgets'][k]:
                            why = label + '预算不足'
                            break
                if why:
                    row['binding'] = why
                    hi = lots - 1
                else:
                    row.update(qty=qty, reserve=reserve, planned=fit['estimated_loss_at_stop'] + friction)
                    lo = lots + 1
            if not row['qty']:
                row['reason'] = row['binding']
                continue
            row['reason'] = '待开盘'
            cash -= row['reserve']
            stock[code] += row['planned']
            self.pending.append(row)

    def _open(self, day, bars):
        for row in self.pending:
            bar = bars[row['code']]
            row['attempt'] = day
            if bar is None or bar.st or bar.open >= bar.up or bar.open > row['limit']:
                row['reason'] = ('停牌' if bar is None else '转ST' if bar.st else
                                 '开盘涨停' if bar.open >= bar.up else '超限价')
                continue
            qty = row['qty']
            stop = _stop(bar.open, row['distance_bp'])
            if not stop:
                row['reason'] = '保护价无效'
                continue
            gross = bar.open * qty
            fee = trade_risk._fee(gross) + self._extra(gross, day)
            exit_value = stop * qty
            risk = gross + fee - exit_value + trade_risk._fee(exit_value, True) + self._extra(exit_value, day, True)
            self.cash -= gross + fee
            shock = _stop(bar.open, 1000) * qty
            loss10 = gross + fee - shock + trade_risk._fee(shock, True) + self._extra(shock, day, True)
            row.update(bought=day, buy=bar.open, gross=gross, buy_fee=fee, risk=risk, stop=stop, shock10=loss10,
                       reason='持有', mark=bar.close * qty)
            self.held.append(row)
        self.pending.clear()

    def step(self, day, bars, ideas=(), *, available=None, manual_resume=False):
        """先处理前夜计划及存量仓位，再按收盘净值决定下一日计划。缺档不作停牌。"""
        if date.fromisoformat(day).isoformat() != day or (self.daily and day <= self.daily[-1]['date']):
            raise ValueError('交易日须严格递增')
        if type(manual_resume) is not bool or (available is not None and (type(available) is not int or available < 0)):
            raise ValueError('本人恢复确认或可用现金无效')
        if len({idea.code for idea in ideas}) != len(ideas):
            raise ValueError('同批代码重复')
        missing = {r['code'] for r in self.pending + self.held} - bars.keys()
        if missing:
            raise ValueError(f'{day} 缺档 {sorted(missing)}')
        prior = self.equity
        self._open(day, bars)
        exposure = sum(r['gross'] / r['equity'] for r in self.held)
        locked = t1 = low_gap = 0
        low_known = True
        for row in self.held.copy():
            bar = bars[row['code']]
            if row['bought'] == day:
                if bar.low is None:
                    low_known = False
                else:
                    low_gap += row['mark'] - row['qty'] * bar.low
                t1 += 1
                continue
            if bar is not None:
                # 用昨收链接除权，保留精确比例，逐日仅对账面金额取整。
                units = row.get('_value', row['mark']) / Fraction(bar.pre)
                price = bar.open if row['blocked'] else bar.close
                # 顺延成功在开盘即卖出，当日低点已与该仓无关。
                if not row['blocked'] or price <= bar.down:
                    if bar.low is None:
                        low_known = False
                    else:
                        low_gap += round(units * bar.close) - round(units * bar.low)
                if price > bar.down:
                    gross = round(units * price)
                    fee = trade_risk._fee(gross, True) + self._extra(gross, day, True)
                    self.cash += gross - fee
                    row.update(sold=day, sell=price, proceeds=gross, sell_fee=fee,
                               pnl=gross - fee - row['gross'] - row['buy_fee'],
                               reason='顺延开盘退出' if row['blocked'] else '收盘退出')
                    row['excess_loss'] = max(0, -row['pnl'] - row['planned'])
                    row.pop('_value', None)
                    self.held.remove(row)
                    continue
                row['_value'] = units * bar.close
                row['mark'] = round(row['_value'])
            row['blocked'] += 1
            row['reason'] = '停牌顺延' if bar is None else '跌停顺延'
            locked += 1
        held = sum(r['mark'] for r in self.held)
        self.equity = self.cash + held
        low = self.equity - low_gap if low_known else None
        low_dd = max(0, 1 - low / self.peak) if low_known else None
        self.peak = max(self.peak, self.equity)
        loss = (self.peak - self.equity) * 100
        resumed = self.paused and manual_resume and loss < 7 * self.peak
        self.paused = loss >= 7 * self.peak or (self.paused and not resumed)
        bp = limits(self.equity, self.peak)
        if ideas:
            self._plan(day, ideas, self.cash if available is None else available, bp)
        snapshot = dict(date=day, equity=self.equity, cash=self.cash, held=held, peak=self.peak,
                        drawdown=loss / (100 * self.peak), beyond_target=loss > 10 * self.peak,
                        low=low, low_dd=low_dd, flat_paused=self.paused and not self.held,
                        exposure=exposure, t1=t1, locked=locked, paused=self.paused, resumed=resumed,
                        reserved=sum(r['reserve'] for r in self.pending), change=self.equity - prior, **bp)
        self.daily.append(snapshot)
        return snapshot

    def summary(self):
        reasons = Counter(r['reason'] for r in self.orders if not r['qty'])
        unfilled = Counter(r['reason'] for r in self.orders if 'attempt' in r and 'bought' not in r)
        excess = [r['excess_loss'] for r in self.orders if r.get('excess_loss')]
        n = len(self.orders) - len(self.pending)
        attempted = n - reasons.total()
        return dict(capital=self.capital, equity=self.equity, net=self.equity / self.capital - 1,
                    mdd=max((r['drawdown'] for r in self.daily), default=0),
                    low_dd=max((r['low_dd'] for r in self.daily if r['low_dd'] is not None), default=None),
                    low_missing=sum(r['low_dd'] is None for r in self.daily),
                    flat_paused=sum(r['flat_paused'] for r in self.daily),
                    excess_count=len(excess), excess_loss=sum(excess),
                    pause=next((r['date'] for r in self.daily if r['paused']), None),
                    exposure=sum(r['exposure'] for r in self.daily) / len(self.daily) if self.daily else None,
                    fee=sum(r.get('buy_fee', 0) + r.get('sell_fee', 0) for r in self.orders),
                    evaluated=n, attempted=attempted, filled=attempted - unfilled.total(), skipped=reasons.total(),
                    unfilled=unfilled.total(), unfilled_reasons=dict(unfilled),
                    unfilled_rate=unfilled.total() / attempted if attempted else None,
                    skip_rate=reasons.total() / n if n else None, reasons=dict(reasons),
                    pending=len(self.pending), open_end=len(self.held))
