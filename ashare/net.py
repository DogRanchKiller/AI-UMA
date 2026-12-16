"""HTTP 取数：先直连，失败再走系统代理（没配代理时只直连）。

本机环境变量里配了本地代理（HTTP_PROXY），东财接口经代理时常报 ProxyError；
国内行情站直连更稳，所以默认 trust_env=False，直连失败才退回系统代理。

东财会断开请求太多的电脑（12-05 下午起快照、分时资金、日线接口时断时续），所以发往东财的请求：
两个之间至少隔 EM_GAP 秒；同一个接口这次运行里试满 RETRIES 轮还没取到，之后就不再请求它、直接抛错，
调用方照旧改用腾讯、BaoStock、同花顺这些备用来源。下一次运行重新试。
"""
from __future__ import annotations

import time
from contextvars import ContextVar
from urllib.parse import urlsplit

import requests

HEADERS = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://quote.eastmoney.com/'}
TIMEOUT = 10
RETRIES = 3
EM_GAP = 1.0
repair_deadline = ContextVar('repair_deadline', default=float('inf'))

_sessions: dict[bool, requests.Session] = {}
_em_last = float('-inf')                # 上一个东财请求结束的时刻（monotonic）
_em_down: dict[str, Exception] = {}     # 这次运行里已经试满还没取到的东财接口


class MarketRedirect(requests.RequestException):
    """原行情接口重定向，不能将其他主机的延时报价当成原接口成功。"""


def _session(trust_env: bool) -> requests.Session:
    if trust_env not in _sessions:
        s = requests.Session()
        s.trust_env = trust_env
        s.headers.update(HEADERS)
        _sessions[trust_env] = s
    return _sessions[trust_env]


def get_json(url: str, params: dict | None = None, *, retries: int = RETRIES):
    """GET 并解析 JSON；每轮先直连，配了代理再走代理。全部失败时抛出直连那次的异常：
    代理那次几乎总是 ProxyError，看不出东财到底怎么了。"""
    global _em_last
    parts = urlsplit(url)
    endpoint = f'{parts.hostname}{parts.path}'
    eastmoney = (parts.hostname or '').endswith('eastmoney.com')
    if eastmoney and endpoint in _em_down:
        raise requests.ConnectionError(f'{endpoint} 这次运行里已经连不上，不再请求') from _em_down[endpoint]
    # 没配代理时 trust_env 那次也是直连，等于同一个请求连发两遍。环境里只有 NO_PROXY 时
    # get_environ_proxies 也非空（{'no': ...}），要看这个地址实际选不选得到代理
    proxy = requests.utils.select_proxy(url, requests.utils.get_environ_proxies(url))
    routes = (False, True) if proxy else (False,)
    direct = None
    for attempt in range(retries):
        for trust_env in routes:
            if eastmoney and (wait := _em_last + EM_GAP - time.monotonic()) > 0:
                time.sleep(wait)
            remaining = repair_deadline.get() - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('补历史时间预算已用完')
            try:
                r = _session(trust_env).get(url, params=params, timeout=min(TIMEOUT, remaining),
                                            allow_redirects=not eastmoney)
                if eastmoney and 300 <= r.status_code < 400:
                    raise MarketRedirect(f'{endpoint} HTTP {r.status_code} 重定向，未跟随')
                r.raise_for_status()
                return r.json()
            except MarketRedirect as exc:
                _em_down[endpoint] = exc
                raise
            except (requests.RequestException, ValueError) as exc:
                if not trust_env:
                    direct = exc
            finally:
                if eastmoney:
                    _em_last = time.monotonic()
        time.sleep(0.5 * (attempt + 1))
    if eastmoney:
        _em_down[endpoint] = direct
    raise direct
