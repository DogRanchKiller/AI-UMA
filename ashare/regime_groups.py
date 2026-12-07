"""七项信号日收盘条件。各条件独立比较，不交叉拼档。"""
import numpy as np
import pandas as pd

from . import paths, trend

CONDITIONS = {
    'volume': ('当天量 / 前5日均量，低于0.8为缩量，高于2为放量', ('缩量', '正常量', '放量')),
    'up_down': ('近10日上涨日总量 / 下跌日总量，低于0.7为背离，高于1.5为配合', ('量价背离', '中性', '量价配合')),
    'close_pos': ('收盘在当日最低至最高的哪个三分段，一字价归不明', ('下三分之一', '中三分之一', '上三分之一')),
    'sector_boards': ('当天行业内主板涨停数（按现在的行业分类回填，是事后描述）', ('0–1家', '2–4家', '至少5家')),
    'sector_ma': ('行业等权指数相对20日均线，当天须有至少5只有效主板股（按现在的行业分类回填，是事后描述）', ('线下或持平', '线上')),
    'relative': ('个股近20个市场交易日涨幅减行业同期涨幅（按现在的行业分类回填，是事后描述）', ('弱于或持平', '强于行业')),
    'order': ('5、10、20日复权均线排列', trend.ORDERS),
}
BANDS = [f'{key}/{label}' for key, (_, labels) in CONDITIONS.items() for label in (*labels, '不明')]


def stock_bins(f, ok, industry=None):
    """返回每行七个档号，缺数为 -1。行业用当前分类回填历史，这是样本局限。"""
    if industry is None:
        path = paths.DATA / 'info.csv'
        industry = pd.read_csv(path).drop_duplicates('code').set_index('code').industry if path.exists() else {}
    g = f.groupby('code', sort=False)
    volume = f.volume / f.v5.where(f.v5 > 0)
    up = f.volume.where(f.pct > 0, 0).groupby(f.code).transform(lambda x: x.rolling(10).sum())
    down = f.volume.where(f.pct < 0, 0).groupby(f.code).transform(lambda x: x.rolling(10).sum())
    pos = (f.close - f.low) / (f.high - f.low).replace(0, np.nan)
    out = pd.DataFrame(index=f.index)
    out['volume'] = np.select([volume.isna(), volume < .8, volume > 2], [-1, 0, 2], 1)
    out['up_down'] = np.select([up.isna() | (up+down == 0), up < .7*down, up > 1.5*down], [-1, 0, 2], 1)
    out['close_pos'] = np.select([pos.isna(), pos < 1/3, pos > 2/3], [-1, 0, 2], 1)
    sector = f.code.map(industry).replace('', np.nan)
    group = f[ok].groupby([sector[ok], f.market_day[ok]])
    sums = group.agg(n=('code', 'size'), boards=('zt', 'sum'), ret=('pct', 'mean'))
    moves = sums.ret.unstack().T.reindex(range(int(f.market_day.min()), int(f.market_day.max())+1))
    index = (1+moves.fillna(0)).cumprod().where(moves.notna())
    # 行业均线要求窗口内每天均至少五只；同期相对涨幅只需有行业收益。
    ma = index.where(sums.n.unstack().T.ge(5)).rolling(20).mean()
    gain = index.pct_change(20, fill_method=None).where(moves.rolling(20).count() == 20)
    keys = pd.MultiIndex.from_arrays([sector, f.market_day])
    count = sums.boards.reindex(keys).to_numpy()
    out['sector_boards'] = np.select([np.isnan(count), count < 2, count < 5], [-1, 0, 1], 2)
    def expand(wide):
        return wide.T.stack().reindex(keys).to_numpy()
    dist = expand(index / ma - 1)
    out['sector_ma'] = np.select([np.isnan(dist), dist > 0], [-1, 1], 0)
    # 同一市场日期窗口，期初停牌无可比价格时留空。
    prices = pd.Series(f.c.to_numpy(), index=pd.MultiIndex.from_arrays([f.code, f.market_day]))
    before = prices.reindex(pd.MultiIndex.from_arrays([f.code, f.market_day-20])).to_numpy()
    excess = f.c.to_numpy() / before - 1 - expand(gain)
    out['relative'] = np.select([np.isnan(excess), excess > 0], [-1, 1], 0)
    ma5 = f.ma5 if 'ma5' in f else g.c.transform(lambda x: x.rolling(5).mean())
    ma20 = g.c.transform(lambda x: x.rolling(20).mean())
    out['order'] = pd.Categorical(trend.order(ma5, f.ma10, ma20), categories=trend.ORDERS).codes
    return out.where(ok, -1).astype('int8')
