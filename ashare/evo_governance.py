"""策略版本按评估日重新核定资格。只使用调用方传入的封存证据和授权。"""
from datetime import date
from math import ceil, isclose, isfinite, prod
from unicodedata import normalize

from .evo_store import digest


def evidence(record):
    return digest({key: record[key] for key in ('version', 'engine', 'criteria', 'spec', 'registered',
                                               'training', 'independent', 'forward', 'counter')})


def criteria() -> dict:
    """登记时保存原值。收益和回撤均为百分数，收益下限严格，回撤上限含边界。"""
    return dict(history_n=60, holdout_n=20, forward_n=20, max_drawdown=10,
                min_net=0, min_stress=0, beat_base=True, beat_market=True, check_latest=True,
                trim_pct=5, require_positive_trimmed=True)


def _date(value):
    try:
        return isinstance(value, str) and date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _valid(row, after, through):
    if not isinstance(row, dict) or type(row.get('n')) is not int or row['n'] <= 0:
        return False
    if not (_date(row.get('start')) and _date(row.get('end'))
            and after < row['start'] <= row['end'] <= through):
        return False
    for key in ('net', 'base', 'market', 'drawdown', 'stress'):
        value = row.get(key)
        if type(value) not in (int, float) or not isfinite(value):
            return False
    return 0 <= row['drawdown'] <= 100


def _single_batch(row, after, through):
    if not _valid(row, after, through) or row['n'] != 1:
        return False
    nav = row.get('nav')
    # 单批净收益存到六位百分点，缺净值不能退回到汇总均值绕过剔除检查。
    return (isinstance(nav, list) and bool(nav)
            and all(type(v) in (int, float) and isfinite(v) and v >= 0 for v in nav)
            and isclose((nav[-1] - 1) * 100, row['net'], abs_tol=0.00000051, rel_tol=0))


def _failure(row, minimum, gates):
    if row['n'] < minimum:
        return f"样本不足（{row['n']}/{minimum}）"
    if row['drawdown'] > gates['max_drawdown']:
        return '回撤超限'
    if row['net'] <= gates['min_net']:
        return '净收益未过线'
    if gates['beat_base'] and row['net'] <= row['base']:
        return '未跑赢基准策略'
    if gates['beat_market'] and row['net'] <= row['market']:
        return '未跑赢市场'
    if row['stress'] <= gates['min_stress']:
        return '压力测试未过线'
    if minimum > 1 and 'trimmed' in row and (row['trimmed'] is None or row['trimmed'] <= 0):
        return '剔除极端盈利后未过线'
    return ''


def _summary(rows):
    n = sum(row['n'] for row in rows)
    result = dict(n=n, start=rows[0]['start'] if rows else None, end=rows[-1]['end'] if rows else None,
                  drawdown=max((row['drawdown'] for row in rows), default=None))
    if rows and all('nav' in row for row in rows):
        returns = sorted(row['net'] for row in rows)
        keep = len(rows) - min(ceil(len(rows)/20), sum(x > 0 for x in returns))
        result['trimmed'] = 100 * (prod(1 + r/100 for r in returns[:keep]) - 1) if keep else None
        result['trimmed_n'] = keep
        streak = longest = 0
        for row in rows:
            streak = streak + 1 if row['net'] < 0 else 0
            longest = max(streak, longest)
        result['loss_streak'] = longest
        peak = wealth = 1.
        for row in rows:
            for relative in row['nav']:
                value = wealth * relative
                peak = max(peak, value)
                result['drawdown'] = max(result['drawdown'], 100 * (1 - value / peak))
            wealth *= row['nav'][-1]
        for key in ('net', 'base', 'market', 'stress'):
            result[key] = 100 * (prod(1 + row[key] / 100 for row in rows) - 1)
    else:
        for key in ('net', 'base', 'market', 'stress'):
            result[key] = sum(row[key] * row['n'] for row in rows) / n if n else None
    return result


def assess(record: dict, day: str) -> dict:
    """L0 待登记，L1 已登记，L2 历史通过，L3 留出通过，L4 前向通过。

    L5 限定使用，L6 正式启用。L7 暂停和 L8 退役是禁用状态，不能用 >= 6 判定可用。
    """
    forward = _summary([])
    reviewed = False

    def result(level, reason):
        if record.get('retired') is True:
            level, reason = 8, '已退役'
        elif record.get('paused') is True:
            level, reason = 7, '已手动暂停'
        return dict(level=level, reason=reason, forward=forward, reviewed=reviewed)

    gates = criteria()
    spec = record.get('spec')
    registered = record.get('registered')
    if not (_date(day) and _date(registered) and registered <= day):
        return result(0, '登记或评估日期无效，或尚未登记')
    if not (isinstance(spec, dict) and all(_text(spec.get(k)) for k in ('id', 'name', 'reason'))
            and (_text(spec.get('rule')) or isinstance(spec.get('rule'), dict) and spec['rule'])
            and _text(record.get('owner')) and _text(record.get('version'))):
        return result(0, '策略说明、版本或负责人不完整')
    if record.get('criteria') != gates:
        return result(0, '事前门槛缺失或已变化，需另行登记')

    previous = ''
    for level, key, label in ((1, 'history', '历史'), (2, 'holdout', '独立验证')):
        if 'independent' in record:
            rows = record['training' if level == 1 else 'independent']
            for item in rows:
                if not _single_batch(item, previous, day):
                    return result(level, label + '日期或对照证据异常')
                previous = item['end']
            row = _summary(rows)
        else:
            row = record.get(key)
            if not _valid(row, previous, registered):
                return result(level, label + '证据不完整、区间重叠或超出登记日')
            previous = row['end']
        problem = _failure(row, gates[key + '_n'], gates)
        if problem:
            return result(level, label + problem)
        if 'independent' in record or level == 2:
            previous = max(previous, registered)

    rows = record.get('forward')
    if not isinstance(rows, list) or not rows:
        return result(3, '等待登记后的前向样本')
    valid = _single_batch if 'independent' in record else _valid
    for row in rows:
        if not valid(row, previous, day):
            return result(3, '前向证据不完整、日期越界、倒序或重叠')
        previous = row['end']
    forward = _summary(rows)
    problem = _failure(forward, gates['forward_n'], gates)
    if problem:
        return result(3, '前向' + problem)
    if gates['check_latest'] and (problem := _failure(rows[-1], 1, gates)):
        return result(3, '最新一期前向' + problem)

    review = record.get('review')
    if 'independent' in record and (record.get('origin') == '外部导入' or not isinstance(review, dict)
                                    or review.get('trusted') is not True or review.get('samples') != evidence(record)):
        return result(4, '缺可信提案来源或独立模型复核')
    if not isinstance(review, dict) or review.get('passed') is not True or not _text(review.get('reason')):
        return result(4, '等待有明确结论和理由的独立审查通过')
    reviewer = review.get('reviewer')
    if not _text(reviewer) or (normalize('NFKC', reviewer).strip().casefold()
                               == normalize('NFKC', record['owner']).strip().casefold()):
        return result(4, '审查人缺失或与负责人相同')
    at = review.get('at')
    if review.get('version') != record['version'] or not _date(at) or not forward['end'] <= at <= day:
        return result(4, '独立审查需匹配本版本并覆盖最新前向证据')
    reviewed = True
    if record.get('paused') is not False or record.get('retired') is not False:
        return result(4, '停用状态待核')
    if record.get('limited') is not True:
        return result(4, '独立审查通过，等待限定使用授权')
    if record.get('active') is not True:
        return result(5, '已授权限定使用，等待正式启用授权')
    return result(6, '各项验证和独立审查通过，已获限定及正式启用授权')


def select(records: list[dict], tags: list[str], blocked: bool) -> list[str]:
    """传入当次评估后的原记录（保留前向列表）。按最近一期相对较强对照的超额排序。"""
    if blocked is not False or not tags:
        return []
    ranked = []
    gates = criteria()
    for record in records:
        if (record.get('level') != 6 or record.get('paused') is not False or record.get('retired') is not False
                or record.get('limited') is not True or record.get('active') is not True):
            continue
        version = record.get('version')
        environments = record.get('environments')
        groups = record.get('groups')
        if not (_text(version) and isinstance(environments, list) and all(map(_text, environments))
                and set(tags).intersection(environments) and isinstance(groups, list) and groups and all(map(_text, groups))):
            continue
        rows = record.get('forward')
        if not isinstance(rows, list) or not rows or not _valid(rows[-1], '', date.max.isoformat()):
            continue
        recent = rows[-1]
        if _failure(recent, 1, gates):
            continue
        edge = recent['net'] - max(recent['base'], recent['market'])
        ranked.append((-edge, recent['drawdown'], version, groups))

    selected, used = [], set()
    for _, _, version, groups in sorted(ranked):
        if version not in selected and used.isdisjoint(groups):
            selected.append(version)
            used.update(groups)
    return selected
