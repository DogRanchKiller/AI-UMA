"""data/inbox/：把用户放入的外部 CSV/Excel 读成与网络来源同一口径。

    data/inbox/bars/<代码>.csv|xlsx   日线：01_fetch.py --inbox 导入行情缓存
    data/inbox/ext/<类别>*.csv|xlsx   holder / forecast / lhb：09_fetch_ext.py 与构建时合并

外部行与已有记录只做并集：同键同值折叠，同键不同值整份文件拒收，不自行择一。
用户文件只读，不移动、不改写；格式见 docs/inbox.md。
"""
from __future__ import annotations

import logging
import re
from pathlib import Path

import numpy as np
import pandas as pd

from .config import INBOX_DIR

log = logging.getLogger(__name__)

SUFFIXES = (".csv", ".xlsx", ".xls")

# 列名别名 → 规范列。成交量单位必须写明：手与股不能凭列名猜。
_BAR_ALIASES = {
    "日期": "date", "交易日期": "date", "代码": "code", "证券代码": "code",
    "开盘": "open", "开盘价": "open", "最高": "high", "最高价": "high",
    "最低": "low", "最低价": "low", "收盘": "close", "收盘价": "close",
    "成交量(手)": "volume", "成交量（手）": "volume",
    "成交量(股)": "volume_shares", "成交量（股）": "volume_shares",
    "成交额(元)": "amount", "成交额（元）": "amount", "成交额": "amount",
    "复权因子": "adj_factor", "累计复权因子": "adj_factor",
}
_BAR_REQUIRED = ("date", "open", "high", "low", "close", "amount", "adj_factor")


def files(sub: str, prefix: str = "") -> list[Path]:
    folder = INBOX_DIR / sub
    if not folder.is_dir():
        return []
    return sorted(p for p in folder.iterdir()
                  if p.is_file() and p.suffix.lower() in SUFFIXES
                  and p.name.lower().startswith(prefix) and not p.name.startswith(("~$", ".")))


def read_table(path: Path) -> pd.DataFrame:
    """所有列按文本读入，数值与日期由调用方显式转换，避免 Excel 吃掉代码前导零。"""
    if path.suffix.lower() == ".csv":
        df = pd.read_csv(path, dtype=str, encoding="utf-8-sig")
    else:
        df = pd.read_excel(path, dtype=str)  # 需要 openpyxl（.xlsx）
    df.columns = [str(c).strip() for c in df.columns]
    return df.dropna(how="all")


def bar_code(text) -> str:
    """sh600000 / sh.600000 / 600000.SH → sh600000；纯六位数只认个股（指数须带前缀）。"""
    s = str(text).strip().lower().replace("_", ".")
    m = re.fullmatch(r"(sh|sz)\.?(\d{6})|(\d{6})\.(sh|sz)|(\d{6})", s, flags=re.ASCII)
    if not m:
        raise ValueError(f"无法识别的证券代码 {text!r}")
    if m.group(5):
        digits = m.group(5)
        if digits.startswith(("60", "68")):
            return "sh" + digits
        if digits.startswith(("00", "30")):
            return "sz" + digits
        raise ValueError(f"无法从 {text!r} 判断沪深市场，请写成 sh/sz 前缀")
    return (m.group(1) or m.group(4)) + (m.group(2) or m.group(3))


def _code_from(path: Path, df: pd.DataFrame) -> str:
    try:
        named = bar_code(path.stem)
    except ValueError:
        named = None
    if "code" in df:
        codes = {bar_code(c) for c in df["code"]}
        if len(codes) != 1 or (named and codes != {named}):
            raise ValueError(f"code 列须只有一只证券且与文件名一致：{sorted(codes)[:3]}")
        return codes.pop()
    if not named:
        raise ValueError("文件名不是证券代码（如 sh600000.csv），表内也没有 code 列")
    return named


def read_bars(path: Path) -> pd.DataFrame:
    """读成与 BaoStock 缓存相同的列：不复权 OHLC、成交量（手）、成交额（元）、累计复权因子。"""
    from . import datasource as ds

    df = read_table(path).rename(columns=lambda c: _BAR_ALIASES.get(c, c))
    if "volume" in df and "volume_shares" in df:
        raise ValueError("同时给了成交量（手）和成交量（股），请只保留一列")
    if "volume_shares" in df:
        df["volume"] = pd.to_numeric(df.pop("volume_shares"), errors="raise") / 100.0
    missing = [c for c in (*_BAR_REQUIRED, "volume") if c not in df]
    if missing:
        raise ValueError(f"缺少列 {missing}；成交量须注明单位（volume=手 或 volume_shares=股）")
    code = _code_from(path, df)
    df["code"] = code
    frame = ds._dated_bars(df, code)
    if (frame.index.dayofweek >= 5).any():
        raise ValueError("含周末日期，不是交易日线")
    is_index = code in ds.REFERENCE_INDICES
    ds._validate_bars(frame, is_index)
    return frame


def import_bars() -> pd.DataFrame:
    """逐文件导入行情缓存，返回每个文件一行的回执；已有日期一行都不改。

    与已有缓存必须有共同成交日并逐列一致（与 Tushare 接续同一套 align_overlap），
    外部累计因子按重叠日比例归一到已落盘基准。只追加缓存里没有的日期，来源记为 inbox。
    交易日历在下一次联网 01_fetch 时对整份缓存复核；导入时离线，不能代替日历。
    """
    from . import datasource as ds
    from .fetch_sources import align_overlap

    recs = []
    for path in files("bars"):
        rec = {"file": path.name, "code": None, "status": "rejected", "added": 0, "rows": 0, "detail": ""}
        recs.append(rec)
        try:
            incoming = read_bars(path)
            code = rec["code"] = incoming.code.iloc[0]
            target = ds._cache_path(code)
            incoming["source"] = "inbox"
            if target.exists():
                raw = pd.read_csv(target)
                old = ds._dated_bars(raw, code)
                old["source"] = raw.set_index(pd.to_datetime(raw.date)).source if "source" in raw else "baostock"
                ds._validate_bars(old, code in ds.REFERENCE_INDICES)
                incoming = align_overlap(old, incoming)
                new = incoming.loc[~incoming.index.isin(old.index)]
                out = pd.concat([old, new]).sort_index()
            else:
                new = out = incoming
            ds._validate_bars(out, code in ds.REFERENCE_INDICES)
            rec.update(added=len(new), rows=len(out))
            if new.empty:
                rec.update(status="unchanged", detail="全部日期已在缓存且一致")
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            ds.save_fetch_table(out, target, write_index=True)
            rec.update(status="imported", detail=f"{new.index[0].date()} ~ {new.index[-1].date()}")
        except (ValueError, KeyError, TypeError, OSError, ImportError, pd.errors.ParserError) as exc:
            rec["detail"] = str(exc)
    return pd.DataFrame(recs, columns=["file", "code", "status", "added", "rows", "detail"])


# --------------------------------------------------------------------------- #
# 外部增量数据（股东户数 / 业绩预告 / 龙虎榜）
# --------------------------------------------------------------------------- #
EXT_SPECS = {
    "holder": {"key": ["code", "report_date"], "dates": ["ann_date"],
               "num": ["holders", "holder_chg_pct", "avg_mv"], "text": []},
    "forecast": {"key": ["code", "ann_date"], "dates": ["ann_date"],
                 "num": ["fc_amp"], "text": ["report_date", "fc_type"]},
    "lhb": {"key": ["code", "trade_date"], "dates": ["trade_date"],
            "num": ["lhb_net", "lhb_buy", "lhb_sell"], "text": []},
}


def read_ext(path: Path, name: str) -> pd.DataFrame:
    from .extdata import norm_code

    spec = EXT_SPECS[name]
    df = read_table(path)
    cols = list(dict.fromkeys([*spec["key"], *spec["dates"], *spec["num"], *spec["text"]]))
    missing = [c for c in cols if c not in df]
    if missing:
        raise ValueError(f"缺少列 {missing}")
    df = df[cols].copy()
    df["code"] = df["code"].map(norm_code)
    if not df["code"].str.fullmatch(r"(?:sh|sz|bj)\d{6}").all():
        raise ValueError("code 列含无法识别的证券代码")
    for c in spec["dates"]:
        df[c] = pd.to_datetime(df[c], errors="raise")
    if "report_date" in df:
        df["report_date"] = pd.to_datetime(df["report_date"], errors="raise").dt.strftime("%Y%m%d")
    for c in spec["num"]:
        df[c] = pd.to_numeric(df[c], errors="raise")
    if df.duplicated(spec["key"]).any():
        raise ValueError(f"文件内 {spec['key']} 重复")
    return df


def merge_ext(name: str, base: pd.DataFrame) -> tuple[pd.DataFrame, list[str]]:
    """把 inbox 中该类别的文件逐份并入 base；返回合并结果与被拒文件说明。"""
    spec = EXT_SPECS[name]
    key, errors, out = spec["key"], [], base.copy()
    for c in spec["dates"]:
        if c in out:
            out[c] = pd.to_datetime(out[c], errors="coerce")
    if "report_date" in out:
        out["report_date"] = out["report_date"].astype(str)
    for path in files("ext", name):
        try:
            add = read_ext(path, name)
            both = add.merge(out, on=key, how="inner", suffixes=("", "_old"))
            for c in add.columns.difference(key):
                if c + "_old" not in both:
                    continue
                a, b = both[c], both[c + "_old"]
                same = (a == b) | (a.isna() & b.isna())
                if a.dtype.kind == "f" and b.dtype.kind in "fi":
                    same |= np.isclose(a.astype(float), b.astype(float), rtol=1e-9, atol=1e-9)
                if not same.all():
                    row = both.loc[~same, key].iloc[0].tolist()
                    raise ValueError(f"与已有记录 {row} 的 {c} 不一致，整份不并入")
            fresh = add.merge(out[key], on=key, how="left", indicator=True)
            fresh = fresh.loc[fresh.pop("_merge") == "left_only"]
            out = pd.concat([out, fresh], ignore_index=True)
            log.info("inbox %s：%s 新增 %d 条", name, path.name, len(fresh))
        except (ValueError, KeyError, TypeError, OSError, ImportError, pd.errors.ParserError) as exc:
            errors.append(f"{path.name}: {exc}")
            log.error("inbox %s 拒收 %s：%s", name, path.name, exc)
    return out, errors
