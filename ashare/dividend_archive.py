"""离线提取通达信权息档案中的税前现金分红。未观察到事件的区间保持未知。"""
from __future__ import annotations

import gzip
import hashlib
import json
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd

from . import paths

START = '2019-01-01'
END = '2026-12-11'


def read_gbbq(raw: bytes, table: bytes) -> pd.DataFrame:
    """按 pytdx 1.72 GbbqReader 的公开文件格式，批量读取每行前三个 8 字节块。"""
    if len(raw) != 4 + int.from_bytes(raw[:4], 'little') * 29 or len(table) != 4176:
        raise ValueError('gbbq 行数或格式表长度不对')
    records = np.frombuffer(raw, dtype='u1', offset=4).reshape(-1, 29).copy()
    words = records[:, :24].view('<u4')
    t = np.frombuffer(table, dtype='<u4')
    x, y = words[:, ::2] ^ t[17], words[:, 1::2].copy()
    for i in range(16, 0, -1):
        f = t[18 + (x >> 24)] + t[274 + ((x >> 16) & 255)]
        f = (f ^ t[530 + ((x >> 8) & 255)]) + t[786 + (x & 255)]
        x, y = y ^ f ^ t[i], x
    words[:, ::2], words[:, 1::2] = y ^ t[0], x
    rows = records.view('u1,S7,<u4,u1,<f4,<f4,<f4,<f4').ravel()
    return pd.DataFrame({'market': rows['f0'], 'symbol': np.char.decode(rows['f1'], 'ascii'),
                         'day': rows['f2'], 'category': rows['f3'], 'cash10': rows['f4']})


def cash_events(rows: pd.DataFrame, listed: pd.DataFrame, *, end=END) -> pd.DataFrame:
    """类别 1 的红利是每 10 股金额。其余类别复用此字段记录股本。"""
    symbol = rows.symbol
    stocks = ((rows.market.eq(0) & symbol.str.startswith(('00', '30')))
              | (rows.market.eq(1) & symbol.str.startswith(('60', '688')))
              | (rows.market.eq(2) & symbol.str.startswith('920')))
    valid = (stocks & rows.category.eq(1) & rows.cash10.gt(0)
             & rows.day.between(int(START.replace('-', '')), int(end.replace('-', ''))))
    r = rows.loc[valid]
    events = pd.DataFrame({
        'code': r.market.map({0: 'sz', 1: 'sh', 2: 'bj'}) + r.symbol,
        'ex_date': pd.to_datetime(r.day, format='%Y%m%d').dt.strftime('%Y-%m-%d'),
        # 先取 float32 的最短十进制表示，避免扩大精度后带入二进制尾差。
        'cash': r.cash10.astype(str).astype(float) / 10,
    }).merge(listed, on='code', validate='many_to_one')
    active = (events.ipoDate.ne('') & (events.ex_date >= events.ipoDate)
              & (events.outDate.eq('') | (events.ex_date < events.outDate))
              & (~events.code.str.startswith('bj') | (events.ex_date >= '2021-11-15')))
    events = events.loc[active, ['code', 'ex_date', 'cash']]
    if events.duplicated(['code', 'ex_date']).any() or not np.isfinite(events.cash).all():
        raise ValueError('现金分红存在重复键或金额异常')
    return events.sort_values(['code', 'ex_date']).reset_index(drop=True)


def build(directory: Path) -> dict:
    with zipfile.ZipFile(directory / 'gbbq.zip') as archive:
        rows = read_gbbq(archive.read('gbbq'), (directory / 'gbbq-format.bin').read_bytes())
    listed = pd.read_csv(directory / 'baostock-listed.csv', keep_default_na=False)
    listed.code = listed.code.str.replace('.', '', regex=False)
    bj = pd.read_csv(directory / 'cninfo-bj.csv')
    bj = bj[bj.MARKET.eq('北交所') & bj.F006D.notna()]
    bj = bj[['code', 'F006D']].rename(columns={'F006D': 'ipoDate'}).assign(outDate='')
    delisted = pd.read_csv(directory / 'bj-delisted.csv')
    events = cash_events(rows, pd.concat([listed, bj, delisted], ignore_index=True))

    check = pd.read_csv(directory / 'baostock-check.csv')
    check.code = check.code.str.replace('.', '', regex=False)
    sample = check.rename(columns={'dividOperateDate': 'ex_date'}).merge(
        events, how='left', on=['code', 'ex_date'], validate='one_to_one')
    error = (sample.cash - sample.dividCashPsBeforeTax).abs()
    if error.isna().any() or error.max() > 1e-6:
        raise ValueError('除息日或每股税前现金与 BaoStock 抽样不符')

    content = events.to_csv(index=False, float_format='%.10g', lineterminator='\n').encode()
    summary = {
        'start': START, 'end': END, 'missing': 'unknown', 'unit': 'CNY/share before tax',
        'events': len(events), 'codes': events.code.nunique(),
        'first': events.ex_date.min(), 'last': events.ex_date.max(),
        'check_rows': len(sample), 'max_abs_error': float(error.max()),
        'sha256_csv': hashlib.sha256(content).hexdigest(),
        'year': events.groupby(events.ex_date.str[:4]).code.agg(['size', 'nunique']).to_dict('index'),
        'board': events.groupby(events.code.str[:4]).code.agg(['size', 'nunique']).to_dict('index'),
    }
    (directory / 'events.csv.gz').write_bytes(gzip.compress(content, mtime=0))
    (directory / 'coverage.json').write_text(json.dumps(summary, indent=2) + '\n', encoding='utf-8')
    return summary


if __name__ == '__main__':
    print(build(paths.DATA / 'research' / 'factor-study' / 'dividends'))
