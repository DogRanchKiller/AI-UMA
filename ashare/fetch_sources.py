"""01_fetch 的逐批来源选择与跨供应方价格基准核验。"""
from __future__ import annotations

import logging
import os
import socket
import time
from contextlib import contextmanager
from contextvars import ContextVar
from types import SimpleNamespace
from dataclasses import dataclass
from datetime import datetime

import numpy as np

from . import datasource as ds

log = logging.getLogger(__name__)


# 仅在当前 auto 请求的 SDK 会话中启用。锁由 datasource._bs_session 持有。
_guard_active = ContextVar('guard_baostock', default=False)


def guarded_call(func, *args, **kwargs):
    token = _guard_active.set(True)
    try:
        return func(*args, **kwargs)
    finally:
        _guard_active.reset(token)


class _BoundedSocket(socket.socket):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.deadline = time.monotonic() + 60
        self.settimeout(10)

    def recv(self, *args, **kwargs):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError('BaoStock 会话超时')
        self.settimeout(min(10, remaining))
        chunk = super().recv(*args, **kwargs)
        if not chunk:
            raise ConnectionError('BaoStock 在完整应答前断开连接')
        return chunk


@contextmanager
def sdk_transport():
    if not _guard_active.get():
        yield
        return
    import baostock.util.socketutil as transport
    previous = transport.socket
    opened = []

    def create(*args, **kwargs):
        stream = _BoundedSocket(*args, **kwargs)
        opened.append(stream)
        return stream

    transport.socket = SimpleNamespace(socket=create, AF_INET=socket.AF_INET, SOCK_STREAM=socket.SOCK_STREAM)
    try:
        yield
    finally:
        transport.socket = previous
        for stream in opened:
            stream.close()


@dataclass
class Sources:
    mode: str
    feed: object | None
    calendar_source: str = 'baostock'
    roster_source: str = 'baostock'

    @classmethod
    def configured(cls, mode):
        if mode not in ('auto', 'baostock', 'tushare'):
            raise ValueError('未知行情来源')
        token = os.environ.get('TUSHARE_TOKEN', '').strip() if mode != 'baostock' else ''
        if mode == 'tushare' and not token:
            raise ValueError('--source tushare 需要 TUSHARE_TOKEN')
        if token:
            from .tushare_feed import TushareFeed
            return cls(mode, TushareFeed(token))
        return cls(mode, None)

    def calendar(self, cfg):
        if self.feed is None:
            return ds.resolve_market_calendar(cfg)
        from . import tushare_market as market
        # 配置无效是本地失败，不触发任何网络请求。
        ds.calendar_bounds(cfg)
        if self.mode != 'tushare':
            try:
                cal = guarded_call(ds.resolve_market_calendar, cfg)
            except (RuntimeError, ValueError, OSError, ImportError):
                log.warning('BaoStock 日历不可用，切换至 Tushare')
            else:
                primary_halts = cal.query_halts

                def halts(day):
                    if primary_halts:
                        try:
                            return guarded_call(primary_halts, day)
                        except (RuntimeError, ValueError, OSError):
                            pass
                    return market.confirmed_halts(self.feed, day)

                cal.query_halts = halts
                if not cal.stocks:
                    self.roster_source = 'unknown'
                    cal.halted.pop(cal.target, None)
                    try:
                        cal.stocks = market.load_roster(self.feed, cal.target, today=datetime.now(ds.SHANGHAI).date())
                        self.roster_source = 'tushare' if cal.stocks else 'unknown'
                    except (ValueError, RuntimeError, OSError):
                        log.warning('Tushare 目标日名册不可用')
                return cal
        self.calendar_source = self.roster_source = 'tushare'
        cal = market.resolve_calendar(self.feed, cfg)
        if not cal.stocks:
            self.roster_source = 'unknown'
        return cal

    @property
    def primary(self):
        return 'tushare' if self.mode == 'tushare' else self.calendar_source


def align_overlap(reference, incoming):
    """按共同交易行验证市场口径，传入因子归一到 reference 已落盘基准。"""
    shared = reference.index.intersection(incoming.index)
    if shared.empty or not (reference.loc[shared, 'volume'] > 0).any():
        raise ValueError('跨源无共同成交锚点，拒绝接续')
    a, b = reference.loc[shared], incoming.loc[shared]
    # 绝对容差仅覆盖报价最末位的小数舍入，不能掩盖单位换算错误。
    for col, atol in [('open', .00051), ('close', .00051), ('high', .00051), ('low', .00051),
                      ('volume', .0051), ('amount', .51)]:
        if not np.allclose(a[col], b[col], rtol=0, atol=atol):
            raise ValueError(f'跨源重叠 {col} 不一致，保留旧缓存')
    ratio = (a.adj_factor / b.adj_factor).to_numpy()
    if not np.isfinite(ratio).all() or not np.allclose(ratio, ratio[-1], rtol=1e-4, atol=0):
        raise ValueError('跨源重叠累计因子比例不稳定，保留旧缓存')
    out = incoming.copy()
    out['adj_factor'] = out.adj_factor * ratio[-1]
    return out
