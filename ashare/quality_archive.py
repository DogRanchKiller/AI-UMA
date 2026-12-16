"""离线归档主板财报，日期按 BaoStock 的 pubDate，金额与比例沿用原值。"""
from __future__ import annotations

import hashlib
from pathlib import Path

import pandas as pd

from .board import is_main


ROOT = Path('data/research/factor-study/quality')
META = Path('data/research/long-audit/identity/meta.csv')
CUTOFF = '2026-12-11'
DIGEST = '7804ad7bdcd08cd16ff39950dcd8038238007f97e2805c37df44104117f05476'
KEY = ['code', 'period', 'published']
PROFIT = {'roeAvg': 'roe', 'netProfit': 'net_profit', 'npMargin': 'net_margin',
          'gpMargin': 'gross_margin', 'epsTTM': 'eps_ttm', 'MBRevenue': 'revenue'}
CASH = {'CFOToOR': 'cfo_to_revenue', 'CFOToNP': 'cfo_to_profit', 'CFOToGr': 'cfo_to_total_revenue'}
BALANCE = {'liabilityToAsset': 'debt_ratio', 'currentRatio': 'current_ratio',
           'quickRatio': 'quick_ratio', 'YOYLiability': 'liability_yoy'}


def fetch_sample():
    """额外联网取小样本，固定代码顺序和期次，不按未来收益或退市状态筛选。"""
    import baostock as bs

    meta = pd.read_csv(META, dtype=str)
    codes = meta.loc[meta.ipoDate <= '2022-01-01', 'code']
    sample = sorted(codes, key=lambda code: hashlib.sha256(code.encode()).digest())[:40]
    login = bs.login()
    if login.error_code != '0':
        raise RuntimeError(login.error_msg)
    try:
        for name, query in [('cash', bs.query_cash_flow_data), ('balance', bs.query_balance_data)]:
            frames = []
            for code in sample:
                for year, quarter in [(2022, 4), (2025, 4), (2026, 3)]:
                    result = query(code=code, year=year, quarter=quarter)
                    if result.error_code != '0':
                        raise RuntimeError((code, year, quarter, result.error_msg))
                    frame = result.get_data()
                    if not frame.empty:
                        frames.append(frame)
            data = pd.concat(frames, ignore_index=True)
            data.to_csv(ROOT / f'{name}.csv', index=False)
            print(name, len(data), data.code.nunique())
    finally:
        bs.logout()


def normalize(source, codes, columns):
    data = source.loc[source.code.isin(codes), ['code', 'statDate', 'pubDate', *columns]].copy()
    data = data.rename(columns={'statDate': 'period', 'pubDate': 'published', **columns})
    data['code'] = data.code.str.replace('.', '', regex=False)
    for name in ('period', 'published'):
        data[name] = pd.to_datetime(data[name], format='%Y-%m-%d', errors='coerce')
    keep = data.period.dt.is_quarter_end & (data.published > data.period) & (data.published <= CUTOFF)
    data = data.loc[keep].copy()
    for name in columns.values():
        data[name] = pd.to_numeric(data[name], errors='coerce')
    data = data.drop_duplicates()
    if data.duplicated(KEY).any():
        raise ValueError('同股同报告期在同一披露日有多组数值')
    return data


def build():
    path = ROOT / 'fin_bs.parquet'
    if hashlib.sha256(path.read_bytes()).hexdigest() != DIGEST:
        raise ValueError('GitHub 财务原档与本次研究使用的版本不同')
    meta = pd.read_csv(META, dtype=str)
    codes = {c for c in meta.code if is_main(c.replace('.', ''))}
    result = normalize(pd.read_parquet(path), codes, PROFIT)
    for name, columns in [('cash', CASH), ('balance', BALANCE)]:
        sample = normalize(pd.read_csv(ROOT / f'{name}.csv', dtype=str), codes, columns)
        result = result.merge(sample, on=KEY, how='outer', validate='one_to_one')
    result = result.sort_values(KEY)
    result.to_csv(ROOT / 'visible.csv.gz', index=False, date_format='%Y-%m-%d',
                  compression={'method': 'gzip', 'mtime': 0, 'compresslevel': 5}, lineterminator='\n')
    print(len(result), result.code.nunique(), result.period.nunique(), result.published.max())
    print(result.count().to_dict())


if __name__ == '__main__':
    build()
