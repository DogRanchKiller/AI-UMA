"""只读指定的 12-16 公开样本批次，逐股对照正式候选中的价格及资金子计算。"""
import argparse
import hashlib
import json
from io import BytesIO
from pathlib import Path

import pandas as pd

from . import board, finance_store, recommend, rules, sources


# 日档本身没有资金来源列；只有已核实的这一份样本能按新浪口径重放。
_MARKET_SHA = '3d091124b5fcf342a53247e1ab92419b2796f37169ffe74c918404f6e850d280'
_DAY = '2026-12-16'


def _silver(tables):
    quotes, flows = tables['quotes'], tables['flows']
    quotes = quotes.loc[quotes.source.eq('market')]
    flows = flows.loc[flows.source.eq('sina')]
    for frame in (quotes, flows):
        if not frame.code.is_unique:
            raise ValueError('同来源代码重复')
        if (frame.empty or not frame.day.eq(_DAY).fillna(False).all()
                or not frame.source_day.eq(_DAY).fillna(False).all()
                or not frame.input_count.eq(1).fillna(False).all()):
            raise ValueError('来源日期或原始行数不符')
    if not quotes.status.eq('ok').fillna(False).all():
        raise ValueError('存在未核行情')
    q = quotes.set_index('code')
    f = flows.set_index('code')
    if not q.index.sort_values().equals(f.index.sort_values()):
        raise ValueError('日档行情和新浪资金代码集合不符')
    # 旧候选用申报值；另列可用值的差异，不能静默换口径。
    rows = q[['name', 'close', 'amount_yuan']].rename(columns={'amount_yuan': 'amount'})
    rows['net_main'] = f['reported_net_yuan']
    rows['usable'] = f['net_main_yuan'].where(f.status.eq('ok'))
    return rows


def _calculate(rows):
    if not rows.index.is_unique or not rows.index.fillna('').map(board.is_main).all():
        raise ValueError('日档代码无效或重复')
    rows = rows.loc[rows.name.fillna('').map(board.tradable_name)].sort_index()
    if rows.empty or not rows.close.between(0, float('inf'), inclusive='neither').fillna(False).all():
        raise ValueError('缺有效收盘价')
    net = sources.flow_values(rows, sources.SINA_SOURCE)
    ratio = [recommend._ratio(n, a) for n, a in zip(net, rows.amount)]
    price, cut, _, _ = rules.dip_levels(rows.close)
    return pd.DataFrame({'limit': rows.close.map(board.limit_up), 'dip': price, 'cut': cut,
                         'net': net, 'ratio': ratio}, index=rows.index)


def _changes(a, b):
    same = a.eq(b).fillna(False) | (a.isna() & b.isna())
    return a.index[~same].tolist()


def compare_batch(output: Path | str, batch_id: str) -> dict:
    tables = finance_store.read_batch(output, batch_id)
    raw = (Path(output) / 'batches' / batch_id / 'bronze/market.csv').read_bytes()
    if hashlib.sha256(raw).hexdigest() != _MARKET_SHA:
        raise ValueError('不是已确认新浪口径的公开日档')
    original = pd.read_csv(BytesIO(raw), dtype={'code': str}).set_index('code')
    silver = _silver(tables)
    if not original.index.sort_values().equals(silver.index.sort_values()):
        raise ValueError('原件与 Silver 代码集合不符')
    old, new = _calculate(original), _calculate(silver)
    if not old.index.equals(new.index):
        raise ValueError('正式名称过滤后的代码集合不符')
    changed = _changes(silver.net_main, silver.usable)
    return {
        'batch_id': batch_id, 'day': _DAY, 'eligible': len(old),
        'different_codes': {key: _changes(old[key], new[key]) for key in old},
        'unavailable_ratio': new.index[new.ratio.isna()].tolist(),
        'reported_vs_usable': changed,
        'eligible_changed_if_substituted': new.index[new.index.isin(changed)].tolist(),
        'example_sh600000': {layer: {key: recommend._f(v) for key, v in frame.loc['sh600000'].items()}
                             for layer, frame in [('bronze', old), ('silver', new)]},
    }


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--batch', required=True)
    args = parser.parse_args()
    result = compare_batch(args.output, args.batch)
    print(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2))
    if any(result['different_codes'].values()):
        raise SystemExit(1)
