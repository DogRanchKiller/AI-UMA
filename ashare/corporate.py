"""公司行为（分红送配）原始记录：字段契约与读取。

回测不允许从复权因子反推权益，必须用公告口径的原始字段记账，
所以这里是字段定义的唯一出处。数据由分红补抓脚本按代码分片写入
``data/cache/dividends/<code>.csv``，每行都是 SDK 原样字符串。
"""
from __future__ import annotations

import re
from pathlib import Path

import pandas as pd

from .config import CACHE_DIR

FIELDS = ('code', 'dividPreNoticeDate', 'dividAgmPumDate', 'dividPlanAnnounceDate',
          'dividPlanDate', 'dividRegistDate', 'dividOperateDate', 'dividPayDate',
          'dividStockMarketDate', 'dividCashPsBeforeTax', 'dividCashPsAfterTax',
          'dividStocksPs', 'dividCashStock', 'dividReserveToStockPs')

DIVIDEND_DIR = CACHE_DIR / 'dividends'

# 括注里的扣税后金额是提示性文字，不参与记账；同一事件的两次返回会在这里给出不同数值。
_TAX_NOTE = re.compile(r'[（(]含税(?:[，,]扣税后[\d.]+(?:或[\d.]+)*元?)?[）)]$')


def plan_core(text: str) -> str:
    """去掉公告文本尾部的"(含税，扣税后…)"括注，只留"10送4派0.65元"这样的方案本体。"""
    return _TAX_NOTE.sub('', text)


def load_actions(directory: Path | str | None = None) -> pd.DataFrame:
    """读取全部分片；缺字段直接报错，空目录返回只有表头的空表。"""
    root = Path(directory) if directory is not None else DIVIDEND_DIR
    files = sorted(root.glob('*.csv')) if root.is_dir() else []
    if not files:
        return pd.DataFrame(columns=list(FIELDS))
    frames = [pd.read_csv(path, dtype=str, keep_default_na=False, encoding='utf-8')
              for path in files]
    frame = pd.concat(frames, ignore_index=True)
    missing = set(FIELDS) - set(frame.columns)
    if missing:
        raise ValueError(f'公司行为记录缺少字段：{sorted(missing)}')
    # 同一事件可能被相邻年份的查询各返回一次（逐字段相同）→ 去重；
    # 也可能一次返回"仅有方案、尚无每股数值"的残缺行和完整行 → 合并取最完整的一行。
    frame = frame.loc[:, list(FIELDS)].drop_duplicates()
    return _collapse_incomplete(frame).reset_index(drop=True)


def _collapse_incomplete(frame: pd.DataFrame) -> pd.DataFrame:
    """同一 (代码, 经营日) 的多行只保留信息最全的一行；信息量打平才交给回测判冲突。

    实测供应方对同一个除权日会返回两三条同源记录：早期版本缺"扣税后"数值、
    缺方案公告日，后续版本补齐；方案文本也随之从 ``10派0.5元`` 变成
    ``10派0.5元（含税，扣税后0.45或0.5元）``。逐字段比较会被这种补齐当成冲突，
    因此按"非空字段最多"取定稿行。若两行信息量相同却互相矛盾（可能是两个
    真正不同的分红事件落在同一天），原样保留，由回测的重复冲突校验拒绝。
    """
    keys = ['code', 'dividOperateDate']
    rows = []
    for _, group in frame.groupby(keys, sort=False):
        records = group.to_dict('records')
        if len(records) == 1:
            rows.append(records[0])
            continue
        scores = [sum(1 for value in record.values() if value) for record in records]
        best = max(scores)
        winner = [record for record, score in zip(records, scores) if score == best]
        if len(winner) == 1:
            rows.append(winner[0])
        else:
            rows.extend(records)                    # 原样保留，让回测的冲突校验报错
    out = pd.DataFrame(rows, columns=list(FIELDS))
    return out.fillna('').astype(str)
