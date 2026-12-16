"""用已核对的历史归档计算月末横截面，信号与未来结果分开保存。"""
from __future__ import annotations

import hashlib

import numpy as np
import pandas as pd

from . import paths
from .archive_identity import END, RELEASE_SHA256, _listing
from .lab.archives import industries


ROOT = paths.DATA / 'research' / 'factor-study'
SOURCE = ROOT.parent / 'long-audit' / 'identity'
FACTORS = {
    'reverse5': ('短期反转', '过去 5 个交易日复权收益取负'),
    'reverse20': ('月度反转', '过去 20 个交易日复权收益取负'),
    'momentum': ('中期动量', '20 日前复权收盘除以 120 日前收盘减一'),
    'vol60': ('低波动', '60 日日收益样本标准差取负'),
    'down60': ('低下行波动', '60 日负收益平方均值开方取负，非负日贡献零'),
    'range20': ('低振幅', '20 日均值，日内高低价差除以昨收后取负'),
    'high60': ('接近高点', '复权收盘除以 60 日最高复权收盘'),
    'slope20': ('趋势斜率', '20 日复权收盘对时间的回归斜率除以当日复权收盘'),
    'fit20': ('趋势拟合度', '20 日复权收盘对时间的一元回归 R²，不区分方向'),
    'wick': ('短上影', '当日上影长度占振幅比例取负，零振幅留空'),
    'clv': ('收盘位置', '当日收盘减最低价，再除以振幅，零振幅留空'),
    'overnight': ('低隔夜涨幅', '20 日开盘相对昨收涨幅均值取负'),
    'intraday': ('日内强度', '20 日收盘相对开盘涨幅均值'),
    'turn20': ('低换手', '过去 20 日平均换手率取负'),
    'turn_cv': ('换手平稳', '60 日换手率标准差除以均值后取负'),
    'burst': ('成交放大', '当日成交额除以前 20 日均额'),
    'impact': ('非流动性', '20 日平均绝对收益除以当日成交亿元，逐日求比后平均'),
    'size': ('小流通规模', '流通市值估算值取负，按成交股数、换手率和收盘价推算'),
    'rsv20': ('20 日区间位置', '当日复权收盘在 20 日复权最高价与最低价之间的位置'),
    'pv20': ('量价相关', '20 日复权收盘与成交股数加一取对数的相关系数'),
    'body': ('实体方向', '收盘减开盘除以高低价差加 0.001，一字日留空'),
    'alpha101_2': ('量价背离两日', '两日对数量变化与日内收益各取主板非 ST 截面秩，求近六日相关后取负'),
    'alpha191_1': ('量价背离一日', '一日对数量变化与日内收益各取主板非 ST 截面秩，求近六日相关后取负'),
    'defensive': ('低波低换手', '低波动与低换手在同日的百分位等权'),
}


def read_market():
    import pyarrow.parquet as pq

    file = SOURCE / 'daily_bs.parquet'
    with file.open('rb') as f:
        if hashlib.file_digest(f, 'sha256').hexdigest() != RELEASE_SHA256:
            raise ValueError('GitHub 日线归档校验不符')
    listing = _listing(SOURCE / 'meta.csv')
    fields = ['date', 'code', 'open', 'high', 'low', 'close', 'preclose', 'volume', 'amount', 'turn', 'isST']
    raw = pq.read_table(file, columns=fields, filters=[('tradestatus', '=', 1), ('date', '<=', END)]).to_pandas()
    raw = raw[raw.code.isin(listing)].copy()
    raw['code'] = raw.code.str.replace('.', '', regex=False)
    listed = {code.replace('.', ''): bounds for code, bounds in listing.items()}
    if (raw.duplicated(['code', 'date']).any() or not raw.isST.isin([0, 1]).all()
            or not (raw[fields[2:9]] > 0).all().all() or (raw.high < raw[['open','close']].max(axis=1)).any()
            or (raw.low > raw[['open','close']].min(axis=1)).any()):
        raise ValueError('日线股票日、身份或价量无效')
    days = pd.Index(sorted(raw.date.unique()))
    codes = pd.Index(sorted(raw.code.unique()))
    i, j = days.get_indexer(raw.date), codes.get_indexer(raw.code)
    market = {}
    for key in fields[2:]:
        a = np.full((len(days), len(codes)), np.nan)
        a[i, j] = raw[key]
        market[key] = pd.DataFrame(a, index=days, columns=codes)
    return market, pd.DataFrame.from_dict(listed, orient='index', columns=['ipo','out']).loc[codes]


def observations(m, rows):
    """按市场日历滚动，缺失日不跨过。复权指数只依赖当日及过去的收盘和昨收。"""
    c, o, h, l, pre = (m[key] for key in ('close', 'open', 'high', 'low', 'preclose'))
    cash, turn = m['amount'], m['turn'].where(m['turn'] > 0)
    r = c / pre - 1
    px = (1 + r).cumprod()
    width = (h - l).where(h > l)
    values = {}
    def keep(name, frame):
        values[name] = frame.iloc[rows].to_numpy().ravel()
    keep('reverse5', 1 - px / px.shift(5))
    keep('reverse20', 1 - px / px.shift(20))
    keep('momentum', px.shift(20) / px.shift(120) - 1)
    keep('vol60', -r.rolling(60).std())
    keep('down60', -np.sqrt(r.clip(upper=0).pow(2).rolling(60).mean()))
    keep('range20', -((h - l) / pre).rolling(20).mean())
    keep('high60', px / px.rolling(60).max())
    lo = (px * l / c).rolling(20).min()
    rng = (px * h / c).rolling(20).max() - lo
    keep('rsv20', (px - lo) / rng.where(rng > 0))
    keep('pv20', px.rolling(20).corr(np.log1p(m['volume'])).clip(-1, 1))
    keep('body', (c - o) / (width + .001))
    t = np.arange(20) - 9.5
    windows = np.stack([px.iloc[rows-k].to_numpy() for k in range(19, -1, -1)])
    centered = windows - windows.mean(axis=0)
    slope = np.einsum('i,ijk->jk', t, centered) / (t @ t)
    values['slope20'] = (slope / windows[-1]).ravel()
    denom = (centered**2).sum(axis=0)
    values['fit20'] = (slope**2 * (t @ t) / np.where(denom > 0, denom, np.nan)).ravel()
    keep('wick', -(h - np.maximum(o, c)) / width)
    keep('clv', (c - l) / width)
    keep('overnight', -(o / pre - 1).rolling(20).mean())
    keep('intraday', (c / o - 1).rolling(20).mean())
    keep('turn20', -turn.rolling(20).mean())
    keep('turn_cv', -turn.rolling(60).std() / turn.rolling(60).mean())
    keep('burst', cash / cash.shift().rolling(20).mean())
    keep('impact', (r.abs() * 1e8 / cash).rolling(20).mean())
    keep('size', -c * m['volume'] * 100 / turn)
    keep('amount60', cash.rolling(60).mean())
    keep('price', c)
    keep('flag', m['isST'])
    keep('history', c.rolling(121, min_periods=1).count())
    index = pd.MultiIndex.from_product([c.index[rows], c.columns], names=['date', 'code'])
    return pd.DataFrame(values, index=index).replace([np.inf, -np.inf], np.nan)


def rank_divergence(m, rows, lag):
    days = rows[:,None] - np.arange(5, -1, -1)
    valid = m['isST'].to_numpy()[days] == 0
    vol = np.log(m['volume'].to_numpy())
    intraday = m['close'].to_numpy()[days] / m['open'].to_numpy()[days] - 1
    def ranked(a):
        # 将每个截面整体排序，不能分股票批次求秩。
        x = np.where(valid, a, np.nan)
        ranks = pd.DataFrame(x.reshape(-1, x.shape[-1])).rank(axis=1,pct=True).to_numpy().reshape(x.shape)
        return ranks - ranks.mean(axis=1,keepdims=True)
    x, y = ranked(vol[days]-vol[days-lag]), ranked(intraday)
    scale = np.sqrt((x*x).sum(axis=1) * (y*y).sum(axis=1))
    return -(x*y).sum(axis=1) / np.where(scale>1e-10,scale,np.nan)


def labels(m, listing, rows, horizon):
    c, o, pre = (m[k] for k in ('close','open','preclose'))
    quote = np.rint(o.to_numpy() * 100)
    ref = np.rint(pre.to_numpy() * 100)
    st = m['isST'].to_numpy()
    narrow = (st == 1) & (c.index.to_numpy()[:, None] < '2026-07-06')
    limit = np.where(narrow, 5, 10)
    up = (ref * (100 + limit) + 50) // 100
    down = (ref * (100 - limit) + 50) // 100
    # 每个样本从入场日开盘持有至第 h 个市场日之后的开盘，不能卖时单列收盘估值。
    level = (c / pre).cumprod().ffill().to_numpy()
    opened = level * (o / c).to_numpy()
    valid = rows + 1 + horizon < len(c)
    entry = rows[valid] + 1
    end = entry + horizon
    filled = (st[entry] == 0) & (quote[entry] < up[entry])
    locked = ~(quote[end] > down[end])
    delisted = listing.out.to_numpy()[None, :] <= c.index.to_numpy()[end, None]
    sale = np.where(delisted, 0., np.where(locked, level[end], opened[end]))
    gross = np.divide(sale, opened[entry], out=np.ones_like(sale), where=filled) - 1
    index = pd.MultiIndex.from_product([c.index[rows[valid]], c.columns], names=['date','code'])
    return pd.DataFrame({'gross': gross.ravel(), 'filled': filled.ravel(),
                         'marked': (locked & filled & ~delisted).ravel(), 'retired': (delisted & filled).ravel(),
                         'exit': np.repeat(c.index[end], len(c.columns))}, index=index)


def generate():
    folder = ROOT / 'panel'
    folder.mkdir(parents=True, exist_ok=True)
    m, listing = read_market()
    days = m['close'].index
    rows = np.array([i for i in range(len(days)-1) if days[i] >= '2019' and days[i][:7] != days[i+1][:7]])
    chunks = []
    for codes in np.array_split(m['close'].columns.to_numpy(), 8):
        chunks.append(observations({k: v[codes] for k, v in m.items()}, rows))
    panel = pd.concat(chunks).sort_index().reset_index()
    for lag, name in [(1,'alpha191_1'), (2,'alpha101_2')]:
        panel[name] = rank_divergence(m, rows, lag).ravel()
    age = pd.to_datetime(panel.date) - pd.to_datetime(panel.code.map(listing.ipo))
    counts = {'当月交易': panel.flag.notna(), '非ST':panel.flag.eq(0)}
    counts['上市满一年'] = counts['非ST'] & (age.dt.days >= 365)
    counts['连续成交'] = counts['上市满一年'] & panel.history.eq(121)
    counts['流动性合格'] = counts['连续成交'] & panel.amount60.ge(5e7)
    pd.DataFrame(counts).groupby(panel.date).sum().to_csv(folder/'coverage.csv',encoding='utf-8-sig')
    panel = panel[counts['流动性合格']].copy()
    panel['defensive'] = panel.groupby('date')[['vol60','turn20']].rank(pct=True).mean(axis=1, skipna=False)
    snapshots = industries(ROOT.parent/'model-lab'/'sources', days[rows])
    sectors = []
    for day, available in snapshots.items():
        if available:
            mapping = available.get('BaoStock历史行业', available.get('证监会季表'))
            sectors.append(pd.DataFrame({'date':day, 'code': mapping.index, 'sector':mapping.values}))
    panel = panel.merge(pd.concat(sectors), on=['date','code'], how='left', validate='1:1')
    panel = panel.set_index(['date','code'])
    panel.to_parquet(folder/'signals.parquet')
    for horizon in (5, 20):
        target = labels(m, listing, rows, horizon)
        target.loc[target.index.isin(panel.index)].to_parquet(folder/f'outcomes{horizon}.parquet')
    print(len(panel), panel.index.get_level_values('date').nunique(), panel.sector.notna().sum())


if __name__ == '__main__':
    generate()
