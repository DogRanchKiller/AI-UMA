"""纯离线：重放 Pro HTTP 的 fields/items 信封，覆盖共享客户端及缓存日线契约。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from threading import Barrier
from types import SimpleNamespace
import traceback

import pandas as pd
import pytest
import requests

from ashare import tushare_feed as tf
from ashare.config import Config


TOKEN = "fixture-only-credential"
FIRST, LAST = date(2024, 2, 27), date(2024, 3, 1)
STOCK = "600000.SH"
COLUMNS = ["date", "open", "close", "high", "low", "volume", "amount", "adj_factor", "code"]


def forbidden(*args, **kwargs):
    pytest.fail("离线测试禁止真实 HTTP 请求")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(requests.sessions.Session, "send", forbidden)
    monkeypatch.setattr(tf.requests, "post", forbidden)
    now = [100.0]
    monkeypatch.setattr(tf, "monotonic", lambda: now[0])

    def advance(seconds):
        now[0] += seconds

    monkeypatch.setattr(tf, "sleep", advance)
    return advance


def response(payload, status=200):
    return SimpleNamespace(status_code=status, json=lambda: payload)


def stub_post(monkeypatch, payload, status=200):
    calls = []

    def post(url, **opts):
        calls.append((url, opts))
        return response(payload, status)

    monkeypatch.setattr(tf.requests, "post", post)
    return calls


def replay(monkeypatch, tables):
    """原样返回相应接口的记录，不按请求过滤坏行，测试才能发现错标的/日期。"""
    calls = []

    def post(url, *, json, **kwargs):
        api = json["api_name"]
        params = json["params"]
        names = json["fields"].split(",")[::-1]  # 响应表头顺序可与请求不同
        source = tables[api]
        rows = source(params) if callable(source) else source
        calls.append((api, params))
        return response({"code": 0, "data": {"fields": names, "items": [[r[f] for f in names] for r in rows]}})

    monkeypatch.setattr(tf.requests, "post", post)
    return calls


def bar(day="20240227", ts_code=STOCK, **changes):
    return dict({"ts_code": ts_code, "trade_date": day, "open": 10.2, "high": 11.0,
                 "low": 10.0, "close": 10.4, "vol": 321.5, "amount": 332.345}, **changes)


def factor(day="20240227", value=2.0, ts_code=STOCK):
    return dict(ts_code=ts_code, trade_date=day, adj_factor=value)


def klines(code="sh600000", cfg=None, *, start=FIRST, end=LAST):
    return tf.TushareFeed(TOKEN).fetch_kline(code, cfg or Config(), start=start, end=end)


def test_query_posts_only_to_official_https_with_bounded_timeout_and_no_redirect(monkeypatch):
    payload = {"code": 0, "data": {"fields": ["is_open", "cal_date"], "items": [[1, "20240227"]]}}
    calls = stub_post(monkeypatch, payload)
    feed = tf.TushareFeed(TOKEN)
    out = feed.query("trade_cal", fields=("cal_date", "is_open"), exchange="SSE")
    assert out.to_dict("records") == [{"cal_date": "20240227", "is_open": 1}]
    assert list(out) == ["cal_date", "is_open"]
    [(url, opts)] = calls
    assert url == "https://api.tushare.pro"
    assert opts["allow_redirects"] is False
    assert all(0 < t <= 60 for t in opts["timeout"])
    assert opts["json"] == dict(api_name="trade_cal", token=TOKEN, params={"exchange": "SSE"},
                                fields="cal_date,is_open")
    assert TOKEN not in repr(feed)


@pytest.mark.parametrize("token", [None, "", "   "])
def test_missing_credential_fails_before_transport(token):
    with pytest.raises(ValueError, match="凭证"):
        tf.TushareFeed(token)


@pytest.mark.parametrize("api,fields,params", [
    ("", ("name",), {}), ("a/b", ("name",), {}), ("daily", (), {}), ("daily", "name", {}),
    ("daily", ("name", "name"), {}), ("daily", ("name,vol",), {}), ("daily", ("name",), {"offset": 0}),
    ("daily", ("name",), {"limit": 5}), ("daily", ("name",), {"offset": -1, "limit": 5}),
    ("daily", ("name",), {"offset": 0, "limit": False}),
])
def test_invalid_request_rejected_before_transport(api, fields, params):
    with pytest.raises(ValueError):
        tf.TushareFeed(TOKEN).query(api, fields=fields, **params)


@pytest.mark.parametrize("payload", [
    None, {}, {"code": False}, {"code": "0"}, {"code": 0, "data": None},
    {"code": 0, "data": {"fields": ["y"], "items": []}},
    {"code": 0, "data": {"fields": ["x", "x"], "items": []}},
    {"code": 0, "data": {"fields": ["x"], "items": None}},
    {"code": 0, "data": {"fields": ["x"], "items": ["a"]}},
    {"code": 0, "data": {"fields": ["x"], "items": [[1, 2]]}},
    {"code": 0, "data": {"fields": ["x"], "items": [[]]}},
    {"code": 0, "data": {"fields": ["x"], "items": [[{"field": 1}]]}},
    {"code": 0, "data": {"fields": ["x"], "items": [[[1]]]}},
    {"code": 0, "data": {"fields": ["x"], "items": []}, "has_more": True},
    {"code": 0, "data": {"fields": ["x"], "items": [[1]], "has_more": True}},
    {"code": 0, "data": {"fields": ["x"], "items": [[1]], "has_more": "false"}},
])
def test_query_fails_closed_on_invalid_or_incomplete_envelope(monkeypatch, payload):
    stub_post(monkeypatch, payload)
    with pytest.raises(RuntimeError):
        tf.TushareFeed(TOKEN).query("daily", fields=("x",))


@pytest.mark.parametrize("size,more,params,ok", [
    (0, False, {}, True), (2, True, {"limit": 2, "offset": 4}, True),
    (1, True, {"limit": 2, "offset": 4}, False), (3, False, {"limit": 2, "offset": 4}, False),
    (6000, False, {}, False), (6000, False, {"limit": 6000, "offset": 0}, True),
    (6000, False, {"limit": 7000, "offset": 0}, False), (6001, False, {"limit": 6001, "offset": 0}, False),
])
def test_query_cannot_treat_a_truncated_page_as_complete(monkeypatch, size, more, params, ok):
    stub_post(monkeypatch, {"code": 0, "data": {"fields": ["x"], "items": [[1]] * size, "has_more": more}})
    feed = tf.TushareFeed(TOKEN)
    if ok:
        out = feed.query("stock_basic", fields=("x",), **params)
        assert list(out) == ["x"] and len(out) == size
    else:
        with pytest.raises(RuntimeError):
            feed.query("stock_basic", fields=("x",), **params)


@pytest.mark.parametrize("status", [302, 307, 308, 401, 403, 500])
def test_http_errors_and_redirects_hide_untrusted_body(monkeypatch, status):
    calls = stub_post(monkeypatch, {"msg": "echo " + TOKEN}, status)
    with pytest.raises(RuntimeError) as caught:
        tf.TushareFeed(TOKEN).query("daily", fields=("ts_code",))
    assert str(status) in str(caught.value) and TOKEN not in str(caught.value)
    assert len(calls) == 1 and calls[0][1]["allow_redirects"] is False


@pytest.mark.parametrize("problem", ["json", "network", "api"])
def test_payload_and_network_error_cannot_echo_credential(monkeypatch, problem):
    def post(*args, **kwargs):
        if problem == "network":
            raise requests.Timeout(TOKEN)
        if problem == "json":
            def bad_json():
                raise ValueError(TOKEN)
            return SimpleNamespace(status_code=200, json=bad_json)
        return response({"code": -17, "msg": "echo " + TOKEN})

    monkeypatch.setattr(tf.requests, "post", post)
    with pytest.raises(RuntimeError) as caught:
        tf.TushareFeed(TOKEN).query("daily", fields=("ts_code",))
    assert TOKEN not in "".join(traceback.format_exception(caught.value))


@pytest.mark.parametrize("status,payload", [
    (429, {}), (200, {"code": -2001, "msg": "抱歉，您每分钟最多访问该接口50次。" + TOKEN})
])
def test_parallel_quota_errors_open_one_shared_cooldown(monkeypatch, offline, status, payload):
    feed = tf.TushareFeed(TOKEN)
    calls = stub_post(monkeypatch, payload, status)
    workers = 8
    barrier = Barrier(workers)

    def run(_):
        barrier.wait(timeout=10)
        with pytest.raises(RuntimeError, match="限额") as caught:
            feed.query("daily", fields=("ts_code",))
        assert TOKEN not in str(caught.value)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(run, range(workers)))
    assert len(calls) == 1
    with pytest.raises(RuntimeError, match="冷却"):
        feed.query("adj_factor", fields=("ts_code",))
    offline(61.0)
    stub_post(monkeypatch, {"code": 0, "data": {"fields": ["ts_code"], "items": []}})
    assert feed.query("daily", fields=("ts_code",)).empty


def test_denied_endpoint_is_not_retried_for_every_security(monkeypatch):
    feed = tf.TushareFeed(TOKEN)
    calls = stub_post(monkeypatch, {"code": 2002, "msg": "无权限 " + TOKEN})
    for _ in range(3):
        with pytest.raises(RuntimeError, match="权限") as caught:
            feed.query("index_daily", fields=("ts_code",))
        assert TOKEN not in str(caught.value)
    assert len(calls) == 1
    stub_post(monkeypatch, {"code": 0, "data": {"fields": ["ts_code"], "items": []}})
    assert feed.query("daily", fields=("ts_code",)).empty


def test_regular_calls_share_rate_limit_across_endpoints(monkeypatch):
    times = []

    def post(*args, **kwargs):
        times.append(tf.monotonic())
        return response({"code": 0, "data": {"fields": ["x"], "items": []}})

    monkeypatch.setattr(tf.requests, "post", post)
    feed = tf.TushareFeed(TOKEN)
    for api in ("trade_cal", "daily", "adj_factor"):
        feed.query(api, fields=("x",))
    assert len(times) == 3 and all(b - a >= 1.2 for a, b in zip(times, times[1:]))


def test_stock_converts_wire_units_and_joins_factors_by_key_without_filling_halts(monkeypatch):
    # 请求历史倒序，因子升序且含停牌日。千元/手不精确等于收盘价。
    calls = replay(monkeypatch, {"daily": [bar("20240301", close=10.1), bar()],
                                 "adj_factor": [factor(), factor("20240229"), factor("20240301", 2.125)]})
    got = klines("sh.600000")
    assert list(got) == COLUMNS
    assert got.date.tolist() == [pd.Timestamp(FIRST), pd.Timestamp(LAST)]
    assert got.code.tolist() == ["sh600000"] * 2
    assert got[["open", "close", "high", "low"]].values.tolist() == [[10.2, 10.4, 11, 10], [10.2, 10.1, 11, 10]]
    assert got.volume.tolist() == [321.5] * 2
    assert got.amount.tolist() == pytest.approx([332345.0] * 2)
    assert got.adj_factor.tolist() == [2.0, 2.125]
    params = dict(ts_code=STOCK, start_date="20240227", end_date="20240301")
    assert calls == [("daily", params), ("adj_factor", params)]


@pytest.mark.parametrize("code,ts_code", [("sh000001", "000001.SH"), ("sz399006", "399006.SZ")])
def test_reference_and_configured_index_use_index_daily_lots_and_yuan(monkeypatch, code, ts_code):
    # 官方 index_daily 的 vol 是手、amount 是千元；指数点位不能拿来估算成交额。
    rows = [bar(ts_code=ts_code, open=3120.05, high=3140.0, low=3110.25, close=3121.75,
                vol=123456789.125, amount=456789012.875)]
    calls = replay(monkeypatch, {"index_daily": rows})
    out = klines(code, Config(benchmark="sz399006"))
    assert [api for api, _ in calls] == ["index_daily"]
    assert out.code.tolist() == [code] and calls[0][1]["ts_code"] == ts_code
    assert out.loc[0, ["close", "volume", "amount", "adj_factor"]].tolist() == [
        3121.75, 123456789.125, 456789012875, 1.0]


def test_no_bars_returns_dated_empty_schema_without_synthetic_prices_or_factors(monkeypatch):
    calls = replay(monkeypatch, {"daily": []})
    out = klines()
    assert out.empty and list(out) == COLUMNS and pd.api.types.is_datetime64_any_dtype(out.date)
    assert [api for api, _ in calls] == ["daily"]


@pytest.mark.parametrize("rows,factors", [
    ([bar(ts_code="000001.SZ")], [factor()]), ([bar()], [factor(ts_code="000001.SZ")]),
    ([bar("20240230")], []), ([bar(20240227)], []), ([bar(None)], []), ([bar("20240226")], []),
    ([bar(), bar()], [factor()]), ([bar()], [factor(), factor()]),
    ([bar()], []), ([bar()], [factor("20240228")]), ([bar()], [factor(), factor("20240302")]),
    ([bar()], [factor(value=0)]), ([bar()], [factor(value=-1)]), ([bar()], [factor(value=float("inf"))]),
    ([bar(high=10.3)], [factor()]), ([bar(low=10.5)], [factor()]), ([bar(close=-1)], [factor()]),
    ([bar(vol=-1)], [factor()]), ([bar(vol=0)], [factor()]), ([bar(amount=0)], [factor()]),
    ([bar(amount="bad number")], [factor()]), ([bar(open=True)], [factor()]),
    ([bar(vol=float("nan"))], [factor()]),
])
def test_malformed_stock_inputs_never_return_price_rows(monkeypatch, rows, factors):
    replay(monkeypatch, {"daily": rows, "adj_factor": factors})
    with pytest.raises(ValueError):
        klines()


def test_long_history_queries_nonoverlapping_windows_including_both_endpoints(monkeypatch):
    start, end = date(1990, 1, 1), date(2024, 3, 1)

    def days(params):
        return sorted({params["start_date"], params["end_date"]}, reverse=True)

    calls = replay(monkeypatch, {"daily": lambda p: [bar(d) for d in days(p)],
                                 "adj_factor": lambda p: [factor(d) for d in reversed(days(p))]})
    out = klines(start=start, end=end)
    windows = [(pd.Timestamp(p["start_date"]).date(), pd.Timestamp(p["end_date"]).date())
               for api, p in calls if api == "daily"]
    assert [p for api, p in calls if api == "daily"] == [p for api, p in calls if api == "adj_factor"]
    assert len(windows) > 1 and windows[0][0] == start and windows[-1][1] == end
    assert all(0 <= (b - a).days < 6000 for a, b in windows)
    assert all(left[1] + timedelta(days=1) == right[0] for left, right in zip(windows, windows[1:]))
    assert out.date.dt.date.tolist() == sorted({d for w in windows for d in w})


def test_error_in_later_window_raises_instead_of_returning_partial_history(monkeypatch):
    def incomplete(params):
        return [] if params["start_date"] != "19900101" else [factor("19900101")]

    replay(monkeypatch, {"daily": lambda p: [bar(p["start_date"])], "adj_factor": incomplete})
    with pytest.raises(ValueError, match="缺少同证券"):
        klines(start=date(1990, 1, 1))


@pytest.mark.parametrize("code,start,end", [("600000", FIRST, LAST), ("sh１２３４５６", FIRST, LAST),
                                             ("sh600000", LAST, FIRST)])
def test_invalid_security_or_reversed_interval_makes_no_request(code, start, end):
    with pytest.raises(ValueError):
        klines(code, start=start, end=end)
