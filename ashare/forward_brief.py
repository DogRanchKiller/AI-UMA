"""盘前无 D1 预案时，只读上一交易日按时封存的 R21 公开市场统计。"""
from datetime import date, datetime, time, timedelta, timezone
import hashlib
import json
from pathlib import Path

from .exchange_calendar import is_session, next_session


BJ = timezone(timedelta(hours=8))


def _digest(value):
    # 香港盘前使用系统 Python，不能导入依赖 pandas 的 duel。
    raw = json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(raw.encode()).hexdigest()


def render(data: Path, today: date):
    root = data / 'research' / 'evo-r21'
    previous = _digest(json.loads((root/'lock.json').read_bytes()))
    files = sorted((root/'forward').glob('*.json'))
    if not files or files[0].stem != '2026-12-18':
        raise ValueError('缺首日封存')
    for path in files:
        row = json.loads(path.read_bytes())
        digest = row.pop('digest')
        if path.stem != row['day'] or row['previous'] != previous or digest != _digest(row):
            raise ValueError('前向记录与封存不符')
        previous = digest
    source = date.fromisoformat(row['day'])
    at = datetime.fromisoformat(row['at'])
    if (not is_session(source) or next_session(source) != today or row['next_day'] != str(today)
            or row['timely'] is not True or at.tzinfo is None or at > datetime.now(BJ)
            or not datetime.combine(source, time(15), BJ) <= at < datetime.combine(today, time(9, 15), BJ)):
        raise ValueError('没有对应交易日的按时封存记录')
    candidates = row['candidates']
    selected = sum(bool(item['accepted']) for item in candidates)
    rows = [
        ['盘前研究', '缺少当日 D1 预案。以下为第 21 轮模拟规则的收盘筛选，尚未完成盘前 AI 复核。'],
        ['市场宽度', f"符合条件的主板股票共 {row['eligible']} 只，上涨占 {row['breadth']:.2%}，近五日平均 {row['breadth5']:.2%}。"],
        ['筛选结果', f'原始候选 {len(candidates)} 条，其中 {selected} 条通过至少一组筛选。'],
    ]
    if any(c['key'] == 'E1' and not c['keep'] for c in candidates):
        rows.append(['趋势筛选', '近五日平均上涨占比未落在 45% 至不足 55% 的区间，趋势候选未通过。'])
    if any(c['peer_missing'] for c in candidates):
        rows.append(['资料缺口', '部分同业相对强度缺测，按原规则不计该项。'])
    rows.append(['观察范围', '仅使用已封存日线，未含隔夜消息、今日竞价及盘中资金。'])
    return [str(today), str(source), rows]
