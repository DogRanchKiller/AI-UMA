"""net.get_json：东财两个请求至少隔 EM_GAP 秒；同一个东财接口一次运行里试满还没取到就不再请求；没配代理不重复发。"""
from types import SimpleNamespace

import pytest
import requests

from ashare import net

ULIST = 'https://push2.eastmoney.com/api/qt/ulist.np/get'
KLINE = 'https://push2his.eastmoney.com/api/qt/stock/kline/get'
QQ = 'https://web.ifzq.gtimg.cn/appstock/app/fqkline/get'


@pytest.fixture
def wire(monkeypatch):
    """假会话、假时钟：记下每个请求（地址、走不走代理、开始时刻）和每次等待；fail 里的地址都被服务器断开。"""
    clock, calls, waits, fail = [0.0], [], [], set()

    def sleep(seconds):
        waits.append(round(seconds, 3))
        clock[0] += seconds

    def session(trust_env):
        def get(url, params=None, timeout=None, allow_redirects=True):
            calls.append((url, trust_env, round(clock[0], 3)))
            clock[0] += 0.2
            if url in fail:
                raise requests.ConnectionError('Remote end closed connection without response')
            return SimpleNamespace(status_code=200, raise_for_status=lambda: None, json=lambda: {'rc': 0})
        return SimpleNamespace(get=get)

    monkeypatch.setattr(net, '_session', session)
    monkeypatch.setattr(net, '_em_down', {})
    monkeypatch.setattr(net, '_em_last', float('-inf'))
    monkeypatch.setattr(net.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(net.time, 'sleep', sleep)
    # 本机环境里只有 NO_PROXY：不算配了代理
    monkeypatch.setattr(net.requests.utils, 'get_environ_proxies', lambda url, no_proxy=None: {'no': 'localhost,127.0.0.1'})
    return SimpleNamespace(calls=calls, waits=waits, fail=fail)


def test_eastmoney_requests_at_least_a_second_apart(wire):
    for url in (ULIST, KLINE, ULIST):
        assert net.get_json(url) == {'rc': 0}
    assert wire.waits == [net.EM_GAP, net.EM_GAP]          # 每个请求 0.2 秒，上一个结束后再等满 1 秒
    assert [t for *_, t in wire.calls] == [0, 1.2, 2.4]


def test_delay_redirect_never_followed_or_retried(wire, monkeypatch):
    def redirect(url, **kw):
        wire.calls.append((url, kw['allow_redirects']))
        return SimpleNamespace(status_code=302)

    monkeypatch.setattr(net, '_session', lambda trust_env: SimpleNamespace(get=redirect))
    with pytest.raises(net.MarketRedirect, match='HTTP 302'):
        net.get_json(ULIST)
    with pytest.raises(requests.ConnectionError, match='不再请求'):
        net.get_json(ULIST)
    assert wire.calls == [(ULIST, False)]


def test_refused_endpoint_not_requested_again_this_run(wire):
    wire.fail.add(ULIST)
    with pytest.raises(requests.ConnectionError, match='without response'):
        net.get_json(ULIST)
    assert [(url, proxy) for url, proxy, _ in wire.calls] == [(ULIST, False)] * net.RETRIES   # 没配代理：每轮只发一次
    with pytest.raises(requests.ConnectionError, match='不再请求'):
        net.get_json(ULIST)
    assert len(wire.calls) == net.RETRIES
    assert net.get_json(KLINE) == {'rc': 0}                 # 同一台服务器的别的接口照常请求


def test_proxy_only_tried_when_configured(wire, monkeypatch):
    monkeypatch.setattr(net.requests.utils, 'get_environ_proxies', lambda url, no_proxy=None: {'https': 'http://127.0.0.1:1'})
    wire.fail.add(KLINE)
    with pytest.raises(requests.ConnectionError):
        net.get_json(KLINE)
    assert [proxy for _, proxy, _ in wire.calls] == [False, True] * net.RETRIES


def test_other_hosts_keep_old_behaviour(wire):
    """腾讯等别的来源不隔 1 秒，失败了下一次照样请求。"""
    assert net.get_json(QQ) == {'rc': 0} and net.get_json(QQ) == {'rc': 0}
    assert wire.waits == []
    wire.fail.add(QQ)
    for _ in range(2):
        with pytest.raises(requests.ConnectionError):
            net.get_json(QQ)
    assert len(wire.calls) == 2 + 2 * net.RETRIES
