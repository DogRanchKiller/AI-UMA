"""行情数据获取与本地缓存。

数据源：
  * BaoStock 不复权日线、真实成交额和上市以来累计后复权因子
  * 腾讯批量快照接口（市值、换手、PE、PB 等截面字段）
  * BaoStock 提供交易日历、停牌状态和 A 股主列表（含证券名称，用于 ST 判定）

设计原则：
  1. 单只失败不阻断整体；BaoStock 进程共享会话必须串行访问。
  2. 落盘缓存为逐股 CSV，二次运行不重复下载。
  3. 返回的 DataFrame 统一列名，日期为 datetime，按日期升序。
"""

from __future__ import annotations

import logging
import os
import re
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, time as wall_time, timedelta, timezone
from pathlib import Path
from threading import Lock
from typing import Callable, Iterable, Sequence

import numpy as np
import pandas as pd
import requests

from .config import CACHE_DIR, RAW_DIR, Config

log = logging.getLogger(__name__)

KLINE_COLS = ["date", "open", "close", "high", "low", "volume", "amount", "adj_factor"]
_PRICE_COLS = ["open", "close", "high", "low"]
SHANGHAI = timezone(timedelta(hours=8))
REFERENCE_INDICES = ("sh000300", "sh000905", "sh000852", "sh000001")
_STOCK_PREFIX = ("sh.600", "sh.601", "sh.603", "sh.605", "sh.688", "sz.000", "sz.001", "sz.002", "sz.003", "sz.300", "sz.301")
_UA = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Referer": "https://gu.qq.com/",
}

_BS_LOCK = Lock()
_RAW_VERSION = "baostock_raw_v1"
_BS_BAR_FIELDS = ("date", "code", "open", "high", "low", "close", "volume", "amount", "adjustflag")
# 已知的上游单行缺陷：(证券, 日期) 上有成交量却返回 0 成交额这类矛盾，属于数据源问题。
# 只放行明确登记过的行，其余仍整条拒绝；每次放行都写 warning，绝不静默修补。
KNOWN_DEFECTS = CACHE_DIR / "known_source_defects.csv"


@contextmanager
def _bs_session():
    # SDK 的 socket 和 user_id 都在模块全局；锁覆盖登录、所有分页、登出。
    import baostock as bs

    from .fetch_sources import sdk_transport

    with _BS_LOCK, sdk_transport():
        if bs.login().error_code != "0":
            raise RuntimeError("BaoStock 登录失败")
        try:
            yield bs
        finally:
            bs.logout()


# --------------------------------------------------------------------------- #
# 基础工具
# --------------------------------------------------------------------------- #
def _session() -> requests.Session:
    s = requests.Session()
    s.headers.update(_UA)
    return s


def _get(sess: requests.Session, url: str, retries: int = 3, **kw) -> requests.Response:
    last = None
    for i in range(retries):
        try:
            r = sess.get(url, timeout=kw.pop("timeout", 20), **kw)
            if r.status_code == 200:
                return r
            last = RuntimeError(f"HTTP {r.status_code}")
        except Exception as exc:  # noqa: BLE001 - 网络层错误统一重试
            last = exc
        time.sleep(0.4 * (i + 1))
    raise RuntimeError(f"请求失败 {url}: {last}")


def _num(x) -> float:
    try:
        v = float(x)
        return v
    except (TypeError, ValueError):
        return float("nan")


# --------------------------------------------------------------------------- #
# 批次交易日与有证据的停牌（不能用工作日或最新本地行情猜交易日）
# --------------------------------------------------------------------------- #
def _bs_rows(rs, required):
    if rs.error_code != "0" or not set(required).issubset(rs.fields):
        raise RuntimeError(f"BaoStock 查询失败或缺少字段 {required}：{rs.error_code}")
    columns = [rs.fields.index(name) for name in required]
    rows = []
    while rs.next():  # 不用 get_data()：部分版本在分页时调用已移除的 pandas.append。
        row = rs.get_row_data()
        rows.append(tuple(row[i] for i in columns))
    # SDK 0.9.40 遇到空网络响应时 next() 也返回 False，却不更新 error_code；
    # 真正读完整页后必收到短页或空页，不能把仍停在满页当成正常结束。
    page = getattr(rs, "data", None)
    if rs.error_code != "0" or (page and len(page) == int(rs.per_page_count)):
        raise RuntimeError(f"BaoStock 分页中断：{rs.error_code}")
    return rows


def _roster_on(bs, day: date) -> tuple[frozenset[str], dict[str, str]]:
    rows = _bs_rows(bs.query_all_stock(day=day.isoformat()), ("code", "tradeStatus", "code_name"))
    if not rows or len({r[0] for r in rows}) != len(rows):
        raise ValueError("BaoStock 状态清单为空或重复")
    stocks = {code: name for code, _, name in rows if code.startswith(_STOCK_PREFIX)}
    if not stocks or any(not re.fullmatch(r"(?:sh|sz)\.[0-9]{6}", c) or not isinstance(n, str) or not n.strip()
                         for c, n in stocks.items()):
        raise ValueError("目标日股票名单为空或含无效名称/代码")
    return frozenset(to_tencent(code) for code, state, _ in rows if state == "0"), stocks


def _roster_with_retry(bs, day: date, attempts: int = 3) -> tuple[frozenset[str], dict[str, str]]:
    """目标日名册偶发失败；重试几次再判不可用，避免把暂停误成「停牌未证实」。"""
    last: Exception | None = None
    for i in range(attempts):
        try:
            return _roster_on(bs, day)
        except Exception as exc:  # 网络或供应方短时不可用
            last = exc
            if i + 1 < attempts:
                time.sleep(0.5 * (i + 1))
    raise last if last else RuntimeError("名册查询失败")


def _historical_halts(day: date) -> frozenset[str]:
    with _bs_session() as bs:
        return _roster_with_retry(bs, day)[0]


@dataclass
class MarketCalendar:
    """本批已收盘的实际交易日。历史确证停牌仅在遇到缺行时查询，每日全批最多查一次。"""
    sessions: pd.DatetimeIndex
    halted: dict[date, frozenset[str]] = field(default_factory=dict)
    stocks: dict[str, str] = field(default_factory=dict)  # 本批目标日的 BaoStock 原代码和名称
    query_halts: Callable[[date], frozenset[str]] | None = field(default=None, repr=False)
    covered_from: date | None = None  # 原始日历起点可能早于第一个开市日。
    _lock: Lock = field(default_factory=Lock, init=False, repr=False)

    def __post_init__(self):
        idx = self.sessions
        if (not isinstance(idx, pd.DatetimeIndex) or idx.empty or idx.hasnans or not idx.is_unique
                or not idx.is_monotonic_increasing or idx.tz is not None or not idx.equals(idx.normalize())):
            raise ValueError("交易日历必须为升序且不重复的本地交易日期")

    @property
    def target(self) -> date:
        return self.sessions[-1].date()

    def known_halt_days(self, code: str) -> set[date]:
        """只读本批已取得的确证记录，不发起历史补查。"""
        with self._lock:
            return {day for day, halted in self.halted.items() if code in halted}

    def is_halted(self, code: str, day: date) -> bool:
        # BaoStock 的会话是进程共享的；同一历史日的状态不能在行情线程间重复登录查询。
        with self._lock:
            if day not in self.halted:
                try:
                    self.halted[day] = self.query_halts(day) if self.query_halts else frozenset()
                except Exception as exc:
                    log.warning("无法核实 %s 停牌状态，无行仍按未知：%s", day, exc)
                    self.halted[day] = frozenset()
            return code in self.halted[day]


def calendar_bounds(cfg: Config, *, now: datetime | None = None) -> tuple[date, date]:
    """上海15:00（含）后可选当天，否则只考虑前一自然日及以前；缺日历即失败。"""
    clock = now if now is not None else datetime.now(SHANGHAI)
    clock = clock.astimezone(SHANGHAI) if clock.tzinfo is not None else clock.replace(tzinfo=SHANGHAI)
    end = clock.date() if clock.time() >= wall_time(15) else clock.date() - timedelta(days=1)
    if cfg.end_date:
        end = min(end, date.fromisoformat(cfg.end_date))
    start = min(date.fromisoformat(cfg.start_date), end - timedelta(days=31))
    return start, end


def resolve_market_calendar(cfg: Config, *, now: datetime | None = None) -> MarketCalendar:
    start, end = calendar_bounds(cfg, now=now)
    with _bs_session() as bs:
        rows = _bs_rows(bs.query_trade_dates(start_date=start.isoformat(), end_date=end.isoformat()),
                        ("calendar_date", "is_trading_day"))
        expected = pd.date_range(start, end)
        if (len(rows) != len(expected) or any(day != stamp.date().isoformat() or flag not in ("0", "1")
                                               for (day, flag), stamp in zip(rows, expected))):
            raise ValueError("交易日历不连续、过期或标记无效；不能推定最近收盘日")
        sessions = expected[[flag == "1" for _, flag in rows]]
        cal = MarketCalendar(sessions, query_halts=_historical_halts, covered_from=start)
        if cal.target < date.fromisoformat(cfg.start_date):
            raise ValueError("请求起点晚于最近已收盘交易日")
        try:
            cal.halted[cal.target], cal.stocks = _roster_with_retry(bs, cal.target)
        except Exception as exc:
            log.warning("当日停牌状态不可用，缺行不能认定停牌：%s", exc)
            cal.halted[cal.target] = frozenset()
        return cal


# --------------------------------------------------------------------------- #
# A 股主列表
# --------------------------------------------------------------------------- #
def _baostock_master() -> pd.DataFrame:
    rows = []
    with _bs_session() as bs:
        for back in range(20):
            day = (datetime.now() - timedelta(days=back)).strftime("%Y-%m-%d")
            rows = _bs_rows(bs.query_all_stock(day=day), ("code", "code_name"))
            if rows:
                break
    df = pd.DataFrame(rows, columns=["code", "code_name"])
    if df.empty:
        raise RuntimeError("baostock 返回空主列表")
    return df.rename(columns={"code": "code", "code_name": "name"})


def master_list(cfg: Config, force: bool = False) -> pd.DataFrame:
    """返回全 A 股/指数主列表：code, name, kind。"""
    path = CACHE_DIR / "master_list.csv"
    if path.exists() and not force:
        return pd.read_csv(path, dtype={"code": str})

    df = _baostock_master()
    df["code"] = df["code"].astype(str)
    # 仅保留 A 股个股。baostock 的 query_all_stock 同时返回 ETF/LOF/指数/债券，
    # 这里用交易所内股票代码段白名单过滤，而不是用后缀排除法。
    df = df[df["code"].str.startswith(_STOCK_PREFIX)].copy()
    df["kind"] = "stock"
    out = df[["code", "name", "kind"]].drop_duplicates("code").reset_index(drop=True)
    out.to_csv(path, index=False, encoding="utf-8-sig")
    log.info("主列表已缓存：%d 只", len(out))
    return out


def to_tencent(code: str) -> str:
    """baostock 风格代码 sh.600000 -> 腾讯风格 sh600000。"""
    return code.replace(".", "").strip().lower()


# --------------------------------------------------------------------------- #
# 行业分类
# --------------------------------------------------------------------------- #
def industry_map(cfg: Config, force: bool = False) -> dict[str, str]:
    """返回 {腾讯风格代码: 行业名}。

    数据源为 baostock 的证监会行业分类。注意这是**当前快照**而非历史分类，
    个股历史上改行业的极少，但这一近似会带来轻微的前视偏差（见 README 局限）。
    """
    path = CACHE_DIR / "industry.csv"
    if path.exists() and not force:
        df = pd.read_csv(path, dtype={"code": str})
    else:
        fields = ["code", "industry"]
        with _bs_session() as bs:
            rows = _bs_rows(bs.query_stock_industry(), fields)
        if not rows:
            log.warning("行业分类获取失败，返回空映射")
            return {}
        df = pd.DataFrame(rows, columns=fields)
        df = df.rename(columns={"code": "code_raw"})
        df["code"] = df["code_raw"].map(to_tencent)
        df["industry"] = df["industry"].astype(str).str.strip()
        df = df[["code", "industry"]]
        df.to_csv(path, index=False, encoding="utf-8-sig")
        log.info("行业分类已缓存：%d 只", len(df))

    blank = df["industry"].isin(["", "None", "nan"])
    df = df[~blank]
    return dict(zip(df["code"], df["industry"]))


# --------------------------------------------------------------------------- #
# 单只 K 线（不复权，成交额元、成交量手）
# --------------------------------------------------------------------------- #
_BLANK_TOKENS = frozenset({"", "nan", "none", "null"})


def _is_blank(value) -> bool:
    return str(value).strip().lower() in _BLANK_TOKENS


def _normalize_halt_rows(df: pd.DataFrame, code: str) -> pd.DataFrame:
    """把 BaoStock 的停牌行归零，其余缺量仍按数据缺失报错。

    停牌当日 BaoStock 把 volume/amount 写成空字符串，并把 OHLC 四个价重复成同一个值；
    pandas 的 ``pd.to_numeric`` 会把空串静默转成 NaN（不抛错），若不归零就会在
    ``_validate_bars`` 里被判成"日线数值无效"，把正常的停牌表示误报为脏数据。

    判据是"两列同时为空且四个价彼此相等"（当日无价格区间），不拿前收做比较：
    长停牌期间供应方会在停牌中改掉这个重复价（实测 sh600027 2024-07-19..08-01 停牌，
    07-25 起四个价由 6.08 变成 5.93），要求等于前收会把正常停牌判成脏数据；
    而增量抓取的窗口若正好从停牌日开始，也取不到前一行。
    缺量但四个价不相等（说明当天真的成交过，只是量没给）、或两列只有一侧为空，
    都按来源数据损坏报错，不静默补零——把真缺口洗成零成交比直接失败更危险。
    """
    vol_blank = df["volume"].map(_is_blank)
    amt_blank = df["amount"].map(_is_blank)
    if (vol_blank != amt_blank).any():
        raise ValueError(f"{code} 成交量为空但成交额有值（或相反），停牌形态不成立")
    if not vol_blank.any():
        return df
    price = df[[*_PRICE_COLS]].apply(pd.to_numeric, errors="coerce")
    flat = price.eq(price.iloc[:, [0]].to_numpy()).all(axis=1)
    moved = vol_blank & ~flat
    if moved.any():
        days = "、".join(str(d) for d in df.loc[moved, "date"].head(3))
        raise ValueError(f"{code} 有 {int(moved.sum())} 行无成交量但四个价不相等（如 {days}），"
                         f"不能按停牌处理")
    out = df.copy()
    # 写字符串 "0" 而不是数字 0：pandas 3.0 会把这两列推断成不可变 str dtype，
    # 直接赋整数会抛 TypeError；写成 "0" 后下游 pd.to_numeric(errors="raise") 仍然严格。
    out.loc[vol_blank, "volume"] = "0"
    out.loc[vol_blank, "amount"] = "0"
    return out


def fetch_kline(code: str, cfg: Config, *, start: date | None = None,
                end: date | None = None) -> pd.DataFrame:
    """不复权 OHLC 搭配截至报价日已生效的累计后复权乘数；不回填未来事件。"""
    tcode = to_tencent(code)
    if not re.fullmatch(r"(?:sh|sz)[0-9]{6}", tcode):
        raise ValueError(f"无效证券代码：{code!r}")
    bs_code = f"{tcode[:2]}.{tcode[2:]}"
    start = start or date.fromisoformat(cfg.start_date)
    end = end or resolve_market_calendar(cfg).target
    is_index = tcode in {*REFERENCE_INDICES, to_tencent(cfg.benchmark)}
    with _bs_session() as bs:
        # tradestatus 与行情同一次请求取回：0=停牌。它只用于本次校验，
        # 不进缓存列（见下），避免改缓存 schema；有它就不必再按日回查全市场停牌表。
        fields = (*_BS_BAR_FIELDS, "tradestatus")
        rs = bs.query_history_k_data_plus(bs_code, ",".join(fields), start_date=start.isoformat(),
                                          end_date=end.isoformat(), frequency="d", adjustflag="3")
        raw_rows = _bs_rows(rs, fields)
        halt_dates = frozenset(row[0] for row in raw_rows if row[-1] == "0")
        rows = [row[:-1] for row in raw_rows]
        events = []
        if rows and not is_index:
            # 从沪深开市之前起查，增量/短窗口也必须继承此前累计因子，而非重新锚为1。
            events = _bs_rows(bs.query_adjust_factor(bs_code, start_date="1990-01-01", end_date=end.isoformat()),
                              ("code", "dividOperateDate", "backAdjustFactor"))
    df = pd.DataFrame(rows, columns=_BS_BAR_FIELDS)
    # 0.9.40 实盘 ResultData.adjustflag 头为空；股票和指数逐行才返回所请求的 '3'。
    if not df.pop("adjustflag").eq("3").all():
        raise ValueError(f"{tcode} 未返回不复权日线")
    if not df.code.eq(bs_code).all() or any(c != bs_code for c, _, _ in events):
        raise ValueError(f"{tcode} 行情或复权因子证券代码不匹配")
    df = _normalize_halt_rows(df, tcode)
    df["code"] = tcode
    df["volume"] = pd.to_numeric(df.volume, errors="raise") / 100.0
    df["date"] = pd.to_datetime(df.date, errors="raise")
    df["adj_factor"] = 1.0
    if events:
        factor = pd.Series([float(v) for _, _, v in events],
                           index=pd.to_datetime([d for _, d, _ in events], errors="raise")).sort_index()
        if (factor.index.has_duplicates or factor.index.hasnans or not np.isfinite(factor).all()
                or (factor <= 0).any() or not factor.index.equals(factor.index.normalize())):
            raise ValueError(f"{tcode} 复权日期或累计因子无效")
        df["adj_factor"] = factor.reindex(df.date, method="ffill").fillna(1.0).to_numpy()
    frame = _dated_bars(df, tcode, start=start, end=end)
    _validate_bars(frame, is_index)
    out = frame.reset_index()
    # 把本次请求自带的停牌标记交给调用方：省掉逐日回查全市场停牌表（曾占抓取总时长的九成）。
    out.attrs["halt_dates"] = frozenset(d for d in halt_dates if start.isoformat() <= d <= end.isoformat())
    return out


# --------------------------------------------------------------------------- #
# 批量快照（截面字段）
# --------------------------------------------------------------------------- #
def fetch_snapshot(codes: Sequence[str], batch: int = 200) -> pd.DataFrame:
    """批量取实时快照：总市值、流通市值、换手率、PE、PB、量比等。"""
    sess = _session()
    tcs = [to_tencent(c) for c in codes]
    recs = []
    for i in range(0, len(tcs), batch):
        chunk = tcs[i : i + batch]
        url = "https://qt.gtimg.cn/q=" + ",".join(chunk)
        try:
            r = _get(sess, url)
            r.encoding = "gbk"
        except RuntimeError as exc:
            log.warning("快照批次 %d 失败: %s", i // batch, exc)
            continue
        for line in r.text.split("\n"):
            line = line.strip()
            if not line.startswith("v_") or "~" not in line:
                continue
            head, _, payload = line.partition("=")
            f = payload.strip().strip('";').split("~")
            if len(f) < 50:
                continue
            recs.append(
                {
                    "code": head[2:].strip(),
                    "name": f[1],
                    "price": _num(f[3]),
                    "prev_close": _num(f[4]),
                    "open": _num(f[5]),
                    "volume": _num(f[6]),
                    "turnover": _num(f[38]),        # 换手率 %
                    "pe_ttm": _num(f[39]),
                    "amplitude": _num(f[43]),
                    "float_mv": _num(f[44]),        # 流通市值（亿）
                    "total_mv": _num(f[45]),        # 总市值（亿）
                    "pb": _num(f[46]),
                    "limit_up": _num(f[47]),
                    "limit_down": _num(f[48]),
                }
            )
        time.sleep(0.05)
    df = pd.DataFrame(recs)
    if not df.empty:
        span = (df["limit_up"] - df["limit_down"]) / df["prev_close"].replace(0, pd.NA)
        df["limit_pct"] = span.round(3)  # 0.20=20cm, 0.10=10cm, 0.05=5cm(ST)
    return df


# --------------------------------------------------------------------------- #
# 批量下载 + 缓存
# --------------------------------------------------------------------------- #
def _cache_path(code: str) -> Path:
    code = to_tencent(code)
    if not re.fullmatch(r"(?:sh|sz)\d{6}", code, flags=re.ASCII):
        raise ValueError(f"无效证券代码：{code!r}")
    return RAW_DIR / _RAW_VERSION / f"{code}.csv"


def load_cached(code: str) -> pd.DataFrame | None:
    p = _cache_path(code)
    if not p.exists():
        if (RAW_DIR / p.name).exists():
            raise ValueError(f"{p.name} 仅有旧腾讯缓存；请重新下载 BaoStock 不复权行情，旧文件保持原样")
        return None
    frame = _dated_bars(pd.read_csv(p), to_tencent(code))
    if frame.empty:
        raise ValueError(f"{p.name} 行情缓存为空，请重新下载")
    _validate_bars(frame, to_tencent(code) in REFERENCE_INDICES)
    return frame.reset_index()


_BAR_COLUMNS = [*KLINE_COLS, "code"]
_FRESH = {"cached", "incremental", "full", "rebased"}


class _Incomplete(RuntimeError):
    def __init__(self, status, detail):
        super().__init__(detail)
        self.status = status


def _dated_bars(frame, code, *, start=None, end=None):
    """先限定返回窗口再核验价量，且永不静默去重/舍弃损坏的历史行。"""
    if not set(_BAR_COLUMNS).issubset(frame.columns):
        raise ValueError(f"{code} 日线缺少 不复权 OHLCV、amount、adj_factor 或标识字段；旧缓存必须重新下载")
    frame = frame[_BAR_COLUMNS].copy()
    dates = pd.DatetimeIndex(pd.to_datetime(frame.pop("date"), errors="raise"))
    if dates.hasnans or dates.tz is not None or not dates.equals(dates.normalize()):
        raise ValueError(f"{code} 日期为空、带时区或含非日线时间")
    frame.index = dates.rename("date")
    if start is not None:
        frame = frame.loc[(frame.index >= pd.Timestamp(start)) & (frame.index <= pd.Timestamp(end))]
    if frame.index.has_duplicates or not frame.code.eq(code).all():
        raise ValueError(f"{code} 返回重复日期或证券代码不符")
    fields = [*_PRICE_COLS, "volume", "amount", "adj_factor"]
    frame[fields] = frame[fields].apply(pd.to_numeric, errors="raise")
    return frame.sort_index()


_DEFECT_CACHE: dict[float, frozenset[tuple[str, str, str]]] = {}


def known_defects() -> frozenset[tuple[str, str, str]]:
    """读登记过的上游单行缺陷 (证券, 日期, 字段)；文件不存在就不放行任何行。"""
    if not KNOWN_DEFECTS.exists():
        return frozenset()
    try:
        mtime = KNOWN_DEFECTS.stat().st_mtime
        if mtime in _DEFECT_CACHE:
            return _DEFECT_CACHE[mtime]
        frame = pd.read_csv(KNOWN_DEFECTS, dtype=str)
    except (OSError, ValueError, pd.errors.ParserError) as exc:
        log.warning("已知缺陷清单读取失败，本次不放行任何行：%s", exc)
        return frozenset()
    need = {"code", "date", "field"}
    if not need.issubset(frame.columns):
        log.warning("已知缺陷清单缺少列 %s，本次不放行任何行", sorted(need - set(frame.columns)))
        return frozenset()
    table = frozenset(
        (str(c).strip(), str(d).strip()[:10], str(f).strip())
        for c, d, f in zip(frame["code"], frame["date"], frame["field"])
    )
    _DEFECT_CACHE[mtime] = table
    return table


def _check_amount_volume(frame) -> None:
    """有成交必须同时有成交额，反之亦然；只放行登记过的单行缺陷。"""
    inconsistent = (frame["amount"] == 0) != (frame["volume"] == 0)
    if not inconsistent.any():
        return
    allowed = {(code, day) for code, day, col in known_defects() if col in ("amount", "volume")}
    tolerated, rejected = [], []
    for stamp in frame.index[inconsistent]:
        pair = (str(frame.at[stamp, "code"]), pd.Timestamp(stamp).strftime("%Y-%m-%d"))
        (tolerated if pair in allowed else rejected).append(pair)
    for code, day in tolerated:
        log.warning("%s %s 的量/额矛盾已登记为上游缺陷，按原值保留", code, day)
    if rejected:
        raise ValueError(f"成交量与成交额不匹配且未登记：{rejected[:3]}")


def _validate_bars(frame, is_index):
    prices = frame[_PRICE_COLS].to_numpy(dtype=float)
    if (not np.isfinite(frame[[*_PRICE_COLS, "volume", "amount", "adj_factor"]]).all().all()
            or (prices <= 0).any() or (frame.volume < 0).any() or (frame.amount < 0).any()
            or (frame.adj_factor <= 0).any() or (is_index and not frame.adj_factor.eq(1).all())
            or (frame.high < frame[["open", "close"]].max(axis=1)).any()
            or (frame.low > frame[["open", "close"]].min(axis=1)).any()):
        raise ValueError("日线数值无效、实际交易锚不为正或 OHLC 区间矛盾")
    _check_amount_volume(frame)


def _check_halt_conflicts(frame, days):
    if days and frame.index[frame.volume > 0].isin(pd.DatetimeIndex(days)).any():
        raise ValueError('已证实的停牌日出现成交记录，拒绝写入')


def _target_status(frame, code, cal, is_index, proven_halt=()):
    target = pd.Timestamp(cal.target)
    halted = not is_index and (cal.target.isoformat() in proven_halt or cal.is_halted(code, cal.target))
    has_row = target in frame.index
    if has_row and (not np.isfinite(frame.at[target, 'volume']) or frame.at[target, 'volume'] < 0):
        raise ValueError("目标日成交量无效")
    if not has_row or frame.at[target, 'volume'] == 0:
        if halted:
            raise _Incomplete("suspended", "名册明确该证券目标日停牌，不生成价格行")
        if not has_row:
            raise _Incomplete("missing_target", "来源未返回目标日，停牌未证实；未写行情")
        raise _Incomplete("no_trade_unconfirmed", "目标日零成交量，不能证实有效报价或停牌")
    if halted:
        raise _Incomplete("invalid", "供应方有成交，但名册确认当日停牌；来源冲突")


def _check_session_dates(frame, cal):
    # 只在本批官方日历的覆盖区间内判断，不推定缺行原因。
    within = frame.index[frame.index >= pd.Timestamp(cal.covered_from or cal.sessions[0])]
    if not within.isin(cal.sessions).all():
        raise ValueError("日线含权威交易日历以外的日期")


def _check_sessions(frame, code, cal, is_index, start, proven_halt=None):
    expected = cal.sessions[cal.sessions >= pd.Timestamp(start)]
    missing = expected.difference(frame.index[frame.volume > 0])
    for ts in missing:
        # proven_halt 来自同一份请求里的 tradestatus=0，是直接的停牌证据，
        # 不必再按日回查全市场停牌快照（每天 5–11s）。
        if is_index or (
            ts.date().isoformat() not in (proven_halt or ()) and not cal.is_halted(code, ts.date())
        ):
            raise _Incomplete("missing_sessions", f"{ts.date()} 缺有效日线且未证实停牌，保留旧缓存")


def save_fetch_table(frame: pd.DataFrame, path: Path, *, write_index=False):
    """在同目录生成并刷盘，只有完整写入才一次性替换目标。"""
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.fetch-', suffix='.tmp', delete=False) as temp:
        tmp = Path(temp.name)
    try:
        with tmp.open('w', encoding='utf-8-sig', newline='') as stream:
            frame.to_csv(stream, index=write_index)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _download_one(code: str, cfg: Config, force: bool, cal: MarketCalendar, sources=None) -> dict:
    from .fetch_sources import align_overlap, guarded_call

    code = to_tencent(code)
    target = cal.target
    is_index = code in {*REFERENCE_INDICES, to_tencent(cfg.benchmark)}
    original_rows, last = 0, None

    provider = sources.primary if sources else "baostock"
    attempted = []
    cache_source = "none"
    observed = None

    def result(status, detail=""):
        return {"code": code, "target_date": str(target), "last_date": str(last) if last else None,
                "source": "+".join(attempted) or "cache", "cache_source": cache_source,
                "rows": original_rows, "status": status, "fresh": status in _FRESH, "detail": detail}

    proven_halt = set()

    def request(start):
        nonlocal observed
        if provider not in attempted:
            attempted.append(provider)
        fetch = fetch_kline if provider == 'baostock' else sources.feed.fetch_kline
        try:
            if provider == 'baostock' and sources and sources.feed is not None:
                df = guarded_call(fetch, code, cfg, start=start, end=target)
            else:
                df = fetch(code, cfg, start=start, end=target)
        except (OSError, RuntimeError, ImportError) as exc:
            raise _Incomplete('error', str(exc)) from exc
        proven_halt.update(df.attrs.get('halt_dates', ()))
        if df.empty:
            df = pd.DataFrame(columns=_BAR_COLUMNS)
        out = _dated_bars(df, code, start=start, end=target)
        _check_session_dates(out, cal)
        out['source'] = provider
        if provider == 'baostock':
            observed = out
        elif observed is not None and not observed.empty:
            _validate_bars(observed, is_index)
            _validate_bars(out, is_index)
            out = align_overlap(observed, out)
            out = pd.concat([observed, out.loc[~out.index.isin(observed.index)]]).sort_index()
        _check_halt_conflicts(out, proven_halt)
        _target_status(out, code, cal, is_index, proven_halt)
        _validate_bars(out, is_index)
        return out

    try:
        path = _cache_path(code)
        old = None
        start = date.fromisoformat(cfg.start_date)
        repair = False
        if path.exists():
            raw = pd.read_csv(path)
            old = _dated_bars(raw, code)
            if 'source' in raw:
                if not raw.source.isin(['baostock', 'tushare', 'inbox']).all():
                    raise ValueError('缓存含无效来源')
                old['source'] = raw.set_index(pd.to_datetime(raw.date)).source
            else:
                old['source'] = 'baostock'  # 此版本目录的旧文件只由 BaoStock 写入。
            cache_source = '+'.join(sorted(old.source.unique()))
            if old.empty:
                raise ValueError("已有缓存无可校验的历史日线")
            original_rows, last = len(old), old.index[-1].date()
            if last > target:
                raise _Incomplete("cache_ahead", "缓存含晚于本批已收盘日的行；不采信、不截断")
            _check_session_dates(old, cal)
            start = min(start, old.index[0].date())  # --force 也不得丢掉更早历史。
            try:
                _validate_bars(old, is_index)
            except ValueError:
                if not force:
                    raise
                repair = True  # 仅在完整重取且旧日期全部覆盖后允许修复。
            if not repair and not force and last == target:
                _check_halt_conflicts(old, cal.known_halt_days(code))
                _target_status(old, code, cal, is_index)
                if is_index:
                    _check_sessions(old, code, cal, True, start)
                return result("cached", "已有目标日完整有效的日线")

        def prepare():
            incremental = old is not None and not force
            # inbox 行（data/inbox 导入）与 Tushare 一样要按重叠日逐列核对后才能接续。
            cross = old is not None and (provider == 'tushare' or old.source.ne('baostock').any())
            anchors = old.index[-3:] if incremental else None
            if cross and incremental:
                traded = old.index[old.volume > 0][-3:]
                if traded.empty:
                    raise ValueError('跨源缓存无成交锚点，拒绝接续')
                anchors = old.index[old.index >= min(traded[0], anchors[0])]
            incoming = request(anchors[0].date() if incremental else start)
            if cross:
                if repair:
                    raise ValueError('拒绝以跨源行情修复损坏的缓存')
                required = anchors if incremental else old.index
                for ts in required.difference(incoming.index):
                    # BaoStock 可记录零量停牌行，而 Tushare 当日无行。只为确证停牌保留旧行。
                    if (is_index or old.at[ts, 'volume'] != 0 or old.at[ts, 'amount'] != 0 or
                            (ts.date().isoformat() not in proven_halt and not cal.is_halted(code, ts.date()))):
                        raise _Incomplete('incomplete_history', f'来源缺少历史日期 {ts.date()} 且不能确证零量停牌')
                incoming = align_overlap(old, incoming)
                out = pd.concat([old, incoming.loc[~incoming.index.isin(old.index)]]).sort_index()
                status = 'incremental' if incremental else 'full'
            elif incremental:
                if not anchors.isin(incoming.index).all():
                    raise _Incomplete('incomplete_history', '供应方短页遗漏历史锚点，不能验证历史连续性')
                shared = incoming.loc[anchors]
                if ((old.loc[anchors, 'volume'] > 0) & (shared.volume == 0)).any():
                    raise ValueError('历史锚点从有成交变为零量，拒绝覆盖')
                cols = [*_PRICE_COLS, 'adj_factor']
                if np.allclose(old.loc[anchors, cols], shared[cols], rtol=0, atol=1e-10):
                    out = pd.concat([old.loc[old.index < anchors[0]], incoming])
                    status = 'incremental'
                else:
                    out, status = request(start), 'rebased'
            else:
                out, status = incoming, 'full'
            if status != 'incremental' and old is not None and not old.index.isin(out.index).all():
                raise _Incomplete('incomplete_history', '全量结果缺少已有历史日期，拒绝替换旧缓存')
            needed = start if is_index else (last + timedelta(days=1) if incremental and status == 'incremental'
                                             else out.index[0].date())
            _check_sessions(out, code, cal, is_index, needed, proven_halt)
            _check_halt_conflicts(out, cal.known_halt_days(code) | {date.fromisoformat(d) for d in proven_halt})
            _validate_bars(out, is_index)
            return out, status

        try:
            out, status = prepare()
        except _Incomplete as exc:
            if (not sources or sources.feed is None or provider != 'baostock' or
                    exc.status not in ('error', 'missing_target', 'missing_sessions', 'incomplete_history')):
                raise
            provider = 'tushare'
            out, status = prepare()
        path.parent.mkdir(parents=True, exist_ok=True)
        save_fetch_table(out, path, write_index=True)
        cache_source = '+'.join(sorted(out.source.unique()))
        original_rows, last = len(out), target
        return result(status)
    except _Incomplete as exc:
        return result(exc.status, str(exc))
    except (ValueError, KeyError, TypeError, pd.errors.ParserError) as exc:
        return result("invalid", str(exc))
    except Exception as exc:  # 单证券失败须可见，但不应中止其余证券的验证。
        return result("error", f"{type(exc).__name__}: {exc}")


def download_all(codes: Iterable[str], cfg: Config, force: bool = False, workers: int = 12,
                 *, calendar: MarketCalendar | None = None, sources=None) -> pd.DataFrame:
    """全批只解析一次收盘目标；rows 是保留的实际行数，不是行情已新的标记。"""
    cal = calendar
    if cal is None:
        cal = sources.calendar(cfg) if sources is not None else resolve_market_calendar(cfg)
    codes = list(dict.fromkeys(to_tencent(c) for c in codes))
    if workers < 1 or not codes:
        raise ValueError("工作线程与证券清单均须非空")
    recs = []
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futures = [ex.submit(_download_one, c, cfg, force, cal, sources) for c in codes]
        for n, fut in enumerate(as_completed(futures), 1):
            recs.append(fut.result())
            if n % 200 == 0 or n == len(codes):
                log.info("下载进度 %d/%d  用时 %.0fs", n, len(codes), time.time() - t0)
    return pd.DataFrame(recs).sort_values('code').reset_index(drop=True)


def load_panel(
    codes: Sequence[str], cfg: Config, min_rows: int = 60
) -> dict[str, pd.DataFrame]:
    """从缓存读取面板数据。

    只读新版 BaoStock 缓存：从未下载、或只留着旧腾讯文件的标的直接跳过，
    不拿旧 schema 顶替（那会静默改掉成交额与复权口径）。跳过的旧文件留原样并告警。
    """
    panel: dict[str, pd.DataFrame] = {}
    for c in codes:
        tcode = to_tencent(c)
        if not _cache_path(tcode).exists():
            if (RAW_DIR / f"{tcode}.csv").exists():
                log.warning("%s 仅剩旧腾讯缓存，未纳入面板；请用 01_fetch 重新下载", tcode)
            continue
        df = load_cached(tcode)
        if df is None or len(df) < min_rows:
            continue
        panel[tcode] = df
    return panel
