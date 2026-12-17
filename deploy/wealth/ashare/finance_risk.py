"""主板公开截面的风险输入对照。只用单日行情和同源分段，不计算持仓或交易。"""
import json
from math import isfinite

import pandas as pd

from . import board, decision_auto, evidence, finance_sessions as sessions, paths, sources


def _pool(day, prices):
    # 市值不在日行情版本内，只使用当日真实涨停池中能核对的行。
    folder = sessions._DAILY / day
    summary, path = folder / 'summary.json', folder / 'zt.csv'
    if any(p.resolve() != p or not p.is_file() for p in (summary, path)):
        return {}
    info = json.loads(summary.read_bytes())
    if info.get('day') != day or 'zt' in (info.get('pool_missing') or []):
        return {}
    pool = sources.saved_table(path)
    if pool is None or len(pool) != info.get('zt') or not {'close', 'float_mv'} <= set(pool):
        return {}
    pool = pool.set_index('code')
    cap = pd.to_numeric(pool.float_mv, errors='coerce')
    matched = prices.reindex(pool.index).eq(pool.close) & pool.close.gt(0)
    return cap[matched & cap.gt(0) & cap.lt(float('inf'))].to_dict()


def _prepare(market, label):
    """按生产决策页的证券范围取数；校验 CSV 的元、手、百分点。"""
    frame = market.loc[market.name.fillna('').map(board.tradable_name)].set_index('code').copy()
    for key in ('close', 'high', 'low', 'amount', 'turnover', 'volume'):
        frame[key] = pd.to_numeric(frame[key], errors='coerce').replace([float('inf'), -float('inf')], float('nan'))
    frame = frame.loc[frame.volume.gt(0)].copy()
    kind = sources.source_kind(label)
    net = sources.flow_values(frame, kind)
    amount = frame.amount
    shares = frame.volume * 100
    # 整手、整元报价有半手、半元舍入误差。直接用股数当手数会放大估算 100 倍。
    units = ((shares - shares.round()).abs().le(1e-6)
             & ((shares - 50) * frame.low - .5).le(amount)
             & ((shares + 50) * frame.high + .5).ge(amount))
    price = frame.low.gt(0) & frame.close.between(frame.low, frame.high)
    turn = frame.turnover
    valid_turn = turn.gt(0) & turn.le(100) & turn.round(2).eq(turn)
    estimate = pd.Series('ok', index=frame.index)
    estimate.loc[~valid_turn] = 'invalid_turnover'
    estimate.loc[~units] = 'unit_mismatch'
    estimate.loc[~price] = 'invalid_price'
    frame['turnover'] = turn.where(estimate.eq('ok'))
    status = pd.Series('ok', index=frame.index)
    status.loc[net.isna()] = 'missing_net'
    status.loc[net.abs().gt(amount)] = 'exceeds_amount'
    status.loc[~units | ~price] = 'unverified_quote'
    status.loc[~amount.gt(0)] = 'invalid_amount'
    if kind not in sources.FLOW_NAMES:
        status[:] = 'unknown_source'
    frame['net_main'] = net.where(status.eq('ok'))
    return frame, status, estimate


def read_risk(day: str, revision: str) -> pd.DataFrame:
    """用指定行情版本计算单股输入；floatValue 是当日池原值，floatEstimate 仅为估算。"""
    # _day_flows 还会探查本机午间和 FTShare 文件。只允许隔离树，分段另取本版本的 read_splits。
    if paths.DATA != sessions._TREE / 'data' or paths.DAILY != paths.DATA / 'daily':
        raise ValueError('风险输入须在独立树默认数据目录运行')
    market = sessions.read_market(day, revision)
    split = sessions.read_splits(day, revision)
    _, meta = sessions._manifest(day, revision)
    label = meta['tables']['market']['source_label'] or ''
    source = sources.FLOW_NAMES.get(sources.source_kind(label))
    if source != (meta['identity']['summary'].get('flow_source') or '东财'):
        label = ''
    frame, status, estimate = _prepare(market, label)
    actual = _pool(day, frame.close)
    current = label, frame.net_main.dropna().to_dict()
    # 不传 previous_day，不把单日净额串接成跨日资金；只采纳产线的日内公共字段。
    values = evidence._day_flows(day, frame, {}, current, frame.index, decision=True, end_visible=False)
    rows = []
    for code, raw in values.items():
        cap = raw.get('floatEstimate')
        if cap is not None and not isfinite(cap):
            cap = None
        flow = dict(net=raw['net'], amount=raw['amount'], floatValue=actual.get(code), floatEstimate=cap)
        strength = decision_auto._strength(flow)
        ratio, intensity = strength if strength is not None else (None, None)
        basis = 'pool' if code in actual else 'estimate' if cap is not None else None
        rows.append(dict(day=day, revision=revision, code=code, source=raw['source'], **flow,
                         cap_basis=basis, net_to_amount=ratio, net_to_float=intensity))
    columns = ['day', 'revision', 'code', 'source', 'net', 'amount', 'floatValue', 'floatEstimate',
               'cap_basis', 'net_to_amount', 'net_to_float']
    result = pd.DataFrame(rows, columns=columns).set_index('code')
    result['estimate_status'] = estimate
    result['net_status'] = status
    result['split_status'] = split.status
    result['am'] = split.net_am.where(status.eq('ok'))
    result['pm'] = split.net_pm.where(status.eq('ok')).round(2)
    return result


def _compare(new, old):
    if set(new.index) != set(old):
        raise ValueError('新旧证券集合不一致')
    strengths = {code: decision_auto._strength(row) for code, row in old.items()}
    diffs = {}
    for field in ('floatValue', 'floatEstimate', 'net', 'am', 'pm', 'net_to_amount', 'net_to_float'):
        if field in ('net_to_amount', 'net_to_float'):
            i = 0 if field == 'net_to_amount' else 1
            before = pd.Series({k: value[i] if value else None for k, value in strengths.items()}, dtype=float)
        else:
            before = pd.Series({k: v.get(field) for k, v in old.items()}, dtype=float)
        after = new[field].astype(float)
        before = before.reindex(new.index)
        common = before.notna() & after.notna()
        diffs[field] = dict(old=int(before.count()), new=int(after.count()), common=int(common.sum()),
                            different=int((common & before.ne(after)).sum()))
    return dict(rows=len(new), source=new.source.value_counts().to_dict(),
                source_diff=sum(new.at[k, 'source'] != v['source'] for k, v in old.items()),
                net_status=new.net_status.value_counts().to_dict(),
                estimate_status=new.estimate_status.value_counts().to_dict(),
                strength_basis=new.loc[new.net_to_float.notna(), 'cap_basis'].value_counts().to_dict(),
                fields=diffs)


if __name__ == '__main__':
    # 独立进程内先读归档，再把旧生产读取位置指向公开日档；不调用归档写入接口。
    frames = {}
    for folder in sorted(sessions._STORE.glob('????-??-??')):
        day = folder.name
        _, identity = sessions._inputs(sessions._DAILY / day)
        frames[day] = read_risk(day, sessions._revision(identity))
    paths.DAILY = sessions._DAILY
    report = {day: _compare(frame, evidence.flows(day)) for day, frame in frames.items()}
    print(json.dumps(report, ensure_ascii=False, indent=2))
