"""个人政策的离线候选。金额为分，比例为基点，只读样例流水。"""
from dataclasses import asdict, fields, replace
from datetime import datetime, time
from fractions import Fraction
from hashlib import sha256
import json
from math import ceil
from secrets import token_hex

from .exchange_calendar import is_session
from .wealth_book import replay
from .wealth_plan import PersonalTrial, Trial, review


_LEVELS = {'first_loss': (50, 100, 150), 'cumulative': (150, 225, 300),
           'portfolio': (200, 350, 500), 'sector': (2000, 3500, 5000)}
_LABELS = {'drawdown': '净值回撤', 'market': '市场环境', 'holdings': '持仓风险', 'validation': '策略验证'}
_FACTORS = {'first_loss': ('drawdown', 'market', 'validation'),
            'cumulative': ('drawdown', 'holdings', 'validation'),
            'portfolio': ('drawdown', 'market', 'holdings', 'validation'),
            'sector': ('drawdown', 'market', 'holdings')}


def assess(plan, at, events, quotes, assets, *, market=None, holdings=None, validation=None,
           groups=None, recovery=None, previous=None, change='', defer='', exception=None):
    """三项外部研判用“偏弱/中性/有利”，缺项按最低档。groups 是行业到共振方向的样例映射。

    exception 可含 pause=True 和逐层申请的基点上限，返回申请情景，常规结果保存在 regular。
    previous 应传上次返回的 regular，调用方使用同一条样例估值链。
    """
    opts = dict(previous=previous, change=change, defer=defer)
    floor = PersonalTrial(**{k:v[0] for k, v in _LEVELS.items()}, recovery=recovery)
    if not events:
        return dict(regular=dict(account=plan['account'], at=at, action='等待', qty=0, equity=None,
                                 reason='没有已确认样例流水'), basis={}, gaps=['账本'],
                    assumptions=asdict(floor), exception=None)
    directions = groups or {}
    sectors = {a.get('sector') for a in assets.values() if 'weights' not in a}
    mapped = bool(sectors) and all(isinstance(directions.get(s), str) and directions[s].strip() for s in sectors)
    grouped = {k: dict(a, sector=directions[a['sector']] if mapped and a.get('sector') in sectors
                       else '合并压力') for k, a in assets.items()}
    # 未披露成分或成分在清单中缺失时，不让 review 按普通股票计算。
    target = grouped.get(plan['code'], {})
    missing_parts = any(k not in grouped for k in target.get('weights', {}))
    review_assets = {} if missing_parts else grouped
    seed = review(plan, at, events, quotes, review_assets, floor, **opts)
    state = seed.get('risk_state', {})
    dd = seed.get('drawdown')
    factors = dict(market=market, holdings=holdings, validation=validation)
    factors['drawdown'] = (None if dd is None else '偏弱' if state.get('breach_at') or dd >= .03
                           else '中性' if dd > 0 else '有利')
    ranks = {'偏弱':0, '中性':1, '有利':2}
    gaps = [_LABELS[k] for k, value in factors.items() if value not in ranks]
    if not mapped:
        gaps.append('行业相关方向映射')
    if 'before' not in seed or seed['before']['unknown'] or state.get('history_gap'):
        gaps.append('账本估值或持仓穿透')
    caps, rationale = {}, {}
    for k, names in _FACTORS.items():
        level = 0 if gaps else min(ranks[factors[name]] for name in names)
        caps[k] = _LEVELS[k][level]
        rationale[k] = dict(bp=caps[k], factors={_LABELS[n]:factors[n] for n in names},
                            reason='资料待核，取下沿' if gaps else '按所列因素中最谨慎的一档')
    cfg = replace(floor, **caps)
    regular = seed if cfg == floor else review(plan, at, events, quotes, review_assets, cfg, **opts)
    result = dict(regular=regular, basis=rationale, gaps=gaps, assumptions=asdict(cfg), exception=None,
                  tiers_bp=_LEVELS.copy(), drawdown_caution_bp=300,
                  note='仅样例。回撤分档、各层取档与行业上限待定。相关方向合并后穿透计算。')
    if not exception:
        return result
    scope = dict(exception)
    pause = scope.pop('pause', False)
    if type(pause) is not bool or scope.keys() - caps.keys():
        raise ValueError('特例范围待核')
    if any(type(v) is not int or v <= caps[k] for k, v in scope.items()):
        raise ValueError('须明确本次放宽的层和上限')
    trial = replace(cfg, **scope)
    if (not plan.get('id') or gaps or plan['action'] not in ('首选', '加仓', '分批建仓')
            or not state or state['target_hit'] or state['paused'] != pause or (pause and scope)):
        return dict(result, reason='计划编号、申请范围、资料或回撤条件不符')
    if pause:
        # 此分支只生成申请。Trial 仍检查费用后净资产的全部预算；历史最大回撤到过 10% 也会拦下。
        trial = Trial(**{f.name:getattr(cfg, f.name) for f in fields(Trial)})
        result['pause_assumptions'] = '保持本次全部预算，按扣待付费用后净资产复算；历史最大回撤达10%也不生成样例。'
    candidate = review(plan, at, events, quotes, grouped, trial, **opts)
    if candidate['qty'] <= regular['qty']:
        return dict(result, reason=candidate['reason'])
    detail = {k:candidate[k] for k in ('qty', 'net', 'fee', 'loss', 'after')}
    detail.update(account=plan['account'], plan_id=plan['id'], at=at, code=plan['code'], action=plan['action'],
                  scope=dict(exception), regular_qty=regular['qty'], regular_paused=state['paused'])
    inputs = [plan, at, events, quotes, grouped, factors, opts, asdict(cfg), detail]
    digest = sha256(json.dumps(inputs, sort_keys=True, allow_nan=False).encode()).hexdigest()
    return dict(result, exception=dict(detail, digest=digest))


class SampleApplications:
    """同一离线演练复用此实例。重启后旧申请失效。"""

    def __init__(self):
        self._pending = {}
        self._used = set()

    def request(self, *args, **kwargs):
        result = assess(*args, **kwargs)
        case = result['exception']
        if case:
            key = case['account'], case['plan_id'], case['at']
            if key in self._used:
                return dict(result, exception=None, reason='本次特例已使用')
            token = token_hex(16)
            self._pending[key] = (token, case['digest'])
            result['token'] = token
        return result

    def confirm(self, token, *args, confirmed=False, **kwargs):
        """显式同意后按相同当时资料重算。返回一次样例回执，常规卡不变。"""
        if confirmed is not True:
            raise ValueError('须本人明确确认金额、压力损失和申请范围')
        result = assess(*args, **kwargs)
        case = result['exception']
        if not case:
            raise ValueError('本次申请不可行，须重新复评')
        key = case['account'], case['plan_id'], case['at']
        if self._pending.get(key) != (token, case['digest']):
            raise ValueError('申请已使用、已替换或复评资料已变')
        del self._pending[key]
        self._used.add(key)
        return dict(result, receipt=dict(case, status='仅本次样例确认'))


def close_protection(account, at, events, *, gain_gate_bp=None, proposed_drawdown_bp=None,
                     risk_checked=False, strategy_checked=False):
    """交易日收盘简报调用。自选门槛和回撤幅度只用来比较两组金额。"""
    now = datetime.fromisoformat(at)
    if now.tzinfo or any(datetime.fromisoformat(e['at']) > now for e in events):
        raise ValueError('只用北京时间该时点已知的账务记录')
    result = dict(account=account, day=now.date().isoformat(), active_drawdown_bp=1000,
                  gain_gate_bp=gain_gate_bp, proposed_drawdown_bp=proposed_drawdown_bp, proposal=None)
    if is_session(now.date()) is not True or now.time() < time(15):
        return dict(result, reason='等待已核交易日收盘')
    if not events:
        return dict(result, reason='缺当日收盘估值')
    book = replay(account, events)
    close = book['curve'][-1]
    if (book['disputes'] or close['equity'] is None or close['at'] != events[-1]['at']
            or events[-1]['kind'] != 'mark' or close['observation'] != '收盘'
            or close['at'][:10] != result['day'] or datetime.fromisoformat(close['at']).time() < time(15)):
        return dict(result, reason='收盘估值或账本待核')
    nav = Fraction(close['equity'], 100) / Fraction(close['units'])
    result.update(equity=close['equity'], profit=close['profit'], gain_bp=int((nav-1)*10000),
                  drawdown=close['drawdown'], current_room=close['room'])
    if any(p['equity'] is None for p in book['curve']):
        return dict(result, reason='历史净值资料有缺口')
    if nav <= 1 or close['profit'] <= 0:
        return dict(result, reason='扣除出入金后尚无净盈利')
    if risk_checked is not True or strategy_checked is not True:
        return dict(result, reason='持仓风险或策略验证资料待核，维持现有限制')
    if gain_gate_bp is not None:
        if type(gain_gate_bp) is not int or gain_gate_bp <= 0:
            raise ValueError('样例盈利门槛无效')
        if (nav-1)*10000 < gain_gate_bp:
            return dict(result, reason='样例盈利条件未满足')
    if proposed_drawdown_bp is None:
        return dict(result, reason='已有净盈利，等待具体放宽幅度和依据')
    if type(proposed_drawdown_bp) is not int or not 1000 < proposed_drawdown_bp < 10000:
        raise ValueError('样例放宽幅度无效')
    peak = max(Fraction(p['equity']) / Fraction(p['units']) for p in book['curve'])
    floor = ceil(peak * Fraction(close['units']) * (10000-proposed_drawdown_bp) / 10000)
    room = close['equity'] - floor
    return dict(result, proposal=dict(floor=floor, room=room, extra_room=room-close['room'],
                                      profit_at_floor=close['profit']-room),
                reason='收盘对照供本人逐次决定，继续沿用当前限制')
