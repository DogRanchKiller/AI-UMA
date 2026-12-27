"""按已确认个人流水或历史样例复评。金额分、价格厘，比例用基点。"""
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
from .wealth_book import _value, instrument, replay, settled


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


def _personal_state(curve, account, cfg, paused=False):
    # 出入金会改变份额，按精确的单位净值找最近一次触线，不能比较余额或显示百分数。
    peak, breach = Fraction(0), None
    for item in curve:
        if item['equity'] is None:
            continue
        nav = item['equity'] / Fraction(item['units'])
        peak = max(peak, nav)
        if account != 'personal' and nav * 100 <= peak * 93:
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
    if account == 'personal' and paused:
        cap = 0
    return dict(breach_at=breach, paused=cap == 0, exposure_cap=cap, budgets=budgets,
                target_hit=nav * 100 <= peak * 90)


def _cost(amount, rate):
    return (amount * rate + 9999) // 10000


def _fee(amount, cfg, sell=False, *, account=None, code=''):
    taxable = sell and (account != 'personal' or instrument(code).stamp_tax)
    return max(cfg.minimum, _cost(amount, cfg.commission)) + (_cost(amount, cfg.tax) if taxable else 0)


def personal_funds(book, at):
    """计划预留不冻结券商余额，复核到期也不自动释放。"""
    if not book.get('version'):
        return None
    funds = {k:book[k] for k in ('cash', 'reserved', 'available', 'earmarked', 'reserves', 'sellable')}
    # 打开时可能还没有当天流水。余单、差异仍按账本冻结，不提前解除。
    if not book['disputes'] and not any(o['remaining'] for o in book['orders'].values()):
        today = datetime.fromisoformat(at).date()
        free = Counter()
        for lot in book['lots']:
            if settled(lot, today, book['account']):
                free[lot['code']] += lot['qty']
        funds['sellable'] = {c:free[c] for c in book['positions']}
    return dict(funds, spendable=max(0, book['available']-book['earmarked']),
                due=[k for k,v in book['reserves'].items() if v['review_at'] <= at])


def exposure(values, assets):
    """按净资产权重穿透一层。未披露部分单列，不能视为分散。"""
    names, sectors, industries, events = Counter(), Counter(), Counter(), Counter()
    unknown = 0
    for code, value in values.items():
        parts = assets[code].get('weights', {code: 10000})
        if any(type(w) is not int or w < 0 for w in parts.values()) or sum(parts.values()) > 10000:
            raise ValueError('成分权重无效')
        unknown += _cost(value, 10000-sum(parts.values()))
        for name, weight in parts.items():
            amount = _cost(value, weight)
            names[name] += amount
            asset = assets[name]
            sectors[asset['sector']] += amount
            industries[asset.get('industry', asset['sector'])] += amount
            for key, label in (('customers','共同客户'), ('chains','产业链')):
                for event in set(asset.get(key, [])):
                    events[label+'·'+event] += amount
    return dict(names=dict(names), sectors=dict(sectors), industries=dict(industries),
                events=dict(events), unknown=unknown)


def _stress(values, losses, assets, cfg, equity=None):
    look = exposure(values, assets)
    total = sum(values.values())
    if equity is not None:
        look['weights_bp'] = {k:{name:amount*10000//equity for name, amount in look[k].items()}
                              for k in ('names','industries','sectors','events')}
        look['event_losses'] = {k:_cost(v+look['unknown'], cfg.industry) for k,v in look['events'].items()}
    else:
        # 历史演练回放要与封存卡逐字段相同。
        del look['industries'], look['events']
    return dict(look, planned=sum(losses.values()), index=_cost(total, cfg.index),
                industry=_cost(max(look['sectors'].values(), default=0)+look['unknown'], cfg.industry),
                gap=_cost(total, cfg.gap), locked=_cost(total, cfg.locked))


def _sale(card, plan, lot, cfg):
    code = card['code']
    held, free = card['positions'].get(code, 0), card['sellable'].get(code, 0)
    target = card.get('sizing', {}).get('target', plan.get('target', 0))
    qty = min(free, held if plan['action'] == '退出' else target)
    limited = 'bid_qty' in plan and plan['bid_qty'] < qty
    if limited:
        qty = plan['bid_qty']
    if qty != held:
        qty = qty // lot * lot
    if not qty:
        if limited:
            return dict(card, reason='买一可见数量不足交易单位')
        if card['account'] == 'personal' and instrument(code).intraday:
            return dict(card, reason='无可卖量或不足交易单位，核对已成交数量和冻结量')
        return dict(card, reason='无可卖量或不足交易单位，核对 T+1 和冻结量')
    gross = _value(qty, plan['low'])
    fee = _fee(gross, cfg, True, account=card['account'], code=code)
    return dict(card, action='减仓' if limited and plan['action']=='退出' else plan['action'],
                qty=qty, net=gross-fee, fee=fee, left=held-qty,
                reason='按买一可见数量缩量，余量待复评' if limited else '仅按可卖量，未成交款不计可用资金')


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
    current = account == 'personal'
    selling = action in ('减仓', '止盈', '退出')
    independent_sale = current and selling and 'target_pct' not in plan
    if current:
        card.update(personal_funds(book, at))
    if personal and previous and previous.get('risk_history'):
        card['risk_history'] = previous['risk_history']

    def wait(reason):
        return dict(card, reason=reason)

    if book['disputes']:
        return wait('账本差异待核')
    if current and not personal:
        return wait('个人风险预算待核')
    pending = [o for o in book['orders'].values() if o['remaining']]
    last_day = datetime.fromisoformat(events[-1]['at']).date()
    if last_day < now.date():
        if pending:
            return wait('先核对跨日余单')
        following = next_session(last_day)
        if not following or following > now.date() or not is_session(now.date()):
            return wait('下一交易日待核')
        # 复评可以发生在次日第一笔账务事件之前。
        if not current:
            card['sellable'] = dict(book['positions'])
    if (not isinstance(cfg, Trial) or not assets or not 0 < plan['low'] <= plan['high']
            or plan['stop'] <= 0 or not (current and selling) and plan['stop'] >= plan['low']):
        return wait('风险参数待核')
    prices = {}
    scheduled = now.replace(second=0, microsecond=0, tzinfo=BJ)
    for symbol in [code, *sorted(book['positions'].keys() - {code})]:
        row, errors = wealth_market.quote(quotes.get(symbol), scheduled)
        if not errors:
            price = Decimal(str(row['price'])) * 1000
            if datetime.fromisoformat(row['collected_at']) > now.replace(tzinfo=BJ):
                errors = ['报价尚未收到']
            elif int(price) != price:
                errors = ['报价精度待核']
        if errors:
            issue = symbol+' · '+'、'.join(errors)
            card.setdefault('quote_gaps', []).append(issue)
            if independent_sale and symbol != code:
                continue
            return wait(issue)
        prices[symbol] = int(price)
    card.update(price=prices[code], quote_at=quotes[code]['quote_at'])
    lot = assets.get(code, {}).get('lot')
    if type(lot) is not int or lot <= 0:
        return wait('交易单位待核')
    active = [o for o in pending if o['code'] == code]
    if active:
        card['remaining'] = sum(o['remaining'] for o in active)
    held = book['positions'].get(code, 0)
    if current and selling:
        if action == '退出':
            card['sizing'] = dict(mode='个人全部持仓', base=held, pct=None, target=held)
        elif 'sell_pct' in plan:
            card['sizing'] = dict(mode='个人持仓', base=held, pct=plan['sell_pct'], target=held*plan['sell_pct']//100)

    def execution_issue():
        if change or defer:
            if change and at >= plan['start']:
                card['invalidated'] = True
            return change or '忙时延后，到时重新核价'
        if (now.date().isoformat() != plan['day'] or at < plan['start'] or at >= plan['until']
                or not is_session(now.date())):
            return '未到复评时间' if at < plan['start'] else '本版已过期，需重新复评'
        if not ('09:30' <= at[11:16] < '11:30' or '13:00' <= at[11:16] < ('14:57' if current else '15:00')):
            return '非连续交易时段'
        if assets[code].get('halt') or assets[code].get('limit') == ('down' if selling else 'up'):
            return '停牌或封板，暂无法执行'
        if not plan['low'] <= prices[code] <= plan['high']:
            card['invalidated'] = True
            return '价格越界，原计划失效'+('，请核对余单' if active else '')
        if active:
            return '已有委托，先核对余单'
        if card.get('invalidated'):
            return '原计划已失效，需新计划重新核对'
        if current and selling and plan.get('quantity_pending'):
            return '个人股数待核'

    issue = execution_issue()
    if card.get('quote_gaps'):
        return wait(issue) if issue else _sale(card, plan, lot, cfg)
    mark = dict(id=f'review-{plan["day"]}-{code}-{version}', kind='mark', source='manual', confirmed=True,
                account=account, at=at, prices=prices)
    # 只在重算副本估值。已观察的净值高点应由账本 mark 事件保存。
    curve = replay(account, events+[mark])['curve']
    point = curve[-1]
    equity = point['equity']
    card.update(equity=equity, drawdown=point['drawdown'], mark=mark, valuation=point)
    target = plan.get('target', 0)
    budget = None
    if current:
        # 百万预案只提供比例意图；分母、可卖量、已持份额和费用一律来自本人。
        mode, base, pct = '个人指定数量', None, None
        if 'target_pct' in plan:
            mode, base, pct = '个人净资产', equity, plan['target_pct']
            delta = equity*pct//100 - _value(held, prices[code])
            if selling:
                target = max(0, -delta)*10//prices[code]
            else:
                budget = max(0, delta)
                target = budget*10//plan['high']
        elif 'buy_pct' in plan or plan.get('quantity_pending'):
            mode, base = '个人可安排现金', card['spendable']
            pct = plan.get('buy_pct')
            budget = base*pct//100 if pct else base
            target = 0 if selling else budget*10//plan['high']
            if plan.get('quantity_pending'):
                mode = '模拟固定数量不可沿用'
        card.setdefault('sizing', dict(mode=mode, base=base, pct=pct, target=target))
    if personal:
        state = card['risk_state'] = _personal_state(curve, account, cfg, book.get('paused', False))
        # 仅核最后一笔会漏掉更早的净值高点或触线记录。缺报价时沿用最后一次完整复评的断点。
        prior = card.get('risk_history')
        if prior and _history_digest(events[:prior['count']]) != prior['digest']:
            state.update(history_gap=True)
            if not current:
                state.update(paused=True, exposure_cap=0)
            point['risk'] = '上次估值未并入或历史账本有变，新增风险待核'
        else:
            card['risk_history'] = dict(count=len(events)+1, digest=_history_digest(events+[mark]))
            if current:
                if state['paused']:
                    point['risk'] = '本人已暂停新增风险'
            elif state['paused']:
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
        for symbol, value in values.items():
            distance = assets[symbol]['loss']
            if type(distance) is not int or not 0 <= distance <= 10000:
                raise ValueError('持仓失效距离待核')
            losses[symbol] = _cost(value, distance+cfg.slip)+_fee(value, cfg, True, account=account, code=symbol)
        before = _stress(values, losses, assets, cfg, equity if current else None)
    except (KeyError, ValueError):
        if current and selling:
            return wait(issue) if issue else _sale(card, plan, lot, cfg)
        return wait('持仓风险或穿透资料待核')
    card.update(before=before, after=before)
    if current:
        requested = _value(target//lot*lot, plan['high']) if not selling else 0
        cost = requested+_fee(requested, cfg) if requested else 0
        funding = dict(now=card['spendable'], wait=card['spendable'], after_release=book['available'],
                       earmarked=card['earmarked'], request=cost, shortfall=max(0, cost-card['spendable']), due=card['due'],
                       reason='等待保留预留用途；改配前须确认释放，未成交卖款和未撤委托不计可用。'
                              if card['earmarked'] else '等待保留可用现金；未成交卖款不计入。')
        card['risk_review'] = dict(room=point['room'], target_hit=state['target_hit'], before=before,
            budgets=state['budgets'], funding=funding, waiting_fees=waiting_fees, equity=equity,
            nav=point['nav'], drawdown=point['drawdown'], peak=point['peak'], paused=state['paused'],
            priority='先核在途委托和受限持仓，按计划损失由大到小复核可减数量；成交后再分配。' if losses else
                     '目前无持仓和在途买单，核对历史损失与当前预算，不按回撤自动暂停。',
            adjustments=[dict(code=s, planned_loss=amount, sellable=card['sellable'].get(s, 0),
                              check=plan['check'], action='先核在途买单，确认撤单后重算' if any(
                                  o['side']=='buy' and o['code']==s for o in pending) else
                              ('按计划损失从高到低复核可减数量' if card['sellable'].get(s) else
                               '核对成交和冻结量' if instrument(s).intraday else '核对冻结或 T+1'))
                         for s, amount in losses.most_common()])
    if not personal and not selling and (point['risk'] == '停止新增' or point['maximum'] >= .1):
        return wait('回撤已触及 10%，停止新增，恢复条件待核')
    if issue:
        return wait(issue)
    if action == '持有':
        return dict(card, action=action, reason='持有依据仍在，复核原条件') if held else wait('没有持仓')
    if selling:
        sale = _sale(card, plan, lot, cfg)
        if not sale['qty']:
            return sale
        values[code] -= _value(sale['qty'], prices[code])
        losses[code] = (_cost(values[code], assets[code]['loss']+cfg.slip)
                        + _fee(values[code], cfg, True, account=account, code=code)
                        if values[code] else 0)
        return dict(sale, weight=values[code]/equity, after=_stress(values, losses, assets, cfg, equity if current else None))
    if action not in ('首选', '分批建仓', '加仓'):
        return wait('等待新条件')
    if personal and (card['risk_state']['paused'] or state.get('history_gap')):
        return wait(point['risk'])
    if held and (action != '加仓' or not plan.get('evidence')):
        return wait('已有持仓，加仓需新增依据')
    if action == '加仓' and not held:
        return wait('没有底仓')
    if before['unknown']:
        return wait('ETF 未披露部分待核')
    room = point['room']
    tight = '本阶段数量上限'
    if current:
        if target < lot:
            return wait('个人目标与现有持仓差额或可安排资金不足一手')
        if 'approved_qty' in plan and target > plan['approved_qty']:
            target, tight = plan['approved_qty'], '策略审批数量'
        if assets[code].get('depth') is not None and target > assets[code]['depth']:
            target, tight = assets[code]['depth'], '卖一可见数量'
        if target > book['available']*10//plan['high']:
            target, tight = book['available']*10//plan['high'], '现金不足'
    for qty in range(target//lot*lot, 0, -lot):
        value = _value(qty, plan['high'])
        fee = _fee(value, cfg)
        loss = (value-_value(qty, plan['stop'])+_cost(value, cfg.slip)+fee
                + _fee(value, cfg, True, account=account, code=code))
        proposed = values + Counter({code: value})
        after = _stress(proposed, losses+Counter({code: loss}), assets, cfg, equity if current else None)
        capital = equity-fee-waiting_fees
        checks = [('现金不足', value+fee > book['available']),
                  ('计划预留待释放', current and value+fee > card['spendable']),
                  ('ETF 未披露部分待核', after['unknown']),
                  ('单股穿透上限', max(after['names'].values(), default=0)*10000 > capital*cfg.single),
                  ('行业穿透上限', max(after['sectors'].values(), default=0)*10000 > capital*cfg.sector)]
        cumulative = losses[code]+loss
        if current:
            checks.extend([('个人比例含费预算', budget is not None and value+fee > budget),
                           ('策略审批金额', 'approved_budget' in plan and value+fee > plan['approved_budget']),
                           ('共同事件穿透上限', max(after['events'].values(), default=0)*10000 > capital*cfg.sector)])
            # 用成分权重分摊基金计划损失；与本人直接持股相加，不重复计入组合。
            company = exposure(losses + Counter({code:loss}), assets)['names']
            cumulative = max(cumulative, max((company.get(s, 0) for s in assets[code].get('weights', {code:10000})), default=0))
        risk_base = equity if personal else capital
        risks = [('本次计划损失', loss, cfg.first_loss),
                 ('单股累计风险', cumulative, cfg.cumulative),
                 ('组合风险', after['planned']+waiting_fees, cfg.portfolio)]
        if personal:
            checks.append(('恢复阶段总仓位上限', sum(proposed.values())*10000 > capital*card['risk_state']['exposure_cap']))
            if 'requested_risk' not in card:
                card['requested_risk'] = dict(qty=qty, losses={label: amount for label, amount, _ in risks},
                                              excess={label: amount-risk_base*rate//10000
                                                      for label, amount, rate in risks if amount*10000 > risk_base*rate})
        checks.extend((label, amount*10000 > risk_base*rate) for label, amount, rate in risks)
        pressure = max(after[k] for k in ('gap','industry','index','locked','planned')) + fee + waiting_fees
        if current:
            card['risk_review'].update(stress=pressure, exceeds_room=pressure >= room,
                                       losses={k:v for k,v,_ in risks}, after=after, stress_qty=qty)
            # 单一方向跳空的增量损失也须容得下；回撤目标本身不作为停仓线。
            checks.append(('新增跳空压力超过组合预算', _cost(value,cfg.gap)+fee+before['planned']+waiting_fees
                           > equity*cfg.portfolio//10000))
        else:
            checks.append(('压力损失超过回撤空间', pressure >= room))
        blocked = next((label for label, fail in checks if fail), None)
        if not blocked:
            if current:
                funding.update(after_purchase=card['spendable']-value-fee, purchase_cost=value+fee,
                               planned_loss=loss, cash_loss=0, objective_net=None,
                               comparison='等待保留现金；缺少可比目标情景，收益差待核。')
                if type(plan.get('objective')) is int and plan['objective']>0:
                    gross = _value(qty, plan['objective'])
                    funding.update(objective_net=gross-_fee(gross,cfg,True,account=account,code=code)-value-fee-_cost(value,cfg.slip),
                                   comparison='按预案目标价与失效价比较本次投入和留现，净额扣估算费用及滑点，不是预期收益。')
            return dict(card, action=action, qty=qty, net=value+fee, fee=fee, loss=loss,
                        weight=proposed[code]/capital, after=after, reason=tight)
        tight = blocked
    return wait(tight+'，不足一手')
