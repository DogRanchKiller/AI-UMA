"""Tushare Pro 的只读 HTTP 适配器。一个批次的所有 worker 应共享同一实例。"""

from __future__ import annotations

import re
from datetime import date, timedelta
from threading import Lock
from time import monotonic, sleep

import numpy as np
import pandas as pd
import requests

from . import datasource as ds
from .config import Config

_URL = "https://api.tushare.pro"
_TIMEOUT = (5, 25)  # 分别限制连接和读取，单位为秒。
_MIN_INTERVAL = 1.25  # 单实例至多约 48 次/分钟；账号的实际权限仍由上游决定。
_COOLDOWN = 60.0
# 单只证券每天最多一行；每段连自然日都少于接口上限，节假日不影响这个保证。
_WINDOW_DAYS = 3 * 365
_ROW_CAPS = {"daily": 6000, "adj_factor": 6000, "stock_basic": 6000, "suspend_d": 5000}
_KEYS = ("ts_code", "trade_date")
_BAR_FIELDS = (*_KEYS, "open", "close", "high", "low", "vol", "amount")
_IDENT = re.compile(r"[a-z][a-z0-9_]*")
_QUOTA = re.compile(r"限[流额频]|频率|频次|每(分钟|小时|天|日).{0,30}(访问|调用|请求)|"
                    r"(访问|调用|请求)次数|rate.?limit|too many requests|quota", re.I)
_DENIED = re.compile(r"权限|积分|token|凭证|permission|unauthori", re.I)


def _page_limit(params: dict) -> int | None:
    if "limit" not in params and "offset" not in params:
        return None
    limit, offset = params.get("limit"), params.get("offset")
    if type(limit) is not int or limit < 1 or type(offset) is not int or offset < 0:
        raise ValueError("Tushare 分页需要正整数 limit 及非负整数 offset")
    return limit


def _decode_table(api_name: str, reply: dict, fields: tuple[str, ...], limit: int | None) -> pd.DataFrame:
    data = reply.get("data")
    if not isinstance(data, dict):
        raise RuntimeError("Tushare 缺少数据表")
    names, rows = data.get("fields"), data.get("items")
    if (not isinstance(names, list) or not all(isinstance(n, str) for n in names)
            or len(names) != len(fields) or set(names) != set(fields)):
        raise RuntimeError("Tushare 返回字段与所请求的字段不符")
    if not isinstance(rows, list):
        raise RuntimeError("Tushare 缺少数据行")
    cap = _ROW_CAPS.get(api_name)
    size = len(rows)
    if limit is not None and size > limit:
        raise RuntimeError("Tushare 返回行数超过所请求的分页大小")
    if cap is not None and (size > cap or (size == cap and limit != cap)):
        raise RuntimeError("Tushare 返回量达到或超过行数上限，需显式分页或分段")
    for envelope in (reply, data):
        more = envelope.get("has_more", False)
        if not isinstance(more, bool) or (more and size != limit):
            raise RuntimeError("Tushare 返回未取完或无效的分页 (has_more)")
    for row in rows:
        if not isinstance(row, list) or len(row) != len(names):
            raise RuntimeError("Tushare 返回行与表头不符")
        if any(isinstance(v, (dict, list)) for v in row):
            raise RuntimeError("Tushare 表中包含非标量数据")
    return pd.DataFrame(rows, columns=names).loc[:, list(fields)]


def _check_keys(frame: pd.DataFrame, ts_code: str, first: str, last: str) -> None:
    dates = frame["trade_date"]
    if not frame["ts_code"].isin([ts_code]).all():
        raise ValueError("Tushare 返回其他证券的数据")
    if (not dates.map(lambda d: isinstance(d, str) and re.fullmatch(r"[0-9]{8}", d) is not None).all()
            or not dates.between(first, last).all() or dates.duplicated().any()
            or pd.to_datetime(dates, format="%Y%m%d", errors="coerce").isna().any()):
        raise ValueError("Tushare 交易日期无效、越界或重复")


def _number(values: pd.Series, field: str) -> pd.Series:
    # JSON true/false 在 Python 可按 1/0 运算，不能把它们静默当行情数值。
    numeric = pd.to_numeric(values, errors="coerce").astype("float64")
    if not np.isfinite(numeric).all() or values.map(lambda v: isinstance(v, bool)).any():
        raise ValueError(f"Tushare {field} 不是有限数值")
    return numeric


class TushareFeed:
    def __init__(self, token: str):
        if not isinstance(token, str) or not token.strip():
            raise ValueError("Tushare 未配置凭证")
        self._token = token.strip()
        self._lock = Lock()
        self._next_call = 0.0
        self._blocked_until = 0.0
        self._denied: set[str] = set()

    def query(self, api_name: str, *, fields: tuple[str, ...], **params) -> pd.DataFrame:
        """按字段名还原响应。显式传 limit、offset 的调用方负责追完满页。"""
        if not isinstance(api_name, str) or not _IDENT.fullmatch(api_name):
            raise ValueError("无效的 Tushare 接口名")
        if (not isinstance(fields, tuple) or not fields
                or not all(isinstance(f, str) and _IDENT.fullmatch(f) for f in fields)
                or len(set(fields)) != len(fields)):
            raise ValueError("Tushare 需要非空、无重复的字段名元组")
        limit = _page_limit(params)
        # 读响应并识别限额后再让出锁：排队的 worker 会看到同一冷却状态，不做网络重试。
        with self._lock:
            if api_name in self._denied:
                raise RuntimeError("Tushare 凭证或接口权限不足，本批跳过此接口")
            now = monotonic()
            if self._blocked_until > now:
                raise RuntimeError("Tushare 请求限额冷却中，请稍后重试")
            if self._next_call > now:
                sleep(self._next_call - now)
            self._next_call = monotonic() + _MIN_INTERVAL
            try:
                resp = requests.post(_URL, json={"api_name": api_name, "token": self._token,
                                                 "params": params, "fields": ",".join(fields)},
                                     timeout=_TIMEOUT, allow_redirects=False)
            except requests.RequestException:
                # 不传播网络库的异常上下文、请求 body 或响应正文。
                raise RuntimeError("Tushare HTTPS 请求失败或超时") from None
            if resp.status_code == 429:
                self._blocked_until = monotonic() + _COOLDOWN
                raise RuntimeError("Tushare HTTP 429 请求限额，请稍后重试")
            if resp.status_code != 200:
                if resp.status_code in (401, 403):
                    self._denied.add(api_name)
                raise RuntimeError(f"Tushare HTTP {resp.status_code} 请求失败")
            try:
                reply = resp.json()
            except ValueError:
                raise RuntimeError("Tushare 响应不是有效 JSON") from None
            if not isinstance(reply, dict) or type(reply.get("code")) is not int:
                raise RuntimeError("Tushare 响应缺少有效状态码")
            code = reply["code"]
            if code != 0:
                # msg 有时含请求和凭据，只用来分类；对外仅返回安全的固定诊断。
                msg = reply.get("msg")
                msg = msg if isinstance(msg, str) else ""
                if code == 429 or _QUOTA.search(msg):
                    self._blocked_until = monotonic() + _COOLDOWN
                    raise RuntimeError("Tushare API 请求限额，请稍后重试")
                if code == 2002 or _DENIED.search(msg):
                    self._denied.add(api_name)
                    raise RuntimeError("Tushare 凭证或接口权限不足，本批跳过此接口")
                raise RuntimeError(f"Tushare API 请求失败 (code={code})")
        return _decode_table(api_name, reply, fields, limit)

    def fetch_kline(self, code: str, cfg: Config, *, start: date, end: date) -> pd.DataFrame:
        """取闭区间内未复权日线及当日已生效的累计因子；保持行情缓存单位。"""
        code = ds.to_tencent(code)
        if not re.fullmatch(r"(?:sh|sz)[0-9]{6}", code):
            raise ValueError("无效的沪深证券代码")
        if start > end:
            raise ValueError("Tushare 行情开始日不能晚于结束日")
        ts_code = f"{code[2:]}.{code[:2].upper()}"
        is_index = code in (*ds.REFERENCE_INDICES, ds.to_tencent(cfg.benchmark))
        chunks = []
        day = start
        while day <= end:
            through = day + timedelta(days=min((end - day).days, _WINDOW_DAYS - 1))
            first, last = day.strftime("%Y%m%d"), through.strftime("%Y%m%d")
            params = dict(ts_code=ts_code, start_date=first, end_date=last)
            bars = self.query("index_daily" if is_index else "daily", fields=_BAR_FIELDS, **params)
            _check_keys(bars, ts_code, first, last)
            if not bars.empty:
                if is_index:
                    bars = bars.assign(adj_factor=1.0)
                else:
                    factors = self.query("adj_factor", fields=(*_KEYS, "adj_factor"), **params)
                    _check_keys(factors, ts_code, first, last)
                    factors["adj_factor"] = _number(factors["adj_factor"], "adj_factor")
                    if (factors["adj_factor"] <= 0).any():
                        raise ValueError("Tushare 复权因子必须为正数")
                    # 停牌日可以只有因子；反向缺失（有价无因子）必须报错。
                    bars = bars.merge(factors, on=list(_KEYS), how="left", validate="one_to_one")
                    if bars["adj_factor"].isna().any():
                        raise ValueError("Tushare 行情缺少同证券、同日复权因子")
                chunks.append(bars)
            if through == end:
                break
            day = through + timedelta(days=1)

        columns = [*_BAR_FIELDS, "adj_factor"]
        frame = pd.concat(chunks, ignore_index=True) if chunks else pd.DataFrame(columns=columns)
        frame = frame.rename(columns={"trade_date": "date", "vol": "volume"})
        frame["date"] = pd.to_datetime(frame["date"], format="%Y%m%d")
        frame["code"] = code
        for field in ("open", "close", "high", "low", "volume", "amount", "adj_factor"):
            frame[field] = _number(frame[field], field)
        # daily / index_daily 都以手和千元发布；缓存 volume 以手、amount 以元计。
        frame["amount"] *= 1000.0
        if ((frame["amount"] == 0) != (frame["volume"] == 0)).any():
            raise ValueError("Tushare 成交量与成交额不匹配")
        out = ds._dated_bars(frame, code)
        ds._validate_bars(out, is_index)
        return out.reset_index()
