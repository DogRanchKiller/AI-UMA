"""规则实验：不同情况下，哪种买法、卖法在历史上待验证。

买法、卖法都取自用户自己的习惯（docs/RETROSPECTIVE.md）：
- 买：当天尾盘（收盘价，涨停股就是排板）、当天盘中碰到涨停就打板（后来炸板的也算买到）、
  次日开盘（竞价）、次日盘中涨停时打板、次日回落 3% 低吸。
- 卖：短线的（不涨停就收盘卖、拿 2 / 3 天）；「默认拿 3 天，还在上升趋势就放长」的；
  「趋势没走完就一直拿」的（出现长上影或放量滞涨、盘中跌破前一天最低价、收盘跌破 5 日 / 10 日线、
  以上见顶信号任一，才卖）。
- 止损 -7% / -10%。无论哪种卖法，收盘涨停都继续拿；最多拿 60 个交易日；跌停封死卖不出，顺延。

情况只用买入那一刻已经知道的信息：信号当天的情绪、次日开盘高低（竞价结果）、连板数。
「待验证」：2019–2022、2023–2026 两段分开看都赚钱，都好过「随便买一只用同样做法」，
每段至少 40 个交易日，全期按天平均的 t 值 ≥ 2；而且按笔平均也赚钱、去掉最好的 5% 交易日两段仍赚钱
（防止靠一两只暴涨股撑起来）。平均都是「按天平均」：先算每天所有信号的平均，
再对天平均，免得某一天几百只信号扎堆（比如 2024-09-30）决定结果。

和体检一样，每个信号单独算一笔，不是账户收益。主力净流出、封单、分时、板块联动没有历史数据，这里检验不了。
"""
from __future__ import annotations

import os
from datetime import datetime

import numpy as np
import pandas as pd

from . import paths, patterns, recap, track, trend

ENTRIES = {'close': '当天尾盘买', 'open': '次日开盘买', 'board': '次日涨停时打板', 'dip': '次日回落 3% 低吸',
           'hit': '当天碰到涨停就打板'}
# 「拿 N 天」从买入后的下一个交易日数起（周一买、拿 2 天 = 周三收盘卖）；体检里的「第 2 天」把买入当天算第 1 天
EXITS = {'weak': '不涨停就收盘卖', 'hold2': '拿 2 天（买入后第 2 个交易日收盘卖）',
         'hold3': '拿 3 天（买入后第 3 个交易日收盘卖）',
         'shadow': '出现长上影或放量滞涨才卖', 'prevlow': '盘中跌破前一天最低价才卖',
         'ma5': '收盘跌破 5 日线才卖', 'ma10': '收盘跌破 10 日线才卖',
         'combo': '破前低、长上影、放量滞涨、破 5 日线任一才卖',
         'ext5': '默认拿 3 天，还在 5 日线上升趋势就放长',
         'ext10': '默认拿 3 天，还在 10 日线上升趋势就放长'}
DEFAULT_DAYS = 3
SHORT = ('weak', 'hold2', 'hold3')     # 其余是「趋势没走完就拿」
STOPS = (-0.07, -0.10)
SETUPS = ['top', 'ladder', 'first', 'pullback', 'breakout']
LIMIT_SETUPS = ('top', 'ladder', 'first')   # 信号日收在涨停价，尾盘买就是排板
# 当天打板：盘中碰到涨停价就按涨停价买，后来炸板的也算买到了。比「只算收盘封住的」更接近实际成交。
HIT_SETUPS = ['hit_first', 'hit_ladder']
TITLES = {'top': '最高板（龙头）', 'ladder': '连板（2 板及以上）', 'first': '首板', 'pullback': '涨停后回调',
          'breakout': '放量突破', 'hit_first': '当天首板打板（昨天没涨停）',
          'hit_ladder': '当天连板打板（昨天涨停）', 'all': '随便买一只'}
KINDS = {'all': '不分情况', 'mood': '当天情绪', 'gap': '次日开盘', 'boards': '连板数', 'sealed': '打板之后'}
INFO_KINDS = ('sealed',)   # 买的时候还不知道，只用来看结果怎么来的，不参与挑做法
COND_ORDER = ['全部', '偏强', '一般', '偏弱', *track.GAP_ORDER, '2板', '3板', '4板及以上', '封住', '炸板']
SPLIT = '2023-01-01'
MIN_DAYS = 40
MIN_T = 2.0
TRIM = 0.05
DIP = 0.97
DIP_THROUGH = .003
VALIDATION_NOTE = ('12 月 6 日按保守口径重算：原来那三条只在每笔成本 0.2%、低吸碰到挂单价就算买到时才通过；'
                   '改成每笔成本 0.3%、低吸要穿价才算买到以后，一条都没通过，成本按 0.5% 算也没有。')
SHADOW = 0.03
SAMPLE_ALL = 0.03
MAX_HOLD = 60
W = MAX_HOLD + 2                   # 信号日、买入日、之后最多 60 天
CURRENT = ('open', 'weak', -0.07)  # 每天记账用的那一种
FWD = ('o', 'l', 'c', 'close_fill', 'close_wait', 'lu_a', 'zt', 'one_word', 'touch', 'open_lu', 'locked', 'below5', 'below10', 'up5', 'up10', 'shadow', 'stall')
RULES_CSV = 'rules.csv'
TREND_CASES = {CURRENT: '默认记账：次日开盘，不涨停收盘卖，止损 7%',
               ('dip', 'weak', -0.07): '偏弱日低吸 3%，不涨停收盘卖，止损 7%',
               ('dip', 'weak', -0.10): '偏弱日低吸 3%，不涨停收盘卖，止损 10%',
               ('dip', 'ext5', -0.07): '偏弱日低吸 3%，默认持有 3 天、5 日线上升趋势延长，止损 7%'}


def prepare(f: pd.DataFrame) -> pd.DataFrame:
    """在 patterns.signals 的结果上加卖出判断要用的列（原地修改并返回）。"""
    f['ma5'] = f.groupby('code', sort=False)['c'].transform(lambda s: s.rolling(5).mean())
    f['below5'] = (f['c'] < f['ma5']).to_numpy(bool)
    f['below10'] = (f['c'] < f['ma10']).to_numpy(bool)
    for n in (5, 10):  # 均线向上
        f[f'up{n}'] = (f[f'ma{n}'] > f.groupby('code', sort=False)[f'ma{n}'].shift()).to_numpy(bool)
    f['shadow'] = ((f['high'] - np.maximum(f['open'], f['close'])) / f['preclose'] >= SHADOW).to_numpy(bool)
    f['stall'] = ((f['volume'] >= f['v5'] * 2) & (f['pct'] < 0.02) & ~f['zt']).to_numpy(bool)
    f['touch'] = f['high'].between(f['lu'] - 1e-3, f['lu'] + 1e-3)
    f['open_lu'] = f['open'] >= f['lu'] - 1e-3
    f['lu_a'] = f['lu'] * f['adj']
    return f


def day_moods(f: pd.DataFrame) -> pd.Series:
    """每天的情绪，和每日复盘同一标准（recap.mood），只是涨停、炸板由日线推算。"""
    from . import regime
    names = regime.known_names_ok(f)
    zt = f['zt'] & names
    touch = f['touch'] & names
    g_code = f.groupby('code', sort=False)
    prev = zt.groupby(f.code, sort=False).shift(fill_value=False) & (g_code['market_day'].diff() == 1) & names
    d = pd.DataFrame({'date': f['date'], 'zt': zt, 'touch': touch})
    g = d.groupby('date')
    n_touch = g['touch'].sum()
    rate = ((n_touch - g['zt'].sum()) / n_touch.where(n_touch > 0)).round(3)
    avg = (f['pct'][prev] * 100).groupby(f['date'][prev]).mean().reindex(rate.index)

    def one(a, r):
        return recap.mood({'y_zt_avg': None if pd.isna(a) else round(float(a), 2), 'zb_rate': None if pd.isna(r) else r})
    return pd.Series([one(a, r) for a, r in zip(avg, rate)], index=rate.index)


def forward(f: pd.DataFrame, rows) -> dict:
    """每个信号行往后 W 天的行情矩阵（信号数 × W）；ok 表示那一天还是同一只股票、有行情。"""
    rows = np.asarray(rows, dtype=np.int64)
    n = len(f)
    pos = rows[:, None] + np.arange(W)
    ok = pos < n
    pos = np.minimum(pos, n - 1)
    code = pd.factorize(f['code'])[0]
    ok &= code[pos] == code[rows][:, None]
    day = f['market_day'].to_numpy()
    M = {'ok': ok, 'next_day': ok[:, 1] & (day[pos[:, 1]] == day[rows] + 1)}
    for k in ('open', 'low', 'preclose', 'adj'):
        M['next_' + k] = f[k].to_numpy()[pos[:, 1]]
    for k in FWD:
        M[k] = f[k].to_numpy()[pos]
    return M


def dip_levels(base, dip=DIP, through=DIP_THROUGH):
    """原始参考价（元）→ 挂单价、穿价（元）及两档整数倍率；支持成批日线。"""
    dip_pct = int(np.floor(dip * 100 + .5))
    cut_permille = int(np.floor((1-through) * 1000 + .5))
    base = np.asarray(base, dtype=float)
    cents = np.where(np.isfinite(base), base, 0.) * 100
    base_c = np.floor(np.nextafter(cents, np.inf) + .5).astype(np.int64)
    price_c = (base_c * dip_pct + 50) // 100
    cut_c = (price_c * cut_permille + 500) // 1000
    price = np.where(np.isfinite(base), price_c / 100, np.nan)
    cut = np.where(np.isfinite(base), cut_c / 100, np.nan)
    return price, cut, dip_pct, cut_permille


def buy(M: dict, entry: str, *, dip=DIP, through=DIP_THROUGH) -> tuple[int, np.ndarray]:
    """返回 (买入在第几天：0 = 信号日，1 = 次日, 复权买入价)；买不到、没触发为 NaN。"""
    if entry == 'close':
        return 0, np.where(M['one_word'][:, 0], np.nan, M['c'][:, 0])  # 一字板排不到
    if entry == 'hit':
        return 0, np.where(M['touch'][:, 0] & ~M['one_word'][:, 0], M['lu_a'][:, 0], np.nan)
    o = M['o'][:, 1]
    if entry == 'open':
        px = np.where(M['open_lu'][:, 1], np.nan, o)                   # 开盘就涨停，买不进
    elif entry == 'board':
        px = np.where(M['touch'][:, 1] & ~M['one_word'][:, 1], M['lu_a'][:, 1], np.nan)
    elif entry == 'dip':
        price, cut, _, _ = dip_levels(M['next_preclose'], dip, through)
        raw = np.where(M['next_open'] < price, M['next_open'], np.where(M['next_low'] <= cut, price, np.nan))
        px = raw * M['next_adj']
    else:
        raise ValueError(entry)
    return 1, np.where(M['next_day'], px, np.nan)


def gap(M: dict) -> np.ndarray:
    return np.where(M['next_day'], np.round(M['o'][:, 1] / M['c'][:, 0] - 1, 12), np.nan)


def sell(M: dict, b0: int, px: np.ndarray, exit: str, stop: float) -> tuple[np.ndarray, np.ndarray]:
    """按卖法逐日往后走（A 股 T+1：买入第二天起才能卖）。返回 (扣成本后的收益, 持有天数)；
    没买到或行情还不够的为 NaN。盘中几个价位同时触发时，按先碰到的（最高的那个）成交，开盘就低于它则按开盘。"""
    N = len(px)
    ret, hold = np.full(N, np.nan), np.full(N, np.nan)
    alive = ~np.isnan(px)
    stop_px = px * (1 + stop)
    for k in range(1, MAX_HOLD + 1):
        t = b0 + k
        alive &= M['ok'][:, t]                     # 后面没有行情了：结果待定
        can = alive & ~M['locked'][:, t]           # 跌停封死卖不出，顺延
        o, l, c = M['o'][:, t], M['l'][:, t], M['c'][:, t]
        level = np.where(l <= stop_px * (1 + 1e-9), stop_px, -np.inf)   # 恰好碰到止损价也算（浮点误差）
        if exit in ('prevlow', 'combo'):
            prev_low = M['l'][:, t - 1]
            level = np.maximum(level, np.where(l < prev_low * (1 - 1e-6), prev_low, -np.inf))
        intraday = can & (level > -np.inf)
        last = k == MAX_HOLD
        rest = alive & ~intraday & (~M['zt'][:, t] | last)   # 收盘涨停就继续拿
        if exit == 'weak':
            at_close = rest
        elif exit in ('hold2', 'hold3'):
            at_close = rest & (k >= int(exit[-1]) or last)
        elif exit in ('ma5', 'ma10'):
            at_close = rest & (M['below' + exit[2:]][:, t] | last)
        elif exit == 'prevlow':
            at_close = rest & last
        elif exit == 'shadow':
            at_close = rest & (M['shadow'][:, t] | M['stall'][:, t] | last)
        elif exit == 'combo':
            at_close = rest & (M['shadow'][:, t] | M['stall'][:, t] | M['below5'][:, t] | last)
        elif exit in ('ext5', 'ext10'):
            # 头 2 天只在见顶信号时卖；第 3 天起，趋势还在（站在均线上、均线向上、比买价高）才继续拿
            n = exit[3:]
            trend = ~M['below' + n][:, t] & M['up' + n][:, t] & (c > px)
            at_close = rest & (M['shadow'][:, t] | M['stall'][:, t] | last | ((k >= DEFAULT_DAYS) & ~trend))
        else:
            raise ValueError(exit)
        price = np.where(intraday, np.minimum(o, level), M['close_fill'][:, t])
        done = intraday | at_close
        ret[done] = price[done] / px[done] - 1 - patterns.COST
        hold[done] = k + np.where(at_close[done], M['close_wait'][done, t], 0)
        alive &= ~done
        if not alive.any():
            break
    return ret, hold


def _aggregate(base: pd.DataFrame, px, ret, hold, kinds) -> pd.DataFrame:
    d = base.assign(trig=~np.isnan(px), ret=ret, hold=hold, win=ret > 0)
    random_days = d[d['setup'] == 'all'].groupby(['half', 'date'])['ret'].mean()
    out = []
    for kind in kinds:
        x = d.assign(cond='全部') if kind == 'all' else d.drop(columns='cond', errors='ignore').rename(columns={kind: 'cond'})
        x = x[x['cond'] != '']
        keys = ['setup', 'cond']
        s = x.groupby(keys).agg(signals=('trig', 'size'), trig=('trig', 'mean'))
        tr = x[x['ret'].notna()]
        s = s.join(tr.groupby(keys).agg(n=('ret', 'size'), trade_mean=('ret', 'mean'), win=('win', 'mean'),
                                        hold=('hold', 'mean')))
        daily = tr.groupby(keys + ['half', 'date'])['ret'].mean()
        # 无连板数/事后封板分组的随机样本，用「全部」按信号日期匹配。
        pairs = daily.rename('own').reset_index()
        if kind in ('boards', 'sealed'):
            pairs = pairs.join(random_days.rename('base'), on=['half', 'date'])
        else:
            by_date = ['cond', 'half', 'date']
            ref = pairs[pairs['setup'] == 'all'].set_index(by_date)['own']
            pairs = pairs.join(ref.rename('base'), on=by_date)
        paired = pairs.dropna(subset=['base']).groupby(keys + ['half']).agg(
            paired=('own', 'mean'), base=('base', 'mean'), days=('base', 'size')).unstack('half')
        for half in ('early', 'late'):
            for col in ('paired', 'base'):
                s[col + '_' + half] = paired.get((col, half), np.nan)
            s['paired_' + half + '_days'] = paired.get(('days', half), 0)
        s['base_mean'] = pairs.groupby(keys)['base'].mean()
        full = daily.groupby(level=[0, 1]).agg(['mean', 'std', 'size'])
        s['mean'], s['days'] = full['mean'], full['size']
        s['t'] = full['mean'] / (full['std'] / np.sqrt(full['size']))
        s['se'] = full['std'] / np.sqrt(full['size'])
        s['pair_diff'] = (pairs['own'] - pairs['base']).groupby([pairs[k] for k in keys]).mean()
        halves = daily.groupby(level=[0, 1, 2]).agg(['mean', 'size'])
        m = halves['mean'].unstack('half').reindex(columns=['early', 'late'])
        n = halves['size'].unstack('half').reindex(columns=['early', 'late'])
        s['early'], s['late'] = m['early'], m['late']
        s['early_days'], s['late_days'] = n['early'].fillna(0), n['late'].fillna(0)
        # 去掉最好的 5% 的交易日再算：防止整段结果靠一两只暴涨股撑着
        top = daily.groupby(level=[0, 1, 2]).rank(ascending=False, pct=True) <= TRIM
        trim = daily[~top].groupby(level=[0, 1, 2]).mean().unstack('half').reindex(columns=['early', 'late'])
        s['early_trim'], s['late_trim'] = trim['early'], trim['late']
        out.append(s.reset_index().assign(kind=kind))
    return pd.concat(out, ignore_index=True)


def _judge(res: pd.DataFrame) -> pd.DataFrame:
    for col in ('n', 'days', 'early_days', 'late_days', 'paired_early_days', 'paired_late_days'):
        res[col] = res[col].fillna(0).astype(int)
    res['score'] = res[['early', 'late']].min(axis=1)
    queue = (res['entry'] == 'close') & res['setup'].isin(LIMIT_SETUPS)
    res['sure'] = ~(res['entry'].isin(['board', 'hit']) | queue)
    close = res['entry'].eq('close')
    # 按最终竞价涨幅分组、再按同一个开盘价买：开盘买要在竞价前挂单，看到档位再买做不到（见 render 里的说明），只作事后对照
    gap_open = res['kind'].eq('gap') & res['entry'].eq('open')
    res['why'] = np.select([queue, close, gap_open], ['尾盘排板，成交没保证，只作对照', '收盘后才确认，只作事后对照',
                                                     '按最终开盘高低分组又按开盘价买，只作事后对照'], '')
    res['positive'] = ((res['early'] > 0) & (res['late'] > 0) & (res['early_days'] >= MIN_DAYS)
                       & (res['late_days'] >= MIN_DAYS) & (res['t'] >= MIN_T) & (res['trade_mean'] > 0)
                       & (res['early_trim'] > 0) & (res['late_trim'] > 0))
    res['stable'] = (res['positive'] & ~close & ~gap_open & (res['setup'] != 'all') & ~res['kind'].isin(INFO_KINDS)
                     & (res['paired_early_days'] >= MIN_DAYS) & (res['paired_late_days'] >= MIN_DAYS)
                     & (res['paired_early'] > res['base_early']) & (res['paired_late'] > res['base_late']))
    for col in ('score', 'mean', 'early', 'late', 'early_trim', 'late_trim', 'trade_mean', 'win', 'trig',
                'paired_early', 'paired_late', 'base_early', 'base_late', 'base_mean'):
        res[col] = (res[col] * 100).round(2)
    res['hold'], res['t'] = res['hold'].round(1), res['t'].round(2)
    cols = ['setup', 'kind', 'cond', 'entry', 'exit', 'stop', 'stable', 'why', 'sure', 'positive', 'score', 'early', 'late',
            'paired_early', 'paired_late', 'paired_early_days', 'paired_late_days',
            'base_early', 'base_late', 'mean', 'base_mean', 't', 'trade_mean', 'early_trim', 'late_trim', 'win', 'hold', 'trig', 'n', 'days',
            'early_days', 'late_days', 'signals']
    return res[cols]


def run(f: pd.DataFrame, log=print, seed: int = 0, *, costs=None) -> pd.DataFrame:
    """f：patterns.signals 之后的历史全量表。返回每个 名单 × 情况 × 买法 × 卖法 × 止损 一行。"""
    prepare(f)
    from . import regime
    ok = (f.n >= patterns.MIN_BARS) & regime.known_names_ok(f)
    moods = day_moods(f)
    g = f.groupby('code', sort=False)
    prev_zt = g['zt'].shift(fill_value=False).to_numpy(bool)
    prev_boards = g['boards'].shift(fill_value=0).to_numpy()
    hit = (ok & f['touch'] & ~f['one_word']).to_numpy(bool)
    masks = regime.setup_masks(f, ok) | {'hit_first': hit & ~prev_zt, 'hit_ladder': hit & prev_zt}
    rng = np.random.default_rng(seed)
    rows, setup = [], []
    for key, mask in masks.items():
        r = np.flatnonzero(mask)
        rows.append(r)
        setup += [key] * len(r)
    pool = np.flatnonzero(ok)
    r = np.sort(rng.choice(pool, int(len(pool) * SAMPLE_ALL), replace=False))
    rows.append(r)
    setup += ['all'] * len(r)
    rows, setup = np.concatenate(rows), np.array(setup)
    M = forward(f, rows)
    date = pd.Series(f['date'].to_numpy()[rows])
    is_hit = np.isin(setup, HIT_SETUPS)
    # 盘中打板时当天情绪还不知道，用前一天的
    bd = np.where(setup == 'hit_ladder', prev_boards[rows] + 1, f['boards'].to_numpy()[rows])
    base = pd.DataFrame({'setup': setup, 'date': date.to_numpy(), 'half': np.where(date < SPLIT, 'early', 'late'),
                         'mood': date.map(moods).fillna('不明'), 'gap': track.gap_labels(gap(M)),
                         'boards': [('4板及以上' if b >= 4 else f'{b}板') if s in ('ladder', 'hit_ladder') else ''
                                    for s, b in zip(setup, bd)],
                         'sealed': np.where(is_hit, np.where(f['zt'].to_numpy(bool)[rows], '封住', '炸板'), '')})
    parts = []
    for entry in ENTRIES:
        sel = (is_hit | (setup == 'all')) if entry == 'hit' else ~is_hit
        sample = base[sel]
        if entry == 'hit':
            sample = sample.assign(mood=sample['date'].map(moods.shift()).fillna('不明'))
        b0, px = buy(M, entry)
        px = np.where(sel, px, np.nan)
        kinds = (['all', 'mood', 'boards'] + (['gap'] if b0 == 1 else [])  # 尾盘买的时候还不知道次日开盘
                 + (['sealed'] if entry == 'hit' else []))
        for exit in EXITS:
            for stop in STOPS:
                if (entry, exit, stop) == CURRENT:
                    ledger = patterns.outcomes(f, rows[sel])
                    ret, hold = ledger['rule'].to_numpy(), ledger['hold'].to_numpy()
                else:
                    ret, hold = sell(M, b0, px, exit, stop)
                    ret, hold = ret[sel], hold[sel]
                parts.append(_aggregate(sample, px[sel], ret, hold, kinds)
                             .assign(entry=entry, exit=exit, stop=stop))
        log(f'  {ENTRIES[entry]}：算完 {len(EXITS) * len(STOPS)} 种卖法')
    raw = pd.concat(parts, ignore_index=True)
    if costs is not None:
        for rate in (patterns.COST, .005, .01):
            part = raw.copy()
            delta = rate - patterns.COST
            for field in ('mean', 'early', 'late', 'early_trim', 'late_trim', 'trade_mean', 'base_mean',
                          'paired_early', 'paired_late', 'base_early', 'base_late'):
                part[field] -= delta
            part['t'] = part['mean'] / part['se']
            # 先在未舍入的统计量上走原判定。成本为常数，成交集合、标准误、同日差都不变。
            costs.append(_judge(part)[['setup','kind','cond','entry','exit','stop','stable','mean']]
                         .assign(cost=rate, excess=raw.pair_diff * 100))
    result = _judge(raw)
    if costs is not None:
        result['cost05_pass'] = costs[1].stable.to_numpy()
        result['pair_diff'] = raw.pair_diff.to_numpy() * 100
    return result


def cost_table(costs):
    frame = pd.concat(costs, ignore_index=True)
    keys = ['setup', 'kind', 'cond', 'entry', 'exit', 'stop']
    original = frame[(frame.cost == patterns.COST) & frame.stable]
    prior = frame[(frame.cost == patterns.COST) & (frame.setup=='pullback') & (frame.kind=='mood') & (frame.cond=='偏弱') & (frame.entry=='dip') &
                  ((frame.exit=='weak') | ((frame.exit=='ext5') & (frame.stop==-.07)))]
    selected = frame.merge(pd.concat([prior[keys], original[keys]]).drop_duplicates(), on=keys)
    fixed = frame[(frame.kind == 'all') & frame.setup.isin(SETUPS) & (frame.entry == CURRENT[0]) &
                  (frame.exit == CURRENT[1]) & (frame.stop == CURRENT[2])]
    lines = ['## 成交成本敏感性', '', '同一批已成交交易，每笔和随机对照同时扣同一档成本。平均收益按天等权，差值只取同日配对。每档按原规则重新判定。', '',
             VALIDATION_NOTE, '', '| 每笔成本 | 原三条通过数 | 全部通过数 |', '|---|---:|---:|']
    for rate, group in frame.groupby('cost'):
        lines.append(f'| {rate:.1%} | {group.merge(prior[keys],on=keys).stable.sum()} / {len(prior)} | {group.stable.sum()} |')
    lines += ['', '| 名单及条件 / 做法 | 成本 | 平均收益 | 相对随机 | 待验证 |', '|---|---:|---:|---:|---|']
    for r in pd.concat([fixed, selected]).sort_values(keys + ['cost']).itertuples():
        lines.append(f'| {TITLES[r.setup]}·{r.cond}，{ENTRIES[r.entry]}，{EXITS[r.exit]}，止损 {abs(r.stop):.0%} | {r.cost:.1%} | {_p(r.mean)} | {_p(r.excess)} | {"是" if r.stable else "否"} |')
    return '\n'.join(lines) + '\n'


def _p(v) -> str:
    return '—' if v is None or pd.isna(v) else f'{v:+.2f}%'


def _trend_pairs(sample: pd.DataFrame) -> pd.DataFrame:
    """同走势、同日两边均已结算才配对。收益按日等权；样本数、赚钱比例按配对日内的笔数。"""
    trades = sample.dropna(subset=['ret'])
    keys = ['order', 'date']
    daily = trades.groupby(['list', *keys]).agg(own=('ret', 'mean'), n=('ret', 'size'), wins=('win', 'sum')).reset_index()
    ref = daily[daily['list'] == 'all'][[*keys, 'own']].rename(columns={'own': 'base'})
    pairs = daily[daily['list'] != 'all'].merge(ref, on=keys)
    pairs['half'] = np.where(pairs['date'] < SPLIT, 'early', 'late')
    groups = pairs.groupby(['list', 'order', 'half'])
    stats = groups.agg(own=('own', 'mean'), base=('base', 'mean'), days=('date', 'size'), n=('n', 'sum'), wins=('wins', 'sum'))
    index = pd.MultiIndex.from_product([SETUPS, trend.ORDERS, ['early', 'late']], names=stats.index.names)
    stats = stats.reindex(index)
    stats['win'] = (100 * stats.pop('wins') / stats['n']).round(2)
    stats[['own', 'base']] = (100 * stats[['own', 'base']]).round(2)
    stats[['days', 'n']] = stats[['days', 'n']].fillna(0).astype(int)
    return stats.reset_index()


def trend_study(f: pd.DataFrame, ledger: pd.DataFrame) -> pd.DataFrame:
    """f 已经由规则实验 prepare；ledger 为同次体检的五张名单和随机对照，含信号行号。"""
    rows = ledger['row'].to_numpy()
    ma20 = f.groupby('code', sort=False)['c'].transform(lambda s: s.rolling(20).mean())
    sample = ledger[['list', 'date']].assign(order=trend.order(f['ma5'].to_numpy()[rows], f['ma10'].to_numpy()[rows],
                                                               ma20.to_numpy()[rows]), ret=ledger['rule'])
    weak = sample['date'].map(day_moods(f)).eq('偏弱').to_numpy()
    matrix = forward(f, rows[weak])
    offset, px = buy(matrix, 'dip')
    parts = []
    for entry, exit, stop in TREND_CASES:
        part = sample
        if entry == 'dip':
            ret, _ = sell(matrix, offset, px, exit, stop)
            part = sample[weak].assign(ret=ret)
        stats = _trend_pairs(part.assign(win=part['ret'] > 0))
        parts.append(stats.assign(entry=entry, exit=exit, stop=stop))
    return pd.concat(parts, ignore_index=True)


def render_trends(study: pd.DataFrame) -> str:
    lines = ['## 按走势分', '', '用信号日收盘已经知道的均线分组：5 日 > 10 日 > 20 日为多头，'
             '5 日 < 10 日 < 20 日为空头，其余为缠绕。默认记账不分情绪；另三种只看偏弱日，'
             '它们原本通过的是回调名单，这里把同样做法放到五张名单上比较。', '',
             '每段只取名单与同走势的随机样本都有已结算交易的信号日。收益先算日均再平均；笔数、赚钱比例也只取配对日。'
             f'任一段不足 {MIN_DAYS} 个配对日就标「样本不够」。这是历史统计，不是买入信号；多分一种情况也多一次碰巧的机会。', '']
    for case, title in TREND_CASES.items():
        entry, exit, stop = case
        section = study[(study['entry'] == entry) & (study['exit'] == exit) & (study['stop'] == stop)]
        lines += [f'### {title}', '', '| 名单 | 走势 | 2019–22 名单 / 对照 | 2023–26 名单 / 对照 | 配对日（早 / 晚） | 已结算笔（早 / 晚） | 赚钱比例（早 / 晚） | 样本 |',
                  '|---|---|---|---|---|---|---|---|']
        for (setup, order), halves in section.groupby(['list', 'order'], sort=False):
            a, b = halves.set_index('half').loc[['early', 'late']].itertuples()
            label = '样本不够' if min(a.days, b.days) < MIN_DAYS else '两段均够'
            win = ' / '.join('—' if pd.isna(x) else f'{x:.1f}%' for x in (a.win, b.win))
            lines.append(f'| {TITLES[setup]} | {order} | {_p(a.own)} / {_p(a.base)} | {_p(b.own)} / {_p(b.base)} '
                         f'| {a.days} / {b.days} | {a.n} / {b.n} | {win} | {label} |')
        lines.append('')
    return '\n'.join(lines) + '\n'


def name(r) -> str:
    star = '' if r['sure'] else '＊'   # 按涨停价成交：排不到的往往是封得最死、后来最好的那些
    return f"{ENTRIES[r['entry']]}{star}，{EXITS[r['exit']]}，止损 {abs(r['stop']) * 100:.0f}%"


def best(res: pd.DataFrame, setup: str, kind: str, cond: str, k: int = 3, sure: bool = True) -> pd.DataFrame:
    """待验证的做法，按两段里较差那段排序。sure：只要成交有保证的（不按涨停价买）。"""
    part = res[(res['setup'] == setup) & (res['kind'] == kind) & (res['cond'] == cond) & res['stable']
               & (res['sure'] == sure)]
    return part.sort_values('score', ascending=False).head(k)


def describe(r) -> str:
    """只在同一批信号日比较名单和对照。"""
    return (f"{name(r)}：同日配对，2019–22 {_p(r['paired_early'])}、2023–26 {_p(r['paired_late'])}"
            f"（随机对照 {_p(r['base_early'])} / {_p(r['base_late'])}），"
            f"赚钱 {r['win']:.0f}%，平均拿 {r['hold']:.1f} 天")


def _cond_title(kind: str, cond: str, setup: str = '') -> str:
    if kind == 'all':
        return '不分情况'
    return f"{'前一天情绪' if kind == 'mood' and setup in HIT_SETUPS else KINDS[kind]}{cond}"


def _row(r) -> str:
    return (f"| {_cond_title(r['kind'], r['cond'], r['setup'])} | {name(r)} | {_p(r['paired_early'])} | {_p(r['paired_late'])} "
            f"| {_p(r['base_early'])} / {_p(r['base_late'])} | {r['win']:.0f}% | {r['hold']:.1f} "
            f"| {r['trig']:.0f}% | {r['n']}（{r['days']}天） |")


HEADER = ['| 情况 | 做法 | 配对日 2019–22 | 配对日 2023–26 | 同日随机对照 | 赚钱比例 | 平均拿几天 | 模拟买到比例 | 笔数（天数） |',
          '|---|---|---|---|---|---|---|---|---|']


def _sealed(part: pd.DataFrame, top: pd.DataFrame) -> list[str]:
    """不分情况结果最好的那种做法（没有就用每天记账那种卖法），按打板后封住 / 炸板拆开。"""
    if len(top):
        r = top.iloc[0]
        rule = (r['entry'], r['exit'], r['stop'])
    else:
        rule = ('hit', CURRENT[1], CURRENT[2])
    rows = part[(part['kind'] == 'sealed') & (part['entry'] == rule[0]) & (part['exit'] == rule[1])
                & (part['stop'] == rule[2])]
    if rows.empty:
        return ['没有数据。']
    return [*HEADER, *[_row(r) for _, r in rows.sort_values('cond', key=lambda c: c.map(COND_ORDER.index)).iterrows()]]


def render(res: pd.DataFrame, span: tuple[str, str], generated: datetime, top: int = 3) -> str:
    # 只作对照、不参与筛选的：尾盘买（收盘后才确认）、事后按封住/炸开分组、按最终开盘高低分组又按开盘价买。
    # 旧的 rules.csv 是按以前的判定算的，这里展示时把对照行的「待验证」去掉，首段和下面的表口径一致
    is_control = (res['entry'].eq('close') | res['kind'].isin(INFO_KINDS)
                  | (res['kind'].eq('gap') & res['entry'].eq('open')))
    res = res.assign(stable=res['stable'].astype(bool) & ~is_control)
    tested = res[res['setup'] != 'all']
    control = is_control[tested.index]
    screened, passed = int((~control).sum()), int(tested['stable'].sum())
    sample = tested[~control]
    ideal = sample[~sample['sure']]
    short = sample[['early_days', 'late_days', 'paired_early_days', 'paired_late_days']].min(axis=1) < MIN_DAYS
    verdict = (f'结论：一共算了 {len(tested)} 个组合，其中 {int(control.sum())} 个只作对照（尾盘买、事后分组），'
               f'进入筛选的 {screened} 个里 {passed} 个达到「待验证」。'
               + ('名单只用于缩小范围，不是买入理由。' if not passed else '通过历史初筛不是买入理由。'))
    L = ['# 规则实验：哪些做法通过了历史初筛', '',
         f'数据：{span[0]} 到 {span[1]} 的日线。生成于 {generated:%Y-%m-%d %H:%M}。', '',
         verdict, '',
         f'不依赖排板的 {screened - len(ideal)} 个，达标 {passed - int(ideal["stable"].sum())} 个；'
         f'假设触板能成交的 {len(ideal)} 个，达标 {int(ideal["stable"].sum())} 个。'
         f'两类中共有 {int(short.sum())} 个至少一段结算日或配对日不足 {MIN_DAYS} 天，证据不足。', '',
         '冻结观察和历史初筛是两回事。' + VALIDATION_NOTE, '',
         '## 怎么算的', '',
         '- 买法：' + '；'.join(ENTRIES.values()) + '。尾盘买按收盘集合竞价的收盘价估算。回调、突破和当天情绪要等收盘才确认；尾盘排板也不保证成交。所有尾盘组合只作事后对照，不参与筛选。次日停牌的不买；'
         '当天打板 = 当天盘中碰到涨停价就按涨停价买，后来炸板的也算买到（只用于「当天首板 / 连板打板」两节）；'
         '次日打板 = 次日盘中碰到涨停价就按涨停价买，'
          '没碰到不买。低吸挂价为次日交易所参考昨收的 97%，穿价为挂价的 99.7%，逐步四舍五入到分。开盘低于挂价按开盘价；否则最低价不高于穿价才按挂价计。日线无法确定触板和开板先后，打板仍按理想排队成交估算。',
         '- 卖法：' + '；'.join(EXITS.values()) + '。前三种是 1–3 天的短线。'
         '「拿 N 天」从买入后的下一个交易日数起，周一买、拿 2 天就是周三收盘卖（体检里的「第 2 天」把买入当天算第 1 天，是周二）。'
         '「默认拿 3 天、上升趋势就放长」：买入后头 2 个交易日只在长上影、放量滞涨或止损时卖；第 3 个交易日起只要收盘还站在均线上、'
         '均线向上、价格高于买入价就继续拿，否则当天收盘卖。其余几种是「上涨趋势没走完就一直拿」，'
          f'只在出现见顶信号时卖。长上影 = 上影线长度至少为昨收的 {SHADOW:.0%}；放量滞涨 = 量是前 5 日均量 2 倍以上、涨不到 2%、没涨停。',
         f'- 止损 -7% 和 -10% 各算一遍。未触发盘中卖出时，收盘涨停就继续拿；买入后第 {MAX_HOLD} 个交易日到期卖，'
         f'每天记账那种做法是第 {patterns.MAX_HOLD} 个交易日到期卖。收盘卖按收盘集合竞价的收盘价算。'
         '「收盘没封涨停就卖」「收盘破均线」「放量滞涨」这类要看收盘才确认的卖法，按同一个收盘价成交是事后判定的理想成交，'
         '实盘只能在确认后的下一个可成交时点卖。'
         '一字跌停或收盘封在跌停价时收盘卖不出，等以后第一个开盘高于跌停价的交易日按开盘价卖；没有后续行情就留空。每笔扣 0.3% 成本。',
         '- 情况只用买入那一刻已经知道的：信号当天的情绪（偏强 / 一般 / 偏弱，和每天复盘同一标准，历史上由日线推算涨停和炸板）；'
         '次日开盘高低（竞价结果，只用于次日买的做法）；连板数。当天打板的用前一天的情绪（盘中还不知道当天收盘的情绪）。'
         '例外是「次日开盘买」按开盘高低分的组：开盘买要在竞价前挂单，按最终竞价涨幅分组只是事后归组，'
         '看到高开再按同一个开盘价买是做不到的。',
         '- 收益按信号日等权。分组表里的两段收益与随机对照仅取双方都有已结算交易的同一天。赚钱比例、持有天数和笔数仍统计全部已结算交易。'
          '当天打板的对照也用前一天情绪、当天碰板才买。',
         f'- 「待验证」：2019–2022 和 2023–2026 两段分开看都赚钱，两段都好过「随便买一只用同样做法」，'
          f'每段结算日、同日配对日各至少 {MIN_DAYS} 天，全期 t 值 ≥ {MIN_T:.0f}（检验名单日均收益与零的差，不检验相对对照的优势）；'
         f'按笔平均也赚钱；去掉最好的 {TRIM * 100:.0f}% 的交易日以后两段仍然赚钱（不是靠一两只暴涨股撑起来的）。'
         '两段按信号日期切：2022 年最后几天的信号要到 2023 年才卖出，所以这不是「只用当时已经知道的结果往前推」；'
         '那种前推在「相似日」一节和冻结后的逐日记账里另做。',
         '- 不同组合共用许多股票和交易日，持仓时间也会重叠。没有对多次筛选做统计校正，两段历史都参与了筛选，仍需用事前固定的规则跟踪新数据。', '',
         '## 这里检验不了的', '',
         '- 主力净流出就卖：本实验没有足够的同口径全期资金数据。现有存档的覆盖与来源见「历史」。',
         '- 封单大小、分时走势、板块联动：部分日期已有封单和分钟采样，不覆盖本实验全期，不能据此推断成交顺序。',
         '- 按涨停价成交的做法（尾盘排板、当天 / 次日打板，标 ＊）单独列：历史日线只知道收在涨停价，不知道你能不能排到。'
         '实际排不到的往往是封得最死、后来走得最好的，排到的往往是要开板的，所以这类结果偏乐观，不和别的混在一起排。',
         '- 每个信号单独算一笔，不是账户收益；同一天信号很多时实际只能买几只。', '']
    for setup in SETUPS + HIT_SETUPS:
        part = res[res['setup'] == setup]
        cur = part[(part['kind'] == 'all') & (part['entry'] == CURRENT[0]) & (part['exit'] == CURRENT[1])
                   & (part['stop'] == CURRENT[2])]
        L += [f'## {TITLES[setup]}', '']
        if len(cur):
            c = cur.iloc[0]
            L += [f"每天记账用的那一种（次日开盘买，不涨停就收盘卖，止损 7%，买入后第 10 个交易日到期）：2019–22 {_p(c['early'])}，"
                  f"2023–26 {_p(c['late'])}。", '']
        candidates = part[part['stable']]
        if candidates.empty:
            L.append('没有待验证的做法。')
        for sure, label in ((True, '不依赖排板'), (False, '假设触板能成交（＊，排队成交没保证）')):
            groups = candidates[candidates['sure'] == sure].groupby(['kind', 'cond'], sort=False)
            if not groups.ngroups:
                continue
            L += [label + '：', '', *HEADER]
            for (kind, cond), _ in groups:
                L += [_row(r) for _, r in best(part, setup, kind, cond, top, sure=sure).iterrows()]
            L.append('')
        if setup in HIT_SETUPS:
            whole = part[part['kind'] == 'all'].sort_values('score', ascending=False)
            sealed = part[(part['kind'] == 'sealed') & (part['entry'] == 'hit') & (part['exit'] == CURRENT[1])
                          & (part['stop'] == CURRENT[2])].set_index('cond')['n']
            if len(whole):
                L += ['', f'事后对照（按两段中较低收益排序的首项，假设排到板）：{describe(whole.iloc[0])}。']
            if sealed.sum():
                L.append(f"打板以后炸板的占 {sealed.get('炸板', 0) / sealed.sum() * 100:.0f}%。")
            L += ['', '打板以后封住和炸板分开看（买的时候不知道，只用来看结果是怎么来的）：', '']
            L += _sealed(part, whole.head(1))
        L.append('')
    alone = res[(res['setup'] == 'all') & res['positive']].sort_values('score', ascending=False).head(5)
    L += ['## 随机对照本身的表现', '']
    if alone.empty:
        L += ['没有随机对照达到收益和样本门槛。仅凭这一点不能判断名单有没有优势。', '']
    else:
        L += ['以下随机样本在两段历史中均为正收益，最多列 5 项。不能据此判断收益来自行情还是名单。', '',
              '| 情况 | 做法 | 2019–22 | 2023–26 | 结算天数 |', '|---|---|---|---|---|']
        for _, r in alone.iterrows():
            L.append(f"| {_cond_title(r['kind'], r['cond'])} | {name(r)} | {_p(r['early'])} | {_p(r['late'])} | {r['days']} |")
        L.append('')
    return '\n'.join(L) + '\n'


def save(res: pd.DataFrame, span: tuple[str, str], log=print, *, study: pd.DataFrame | None = None) -> str:
    paths.DATA.mkdir(parents=True, exist_ok=True)
    tmp = paths.DATA / (RULES_CSV + '.tmp')
    res.to_csv(tmp, index=False, encoding='utf-8-sig')
    os.replace(tmp, paths.DATA / RULES_CSV)
    text = render(res, span, datetime.now())
    if study is not None:
        tmp = paths.DATA / 'rules_trend.csv.tmp'
        study.to_csv(tmp, index=False, encoding='utf-8-sig')
        os.replace(tmp, paths.DATA / 'rules_trend.csv')
        text += '\n' + render_trends(study)
    paths.REPORTS.mkdir(parents=True, exist_ok=True)
    (paths.REPORTS / '规则.md').write_text(text, encoding='utf-8')
    log(f"规则实验完成：待验证 {int(res['stable'].sum())} 个。{VALIDATION_NOTE} 见 {paths.REPORTS / '规则.md'}")
    return text


def load(path=None) -> pd.DataFrame | None:
    path = path or paths.DATA / RULES_CSV
    if not os.path.exists(path):
        return None
    return pd.read_csv(path, encoding='utf-8-sig', dtype={'cond': str})
