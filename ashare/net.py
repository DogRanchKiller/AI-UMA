"""HTTP 取数：先直连，失败再走系统代理。

本机环境变量里配了本地代理（HTTP_PROXY），东财接口经代理时常报 ProxyError；
国内行情站直连更稳，所以默认 trust_env=False，直连失败才退回系统代理。
"""
from __future__ import annotations

import time
from contextvars import ContextVar

import requests

HEADERS = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://quote.eastmoney.com/'}
TIMEOUT = 10
RETRIES = 3
repair_deadline = ContextVar('repair_deadline', default=float('inf'))

_sessions: dict[bool, requests.Session] = {}


def _session(trust_env: bool) -> requests.Session:
    if trust_env not in _sessions:
        s = requests.Session()
        s.trust_env = trust_env
        s.headers.update(HEADERS)
        _sessions[trust_env] = s
    return _sessions[trust_env]


def get_json(url: str, params: dict | None = None, *, retries: int = RETRIES):
    """GET 并解析 JSON；每轮先直连再代理。全部失败时抛出直连那次的异常：
    代理那次几乎总是 ProxyError，看不出东财到底怎么了。"""
    direct = None
    for attempt in range(retries):
        for trust_env in (False, True):
            remaining = repair_deadline.get() - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('补历史时间预算已用完')
            try:
                r = _session(trust_env).get(url, params=params, timeout=min(TIMEOUT, remaining))
                r.raise_for_status()
                return r.json()
            except (requests.RequestException, ValueError) as exc:
                if not trust_env:
                    direct = exc
        time.sleep(0.5 * (attempt + 1))
    raise direct
