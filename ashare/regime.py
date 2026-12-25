"""按收盘盘面找历史相似日。收益存小数，交给页面时转成百分数。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys
from itertools import product
from time import perf_counter

import numpy as np
import pandas as pd

from . import board, paths, patterns, recap, rules, sources, track
from .regime_groups import BANDS, CONDITIONS, stock_bins

K, MIN_PAIRS, PENALTY, LIMIT = 80, 30, 2., 2
PENDING = np.iinfo(np.int32).max
CACHE = 'regime-verdict.json'
SECTION = '## 按相似日挑做法：前推检验'
SETUPS = rules.SETUPS + rules.HIT_SETUPS
STATES = {'zt': '涨停数，看封板广度', 'dt': '跌停数，看下跌压力', 'broken': '炸板率，看封板难度',
          'y_return': '昨日涨停今日平均涨幅，看强股延续', 'promote': '昨日涨停晋级率，看接力',
          'height': '最高连板数，看连板空间', 'breadth': '上涨占比，看普涨程度',
          'amount_ratio': '成交额相对前20日均额，看资金活跃度', 'index5': '等权指数5日涨幅，看短线方向',
          'above20': '等权指数距20日均线，看趋势位置', 'zt_change': '涨停数相对前5日均数变化，看热度变化'}
GAPS = ['', *track.GAP_ORDER]
CASES = list(product(rules.ENTRIES, rules.EXITS, rules.STOPS))


def known_names_ok(f):
    # 只查信号当天存档。用最新 info.csv 倒推旧日会把未来身份带入。
    if 'name' in f:
        return f['name'].map(board.tradable_name)
    ok = pd.Series(True, index=f.index)
    dates = set(f.date.unique())
    for file in paths.DAILY.glob('????-??-??/market.csv'):
        if file.parent.name not in dates:
            continue
        names = sources.saved_table(file)
        if names is None or names.empty or 'name' not in names:
            ok.loc[f.date.eq(file.parent.name)] = False
            continue
        bad = names.loc[~names['name'].fillna('').map(board.tradable_name), 'code']
        if len(bad):
            idx = f.index[f['date'].eq(file.parent.name)]
            ok.loc[idx] = ~f.loc[idx, 'code'].isin(bad)
    return ok


def eligible(f):
    codes = f['code'].unique()
    return (f.n >= patterns.MIN_BARS) & f.code.isin([c for c in codes if board.is_main(c)]) & known_names_ok(f)


def setup_masks(f, ok):
    groups = {k: ok & f[k] for k in rules.SETUPS}
    ladder = groups['ladder']
    groups['top'] = ladder & f.boards.eq(f.boards.where(ladder).groupby(f.date).transform('max'))
    return groups


def day_states(f, ok=None):
    """index=date（全部交易日），比例/涨幅用小数，分母没有观测时留空。"""
    ok = eligible(f) if ok is None else ok
    idx = pd.Index(sorted(f['date'].unique()), name='date')
    x = f.loc[ok, ['date', 'code', 'market_day', 'zt', 'dt', 'pct', 'boards', 'amount', 'high', 'lu']].copy()
    x['touch'] = x['high'].between(x['lu'] - .001, x['lu'] + .001)
    g = x.groupby('code', sort=False)
    prev = g['zt'].shift(fill_value=False) & g['market_day'].diff().eq(1)
    x['y_return'] = x['pct'].where(prev)
    x['promote'] = x['zt'].astype(float).where(prev)
    x['up'] = x['pct'] > 0
    s = x.groupby('date').agg(zt=('zt', 'sum'), dt=('dt', 'sum'), touch=('touch', 'sum'),
                               y_return=('y_return', 'mean'), promote=('promote', 'mean'), height=('boards', 'max'),
                               breadth=('up', 'mean'), amount=('amount', 'sum'), pct=('pct', 'mean')).reindex(idx)
    s['broken'] = 1 - s.zt / s.touch.replace(0, np.nan)
    s['amount_ratio'] = s.amount / s.amount.shift().rolling(20).mean()
    index = (1 + s.pct).cumprod()
    s['index5'] = index.pct_change(5, fill_method=None)
    s['above20'] = index / index.rolling(20).mean() - 1
    s['zt_change'] = s.zt / s.zt.shift().rolling(5).mean().replace(0, np.nan) - 1
    return s[list(STATES)].replace([np.inf, -np.inf], np.nan)


def columns():
    return [(s, g, *c) for s in [*SETUPS, 'all'] for c in CASES
            if s == 'all' or (s in rules.HIT_SETUPS) == (c[0] == 'hit') or c == rules.CURRENT
            for g in ((GAPS + (BANDS if s not in rules.HIT_SETUPS else [])) if c[0] in ('open', 'board', 'dip') else [''])]


def build(f, log=print):
    if 'touch' not in f:
        rules.prepare(f)
    ok = eligible(f)
    states = day_states(f, ok)
    bands = stock_bins(f, ok)
    prev = f.groupby('code', sort=False)['zt'].shift(fill_value=False)
    hit = f.touch & ~f.one_word
    # 每个 code/date 的抽样身份独立于全期行数、次序及未来新增股票。
    pool = np.flatnonzero(ok)
    hashes = pd.util.hash_pandas_object(f[['code', 'date']].iloc[pool], index=False).to_numpy()
    random = pool[hashes < int(rules.SAMPLE_ALL * 2**64)]
    groups = setup_masks(f, ok)
    groups.update(hit_first=ok & hit & ~prev, hit_ladder=ok & hit & prev)
    rows = {k: np.flatnonzero(v) for k, v in groups.items()} | {'all': random}
    cols = columns()
    shape = (len(states), len(cols))
    ix = {col: i for i, col in enumerate(cols)}
    a = {k: np.zeros(shape, dtype=np.int32 if k in ('end', 'count') else np.float64)
         for k in ('own', 'hold', 'count', 'end')}
    days = f.market_day.to_numpy()
    for setup, group in rows.items():
        for chunk in np.array_split(group, max(1, int(np.ceil(len(group) / 30000)))):
            if not len(chunk):
                continue
            m = rules.forward(f, chunk)
            labels = track.gap_labels(rules.gap(m))
            for entry in rules.ENTRIES:
                cases = [c for c in CASES if c[0] == entry and (setup, '', *c) in ix]
                if not cases:
                    continue
                offset, px = rules.buy(m, entry)
                traded = np.flatnonzero(np.isfinite(px))
                if not len(traded):
                    continue
                small = {k: v[traded] for k, v in m.items()}
                rr, price = chunk[traded], px[traded]
                signal = days[rr]
                bins = {'': np.arange(len(rr))}
                if offset:
                    bins.update({g: np.flatnonzero(labels[traded] == g) for g in track.GAP_ORDER})
                    if setup not in rules.HIT_SETUPS:
                        for key, (_, tags) in CONDITIONS.items():
                            values = bands[key].to_numpy()[rr]
                            bins.update({f'{key}/{tag}': np.flatnonzero(values == j) for j, tag in enumerate(tags)})
                            bins[f'{key}/不明'] = np.flatnonzero(values < 0)
                for case in cases:
                    if case == rules.CURRENT:
                        ledger = patterns.outcomes(f, rr)
                        ret, hold = ledger.rule.to_numpy(), ledger.hold.to_numpy()
                    else:
                        ret, hold = rules.sell(small, offset, price, *case[1:])
                    done = np.isfinite(ret) & np.isfinite(hold)
                    end = np.full(len(rr), PENDING, dtype=np.int32)
                    end[done] = days[rr[done] + offset + hold[done].astype(int)]
                    for g, selected in bins.items():
                        if not len(selected):
                            continue
                        col = ix[setup, g, *case]
                        # 只要同组还有一笔待定，整天都不能进训练或打分。
                        np.maximum.at(a['end'][:, col], signal[selected], end[selected])
                        sel = selected[done[selected]]
                        d = signal[sel]
                        for key, w in [('own', ret[sel]), ('hold', hold[sel]), ('count', None)]:
                            a[key][:, col] += np.bincount(d, w, minlength=len(states)).astype(a[key].dtype)
        log(f'  相似日结果矩阵：{rules.TITLES[setup]}')
    for key in ('own', 'hold'):
        with np.errstate(invalid='ignore'):
            a[key] /= a['count']
        a[key] = a[key].astype(np.float32)
    return states, a


def _number(x, scale=1):
    return round(float(x) * scale, 4) if np.isfinite(x) else None


def _mood(row):
    return recap.mood({'y_zt_avg': _number(row['y_return'], 100), 'zb_rate': _number(row['broken'])})


class Picker:
    def __init__(self, states, a):
        self.states, self.x, self.a = states, states.to_numpy(float), a
        self.dates = states.index.to_numpy(str)
        self.moods = np.array([_mood(row) for _, row in states.iterrows()])
        self.cols = columns()
        ix = {c: i for i, c in enumerate(self.cols)}
        self.ref = np.array([ix['all', *c[1:]] for c in self.cols])
        self.fixed = np.array([ix[s, g, *rules.CURRENT] for s, g, *_ in self.cols])
        self.ix = ix
        self.groups = {}
        for i, (s, g, entry, *_) in enumerate(self.cols):
            # 收盘后尾盘做法已无法执行；打板按理想成交单列标星。
            if s != 'all' and entry != 'close' and (s in rules.HIT_SETUPS) == (entry == 'hit'):
                self.groups.setdefault((s, g), []).append(i)
        self.groups = {k: np.array(v) for k, v in self.groups.items()}
        self.blocks = {}
        for key, cols in self.groups.items():
            blocks = []
            for entry in dict.fromkeys(self.cols[i][2] for i in cols):
                which = np.array([i for i in cols if self.cols[i][2] == entry])
                # 同一买法和档位的成交日大多相同。预筛只剔除整列都无配对结果的日期，
                # 实际选择仍逐做法检查两边最晚结算日，绝不按现今是否已结算决定历史入选。
                exists = np.isfinite(a['own'][:, which]) & np.isfinite(a['own'][:, self.ref[which]])
                possible = exists.any(axis=1)
                if possible.sum() >= MIN_PAIRS:
                    blocks.append((which, possible))
            self.blocks[key] = blocks

    def nearest(self, d, hit=False):
        q = d - int(hit)
        if q <= 0 or not np.isfinite(self.x[q]).all():
            return np.array([], dtype=int), np.array([])
        past = self.x[:q]
        valid = np.flatnonzero(np.isfinite(past).all(axis=1))
        if not len(valid):
            return valid, np.array([])
        v = past[valid]
        sd = v.std(axis=0)
        dist = np.sqrt(np.mean(((v - self.x[q]) / np.where(sd > 1e-10, sd, 1)) ** 2, axis=1))
        order = np.argsort(dist, kind='stable')
        # 历史信号日也以信号前一日盘面匹配当天打板。
        return valid[order] + int(hit), dist[order]

    def choose(self, d, detail=False, modes=(False, True)):
        a = self.a
        chosen, explained, neighbors = {}, {}, {}
        for hit in modes:
            order, dist = self.nearest(d, hit)
            cached = order < len(a['end'])
            order, dist = order[cached], dist[cached]
            if detail:
                neighbors[hit] = []
            if len(order) < MIN_PAIRS:
                continue
            for key, blocks in self.blocks.items():
                if (key[0] in rules.HIT_SETUPS) != hit:
                    continue
                pool = []
                for cols, available in blocks:
                    candidates = order[available[order]]
                    if len(candidates) < MIN_PAIRS:
                        continue
                    pool.extend(self._rank(d, cols, candidates, detail, hit))
                pool.sort(key=lambda row: (-row[0], row[1]))
                if pool:
                    chosen[key] = [int(i) for _, i, _ in pool[:LIMIT]]
                    if detail:
                        explained[key] = [row for _, _, row in pool[:LIMIT]]
            if detail:
                # 只展示实际进入不分组做法统计的配对日；各条做法的完整日期单独保留。
                used = {date for (s, g), rows in explained.items() if not g and (s in rules.HIT_SETUPS) == hit
                        for row in rows for date in row['similar']}
                if not used:
                    # 没有过分数线也列盘面参照；当天至少有一条做法和对照都已经结算。
                    cols = np.concatenate([c for (s, g), c in self.groups.items() if not g and (s in rules.HIT_SETUPS) == hit])
                    ref = self.ref[cols]
                    hist = order[:, None]
                    settled = (np.isfinite(a['own'][hist, cols]) & np.isfinite(a['own'][hist, ref]) &
                               (a['end'][hist, cols] < d) & (a['end'][hist, ref] < d)).any(axis=1)
                    used = set(self.dates[order[settled][:K]-int(hit)])
                neighbors[hit] = [{'date': str(self.dates[i]), 'mood': str(self.moods[i]), 'dist': _number(v)}
                                  for i, v in zip(order-int(hit), dist) if self.dates[i] in used][:K]
        return chosen, explained, neighbors

    def _rank(self, d, cols, order, detail, hit):
        a, ref = self.a, self.ref[cols]
        n = min(K + 8, len(order))
        while True:
            hist = order[:n, None]
            own, base = a['own'][hist, cols], a['own'][hist, ref]
            valid = (np.isfinite(own) & np.isfinite(base) & (a['end'][hist, cols] < d)
                     & (a['end'][hist, ref] < d))
            if n == len(order) or (valid.sum(axis=0) >= K).all():
                break
            n = min(n * 3, len(order))
        mask = valid & (valid.cumsum(axis=0) <= K)
        count = mask.sum(axis=0)
        diff = np.where(mask, own - base, 0.).astype(float)
        mean = diff.sum(axis=0) / np.maximum(count, 1)
        sd = np.sqrt(np.where(mask, (diff - mean)**2, 0).sum(axis=0) / np.maximum(count-1, 1))
        se = sd / np.sqrt(np.maximum(count, 1))
        score = mean - PENALTY * se
        good = np.flatnonzero((count >= MIN_PAIRS) & (score > 0))
        good = good[np.argsort(-score[good], kind='stable')[:LIMIT]]
        out = []
        for j in good:
            col, row = cols[j], {}
            if detail:
                take = mask[:, j]
                day = hist[take, 0]
                _, _, entry, exit, stop = self.cols[col]
                row = dict(entry=entry, exit=exit, stop=stop, sure=entry not in ('hit', 'board'))
                row.update(name=rules.name(row), excess=_number(mean[j], 100), days=int(count[j]),
                           own=_number(own[take, j].mean(), 100), base=_number(base[take, j].mean(), 100),
                           t=_number(mean[j]/se[j]) if se[j] else None, win=_number((own[take, j]>0).mean(), 100),
                           hold=_number(a['hold'][day, col].mean()), similar=self.dates[day-int(hit)].tolist())
            out.append((score[j], col, row))
        return out


def pick(day, picker):
    d = picker.states.index.get_loc(str(day))
    _, details, near = picker.choose(d, True)
    state = {}
    for j, k in enumerate(STATES):
        value, past = picker.x[d, j], picker.x[:d, j]
        past = past[np.isfinite(past)]
        state[k] = _number(value)
        state[k+'_pct'] = _number(np.mean(past <= value), 100) if len(past) and np.isfinite(value) else None
    return dict(asof=str(day), state=state, similar=near[False], similar_hit=near[True],
                picks={s: details.get((s, ''), []) for s in SETUPS},
                by_gap={s: {g: details.get((s, g), []) for g in track.GAP_ORDER} for s in rules.SETUPS},
                by_condition={s: {g: details[s,g] for g in BANDS if (s,g) in details} for s in rules.SETUPS})


def static_table(p, d):
    """季度首日冻结静态表。沿用原先 2023 分界，第二段未攒够时无通过项。"""
    out = {}
    hist = np.arange(d)
    for key, cols in p.groups.items():
        setup, gap = key
        if gap in BANDS:
            continue
        moods = p.moods[:d] if setup not in rules.HIT_SETUPS else np.concatenate((['不明'], p.moods[:d-1]))
        for cond in (['全部'] if gap else ['偏弱', '一般', '偏强']):
            rows = hist if gap else hist[moods == cond]
            a = p.a
            v = a['own'][rows[:, None], cols].astype(float)
            ref = p.ref[cols]
            b = a['own'][rows[:, None], ref]
            valid = np.isfinite(v) & (a['end'][rows[:, None], cols] < d)
            pair = valid & np.isfinite(b) & (a['end'][rows[:, None], ref] < d)
            count = valid.sum(axis=0)
            mean = np.where(valid, v, 0).sum(axis=0) / np.maximum(count, 1)
            sd = np.sqrt(np.where(valid, (v-mean)**2, 0).sum(axis=0) / np.maximum(count-1, 1))
            good = ((mean * np.sqrt(count) >= rules.MIN_T * sd) &
                    (np.where(valid, v * a['count'][rows[:, None], cols], 0).sum(axis=0) > 0))
            scores = []
            for half in (p.dates[rows] < rules.SPLIT, p.dates[rows] >= rules.SPLIT):
                take = valid & half[:, None]
                both = pair & half[:, None]
                n = take.sum(axis=0)
                total = np.where(take, v, 0).sum(axis=0)
                good &= ((both.sum(axis=0) >= rules.MIN_DAYS) & (total > 0)
                         & (np.where(both, v-b, 0).sum(axis=0) > 0))
                scores.append(total / np.maximum(n, 1))
                for j in np.flatnonzero(good):
                    vals = pd.Series(v[take[:, j], j])
                    good[j] &= vals[vals.rank(ascending=False, pct=True) > rules.TRIM].sum() > 0
            rank = np.where(good, np.minimum(*scores), -np.inf)
            if good.any():
                sure = np.array([p.cols[i][2] not in ('hit', 'board') for i in cols])
                if (good & sure).any():
                    rank[~sure] = -np.inf
                out[key, cond] = int(cols[np.argmax(rank)])
    return out


def _prefixes(p):
    # 每个季度的键包含从首日到季末的完整输入。任一历史修订都使当季及以后失效。
    digest = hashlib.sha256(repr((sys.version, np.__version__, pd.__version__, p.cols,
                                  K, MIN_PAIRS, PENALTY, LIMIT, rules.CURRENT, rules.SPLIT,
                                  rules.TRIM, rules.MIN_T, rules.MIN_DAYS)).encode())
    for file in (__file__, rules.__file__, recap.__file__):
        digest.update(Path(file).read_bytes())
    for d, date in enumerate(p.dates):
        digest.update(str(date).encode())
        digest.update(str(p.moods[d]).encode())
        for row in (p.x[d], p.a['own'][d], p.a['end'][d], p.a['count'][d], p.a['hold'][d]):
            digest.update(np.ascontiguousarray(row))
        q = (date[:4], (int(date[5:7])-1)//3)
        if d+1 == len(p.dates) or (p.dates[d+1][:4], (int(p.dates[d+1][5:7])-1)//3) != q:
            yield d+1, digest.hexdigest()


def walk(p, log=print, *, cache=None):
    records, last_q, table = [], '', {}
    start = np.searchsorted(p.dates, '2021-01-01')
    if cache is not None:
        from .daily import _write_text
        ends = dict(_prefixes(p))
        for stop, key in ends.items():
            if stop <= start:
                continue
            file = cache/f'{p.dates[start]}.json'
            try:
                saved = json.loads(file.read_bytes())
                body = saved['rows']
                if saved['sha256'] != hashlib.sha256((key + body).encode()).hexdigest():
                    break
                records.extend(json.loads(body))
            except (OSError, ValueError, KeyError, TypeError):
                break
            start = stop
        if records:
            log(f'  相似日前推复用至 {p.dates[start-1]}')
    for d in range(start, len(p.dates)):
        date = p.dates[d]
        quarter = (date[:4], (int(date[5:7])-1)//3)
        if quarter != last_q:
            first, offset = d, len(records)
            table, last_q = static_table(p, d), quarter
            if quarter[1] == 0:
                log(f'  前推 {quarter[0]}')
        chosen, _, _ = p.choose(d)
        for key, cols in chosen.items():
            setup, gap = key
            mood = p.moods[d - int(setup in rules.HIT_SETUPS)]
            baseline = table.get((key, '全部' if gap else mood), -1)
            plain = [p.ix[setup, gap, *p.cols[i][2:]] for i in chosen.get((setup, ''), [])] if gap in BANDS else []
            plain = (plain + [-1, -1])[:2]
            records.extend((d, col, baseline, *plain) for col in cols)
        if cache is not None and d+1 in ends:
            body = json.dumps(records[offset:], separators=(',', ':'))
            saved = dict(rows=body, sha256=hashlib.sha256((ends[d+1] + body).encode()).hexdigest())
            try:
                _write_text(json.dumps(saved), cache/f'{p.dates[first]}.json')
            except OSError as exc:
                log(f'  季度断点未保存：{exc}')
    return np.array(records, dtype=np.int32).reshape(-1, 5)


def stats(frame):
    if frame.empty:
        return dict(days=0, own=None, excess=None, win=None, t=None)
    by_day = frame.groupby('date')[['own', 'base']].mean()
    diff = by_day.own - by_day.base
    sd = diff.std()
    return dict(days=len(diff), own=_number(by_day.own.mean(), 100), excess=_number(diff.mean(), 100),
                win=_number((by_day.own > 0).mean(), 100),
                t=_number(diff.mean()*np.sqrt(len(diff))/sd) if sd > 0 else None)


def verdict(p, records, through):
    a = p.a
    d, col, static, plain1, plain2 = records.T
    valid = d <= through
    d, col, static = d[valid], col[valid], static[valid]
    x = pd.DataFrame({'date': p.dates[d], 'setup': [p.cols[i][0] for i in col], 'gap': [p.cols[i][1] for i in col]}, dtype=str)
    for key, c in [('own', col), ('base', p.ref[col]), ('fixed', p.fixed[col]), ('static', static)]:
        x[key] = np.where((c >= 0) & (a['end'][d, c] <= through), a['own'][d, c], np.nan)
    plain = np.column_stack([plain1[valid], plain2[valid]])
    evaluated = np.where((plain >= 0) & (a['end'][d[:, None], plain] <= through), a['own'][d[:, None], plain], np.nan)
    n = np.isfinite(evaluated).sum(axis=1)
    x['plain'] = np.divide(np.nansum(evaluated, axis=1), n, out=np.full(len(x), np.nan), where=n>0)
    # 每天先平均同一名单的选中做法，再等权平均名单，不按信号笔数或入选条数加权。
    main = x[x.gap == '']

    def paired(rows, other='base'):
        both = rows.dropna(subset=['own', other]).groupby(['date', 'setup'])[['own', other]].mean().reset_index()
        return both.rename(columns={other: 'base'})

    day = paired(main)
    years = sorted(set(p.dates[(p.dates >= '2021') & (p.dates <= p.dates[through])].astype('U4')))
    early, late = stats(day[day.date < rules.SPLIT]), stats(day[day.date >= rules.SPLIT])
    fixed, static = stats(paired(main, 'fixed')), stats(paired(main, 'static'))
    def direction(a, b):
        if not a['days'] or not b['days']:
            return '配对天数不足'
        return '两段平均都领先' if min(a['excess'], b['excess']) > 0 else '没有两段都领先'
    f = paired(main, 'fixed')
    fixed_halves = dict(early=stats(f[f.date < rules.SPLIT]), late=stats(f[f.date >= rules.SPLIT]))
    text = f"逐日检验中，相对随便买{direction(early, late)}，相对固定记账{direction(*fixed_halves.values())}。"
    if any(h['t'] is None or h['t'] < 2 for h in (early, late)):
        text += '分段结果不足以证明挑法有稳定优势。'
    def halves(frame):
        ret = {}
        for other in ('base', 'plain'):
            part = paired(frame, other)
            ret[other] = {'early': stats(part[part.date < rules.SPLIT]), 'late': stats(part[part.date >= rules.SPLIT])}
        return ret
    conditions = {k: {'desc': desc, 'summary': halves(x[x.gap.str.startswith(k+'/')]),
                      'bands': {tag: halves(x[x.gap == k+'/'+tag]) for tag in (*tags, '不明')}}
                  for k, (desc, tags) in CONDITIONS.items()}
    return dict(text=text, through=str(p.dates[through]), early=early, late=late, vs_fixed=fixed, vs_static=static,
                conditions=conditions, fixed_halves=fixed_halves,
                years={y: stats(day[day.date.str.startswith(y)]) for y in years},
                setups={s: stats(day[day.setup == s]) for s in SETUPS},
                gaps={g: stats(paired(x[x.gap == g])) for g in track.GAP_ORDER})


def render(v):
    lines = [SECTION, '', v['text'], '',
             '2021 年起每天重选一次。11 项盘面指标等权，只用当天以前的数据量尺度，找最近 80 个已结算配对日。至少 30 天，平均超额减两倍标准误仍为正，才列前两条。只试这一组。',
             '同一信号日，两边的整组交易都结算才比较。表里先按名单、再按天等权；赚钱比例按日，t 值按同日差计算，持仓重叠会影响它。每笔扣 0.3%，打板按理想成交。',
             '尾盘做法保留在矩阵作对照，收盘后无法回到尾盘成交。当天打板只用前一天状态。竞价四档另验，不并入总数。',
             '静态对照每季度初冻结，收盘按情绪、竞价按开盘档，沿用原表两段、配对、按笔、去掉最好 5% 和 t 值要求。2023 年前第二段尚无数据，两边同日都有结果才报差值。',
             '按信号当天存档名称去 ST。早期日线无当时名称，混入历史 ST 的程度未知，起步库还缺退市股。', '',
             '| 范围 / 对照 | 配对日 | 名单日均 | 同日平均差 | t 值 | 赚钱日占比 |', '|---|---:|---:|---:|---:|---:|']
    rows = {'2021–22': v['early'], '2023 起': v['late'], **v['years'], **{rules.TITLES[k]: x for k, x in v['setups'].items()},
            **{'竞价·'+k: x for k, x in v['gaps'].items()}, '相对固定记账': v['vs_fixed'], '相对季度静态表': v['vs_static']}
    for key, x in rows.items():
        lines.append(f"| {key} | {x['days']} | {rules._p(x['own'])} | {rules._p(x['excess'])} | "
                     + ('—' if x['t'] is None else f"{x['t']:.2f}") + ' | '
                     + ('—' if x['win'] is None else f"{x['win']:.1f}%") + ' |')
    lines += ['', '### 个股条件各自有没有帮助', '',
              '每项单独切档，只看次日做法。把分组与不分组挑出的做法放回同一天、同一名单、同一档股票上比较。两边均有选择且均有结算才配对。不分组当天没有挑出做法，不记为零。',
              '行业按目前 info.csv 的分类回填，历史换行业会错分，起步数据缺退市股。行业均线要求窗口内每天至少五只，行业或个股缺同期价格则相对涨幅归不明。各项均未经多重比较修正。', '',
              '| 条件 | 对同档随机 2021–22 / 2023起 | 对不分组 2021–22 / 2023起 | 不分组配对日 |', '|---|---:|---:|---:|']
    improved = []
    for key, c in v['conditions'].items():
        base, plain = (c['summary'][k] for k in ('base', 'plain'))
        diff = lambda item: ' / '.join(rules._p(item[h]['excess']) for h in ('early', 'late'))
        lines.append(f"| `{key}` {c['desc']} | {diff(base)} | {diff(plain)} | {plain['early']['days']} / {plain['late']['days']} |")
        if all(plain[h]['excess'] is not None and plain[h]['excess'] > 0 for h in ('early', 'late')):
            improved.append(c['desc'])
    lines += ['', ('两段平均都超过不分组的条件：' + '、'.join(improved) if improved else '七项条件均没有在前后两段都超过不分组') + '。']
    return '\n'.join(lines) + '\n'


def save(states, a, log=print):
    p = Picker(states, a)
    cache = paths.DATA/'automation/regime-walk' if paths.HOME != paths.ROOT and paths.enabled('resource_jobs') else None
    records = walk(p, log, cache=cache)
    v = verdict(p, records, len(states)-1)
    path = paths.REPORTS / '规则.md'
    old = path.read_text(encoding='utf-8').split(SECTION)[0].rstrip() if path.exists() else '# 规则实验'
    from .daily import _write_text
    _write_text(old+'\n\n'+render(v), path)
    _write_text(json.dumps(v, ensure_ascii=False, separators=(',', ':'), allow_nan=False), paths.DATA / CACHE)
    from . import frozen
    spec = frozen.load()
    if spec:
        frozen.write_section(spec)
    return v


def rebuild(f=None, log=print):
    from . import checkup
    start = perf_counter()
    cleanup()
    states, a = build(checkup.load(log) if f is None else f, log)
    v = save(states, a, log)
    log(f'相似日矩阵和逐日前推完成，耗时 {perf_counter()-start:.1f} 秒')
    return v


def cleanup():
    for name in ('regime-stage.npz', 'regime-groups-stage.npz', 'regime.npz'):
        (paths.DATA / name).unlink(missing_ok=True)


def stale(day, dates):
    try:
        cleanup()
        last = json.loads((paths.DATA / CACHE).read_text(encoding='utf-8'))['through']
        return sum(last < d <= str(day) for d in dates) > 5
    except (OSError, ValueError, KeyError, IndexError):
        return True
