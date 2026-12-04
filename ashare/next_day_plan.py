"""将当日观察和模拟盘已登记目标译成次开盘计划。纯函数，不读取未来行情。"""
from __future__ import annotations

import math
import re
from datetime import date


def _iso_day(value):
    if isinstance(value, str):
        try:
            if date.fromisoformat(value).isoformat() == value:
                return value
        except ValueError:
            pass
    return None


def sellable_before_open(entry_date, execution_day):
    """只在能证明最近一次买入早于拟成交日时允许卖出整仓。"""
    return bool(_iso_day(entry_date) and _iso_day(execution_day) and entry_date < execution_day)


def observation_gate(snapshot, as_of):
    """当期观察门控。同日数据与冻结的20个交易日评分有效期缺一不可。"""
    if not isinstance(snapshot, dict) or not _iso_day(as_of) or snapshot.get('date') != as_of:
        return 'unknown'
    score = _iso_day(snapshot.get('score_date'))
    age = snapshot.get('score_age')
    gate = snapshot.get('gate')
    if (not score or score > as_of or type(age) is not int or not 0 <= age < 20 or
            (score == as_of) != (age == 0) or type(gate) is not bool):
        return 'unknown'
    return 'open' if gate else 'closed'


def _map_rows(rows, field):
    """拒绝重复、缺字段、非法权重或仓位。不能把损坏数据解释为空仓或清仓。"""
    if not isinstance(rows, list):
        return None
    result = {}
    for row in rows:
        if not isinstance(row, dict):
            return None
        code, value = row.get('code'), row.get(field)
        if not isinstance(code, str) or not re.fullmatch(r'(?:sh|sz)\d{6}', code) or code in result:
            return None
        if field == 'shares':
            if type(value) is not int or value <= 0:
                return None
        elif type(value) not in (int, float) or not math.isfinite(value) or not 0 < value <= 100:
            return None
        result[code] = row
    return result


def build_plan(snapshot, paper):
    """只引用有账本回执的持仓与挂单。观察名单和试算成交均不生成指令。"""
    paper = paper if isinstance(paper, dict) else {}
    day = _iso_day(paper.get('as_of'))
    mode = paper.get('mode')
    reasons, actions = [], []
    plan = dict(as_of=day, execution_date=None, status='unavailable', actions=actions, reasons=reasons)
    if mode == 'advice':
        reasons.append('本次为只读预演，未写入账本。')
    if not day or not isinstance(snapshot, dict) or day != snapshot.get('date') or mode not in ('step', 'advice'):
        reasons.append('缺当期观察或同日纸盘回执，暂停次日操作。')
        return plan
    positions = _map_rows(paper.get('positions'), 'shares')
    if positions is None:
        reasons.append('持仓记录不完整，暂停计划。')
        return plan
    gate = observation_gate(snapshot, day)
    if gate == 'unknown':
        reasons.append('观察开关、评分日期或有效期无法确认，暂不调整持仓。')
        return plan
    if gate == 'closed':
        reasons.append('收盘市场开关关闭，不新建仓。')
    if not positions:
        reasons.append('当前空仓。')
    queue = paper.get('queue_state')
    target = paper.get('pending_target')
    if queue != 'booked':
        plan['status'] = 'preview' if queue == 'preview' else 'no_order'
        reasons.append('仅试算当期目标，尚未入队。' if queue == 'preview' else '没有当期已入队主策略信号。')
        if positions:
            reasons.append('原持仓继续持有，待有效指令。')
        return plan
    if (not isinstance(target, dict) or target.get('date') != day or paper.get('pending_signal_date') != day
            or target.get('risk_on') is not (gate == 'open')):
        reasons.append('挂单日期或市场开关与当期观察不符，暂停操作。')
        return plan
    targets = _map_rows(target.get('buy'), 'weight_pct')
    if targets is None or bool(targets) != (gate == 'open'):
        reasons.append('挂单目标与开关不符或不完整，暂停操作。')
        return plan
    cash = paper.get('cash')
    if type(cash) not in (int, float) or not math.isfinite(cash) or cash < 0:
        reasons.append('可用资金无法确认，暂停操作。')
        return plan
    plan['status'] = 'conditional'
    for code, pos in positions.items():
        if code in targets:
            continue
        entry = _iso_day(pos.get('entry_date'))
        can_exit_next = entry is not None and entry <= day
        reason = ('已移出目标，下一真实交易日才可卖出。跌停、停牌或缺行情则继续持有。'
                  if can_exit_next else '缺少可信买入日期，无法确认 T+1，继续持有。')
        actions.append(dict(side='sell' if can_exit_next else 'hold', code=code, name=pos.get('name') or code,
                            shares=pos['shares'], reason=reason))
    can_fund = cash > 0 or any(a['side'] == 'sell' for a in actions)
    if not cash:
        reasons.append('可用现金为零，只有可卖仓位实际成交并释放资金后才能买入。')
    for code, row in targets.items():
        held = positions.get(code)
        if held:
            side = 'hold'
            reason = '继续持有，开盘时仅在低于目标权重且资金够一手及费用时补足。' if can_fund else '已在目标内，满仓且无可释放资金，继续持有。'
        elif can_fund:
            side, reason = 'buy', '在目标权重内按可用资金买整手，先卖后买。高开时重算，涨停、停牌或缺行情则跳过。'
        else:
            reasons.append(f'{code} 无可用资金，跳过新仓。')
            continue
        actions.append(dict(side=side, code=code, name=row.get('name') or code, held_shares=held['shares'] if held else 0,
                            weight_pct=row['weight_pct'], reason=reason))
    if actions:
        reasons.append('日期和价格待下一真实交易日开盘确认。当日买入的股票须满足 T+1 方可卖出。未成交不顺延，重试须有新信号。')
    return plan


def plan_lines(plan):
    """报告 Markdown 项目行，不含章节标题。"""
    lines = [f'- {reason}' for reason in plan['reasons']]
    for row in plan['actions']:
        side = {'buy': '条件买入', 'sell': '条件卖出', 'hold': '持有'}[row['side']]
        size = f"目标权重 {row['weight_pct']:g}%" if 'weight_pct' in row else f"持仓 {row['shares']} 股"
        lines.append(f"- {side} {row['code']} {row['name']}（{size}）。{row['reason']}")
    return lines
