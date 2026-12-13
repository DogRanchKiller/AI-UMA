"""本机因子研究。固定条件只产生研究分组，不给选股器提供分数。"""
from __future__ import annotations

import hashlib
import inspect
import json
from datetime import datetime

import numpy as np
import pandas as pd

from . import duel, factor_data, paths, patterns, user_picks
from .factor_data import ORDER, LIMIT

# 名称、适用名单、定义、资料来源。不同时间才知道的条件不能混进盘后组合。
LIBRARY = {
    'reverse': ('下午回流 vs 下午转出', ORDER, '只比方向相反的两组。上午负、下午正，对照上午正、下午负；零值和同向不入组。', '同源午间与收盘快照'),
    'strong': ('主力占比 ≥ 5%', ORDER, '当日主力净额 ÷ 当日成交额 ≥ 5%。', '收盘资金与名单成交额'),
    'pm': ('下午净流入', ORDER, '下午净额 = 全天净额 − 上午净额，大于 0。', '同源午间与收盘快照'),
    'both': ('上午下午都流入', ORDER, '上午和下午的主力净额都大于 0。', '同源午间与收盘快照'),
    'streak': ('连续三日净流入', ORDER, '含当日的三个相邻交易日，每天主力净额都为正。必须三天同为东财，日期相连。', '东财三天收盘快照'),
    'early': ('10:00 前首封', LIMIT, '首次封板时间早于 10:00，不含 10:00。', '涨停池首封'),
    'seal': ('封单占比 ≥ 10%', LIMIT, '收盘封单金额 ÷ 当日成交额 ≥ 10%。', '涨停池与成交额'),
    'steady': ('未炸板', LIMIT, '有明确记录且开板 0 次。空白不能算 0。', '涨停池开板次数'),
    'few': ('开板不超过 1 次', LIMIT, '开板 0 或 1 次，对照至少 2 次。', '涨停池开板次数'),
    'top': ('当天最高连板', ('ladder',), '连板名单里当天板数最多，含并列。', '当日连板高度'),
    'theme': ('同题材至少 5 家涨停', LIMIT, '所属当日上榜概念中，至少一个有 5 家主板涨停。涨停表有记录但未进榜算不符合。', '同花顺涨停及概念双表'),
    'turn': ('换手率 ≥ 10%', ORDER, '当日换手率至少 10%。', '复盘名单换手率'),
    'amount': ('成交额 ≥ 2 亿', ORDER, '全天成交额至少 2 亿元。', '名单或日线成交额'),
    'trend': ('均线多头排列', ORDER, '收盘价 > 5 日均线 > 10 日均线 > 20 日均线。', '复权日线'),
    'near': ('距 20 日高点 ≤ 5%', ORDER, '当日收盘不低于近 20 个交易日最高收盘的 95%。', '复权日线'),
    'dry': ('回调量 ≤ 0.8 倍', ('pullback',), '成交量不超过前 5 日均量的 0.8 倍。', '名单或日线成交量'),
    'shallow': ('回撤不超过 10%', ('pullback',), '相对含当天的近 6 日最高收盘，回撤不超过 10%。', '名单或复权日线'),
    'surge': ('突破量 ≥ 3 倍', ('breakout',), '成交量至少是前 5 日均量的 3 倍。', '名单或日线成交量'),
    'gap': ('竞价高开 2% 至 5%', ORDER, '下一交易日竞价涨幅 ≥ 2% 且 < 5%。次日才知道，不能当作昨晚信号。', '次日竞价存档'),
    'bid': ('竞价成交占比 ≥ 3%', ORDER, '下一交易日竞价成交额占前一日成交额至少 3%。次日才知道。', '次日竞价存档'),
}
AUCTION = ('gap', 'bid')
COMBOS = {
    'early_pm': ('早封且下午流入', ('early', 'pm')),
    'early_steady': ('早封、下午流入且未炸板', ('early', 'pm', 'steady')),
    'early_seal': ('早封且封单强', ('early', 'seal')),
    'theme_few': ('题材共振且少开板', ('theme', 'few')),
    'flow_turn': ('主力占比高且换手活跃', ('strong', 'turn')),
    'dry_shallow': ('缩量且回撤浅', ('dry', 'shallow')),
    'surge_trend': ('三倍量且均线多头', ('surge', 'trend')),
}
MOODS = ('偏强', '一般', '偏弱', '不明')
WINDOWS = (20, 60, 120)
MIN_DAYS = 30


def definitions():
    out = {k: dict(name=v[0], lists=v[1], text=v[2], source=v[3], auction=k in AUCTION)
           for k, v in LIBRARY.items()}
    for k, (name, parts) in COMBOS.items():
        lists = [s for s in ORDER if all(s in LIBRARY[p][1] for p in parts)]
        out[k] = dict(name=name, lists=lists, text=' 且 '.join(LIBRARY[p][0] for p in parts),
                      source='各项均须有数', parts=parts)
    return out


def flags(x):
    """1 符合，0 对照，空为缺数或不适用。反向资金的同向、零值另记为 -1。"""
    out = x[['date', 'code', 'list', 'mood']].copy()
    out['flow_source'] = x.get('flow_source', '')
    # nullable 类型保留未知值；不能把 NaN > 0 得到的 False 塞进对照组。
    def number(key):
        if key not in x:
            return pd.Series(pd.NA, index=x.index, dtype='Float64')
        return pd.to_numeric(x[key], errors='coerce').replace([np.inf, -np.inf], np.nan).astype('Float64')

    amount, net = number('amount'), number('net_main')
    amount = amount.where(amount > 0)
    am, pm = number('net_am'), number('net_pm')
    out['reverse'] = pm.gt(0).astype('Int8').mask((am * pm).ge(0), -1).where(am.notna() & pm.notna())
    out['strong'], out['pm'] = net / amount >= .05, pm > 0
    out['both'] = ((am > 0) & (pm > 0)).where(am.notna() & pm.notna())
    out['streak'] = number('min3') > 0
    seal = x.first_seal.astype('string')
    valid_time = seal.str.fullmatch(r'(?:09:25|09:[3-5]\d|1[034]:[0-5]\d|11:(?:[0-2]\d|30)|15:00)')
    out['early'] = seal.where(valid_time) < '10:00'
    fund, breaks = number('seal_fund'), number('breaks')
    out['seal'] = fund.where(fund >= 0) / amount >= .10
    breaks = breaks.where((breaks >= 0) & (breaks % 1 == 0))
    out['steady'], out['few'] = breaks == 0, breaks <= 1
    boards = number('boards').where(x['list'] == 'ladder')
    out['top'] = boards.eq(boards.groupby(x.date).transform('max'))
    out['theme'], out['turn'], out['amount'] = number('breadth') >= 5, number('turnover') >= 10, amount >= 2e8
    c, a, b, d = (number(k) for k in ('c', 'ma5', 'ma10', 'ma20'))
    out['trend'] = ((c > a) & (a > b) & (b > d)).where((c + a + b + d).notna())
    out['near'] = c >= number('high20') * .95
    out['dry'], out['shallow'] = number('vol_x') <= .8, number('drawdown') >= -10
    out['surge'] = number('vol_x') >= 3
    out['gap'] = number('auction_pct').between(2, 5, inclusive='left')
    out['bid'] = number('auction_ratio') >= .03
    for k, (_, groups, *_) in LIBRARY.items():
        out[k] = out[k].where(x['list'].isin(groups)).astype('Int8')
    for k, (_, parts) in COMBOS.items():
        vals = out[list(parts)]
        out[k] = vals.min(axis=1, skipna=False).astype('Int8')
    return out


def _metrics(values):
    if not len(values):
        return {'n': 0}
    return dict(n=len(values), win=float(np.mean(values > 0)), mean=float(values.mean()),
                median=float(np.median(values)), worst=float(values.min()))


def _paired(ids, side, ret, days):
    """每个日期×名单先各算两组均值；同日有多个配对名单先等权，再按日等权。"""
    n = len(days)
    count = np.bincount(ids * 2 + side, minlength=n * len(ORDER) * 2).reshape(n, len(ORDER), 2)
    total = np.bincount(ids * 2 + side, weights=ret, minlength=count.size).reshape(count.shape)
    good = count.min(axis=2) > 0
    means = total / count.clip(min=1)
    daily = (means * good[:, :, None]).sum(axis=1) / good.sum(axis=1).clip(min=1)[:, None]
    return daily, good.any(axis=1)


def _compare(daily, valid):
    if not valid.any():
        return {'days': 0}
    base, hit = daily[valid].mean(axis=0)
    return dict(days=int(valid.sum()), hit=float(hit), base=float(base), diff=float(hit - base))


def _monitor(daily, valid):
    windows = {n: _compare(daily[-n:], valid[-n:]) for n in WINDOWS if len(valid) >= n}
    state = '观察期不足'
    if len(valid) >= 60:
        prev = _compare(daily[-60:-20], valid[-60:-20])
        now = windows[20]
        if now['days'] >= 10 and prev['days'] >= 20:
            state = ('由正转负' if prev['diff'] > 0 > now['diff'] else
                     '由负转正' if prev['diff'] < 0 < now['diff'] else
                     '差值收窄' if now['diff'] < prev['diff'] and now['diff'] > 0 else '未见转向')
        windows['prior'] = prev
    return dict(windows=windows, state=state)


def study(days, x):
    """页面只拿汇总。滚动按完整市场日历截窗，不能用最近有数的 N 天补齐。"""
    report = dict(days=len(days), start=days[0] if days else None, end=days[-1] if days else None,
                  n=len(x), series={})
    if x.empty:
        return report
    dates = x.date.map({d: i for i, d in enumerate(days)}).to_numpy(int)
    lists = x['list'].map(ORDER.index).to_numpy(int)
    ids = dates * len(ORDER) + lists
    moods = x.groupby('date').mood.first().reindex(days).fillna('不明').to_numpy()
    bought = x.buy.eq(1).to_numpy(bool)
    cash = (x.buy.eq(0) & x.exit.astype('string').str.contains('涨停', na=False)).to_numpy(bool)
    returns = {}
    for i, key in enumerate(duel.HORIZONS, 1):
        raw = x[key].to_numpy(float, na_value=np.nan)
        values = np.where(cash, 0., np.where(bought & np.isfinite(raw), raw, np.nan))
        # 最新几天只知道没买进的 0 收益，不能让它们先进入尚未到期的窗口。
        returns[key] = np.where(dates + i < len(days), values, np.nan)
    for key, item in definitions().items():
        raw = x[key].to_numpy(float, na_value=np.nan)
        valid = np.isfinite(raw)
        for group in ['all', *item['lists']]:
            applicable = np.isin(lists, [ORDER.index(s) for s in item['lists']]) if group == 'all' else lists == ORDER.index(group)
            known = valid & applicable
            use = known & (raw >= 0)
            rec = dict(total=int(applicable.sum()), known=int(known.sum()), covered=len(np.unique(dates[known])),
                       hit=int((use & (raw == 1)).sum()), base=int((use & (raw == 0)).sum()))
            if key in ('reverse', 'strong', 'pm', 'both', 'streak', 'early_pm', 'early_steady', 'flow_turn'):
                rec['sources'] = x.loc[known].groupby('flow_source').date.nunique().to_dict()
            report['series'].setdefault(key, {})[group] = rec
            if not use.any():
                continue
            for horizon, ret in returns.items():
                done = use & np.isfinite(ret)
                sides = raw[done].astype(int)
                daily, paired = _paired(ids[done], sides, ret[done], days)
                result = dict(hit=_metrics(ret[done & (raw == 1)]), base=_metrics(ret[done & (raw == 0)]),
                              cash=int((cash & done).sum()), pair=_compare(daily, paired),
                              moods={m: _compare(daily, paired & (moods == m)) for m in MOODS},
                              **_monitor(daily, paired))
                # 只传日差值，缺配对日保留断点。
                result['line'] = [round(float(b - a), 7) if ok else None for (a, b), ok in zip(daily[-60:], paired[-60:])]
                rec[horizon] = result
    report['dates'] = days[-60:]
    return report


def _same_batch(night, current):
    """只在 review 已核验、已揭晓后，才用当时的输入表核对归因所需的字段。"""
    folder = duel._folder(night['day'])
    pair = duel._read(folder / 'pair.json')
    seed = duel._read(folder / (pair['seal']['commit'] + '.json'))
    batch = {r['code']: (s, r) for s in reversed(ORDER) for r in seed['rows'][s]}
    if set(batch) != set(current.code):
        return False
    for r in current.itertuples():
        group, saved = batch[r.code]
        if group != r.list or (saved.get('first_seal') or '') != (r.first_seal if pd.notna(r.first_seal) else ''):
            return False
        for key in ('net_main', 'net_am', 'net_pm', 'close', 'amount', 'boards', 'turnover', 'seal_fund',
                    'breaks', 'vol_x', 'drawdown'):
            a, b = saved.get(key), getattr(r, key)
            if pd.isna(a) and pd.isna(b):
                continue
            if pd.isna(a) or pd.isna(b) or not np.isclose(a, b, rtol=1e-9, atol=1e-7):
                return False
    return True


def attribution(review, raw, marked):
    """把每晚「我 − 机器」精确拆到个股；分组贡献之和等于按晚等权的总差。"""
    nights, skipped, waiting = [], 0, 0
    for n in (review or {}).get('nights', []):
        if 'revealed_at' not in n or n['status'] not in ('paired', 'pending', 'missing'):
            waiting += n['status'] in ('waiting', 'ready')
            continue
        if (n['rule'] != duel.RULE or not _same_batch(n, raw[raw.date == n['day']])):
            skipped += 1
            continue
        nights.append(n)
    out = dict(waiting=waiting, revised=skipped, revealed=len(nights), rule=duel.RULE)
    index = marked.set_index(['date', 'code'])
    for horizon in duel.HORIZONS:
        matched = [n for n in nights if horizon in n['scores']]
        stats = duel._stats(matched, horizon)
        out[horizon] = stats
        if not matched:
            continue
        rows = []
        for n in matched:
            for stock in n['stocks']:
                group = stock['group']
                mine, machine = group != 'machine', group != 'mine'
                weight = mine / n['mine'] - machine / n['machine']
                rows.append(dict(index.loc[n['day'], stock['code']].to_dict(), group=group, mine=mine,
                                 machine=machine, ret=stock[horizon], contribution=weight * stock[horizon]))
        x = pd.DataFrame(rows)
        stats['groups'] = {s: {**_metrics(g.ret.to_numpy()), 'contribution': g.contribution.sum() / len(matched)}
                           for s, g in x.groupby('group')}
        stats['factors'] = {}
        for key in definitions():
            if key in AUCTION:
                continue
            known, hit = x[key].isin([0, 1]), x[key].eq(1).fillna(False)
            rec = {'contribution': x.loc[hit, 'contribution'].sum() / len(matched)}
            for side in ('mine', 'machine'):
                rec[side] = dict(n=int((x[side] & known).sum()), hit=int((x[side] & hit).sum()))
            stats['factors'][key] = rec
    return out


def _version():
    # 同一笔登记只允许使用同一套条件、收益、对照和窗口算法。
    src = ''.join(inspect.getsource(fn) for fn in (factor_data, flags, _metrics, _paired, _compare, _monitor,
                                                  study, forward, patterns.features, patterns.signals, patterns.outcomes))
    spec = json.dumps([definitions(), WINDOWS, MIN_DAYS, patterns.COST], sort_keys=True)
    return hashlib.sha256((src + spec).encode()).hexdigest()


def forward(folder, reg, days, marked, track, now, errors):
    """当晚第一次生成即封存。只写条件，不写未来结果；以后只按键接回结算。"""
    calendar = [d for d in days if d > reg['through']]
    day = days[-1]
    file = folder / f'{day}.json'
    if (calendar and not file.exists() and datetime.fromisoformat(day + 'T15:00+08:00') <= now
            < user_picks._cutoff(day, [])):
        today = marked[marked.date == day].drop(columns=list(AUCTION))
        if len(today):
            duel._freeze(file, dict(day=day, at=now.isoformat(timespec='seconds'), version=reg['version'],
                                    rows=today.to_dict('records')))
    frames = []
    for day in calendar:
        file = folder / f'{day}.json'
        if not file.is_file():
            continue
        batch = json.loads(file.read_text(encoding='utf-8'))
        at = datetime.fromisoformat(batch['at'])
        if (batch['day'] != day or batch['version'] != reg['version']
                or not datetime.fromisoformat(day + 'T15:00+08:00') <= at < user_picks._cutoff(day, [])):
            errors.append(f'{day} 前向记录日期或版本不符')
            continue
        frames.append(pd.DataFrame(batch['rows']))
    if not frames:
        return study(calendar, pd.DataFrame()) | {'locked': 0}
    x = pd.concat(frames, ignore_index=True)
    for k in AUCTION:
        x[k] = np.nan
    return study(calendar, factor_data.settled(x, track)) | {'locked': len(frames)}


def build(now=None):
    from .daily import _write_text

    now = now or datetime.now(user_picks.BJ)
    days, x, errors = factor_data.archive()
    track = pd.read_csv(paths.TRACK, encoding='utf-8-sig')
    marked = flags(x)
    version = _version()
    folder = paths.DATA / 'factors' / version[:16]
    folder.mkdir(parents=True, exist_ok=True)
    registration = folder / 'registration.json'
    if not registration.exists():
        duel._freeze(registration, dict(through=days[-1], version=version, at=now.isoformat(timespec='seconds'),
                                        definitions=definitions(), cost=patterns.COST, windows=WINDOWS))
    reg = json.loads(registration.read_text(encoding='utf-8'))
    future = forward(folder, reg, days, marked, track, now, errors)
    cache = folder / 'history.json'
    if not cache.exists():
        history_days, old = factor_data.rebuild(reg['through'])
        if len(old):
            data = flags(old)
            data[factor_data.OUTCOMES] = old[factor_data.OUTCOMES]
            _write_text(json.dumps(study(history_days, data), ensure_ascii=False, allow_nan=False), cache)
    history = json.loads(cache.read_text(encoding='utf-8')) if cache.exists() else study([], pd.DataFrame())
    try:
        match = attribution(duel.review(track, now), x, marked)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        errors.append(f'本次人机归因未能核对（{type(exc).__name__}）')
        match = None
    return dict(archive=study(days, factor_data.settled(marked, track)), history=history, forward=future,
                at=reg['at'], through=reg['through'], version=version[:8], library=definitions(),
                minDays=MIN_DAYS, match=match, errors=errors, lists=user_picks.TITLES)
