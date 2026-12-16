import pandas as pd

from ashare import daily, market_read, paths
from helpers import make_bars, trading_days


def test_width_uses_continuous_asof_prices_and_matching_close():
    days = trading_days(62)
    prices = [15] * 41 + [8] * 19 + [10, 99]
    f = pd.concat([make_bars(c, prices, days=days) for c in 'ABCD'])
    quotes = pd.DataFrame({'close': [10, 10, 10, 11]}, index=list('ABCD'))
    s = {'day': days[-2]}
    assert market_read._width(s, f, quotes) == (3, 1., 0.)
    # D 收盘不一致，C 停牌，剩余两只覆盖不足；不许拿下一日补缺。
    f.loc[(f.code == 'C') & (f.date == days[0]), 'volume'] = 0
    assert market_read._width(s, f, quotes) is None


def test_rotating_hotspots_and_missing_evidence(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DAILY', tmp_path)
    monkeypatch.setattr(daily, 'INFO', tmp_path / 'info.csv')
    prev, day = '2026-12-11', '2026-12-14'
    codes = [f'sz{i:06d}' for i in range(1, 11)]
    info = pd.DataFrame(dict(code=codes, name=['甲'] * 10, industry=['电力'] * 8 + ['银行'] * 2))
    daily._write_csv(info, daily.INFO)
    market = info.assign(pct=[10, 10, 10, 1, 1, 1, -1, -1, 1, 0], amount=100, volume=1, close=10)
    for d in (prev, day):
        daily._write_csv(market.assign(trade_date=d), paths.day_dir(d) / 'market.csv')
    pool = info.iloc[:3].assign(boards=[1, 2, 2])
    daily._write_csv(pool, paths.day_dir(day) / 'zt.csv')
    daily._write_csv(info.iloc[[0, 1, 8, 9]].assign(boards=1), paths.day_dir(prev) / 'zt.csv')
    daily._write_csv(info.iloc[[3]], paths.day_dir(day) / 'zb.csv')
    prior = dict(day=prev, amount=110, zb_rate=.1)
    s = dict(day=day, previous_day=prev, zt=3, up=7, down=2, amount=100, zb_rate=.25)

    def read(**changes):
        ind5, rotation = daily._industry_review(day)
        return market_read.build({**s, **changes}, [prior], pd.DataFrame(), info.set_index('code').industry,
                                 ind5 | rotation, pool)

    title, rows = read()
    assert title == '缩量普涨，封板分歧加大'
    assert '剔除涨停后 3/5 上涨' in dict(rows)['电力 · 主线扩散']
    assert '银行 2 → 0' in dict(rows)['退出热点']
    title, rows = read(previous_day='2026-12-10')
    assert title == '普涨' and '退出热点' not in dict(rows) and '电力 · 延续待核' in dict(rows)
    title, rows = read(pool_missing=['zt'])
    assert '封板情况待核' in title and '涨停池未核' in dict(rows)['行业轮动']
    title, rows = read(partial_snapshot=True, pool_missing=['zb'])
    assert '涨跌范围待核' in title and '炸板待核' in dict(rows)['电力 · 结构待核']
    assert '成交占比' not in dict(rows)['电力 · 结构待核']
