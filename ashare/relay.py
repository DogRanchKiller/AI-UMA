"""晚间补充段「接力」：昨天涨停的按板位，今天摸到涨停、收盘封住各几只，加近 5 个交易日合计；梯队空层；
前天最高板、昨天断了的今天怎样。

只读 data/daily/<日> 里已经存下的池子和快照，不发请求。结果只进 最新.md / 最新.html（data/daily/<日>/extra.*，
晚上写最新版、9:26 竞价从日期版重出最新版时插回去）；日期版 复盘/<日>.md 和 picks.csv 不变，A1 资料包不受影响。
只描述，不进名单排序，不是成功率预测。
"""
from __future__ import annotations

import json

import pandas as pd

from . import board, paths
from .sources import saved_table

TIERS = (('首板', 1, 1), ('2 板', 2, 2), ('3 板及以上', 3, 99))
WINDOW = 5
MD_TITLE = '## 接力：昨天的板今天怎样'
SLOT = '<!--晚间补充-->'
MARKET_SLOT = '<!--市场诊断-->'
POOL_OK = ('东财', '同花顺')
NOTE = ('只数是昨天这一档的非 ST 主板股里、今天有成交的（停牌、缺行情和今天戴帽的不算）。摸到涨停 = 今天收盘封住、在炸板池里，或收盘快照的最高价等于涨停价'
        '（炸板后又跌停的、碰到涨停价但东财没算封过板的都算摸到过）。「封住 / 只数」和「封住 / 摸到」回答的是两件事，近 5 日是把股票数加起来再除，'
        '不是五天的平均。只描述盘面，不是成功率预测，也不说明能不能买。')


def _csv(path) -> pd.DataFrame | None:
    frame = saved_table(path)
    if frame is not None and path.name == 'market.csv' and {'open', 'high', 'low', 'close'} <= set(frame):
        prices = frame[['open', 'high', 'low', 'close']].apply(pd.to_numeric, errors='coerce')
        valid = (prices.low.gt(0) & prices.high.lt(float('inf')) & prices.open.between(prices.low, prices.high)
                 & prices.close.between(prices.low, prices.high))
        frame.loc[~valid, ['open', 'high', 'close']] = float('nan')
        if 'pct' in frame:
            frame.loc[~valid, 'pct'] = float('nan')
    return frame


def _summary(day: str) -> dict | None:
    path = paths.day_dir(day) / 'summary.json'
    try:
        s = json.loads(path.read_text(encoding='utf-8')) if path.is_file() else None
        return s if isinstance(s, dict) and s.get('day', day) == day else None
    except (OSError, ValueError):
        return None


def _previous(day: str | None, calendar=()) -> str | None:
    """上一个交易日。本地日线日历和摘要里记的 previous_day 不一致时不认（不跨缺口配对）；
    没有日历（或 day 不在日历里）才只看摘要。"""
    if not day:
        return None
    by_calendar = None
    if day in calendar:
        earlier = [d for d in calendar if d < day]
        by_calendar = earlier[-1] if earlier else None
    s = _summary(day) or {}
    recorded = s.get('previous_day')
    if by_calendar and recorded and recorded != by_calendar:
        return None
    return by_calendar or recorded


def _pool(day: str | None, kind: str) -> pd.DataFrame | None:
    """和 daily._cached_pool 同样的规则：空文件要有 .empty 凭据才算真空池；涨停池按日线重建的不用（没有炸板，板数是推算的）。"""
    if not day:
        return None
    d = paths.day_dir(day)
    df = _csv(d / f'{kind}.csv')
    if df is None:
        return None
    if df.empty and not (d / f'{kind}.empty').exists():
        return None
    if kind == 'zt' and ((d / 'zt_rebuilt').exists() or 'first_seal' not in df):
        return None
    return df


def _names(day: str, *frames) -> pd.Series:
    """当天快照的名称优先（戴帽、摘帽按当天算），没有就用当天池子里的。"""
    names = pd.Series(dtype=str)
    for frame in (*frames, _csv(paths.day_dir(day) / 'market.csv')):
        if frame is not None and 'name' in frame and len(frame):
            got = frame.dropna(subset=['name']).set_index('code')['name']
            names = got.astype(str).combine_first(names)
    return names


def _tradable(codes: pd.Series, names: pd.Series) -> pd.Series:
    return codes.map(names).fillna('').map(board.tradable_name).astype(bool)


def _evidence(day: str, traded: dict | None, *pools) -> set | None:
    """day 这天有成交的代码：本地日线里量 > 0 的、当天收盘快照里的、当天涨停/炸板/跌停池里的。都没有就是不知道（None）。"""
    found, known = set(), False
    if traded and day in traded:
        found |= set(traded[day])
        known = True
    market = _csv(paths.day_dir(day) / 'market.csv')
    if market is not None and len(market):
        found |= set(market['code'])
        known = True
    for pool in pools:
        if pool is not None:
            found |= set(pool['code'])
    return found if known else None


def _eligible(day: str, pool: pd.DataFrame) -> pd.DataFrame:
    """那天涨停池里按那天名称算的非 ST 主板股，板数转成数。"""
    pool = pool.assign(boards=lambda d: pd.to_numeric(d['boards'], errors='coerce'))
    return pool.loc[_tradable(pool['code'], _names(day, pool))]


def day_counts(day: str, calendar=(), traded=None) -> list[dict] | None:
    """day 这一天按昨天板位分档的只数、摸到涨停、收盘封住。缺昨天或今天的涨停池就返回 None（不当成 0）。"""
    prev = _previous(day, calendar)
    y = _pool(prev, 'zt')
    zt, zb, dt = _pool(day, 'zt'), _pool(day, 'zb'), _pool(day, 'dt')
    if y is None or zt is None or 'boards' not in y:
        return None
    y = _eligible(prev, y)
    today = _names(day, zt, zb, dt)
    known = y['code'].isin(today.index)
    y = y.loc[~known | _tradable(y['code'], today)]       # 今天戴帽的不算；今天名称不知道的照算
    evidence = _evidence(day, traded, zt, zb, dt)
    sealed, broke = set(zt['code']), set(zb['code']) if zb is not None else None
    # 盘中碰到涨停价、东财没算进炸板池的也算摸到（12-09 泰嘉股份开在涨停价、收 −2.95%）；
    # 没有收盘快照就核不了，这天「摸到」写「—」，也不进近 5 日的「封住 / 摸到」
    hit = _hit_limit(day)
    out = []
    for label, lo, hi in TIERS:
        codes = set(y.loc[y['boards'].between(lo, hi), 'code'])
        halted = None
        if evidence is not None:
            halted = len(codes - evidence)
            codes &= evidence
        touched = None
        if broke is not None and hit is not None:
            in_pools = codes & (sealed | broke)
            # 两池没收的，每只都要有可核的最高价才给确切数；缺一只就写「—」，也不进近 5 日
            if codes - in_pools <= hit[1]:
                touched = len(in_pools | (codes & hit[0]))
        out.append(dict(tier=label, n=len(codes), halted=halted, sealed=len(codes & sealed), touched=touched))
    return out


def _hit_limit(day: str) -> tuple[set, set] | None:
    """收盘快照里 (最高价等于涨停价的, 有有效最高价和昨收、能核的) 非 ST 主板股。
    没有快照就是不知道（None）；快照里没有的那只也核不了，不当成没碰到。"""
    m = _csv(paths.day_dir(day) / 'market.csv')
    if m is None or not {'high', 'preclose', 'name'} <= set(m):
        return None
    pre, high = pd.to_numeric(m['preclose'], errors='coerce'), pd.to_numeric(m['high'], errors='coerce')
    ok = (pre.between(0, float('inf'), inclusive='neither') & high.between(0, float('inf'), inclusive='neither')
          & m['name'].fillna('').map(board.tradable_name).astype(bool))
    limit = pre.where(ok).map(lambda p: board.limit_up(p) if pd.notna(p) else float('nan'))
    return set(m.loc[ok & (high - limit).abs().lt(.005), 'code']), set(m.loc[ok, 'code'])


def _open_limit(day: str) -> dict | None:
    """今天开盘价就等于涨停价的非 ST 主板股，收盘怎样：封住 / 炸开（炸板池或碰过没封）/ 其他。
    按开盘价判断，不按 9:25 首封（一字板首封记 09:25，但 09:25 首封的也可能不是开在涨停价）。"""
    m, zt = _csv(paths.day_dir(day) / 'market.csv'), _pool(day, 'zt')
    if m is None or zt is None or not {'open', 'preclose', 'name'} <= set(m):
        return None
    pre, op = pd.to_numeric(m['preclose'], errors='coerce'), pd.to_numeric(m['open'], errors='coerce')
    ok = (pre.between(0, float('inf'), inclusive='neither') & op.between(0, float('inf'), inclusive='neither')
          & m['name'].fillna('').map(board.tradable_name).astype(bool))
    limit = pre.where(ok).map(lambda p: board.limit_up(p) if pd.notna(p) else float('nan'))
    codes = set(m.loc[ok & (op - limit).abs().lt(.005), 'code'])
    sealed = len(codes & set(zt['code']))
    return dict(n=len(codes), sealed=sealed, broke=len(codes - set(zt['code'])))


def _resealed(day: str) -> dict | None:
    """今天炸开过的（涨停池里炸板次数 > 0 的 + 炸板池），收盘封住几只。炸板池或炸板次数没取到就不算。"""
    zt, zb = _pool(day, 'zt'), _pool(day, 'zb')
    if zt is None or zb is None or 'breaks' not in zt:
        return None
    breaks = pd.to_numeric(zt['breaks'], errors='coerce')
    if breaks.isna().any():
        return None
    names = _names(day, zt, zb)
    sealed = set(zt.loc[breaks.gt(0) & _tradable(zt['code'], names), 'code'])
    broke = set(zb.loc[_tradable(zb['code'], names), 'code'])
    if set(zt['code']) & set(zb['code']):                 # 同一只既在涨停池又在炸板池：两池矛盾，不算
        return None
    return dict(n=len(sealed | broke), sealed=len(sealed))


def _sealed_vs_broken(day: str, calendar=(), traded=None) -> dict | None:
    """昨天收盘封住的和昨天炸开没封住的，今天各几只有成交、平均涨跌、几只收涨。"""
    prev = _previous(day, calendar)
    y_zt, y_zb = _pool(prev, 'zt'), _pool(prev, 'zb')
    market = _csv(paths.day_dir(day) / 'market.csv')
    if y_zt is None or y_zb is None or market is None or 'pct' not in market:
        return None
    if set(y_zt['code']) & set(y_zb['code']):              # 昨天两池矛盾，两组分不开
        return None
    pct = pd.to_numeric(market.set_index('code')['pct'], errors='coerce')
    pct = pct[pct.between(-float('inf'), float('inf'), inclusive='neither')]
    today = _names(day)
    out = {}
    for key, pool in (('sealed', y_zt), ('broken', y_zb)):
        codes = pool.loc[_tradable(pool['code'], _names(prev, pool)), 'code']
        codes = codes[~codes.isin(today.index) | _tradable(codes, today)]
        got = pct.reindex(codes).dropna()
        out[key] = dict(n=int(len(codes)), traded=int(len(got)), mean=float(got.mean()) if len(got) else None,
                        up=int(got.gt(0).sum()))
    return out


def _ladder_gaps(s: dict) -> dict | None:
    if (s.get('pool_source') or {}).get('zt', '东财') not in POOL_OK:
        return None                                       # 梯队是按日线推算或重建的，不说哪层空着
    ladder = {int(k): v for k, v in (s.get('ladder') or {}).items() if v}
    top = max(ladder, default=0)
    if top < 3:
        return None
    return dict(top=top, empty=[k for k in range(top - 1, 1, -1) if k not in ladder])


def _broken_top(day: str, calendar=(), traded=None) -> dict | None:
    """前天最高板（≥2 板，按前天的名称排除 ST）里昨天没封住的，今天竞价和收盘涨跌。
    昨天没有成交证据的不算断板，单列「停牌或缺行情」。"""
    d = _previous(day, calendar)
    p = _previous(d, calendar)
    top_pool, d_pool = _pool(p, 'zt'), _pool(d, 'zt')
    if top_pool is None or d_pool is None or 'boards' not in top_pool:
        return None
    top_pool = _eligible(p, top_pool)
    top = top_pool['boards'].max()
    if not top >= 2:
        return None
    members = top_pool.loc[top_pool['boards'].eq(top)]
    rest = members.loc[~members['code'].isin(set(d_pool['code']))]
    evidence = _evidence(d, traded, d_pool, _pool(d, 'zb'), _pool(d, 'dt'))
    gone = rest.loc[~rest['code'].isin(evidence)] if evidence is not None else rest
    rows = rest.loc[rest['code'].isin(evidence)] if evidence is not None else rest.iloc[:0]
    names = _names(day, top_pool).combine_first(_names(p, top_pool))

    def pct(where: str, file: str) -> pd.Series:
        frame = _csv(paths.day_dir(where) / file)
        if frame is None or 'pct' not in frame:
            return pd.Series(float('nan'), index=rows.index)
        values = pd.to_numeric(frame.set_index('code')['pct'], errors='coerce')
        return rows['code'].map(values.replace([float('inf'), -float('inf')], float('nan')))

    today = _pool(day, 'zt')
    sealed = rows['code'].isin(set(today['code'])) if today is not None else pd.Series(None, index=rows.index, dtype=object)
    out = rows.assign(name=rows['code'].map(names), d_pct=pct(d, 'market.csv'),
                      auction=pct(day, 'auction.csv'), close=pct(day, 'market.csv'), sealed=sealed)
    return dict(top=int(top), p=p, d=d, n=len(members), continued=len(members) - len(rest),
                unknown=[str(names.get(c) or c) for c in gone['code']],
                rows=out[['code', 'name', 'd_pct', 'auction', 'close', 'sealed']].to_dict('records'))


def build(day: str, calendar=(), traded=None) -> dict | None:
    """calendar：本地日线里有行情的日期，用来认上一个交易日和近 5 日；traded：{日期: 当天量 > 0 的代码}，当成交证据。"""
    calendar = sorted(map(str, calendar))
    today = day_counts(day, calendar, traded)
    gaps = _ladder_gaps(_summary(day) or {})
    broken = _broken_top(day, calendar, traded)
    resealed, versus, opened = _resealed(day), _sealed_vs_broken(day, calendar, traded), _open_limit(day)
    if today is None and gaps is None and broken is None and resealed is None and versus is None and opened is None:
        return None
    if day in calendar:
        days = [d for d in calendar if d <= day][-WINDOW:]
    else:
        days = sorted(p.parent.name for p in paths.DAILY.glob('????-??-??/summary.json') if p.parent.name <= day)[-WINDOW:]
    counted = [(d, day_counts(d, calendar, traded)) for d in days]
    counted = [(d, c) for d, c in counted if c is not None]
    sums = []
    for i, (label, _, _) in enumerate(TIERS):
        rows = [c[i] for _, c in counted]
        touch = [r for r in rows if r['touched'] is not None]
        sums.append(dict(tier=label, n=sum(r['n'] for r in rows), sealed=sum(r['sealed'] for r in rows),
                         touch_n=sum(r['touched'] for r in touch), touch_sealed=sum(r['sealed'] for r in touch),
                         touch_days=len(touch)))
    return dict(day=day, today=today, window=sums, days=len(counted), first=counted[0][0] if counted else None,
                gaps=gaps, broken=broken, resealed=resealed, versus=versus, opened=opened)


def ratio(a, b) -> str:
    return f'{a}/{b}（{a / b:.0%}）' if b else '—'


def insert_md(text: str, extra: str) -> str:
    """把补充段插在「昨天涨停的今天去哪了」（没有就「连板梯队」）那一节后面；都没有就放在「说明」前面。"""
    if extra.startswith('## 市场诊断：') and '\n## 近几个交易日' in text:
        readout, title, rest = extra.partition(MD_TITLE)
        text = text.replace('\n## 近几个交易日', '\n' + readout + '## 近几个交易日', 1)
        extra = title + rest
    if not extra:
        return text
    for anchor in ('\n## 昨天涨停的今天去哪了', '\n## 连板梯队'):
        at = text.find(anchor)
        if at >= 0:
            nxt = text.find('\n## ', at + len(anchor))
            break
    else:
        nxt = text.find('\n## 说明')
    if nxt < 0:
        return text.rstrip('\n') + '\n\n' + extra.rstrip('\n') + '\n'
    return text[:nxt] + '\n' + extra.rstrip('\n') + '\n' + text[nxt:]


def insert_html(page: str, extra: str) -> str:
    if MARKET_SLOT in extra:
        readout, _, extra = extra.partition(MARKET_SLOT)
        page = page.replace(MARKET_SLOT, readout, 1)
    return page.replace(SLOT, extra, 1) if extra and page.count(SLOT) == 1 else page
