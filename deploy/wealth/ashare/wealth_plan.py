"""离线样例复评。沿用账本分、厘，比例用基点。无交易和记账入口。"""
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from fractions import Fraction
from hashlib import sha256
import json

from . import wealth_market
from .exchange_calendar import is_session, next_session
from .minute import BJ
from .wealth_book import _value, replay


@dataclass(frozen=True)
class Trial:
    single: int = 2000
    sector: int = 3000
    portfolio: int = 300
    first_loss: int = 100
    cumulative: int = 150
    commission: int = 3
    minimum: int = 500
    tax: int = 5
    slip: int = 10
    gap: int = 1200
    industry: int = 1000
    index: int = 600
    locked: int = 1900


@dataclass(frozen=True)
class Recovery:
    """仅重放本人已确认的样例恢复方案，阶段上限为总持仓基点。"""
    account: str
    breach_at: str
    confirmed_at: str
    stages: tuple[tuple[str, int], ...]
    confirmed: bool = False
    upgrades: tuple[str, ...] = ()

    def __post_init__(self):
        last, cap = datetime.fromisoformat(self.confirmed_at), 0
        breach = datetime.fromisoformat(self.breach_at)
        if last.tzinfo or breach.tzinfo or last <= breach or len(self.stages) < 2:
            raise ValueError('恢复需在触线之后确认，且须分阶段')
        for i, (stamp, limit) in enumerate(self.stages):
            start = datetime.fromisoformat(stamp)
            if (start.tzinfo or start < last or (i and start == last) or type(limit) is not int
                    or not cap < limit <= 10000):
                raise ValueError('恢复时间与上限须依次递增')
            last, cap = start, limit
        if len(self.upgrades) >= len(self.stages) or (self.upgrades and self.confirmed is not True):
            raise ValueError('升档前须先确认首档，且不得越级')
        last = datetime.fromisoformat(self.confirmed_at)
        for i, stamp in enumerate(self.upgrades, 1):
            approval = datetime.fromisoformat(stamp)
            if approval.tzinfo or approval <= last or approval < datetime.fromisoformat(self.stages[i][0]):
                raise ValueError('每次升档到期后须单独确认')
            last = approval


@dataclass(frozen=True, kw_only=True)
class PersonalTrial(Trial):
    """当次核定预算，必须显式提供。费率和压力参数仍为样例。"""
    single: int = 10000
    sector: int = field()
    first_loss: int = field()
    cumulative: int = field()
    portfolio: int = field()
    recovery: Recovery | None = None

    def __post_init__(self):
        if self.recovery is not None and not isinstance(self.recovery, Recovery):
            raise ValueError('恢复方案待核')
        for label, value, low, high in (
                ('单笔', self.first_loss, 50, 150), ('单股累计', self.cumulative, 150, 300),
                ('组合', self.portfolio, 200, 500), ('单股仓位', self.single, 1, 10000),
                ('行业仓位', self.sector, 1, 10000)):
            if type(value) is not int or not low <= value <= high:
                raise ValueError(label+'超出试算范围')


def _history_digest(events):
    return sha256(json.dumps(events, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _personal_state(curve, account, cfg):
    # 出入金会改变份额，按精确的单位净值找最近一次触线，不能比较余额或显示百分数。
    peak, breach = Fraction(0), None
    for item in curve:
        if item['equity'] is None:
            continue
        nav = item['equity'] / Fraction(item['units'])
        peak = max(peak, nav)
        if nav * 100 <= peak * 93:
            breach = item['at']
    point = curve[-1]
    cap = 0 if breach else 10000
    recovery = cfg.recovery
    if (breach and recovery and recovery.confirmed is True
            and recovery.account == account and recovery.breach_at == breach
            and nav * 100 > peak * 93):
        now = datetime.fromisoformat(point['at'])
        for (stamp, limit), approval in zip(recovery.stages, (recovery.confirmed_at, *recovery.upgrades)):
            if max(datetime.fromisoformat(stamp), datetime.fromisoformat(approval)) <= now:
                cap = limit
    budgets = {name: point['equity'] * rate // 10000 for name, rate in (
        ('本次计划损失', cfg.first_loss), ('单股累计风险', cfg.cumulative), ('组合风险', cfg.portfolio))}
    return dict(breach_at=breach, paused=cap == 0, exposure_cap=cap, budgets=budgets,
                target_hit=nav * 100 <= peak * 90)


def _cost(amount, rate):
    return (amount * rate + 9999) // 10000


def _fee(amount, cfg, sell=False):
    return max(cfg.minimum, _cost(amount, cfg.commission)) + (_cost(amount, cfg.tax) if sell else 0)


def exposure(values, assets):
    """按净资产权重穿透一层。未披露部分单列，不能视为分散。"""
    names, sectors = Counter(), Counter()
    unknown = 0
    for code, value in values.items():
        parts = assets[code].get('weights', {code: 10000})
        if any(type(w) is not int or w < 0 for w in parts.values()) or sum(parts.values()) > 10000:
            raise ValueError('成分权重无效')
        unknown += _cost(value, 10000-sum(parts.values()))
        for name, weight in parts.items():
            amount = _cost(value, weight)
            names[name] += amount
            sectors[assets[name]['sector']] += amount
    return dict(names=dict(names), sectors=dict(sectors), unknown=unknown)


def _stress(values, losses, assets, cfg):
    look = exposure(values, assets)
    total = sum(values.values())
    return dict(look, planned=sum(losses.values()), index=_cost(total, cfg.index),
                industry=_cost(max(look['sectors'].values(), default=0)+look['unknown'], cfg.industry),
                gap=_cost(total, cfg.gap), locked=_cost(total, cfg.locked))


def review(plan, at, events, quotes, assets, cfg, *, change='', defer='', previous=None):
    """一次打开产生一个新版本。时刻为北京时间，报价只取本分钟且当时已经收到的行。"""
    now = datetime.fromisoformat(at)
    code, account, action = plan['code'], plan['account'], plan['action']
    if previous and (previous['account'] != account or previous['at'] > at or previous['day'] != plan['day']
                     or previous['code'] != code):
        raise ValueError('非同一账户当日顺序')
    if any(datetime.fromisoformat(e['at']) > now for e in events):
        raise ValueError('含未来账务事件')
    book = replay(account, events)
    version = previous['version']+1 if previous else 1
    card = dict(account=account, day=plan['day'], at=at, version=version, supersedes=version-1,
                ledger=book['version'], cash=book['cash'], reserved=book['reserved'], available=book['available'],
                positions=book['positions'], sellable=book['sellable'], reconciliation=book['reconciliation'],
                qty=0, action='等待', requested=action, code=code, low=plan['low'], high=plan['high'],
                until=plan['until'], check=defer or plan['check'], reason='', price=None, equity=None, drawdown=None,
                plan_id=plan.get('id', 'default'))
    if (previous and previous.get('invalidated') and previous['requested']==action
            and previous.get('plan_id','default')==card['plan_id']):
        card['invalidated'] = True
    personal = isinstance(cfg, PersonalTrial)
    if personal and previous and previous.get('risk_history'):
        card['risk_history'] = previous['risk_history']

    def wait(reason):
        return dict(card, reason=reason)

    if book['disputes']:
        return wait('账本差异待核')
    pending = [o for o in book['orders'].values() if o['remaining']]
    last_day = datetime.fromisoformat(events[-1]['at']).date()
    if last_day < now.date():
        if pending:
            return wait('先核对跨日余单')
        following = next_session(last_day)
        if not following or following > now.date() or not is_session(now.date()):
            return wait('下一交易日待核')
        # 复评可以发生在次日第一笔账务事件之前。
        card['sellable'] = dict(book['positions'])
    if not isinstance(cfg, Trial) or not assets or not 0 < plan['stop'] < plan['low'] <= plan['high']:
        return wait('风险参数待核')
    prices = {}
    scheduled = now.replace(second=0, microsecond=0, tzinfo=BJ)
    for symbol in sorted(set(book['positions']) | {code}):
        row, errors = wealth_market.quote(quotes.get(symbol), scheduled)
        if errors:
            return wait(symbol+' · '+'、'.join(errors))
        if datetime.fromisoformat(row['collected_at']) > now.replace(tzinfo=BJ):
            return wait('报价尚未收到')
        price = Decimal(str(row['price'])) * 1000
        if int(price) != price:
            return wait('报价精度待核')
        prices[symbol] = int(price)
    mark = dict(id=f'review-{plan["day"]}-{code}-{version}', kind='mark', source='manual', confirmed=True,
                account=account, at=at, prices=prices)
    # 只在重算副本估值。已观察的净值高点应由账本 mark 事件保存。
    curve = replay(account, events+[mark])['curve']
    point = curve[-1]
    equity = point['equity']
    card.update(price=prices[code], equity=equity, drawdown=point['drawdown'], quote_at=quotes[code]['quote_at'],
                mark=mark, valuation=point)
    if personal:
        state = card['risk_state'] = _personal_state(curve, account, cfg)
        # 仅核最后一笔会漏掉更早的净值高点或触线记录。缺报价时沿用最后一次完整复评的断点。
        prior = card.get('risk_history')
        if prior and _history_digest(events[:prior['count']]) != prior['digest']:
            state.update(paused=True, exposure_cap=0, history_gap=True)
            point['risk'] = '上次估值未并入或历史账本有变，暂停新增'
        else:
            card['risk_history'] = dict(count=len(events)+1, digest=_history_digest(events+[mark]))
            if state['paused']:
                point['risk'] = '回撤已触及 7%，暂停新增，等待本人确认的恢复阶段'
            elif state['exposure_cap'] < 10000:
                point['risk'] = '分阶段恢复中'
            elif state['breach_at']:
                point['risk'] = '已按确认方案恢复至全部仓位上限'
            else:
                point['risk'] = '未触及 7% 回撤暂停线'
    values = Counter({s: _value(q, prices[s]) for s, q in book['positions'].items()})
    waiting_fees = 0
    for order in pending:
        if order['side'] == 'buy':
            values[order['code']] += _value(order['remaining'], order['price'])
            waiting_fees += order['fee_left']
    losses = Counter()
    try:
        lot = assets[code]['lot']
        if type(lot) is not int or lot <= 0:
            return wait('交易单位待核')
        for symbol, value in values.items():
            losses[symbol] = _cost(value, assets[symbol]['loss']+cfg.slip)+_fee(value, cfg, True)
        before = _stress(values, losses, assets, cfg)
    except (KeyError, ValueError):
        return wait('持仓风险或穿透资料待核')
    card.update(before=before, after=before)
    active = [o for o in pending if o['code'] == code]
    if active:
        card['remaining'] = sum(o['remaining'] for o in active)
    selling = action in ('减仓', '止盈', '退出')
    if not personal and not selling and (point['risk'] == '停止新增' or point['maximum'] >= .1):
        return wait('回撤已触及 10%，停止新增，恢复条件待核')
    if change or defer:
        if change and at >= plan['start']:
            card['invalidated'] = True
        return wait(change or '忙时延后，到时重新核价')
    if (now.date().isoformat() != plan['day'] or at < plan['start'] or at >= plan['until']
            or not is_session(now.date())):
        return wait('未到复评时间' if at < plan['start'] else '本版已过期，需重新复评')
    if not ('09:30' <= at[11:16] < '11:30' or '13:00' <= at[11:16] < '15:00'):
        return wait('非连续交易时段')
    if assets[code].get('halt') or assets[code].get('limit') == ('down' if selling else 'up'):
        return wait('停牌或封板，暂无法执行')
    if not plan['low'] <= prices[code] <= plan['high']:
        return dict(wait('价格越界，原计划失效'+('，请核对余单' if active else '')), invalidated=True)
    if active:
        return wait('已有委托，先核对余单')
    if card.get('invalidated'):
        return wait('原计划已失效，需新计划重新核对')
    held = book['positions'].get(code, 0)
    if action == '持有':
        return dict(card, action=action, reason='持有依据仍在，复核原条件') if held else wait('没有持仓')
    if selling:
        free = card['sellable'].get(code, 0)
        qty = min(free, held if action == '退出' else plan['target'])
        if qty != held:
            qty = qty // lot * lot
        if not qty:
            return wait('无可卖量或不足交易单位，核对 T+1 和冻结量')
        gross = _value(qty, plan['low'])
        fee = _fee(gross, cfg, True)
        values[code] -= _value(qty, prices[code])
        losses[code] = (_cost(values[code], assets[code]['loss']+cfg.slip)+_fee(values[code], cfg, True)
                        if values[code] else 0)
        return dict(card, action=action, qty=qty, net=gross-fee, fee=fee, left=held-qty,
                    weight=values[code]/equity, after=_stress(values, losses, assets, cfg),
                    reason='仅按可卖量，未成交款不计可用资金')
    if action not in ('首选', '分批建仓', '加仓'):
        return wait('等待新条件')
    if personal and card['risk_state']['paused']:
        return wait(point['risk'])
    if held and (action != '加仓' or not plan.get('evidence')):
        return wait('已有持仓，加仓需新增依据')
    if action == '加仓' and not held:
        return wait('没有底仓')
    if before['unknown']:
        return wait('ETF 未披露部分待核')
    room = point['room']
    tight = '本阶段数量上限'
    for qty in range(plan['target']//lot*lot, 0, -lot):
        value = _value(qty, plan['high'])
        fee = _fee(value, cfg)
        loss = value-_value(qty, plan['stop'])+_cost(value, cfg.slip)+fee+_fee(value, cfg, True)
        proposed = values + Counter({code: value})
        after = _stress(proposed, losses+Counter({code: loss}), assets, cfg)
        capital = equity-fee-waiting_fees
        checks = [('现金不足', value+fee > book['available']),
                  ('ETF 未披露部分待核', after['unknown']),
                  ('单股穿透上限', max(after['names'].values(), default=0)*10000 > capital*cfg.single),
                  ('行业穿透上限', max(after['sectors'].values(), default=0)*10000 > capital*cfg.sector)]
        risk_base = equity if personal else capital
        risks = [('本次计划损失', loss, cfg.first_loss),
                 ('单股累计风险', losses[code]+loss, cfg.cumulative),
                 ('组合风险', after['planned']+waiting_fees, cfg.portfolio)]
        if personal:
            checks.append(('恢复阶段总仓位上限', sum(proposed.values())*10000 > capital*card['risk_state']['exposure_cap']))
            if 'requested_risk' not in card:
                card['requested_risk'] = dict(qty=qty, losses={label: amount for label, amount, _ in risks},
                                              excess={label: amount-risk_base*rate//10000
                                                      for label, amount, rate in risks if amount*10000 > risk_base*rate})
        checks.extend((label, amount*10000 > risk_base*rate) for label, amount, rate in risks)
        checks.append(('压力损失超过回撤空间', max(after[k] for k in ('gap','industry','index','locked','planned'))
                       +fee+waiting_fees >= room))
        blocked = next((label for label, fail in checks if fail), None)
        if not blocked:
            return dict(card, action=action, qty=qty, net=value+fee, fee=fee, loss=loss,
                        weight=proposed[code]/capital, after=after, reason=tight)
        tight = blocked
    return wait(tight+'，不足一手')
