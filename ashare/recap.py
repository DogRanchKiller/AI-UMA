"""把一个交易日的数据整理成：市场情绪摘要 + 四张名单。

涨停、炸板、跌停、昨日涨停以东财池子为准（有封板时间、炸板次数）；涨停池取不到时，
过去的日子按下一个交易日的昨日涨停池重建（见 daily._pools），再不行改由日线推算。
回调、突破两张名单由日线判断（见 patterns）。
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from . import board
from .sources import SINA_SOURCE, flow_values, invalid_splits

LIST_COLS = ['code', 'name', 'industry', 'boards', 'first_seal', 'breaks', 'seal_fund', 'pct', 'close',
             'amount', 'turnover', 'net_main', 'net_am', 'net_pm', 'since_zt', 'drawdown', 'vol_x', 'ma10_gap', 'trigger_price', 'trigger_cut']
FATES = ('连板', '炸板', '跌停', '其他', '停牌或缺行情')
FATE_COLS = ['code', 'name', 'industry', 'y_boards', 'fate', 'boards', 'pct', 'net_main']


def _yi(v) -> float | None:
    return None if v is None or pd.isna(v) else round(float(v) / 1e8, 2)


MID_COVER = 0.98          # 主板上午 / 下午资金合计：至少这么多只票有午间净额才算
MOOD_STRONG = (2, 0.3)    # 昨日涨停今天平均涨 ≥ 2% 且炸板率 ≤ 30%：偏强
MOOD_WEAK = (0, 0.45)     # 平均 < 0%，或炸板率 ≥ 45%：偏弱。盘中页（live）用的也是这两组数


def mood(s: dict) -> str:
    """偏强 / 一般 / 偏弱。只看两个数：昨日涨停今天平均涨跌、炸板率。"""
    avg, rate = s.get('y_zt_avg'), s.get('zb_rate')
    if avg is None or rate is None:
        return '不明'
    if avg >= MOOD_STRONG[0] and rate <= MOOD_STRONG[1]:
        return '偏强'
    if avg < MOOD_WEAK[0] or rate >= MOOD_WEAK[1]:
        return '偏弱'
    return '一般'


def _attach(df: pd.DataFrame, snap, morning, info) -> pd.DataFrame:
    df = df.copy()
    if info is not None and len(info):
        meta = info.drop_duplicates('code', keep='last').set_index('code')
        for col in ('name', 'industry'):
            known = df['code'].map(meta[col]) if col in meta else None
            if col not in df:
                df[col] = known
            elif col == 'industry' and known is not None:
                # 涨停池的行业名被截成 4 个字；info 里有快照给的全称就用全称，热点和资金流向才对得上
                df[col] = known.where(known.notna() & (known != ''), df[col])
            elif known is not None:
                df[col] = df[col].where(df[col].notna() & (df[col] != ''), known)
    if snap is not None and len(snap):
        s = snap.set_index('code')
        df['net_main'] = df['code'].map(s['net_main'])
        for col in ('turnover', 'amount'):
            if col in s and (col not in df or df[col].isna().all()):
                df[col] = df['code'].map(s[col])
    if morning is not None:
        am = df['code'].map(morning)
        df['net_am'], df['net_pm'] = am, df.get('net_main', np.nan) - am
    for col in LIST_COLS:
        if col not in df:
            df[col] = np.nan
    keep = [board.tradable_name(n) if isinstance(n, str) and n else True for n in df['name']]
    df = df[np.array(keep, dtype=bool)]
    return df[LIST_COLS].reset_index(drop=True)


def _fates(y, today, zt, dt, zb, snap, names, info):
    rows = y.copy().reset_index(drop=True)
    codes = rows['code']
    name = rows.get('name', codes.map(names)).replace('', np.nan).fillna(codes.map(names))
    if snap is not None and 'name' in snap:
        name = codes.map(snap.set_index('code')['name']).replace('', np.nan).fillna(name)
    rows['name'] = name.fillna(codes)
    rows = rows.loc[codes.map(board.is_main).astype(bool) & rows['name'].map(board.tradable_name).astype(bool)].copy()
    codes = rows['code']
    industry = rows.get('industry', pd.Series(index=rows.index, dtype=str))
    if snap is not None and 'industry' in snap:
        industry = codes.map(snap.set_index('code')['industry']).replace('', np.nan).fillna(industry)
    if info is not None and 'industry' in info:
        full = codes.map(info.drop_duplicates('code', keep='last').set_index('code')['industry'])
        industry = full.replace('', np.nan).fillna(industry)
    rows['industry'] = industry.fillna('')
    rows['boards'] = codes.map(zt.set_index('code')['boards'])
    traded = codes.isin(today['code'])
    pct = codes.map(today.set_index('code')['pct']) * 100
    rows['net_main'] = np.nan
    if snap is not None and len(snap):
        market = snap.set_index('code')
        pct = codes.map(market['pct']).fillna(pct)
        traded |= codes.isin(market.index)
        rows['net_main'] = codes.map(market['net_main'])
    if 'pct' in rows:
        traded |= rows['pct'].notna() & rows['pct'].ne(0)  # 池中停牌股也可能有占位的 0 涨幅
    down = codes.isin(dt['code']) if dt is not None else codes.isin(today.loc[today['dt'], 'code'])
    sealed = codes.isin(zt['code'])
    broken = codes.isin(zb['code']) if zb is not None and len(zb) else False
    rows['fate'] = np.select([sealed, down, broken, traded], ['连板', '跌停', '炸板', '其他'], default=FATES[-1])
    rows['pct'] = rows.get('pct', pct).fillna(pct).where(rows['fate'] != FATES[-1])
    rows['y_boards'] = rows['y_boards'].astype('Int64')
    rows = rows.assign(_order=rows['fate'].map(dict(zip(FATES, range(len(FATES)))))).sort_values(
        ['y_boards', '_order', 'pct', 'code'], ascending=[False, True, False, True])
    levels = []
    for level, group in rows.groupby(rows['y_boards'].clip(upper=3), dropna=False):
        counts = group['fate'].value_counts()
        median = group['pct'].dropna().median()
        levels.append({'level': int(level) if pd.notna(level) else None, 'n': len(group), **{k: int(counts.get(k, 0)) for k in FATES},
                       'median': round(float(median), 2) if pd.notna(median) else None})
    return rows[FATE_COLS].reset_index(drop=True), levels


def checked_flow(net, amount):
    amount = pd.to_numeric(amount, errors='coerce')
    return net.where(np.isfinite(amount) & amount.gt(0) & net.abs().le(amount))


def build(day: str, f: pd.DataFrame, pools: dict, snap=None, mid=None, info=None, *, previous=None, prior_zt=None,
          typical=0, close_source='东财', midday_source='东财') -> dict:
    """f：patterns.signals 之后的全量表；pools：kind → DataFrame 或 None，
    涨停池不是东财原样时另带 note（写进摘要的 source）。"""
    sina = close_source == SINA_SOURCE
    if snap is not None:
        net = flow_values(snap, close_source)
        # 新浪净额与行情来自不同接口，价格和成交额大致匹配仍可能超出该股全天成交额。
        snap = snap.assign(net_main=checked_flow(net, snap.amount) if sina else net)
    morning = None
    # 两套资金定义不能相减；旧版纯腾讯收盘仍可单列东财上午值。
    if mid is not None and len(mid) and sina == (midday_source == SINA_SOURCE):
        mid = mid.set_index('code')
        morning = flow_values(mid, midday_source)
        if sina:
            morning = checked_flow(morning, mid.amount)
        if snap is not None:
            # 留着无效行，避免主板合计将它误当成上午停牌。
            invalid = invalid_splits(snap.set_index('code'), mid)
            morning = morning.mask(morning.index.isin(invalid))
    # 日线不带名称；同一代码优先认当天快照，查不到名称时不因此剔除。
    zt, zb, dt, yzt = (pools.get(k) for k in ('zt', 'zb', 'dt', 'yzt'))
    names = pd.Series(dtype=str)
    # 当天池名优先于最近一次的资料表，最终以当天快照为准（包括戴帽和摘帽）。
    for frame in (info, zt, zb, dt, snap):
        if frame is not None and 'name' in frame:
            named = frame.loc[frame['name'].notna() & frame['name'].ne(''), ['code', 'name']]
            names = named.drop_duplicates('code', keep='last').set_index('code')['name'].combine_first(names)
    excluded = names.index[~names.map(board.tradable_name).astype(bool)]
    zt, zb, dt = (pool.loc[~pool.code.isin(excluded)].assign(name=lambda d: d.code.map(names))
                  if pool is not None else None for pool in (zt, zb, dt))
    today = f[(f['date'] == day) & ~f['code'].isin(excluded)].copy()
    today['name'] = today['code'].map(names).fillna(today['code'])
    prev = str(previous) if previous is not None else f.loc[f['date'] < day, 'date'].max()
    yesterday = f[f['date'] == prev]
    s = {'day': day, 'net_am': None, 'net_pm': None}
    if sina:
        s['flow_source'] = '新浪'
    if zt is None:  # 池子取不到：用日线推算
        z = today[today['zt']]
        zt = pd.DataFrame({'code': z['code'], 'name': z['name'], 'boards': z['boards'], 'pct': z['pct'] * 100,
                           'close': z['close'], 'amount': z['amount']})
        s['source'] = '日线推算（涨停池没取到，没有封板时间和炸板数据）'
    elif pools.get('note'):
        s['source'] = pools['note']
    s['zt'] = len(zt)
    s['dt'] = len(dt) if dt is not None else None
    s['fate_dt_source'] = '跌停池' if dt is not None else '按收盘价算'
    s['zb'] = len(zb) if zb is not None else None
    s['zb_rate'] = round(s['zb'] / (s['zt'] + s['zb']), 3) if s['zb'] is not None and s['zt'] + s['zb'] else None
    if yzt is not None:
        y = yzt.reindex(columns=['code', 'name', 'industry', 'y_boards', 'pct'])
        if prior_zt is not None:
            y = prior_zt[['code','boards']].rename(columns={'boards':'prior_boards'}).merge(y,on='code',how='left')
            y['y_boards'] = y.y_boards.fillna(y.prior_boards)
        else:
            y = y[y['code'].isin(yesterday['code'])]
        prior_boards = yesterday.loc[yesterday['zt'] & yesterday['boards'].gt(0)].set_index('code')['boards']
        y['y_boards'] = y['y_boards'].where(y['y_boards'].gt(0)).fillna(y['code'].map(prior_boards))
    elif prior_zt is not None:
        y = prior_zt[['code','name','boards']].rename(columns={'boards':'y_boards'})
    else:
        y = yesterday.loc[yesterday['zt'], ['code', 'boards']].rename(columns={'boards': 'y_boards'})
    warnings = [s['source']] if s.get('source') else []
    missing_prev = previous is not None and yesterday.empty
    if missing_prev:
        s['missing_bar_days'] = [prev]
        warnings.append(f'缺 {prev} 日线，昨涨停和晋级数据没取到')
        y = y.iloc[:0]
    fate, s['fate'] = _fates(y[~y['code'].isin(excluded)], today, zt, dt, zb, snap, names, info)
    s['y_zt'] = None if missing_prev else len(fate)
    avg = fate['pct'].mean()
    s['y_zt_avg'] = round(float(avg), 2) if pd.notna(avg) else None
    promoted = fate['fate'] == '连板'
    traded = fate['fate'] != FATES[-1]
    s['y_missing'] = int((~traded).sum()) if not missing_prev else None
    s['y_promote_n'] = int(traded.sum()) if not missing_prev else None
    s['y_promote'] = round(float(promoted[traded].mean()), 3) if traded.any() else None
    first = (fate['y_boards'] == 1) & traded
    s['y_first_promote'] = round(float(promoted[first].mean()), 3) if first.any() else None
    ladder_counts = zt['boards'].value_counts().sort_index(ascending=False)
    s['ladder'] = {int(k): int(v) for k, v in ladder_counts.items()}
    s['top_boards'] = max(s['ladder'], default=0)
    net_total = None
    if snap is not None and len(snap):
        live = snap[~snap['code'].isin(excluded)]
        s['up'], s['down'] = int((live['pct'] > 0).sum()), int((live['pct'] < 0).sum())
        amounts = pd.to_numeric(live['amount'], errors='coerce') if 'amount' in live else None
        s['amount'] = _yi(amounts.sum(min_count=max(1, len(live)))) if amounts is not None else None
        if len(snap) < .95 * typical:
            s['amount'] = s['up'] = s['down'] = None
            s['partial_snapshot'] = True
            warnings.append(f'快照只取到 {len(snap)} 只（平常约 {typical} 只），主板成交额和涨跌家数缺数')
        elif live['pct'].isna().any():
            s['up'] = s['down'] = None
            warnings.append(f'有 {live.pct.isna().sum()} 只涨幅未知，涨跌家数缺数')
        expected = max(len(live), len(today), typical - len(snap) + len(live))
        covered = int(live.net_main.notna().sum())
        s['flow_count'], s['flow_total'] = covered, len(live)
        if not sina and covered and covered >= .95 * expected:
            net_total = live.net_main.sum()
        s['net_main'] = _yi(net_total)
        if not sina and s['net_main'] is None:
            warnings.append(f'主力资金覆盖 {covered}/{expected} 只，市场和行业合计没取到')
    else:
        live, expected = today, len(today)
        s['up'], s['down'] = int((today['pct'] > 0).sum()), int((today['pct'] < 0).sum())
        if today['pct'].isna().any():
            s['up'] = s['down'] = None
        s['amount'] = _yi(today['amount'].sum(min_count=max(1, len(today))))
    if not sina and morning is not None:
        # 有全天合计时，两段都只算进入合计的票；缺全天合计仍可单列上午。
        codes = live['code'] if net_total is None else live.loc[live.net_main.notna(), 'code']
        am = morning[morning.index.isin(codes)]
        # 覆盖达标时，仅午间整行缺席的票按上午停牌处理；有行情却缺净额不能算零。
        if len(am) and len(am) >= MID_COVER * expected and am.notna().all():
            am_total = am.sum()
            s['net_am'] = _yi(am_total)
            if net_total is not None:
                s['net_pm'] = _yi(net_total - am_total)
    if warnings:
        s['source'] = '；'.join(warnings)
    s['mood'] = mood(s)

    lists = {}
    zt = _attach(zt, snap, morning, info).assign(reason='', top_concept='')
    lists['ladder'] = zt[zt['boards'] >= 2].sort_values(['boards', 'first_seal'], ascending=[False, True])
    heat = zt['industry'].fillna('').value_counts()
    first = zt[zt['boards'] == 1].assign(_heat=lambda d: d['industry'].map(heat.drop('', errors='ignore')).fillna(0))
    # 热度相同的行业按各自最早的首封排（不按行业名），同一行业仍挨在一起
    first = first.assign(_early=first.groupby(first['industry'].fillna(''))['first_seal'].transform('min'))
    lists['first'] = first.sort_values(['_heat', '_early', 'industry', 'first_seal'],
                                       ascending=[False, True, True, True]).drop(columns=['_heat', '_early'])
    s['hot'] = [{'industry': ind, 'zt': int(n),
                 'names': zt[zt['industry'] == ind].sort_values('boards', ascending=False)['name'].head(4).tolist()}
                for ind, n in heat.items() if ind and n >= 2][:6]

    t = today.assign(drawdown=(today['c'] / today['cmax6'] - 1) * 100, vol_x=today['volume'] / today['v5'],
                     ma10_gap=(today['c'] / today['ma10'] - 1) * 100, pct=today['pct'] * 100)
    pb = _attach(t[t['pullback']], snap, morning, info)
    lists['pullback'] = pb.sort_values(['since_zt', 'drawdown']).reset_index(drop=True)
    bo = _attach(t[t['breakout']], snap, morning, info)
    lists['breakout'] = bo.sort_values('amount', ascending=False).reset_index(drop=True)
    if snap is not None and len(snap) and 'industry' in snap and s.get('net_main') is not None:
        grouped = live.groupby('industry')['net_main']
        flow = grouped.sum(min_count=1)[grouped.count() >= .95 * grouped.size()].dropna().drop('', errors='ignore').sort_values()
        s['flow_in'] = [(k, _yi(v)) for k, v in flow[flow > 0].iloc[::-1].head(5).items()]
        s['flow_out'] = [(k, _yi(v)) for k, v in flow[flow < 0].head(5).items()]
    return {'summary': s, 'lists': lists, 'fate': fate}
