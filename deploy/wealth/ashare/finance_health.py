"""取数前查 ready，整次接口调用结束后 record；按字段 select_field，批量 reconcile 补漏账。

两个账本都从 {} 开始，时间戳为 Unix 秒，调用者按事件顺序传入并持久化返回值。
接口 ID 用固定的「主机/路径」或逻辑接口名，不带查询参数。上游负责解码、单位
换算和整包质量校验；历史资金先用 sources.source_kind 核对，按原始来源分序列。
"""
from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass
from datetime import date, time
from typing import Iterable, Sequence


_NORMAL = {'ok', 'no_data', 'suspended'}
_FAILURES = {'error', 'timeout', 'rate_limited', 'denied', 'missing', 'stale', 'conflict'}
_PRICES = {'open', 'high', 'low', 'close', 'preclose'}
# 仅以下规范化的行情列可跨来源；资金（包括未来新增的资金字段）必须指定唯一来源。
_QUOTES = _PRICES | {'volume', 'amount', 'pct', 'turnover', 'vol_ratio'}


def _endpoint_state(health: dict, endpoint: str) -> dict:
    if not endpoint.strip() or endpoint != endpoint.strip() or '?' in endpoint:
        raise ValueError('需要不带查询参数的固定接口名')
    return health.get(endpoint, {})


def ready(health: dict, endpoint: str, *, now: int) -> bool:
    """无权限暂停自动重试，授权变化后由调用方核验成功再记 ok。"""
    retry = _endpoint_state(health, endpoint).get('retry_at', 0)
    return retry is not None and now >= retry


def record(health: dict, endpoint: str, status: str, *, now: int) -> dict:
    """只记整次接口的结果，单只缺字段不算接口失败。退避 2、4、8、16、30 分钟。"""
    if type(now) is not int or status not in _NORMAL | _FAILURES:
        raise ValueError('需要整数时间戳和已知状态')
    old = _endpoint_state(health, endpoint)
    if now < old.get('at', now):
        raise ValueError('接口事件必须按时间重放')
    failures = 0 if status in _NORMAL else old.get('failures', 0) + 1
    retry = now
    if status == 'denied' or (failures and old.get('retry_at', 0) is None):
        retry = None
    elif failures:
        retry += min(1800, 120 * 2 ** min(failures - 1, 4))
    return {**health, endpoint: {'status': status, 'at': now, 'failures': failures,
                                'last_ok': now if not failures else old.get('last_ok'), 'retry_at': retry}}


@dataclass(frozen=True)
class Field:
    """同一观测点的完整口径。time 是北京时间 HH:MM:SS；日线整包用 daily。"""
    code: str
    day: str
    time: str
    field: str
    unit: str
    adjustment: str
    basis: str

    def __post_init__(self):
        if not all(x.strip() for x in (self.code, self.field, self.unit, self.adjustment, self.basis)):
            raise ValueError('不能用未知口径补字段')
        if date.fromisoformat(self.day).isoformat() != self.day or (
                self.time != 'daily' and time.fromisoformat(self.time).strftime('%H:%M:%S') != self.time):
            raise ValueError('需要 YYYY-MM-DD 和 HH:MM:SS 或 daily')


@dataclass(frozen=True)
class Sample:
    """已经规范化的数值字段；available_at 是此版本最早可见时间，不是行情所属时间。"""
    key: Field
    source: str
    available_at: int | None
    value: int | float | None = None
    status: str = 'ok'


def select_field(target: Field, sources: Sequence[str], samples: Iterable[Sample], *, as_of: int) -> dict:
    """按来源优先级取同口径值。传入每个来源截至 as_of 的当前版本，含待补原值。

    来源 ID 要区分实际提供方及接口；资金在所有时点传相同的单一 ID。合法空结果、
    停牌由适配器显式标明，不能据空表推断。相互矛盾的有效值留待核对，不覆盖原档。
    """
    if not isinstance(sources, (list, tuple)) or not sources or any(not s.strip() for s in sources):
        raise ValueError('需要有序来源列表')
    allowed = list(dict.fromkeys(sources))
    if target.field not in _QUOTES and len(allowed) != 1:
        raise ValueError('非通用行情字段必须锁定唯一来源')

    if type(as_of) is not int:
        raise ValueError('as_of 需要整数时间戳')
    values, issues, available = {}, {}, {}
    for row in samples:
        k = row.key
        if row.source not in allowed or k.code != target.code or k.field != target.field:
            continue
        if row.available_at is None:
            issues.setdefault(row.source, set()).add('missing_available_at')
            continue
        if type(row.available_at) is not int:
            raise ValueError('available_at 需要整数时间戳')
        if row.available_at > as_of or k.day != target.day or k.time != target.time:
            reason = 'stale'
        elif k != target:
            reason = 'incompatible'
        elif row.status not in _NORMAL | _FAILURES:
            raise ValueError('未知字段状态')
        elif row.status != 'ok':
            reason = row.status
        else:
            v = row.value
            if type(v) not in (int, float) or not math.isfinite(v):
                reason = 'missing'
            elif (target.field in _PRICES and v <= 0) or (target.field in {'amount', 'volume'} and v < 0):
                reason = 'invalid'
            else:
                values.setdefault(row.source, set()).add(v)
                available[row.source] = min(available.get(row.source, row.available_at), row.available_at)
                continue
        issues.setdefault(row.source, set()).add(reason)

    reasons = set().union(*issues.values())
    source = None
    unique = set().union(*values.values())
    if 'conflict' in reasons or len(unique) > 1 or (values and 'suspended' in reasons):
        status = 'conflict'
    elif values:
        status = 'ok'
        source = next(s for s in allowed if s in values)
    else:
        priority = ('suspended', 'denied', 'stale', 'missing_available_at', 'incompatible', 'invalid', 'timeout',
                    'rate_limited', 'error', 'missing', 'no_data')
        status = next((s for s in priority if s in reasons), 'missing')
    return {'target': asdict(target), 'sources': allowed, 'as_of': as_of, 'status': status,
            'value': next(iter(unique)) if source else None, 'source': source,
            'available_at': available.get(source), 'evidence': {s: sorted(v) for s, v in values.items()},
            'issues': {s: sorted(items) for s, items in issues.items()}}


def reconcile(pending: dict, decisions: Iterable[dict]) -> dict:
    """按字段口径和允许来源去重。仅同一目标重新核出有效值后销账，接口恢复本身不销账。

    合法空结果、停牌不新建任务；已有缺口保留。denied 和 conflict 需人工核实。
    """
    result = pending.copy()
    for decision in decisions:
        key = json.dumps([decision['target'], sorted(decision['sources'])], sort_keys=True,
                         ensure_ascii=False, separators=(',', ':'))
        previous = result.get(key)
        if previous and previous['as_of'] > decision['as_of']:
            continue
        status = decision['status']
        if status == 'ok':
            result.pop(key, None)
        elif previous or status not in _NORMAL:
            result[key] = {**decision, 'first_seen': previous['first_seen'] if previous else decision['as_of']}
    return result
