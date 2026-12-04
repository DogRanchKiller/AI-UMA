"""沪深主板的代码范围、名称过滤和涨停价。

只做主板：沪市 600/601/603/605，深市 000/001/002/003。创业板、科创板、北交所不进来。
"""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

# (市场前缀, 东财 secid 市场号, 起, 止)，左闭右开
RANGES = (
    ('sh', 1, 600000, 602000),
    ('sh', 1, 603000, 604000),
    ('sh', 1, 605000, 606000),
    ('sz', 0, 0, 4000),
)
LIMIT = Decimal('1.1')  # 主板非 ST 涨跌幅 10%


def is_main(code: str) -> bool:
    """code 形如 sh600519 / sz000001。"""
    if len(code) != 8 or not code[2:].isdigit():
        return False
    n = int(code[2:])
    return any(code[:2] == p and lo <= n < hi for p, _, lo, hi in RANGES)


def to_code(num: str, market: int | str) -> str:
    return ('sh' if int(market) == 1 else 'sz') + str(num).zfill(6)


def secid(code: str) -> str:
    return ('1.' if code.startswith('sh') else '0.') + code[2:]


def all_secids() -> list[str]:
    """主板全部可能的 secid；不存在的代码接口会直接略过。"""
    return [f'{m}.{n:06d}' for _, m, lo, hi in RANGES for n in range(lo, hi)]


def clean_name(name: str) -> str:
    return ''.join(str(name).split()).replace('Ａ', 'A').replace('Ｂ', 'B')


def tradable_name(name: str) -> bool:
    """排除 ST、退市整理和上市头几天的 N/C 新股。"""
    name = clean_name(name)
    if not name or 'ST' in name.upper() or '退' in name:
        return False
    return not (name[0] in 'NC' and len(name) > 1 and not name[1].isascii())


def limit_up(preclose: float) -> float:
    """涨停价：昨收 × 1.1，四舍五入到分。"""
    return float((Decimal(str(preclose)) * LIMIT).quantize(Decimal('0.01'), ROUND_HALF_UP))


def limit_down(preclose: float) -> float:
    return float((Decimal(str(preclose)) * (2 - LIMIT)).quantize(Decimal('0.01'), ROUND_HALF_UP))
