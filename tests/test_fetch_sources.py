"""双源切换从命令行到临时 CSV；socket 测试只使用回环接口。"""
import socket
import sys
from runpy import run_path
from pathlib import Path
from types import SimpleNamespace
from threading import Thread, Event

import pandas as pd
import pytest

from ashare import datasource as ds, fetch_sources as fs, tushare_market as market
from ashare.config import Config
from test_fetch_freshness import bars, FRI, MON, TUE, STOCK, seed


def calendar():
    return ds.MarketCalendar(pd.DatetimeIndex([FRI, MON, TUE]), {TUE: frozenset()}, stocks={'sh.600795': '国电电力'})


@pytest.mark.parametrize('mode', ['auto', 'tushare'])
def test_cli_full_fallback(tmp_path, monkeypatch, mode):
    import ashare.config as settings
    from ashare.tushare_feed import TushareFeed
    monkeypatch.setattr(settings, 'CACHE_DIR', tmp_path)
    monkeypatch.setattr(ds, 'RAW_DIR', tmp_path)
    monkeypatch.setenv('TUSHARE_TOKEN', 'offline')
    primary_calls = []
    def down(cfg):
        primary_calls.append(1)
        raise OSError('offline')
    monkeypatch.setattr(ds, 'resolve_market_calendar', down)
    monkeypatch.setattr(market, 'resolve_calendar', lambda feed, cfg: calendar())
    monkeypatch.setattr(TushareFeed, 'fetch_kline', lambda self, code, cfg, **kw: bars(code, [FRI, MON, TUE]))
    monkeypatch.setattr(ds, 'fetch_kline', lambda *a, **kw: pytest.fail('unexpected primary quote'))
    monkeypatch.setattr(sys, 'argv', ['01_fetch.py', '--source', mode, '--limit', '1', '--start', str(FRI)])
    main = run_path(str(Path(__file__).resolve().parents[1] / 'scripts/01_fetch.py'))['main']
    assert main() == 0 and len(primary_calls) == (mode == 'auto')
    stat = pd.read_csv(tmp_path / 'fetch_stats.csv')
    assert set(stat.code) == {STOCK, *ds.REFERENCE_INDICES, ds.to_tencent(Config().benchmark)}
    assert stat.fresh.all() and stat.calendar_source.eq('tushare').all()
    for code in stat.code:
        assert pd.read_csv(ds._cache_path(code)).source.eq('tushare').all()


@pytest.mark.parametrize('case', ['healthy', 'bad_bar', 'disk_error'])
def test_auto_retries_only_upstream_failures(tmp_path, monkeypatch, case):
    monkeypatch.setattr(ds, 'RAW_DIR', tmp_path)
    feed = SimpleNamespace(fetch_kline=lambda *a, **kw: pytest.fail('不应访问备用行情'))
    primary = bars(STOCK, [FRI, MON, TUE])
    if case == 'bad_bar':
        primary.loc[1, 'open'] = -1.
    if case == 'disk_error':
        def disk_error(*args, **kwargs):
            raise OSError('disk full')
        monkeypatch.setattr(ds, 'save_fetch_table', disk_error)
    monkeypatch.setattr(ds, 'resolve_market_calendar', lambda cfg: calendar())
    monkeypatch.setattr(ds, 'fetch_kline', lambda *args, **kwargs: primary)
    stat = ds.download_all([STOCK], Config(start_date=str(FRI)), sources=fs.Sources('auto', feed)).iloc[0]
    assert stat.source == 'baostock' and stat.status == {'healthy':'full', 'bad_bar':'invalid', 'disk_error':'error'}[case]
    assert ds._cache_path(STOCK).is_file() == (case == 'healthy')


def test_primary_roster_and_halt_failure_repairs_only_metadata(monkeypatch):
    cal = calendar(); cal.stocks = {}
    def offline(day):
        raise OSError('无名册')
    cal.query_halts = offline
    monkeypatch.setattr(ds, 'resolve_market_calendar', lambda cfg: cal)
    monkeypatch.setattr(market, 'load_roster', lambda *args, **kwargs: {'sh.600795': '国电电力'})
    monkeypatch.setattr(market, 'confirmed_halts', lambda *args: frozenset({STOCK}))
    sources = fs.Sources('auto', object())
    resolved = sources.calendar(Config())
    assert resolved.stocks == {'sh.600795':'国电电力'} and resolved.is_halted(STOCK, TUE)
    assert sources.calendar_source == sources.primary == 'baostock' and sources.roster_source == 'tushare'


@pytest.mark.parametrize('conflict', [None, 'open', 'high', 'low', 'close', 'amount', 'volume', 'adj_factor'])
def test_partial_primary_cross_check(tmp_path, monkeypatch, conflict):
    cfg = Config(start_date=str(FRI))
    monkeypatch.setattr(ds, 'RAW_DIR', tmp_path)
    path = ds._cache_path(STOCK)
    path.parent.mkdir()
    seed(path.parent, days=(FRI, MON))
    before = path.read_bytes()
    monkeypatch.setattr(ds, 'fetch_kline', lambda *a, **kw: bars(STOCK, [FRI, MON]))
    def backup(*a, **kw):
        out = bars(STOCK, [FRI, MON, TUE]); out.adj_factor = 2.
        if conflict:
            out.loc[0, conflict] += -1 if conflict == 'low' else 1
        return out
    sources = fs.Sources('auto', SimpleNamespace(fetch_kline=backup))
    stat = ds.download_all([STOCK], cfg, calendar=calendar(), sources=sources).iloc[0]
    assert stat.source == 'baostock+tushare'
    if conflict:
        assert not stat.fresh and path.read_bytes() == before
    else:
        out = pd.read_csv(path)
        assert stat.fresh and out.source.tolist() == ['baostock', 'baostock', 'tushare']
        assert out.adj_factor.tolist() == [1., 1., 1.]


@pytest.mark.parametrize('silent', [False, True])
def test_sdk_stalled_login_switches(tmp_path, monkeypatch, silent):
    import baostock.common.contants as constants
    import baostock.util.socketutil as transport
    from time import monotonic
    listener = socket.socket(); listener.bind(('127.0.0.1', 0)); listener.listen(1)
    listener.settimeout(3)
    monkeypatch.setattr(constants, 'BAOSTOCK_SERVER_IP', '127.0.0.1')
    monkeypatch.setattr(constants, 'BAOSTOCK_SERVER_PORT', listener.getsockname()[1])
    initial = fs._BoundedSocket.__init__
    def short(self, *a, **kw):
        initial(self, *a, **kw); self.deadline = monotonic() + .15
    monkeypatch.setattr(fs._BoundedSocket, '__init__', short)
    done, connected = Event(), Event()
    def server():
        with listener, listener.accept()[0] as stream:
            stream.recv(8192); connected.set()
            if silent:
                done.wait(3)
    thread = Thread(target=server); thread.start()
    monkeypatch.setattr(market, 'resolve_calendar', lambda *a: calendar())
    try:
        sources = fs.Sources('auto', object()); started = monotonic()
        assert sources.calendar(Config()).target == TUE and sources.calendar_source == 'tushare'
        assert connected.is_set() and monotonic() - started < 2
        assert transport.socket is socket
    finally:
        done.set(); thread.join(4)


@pytest.mark.parametrize('case', ['ok', 'halt', 'missing', 'denied'])
def test_https_to_record(tmp_path, monkeypatch, case, caplog):
    from datetime import datetime
    from ashare import tushare_feed as tf
    from test_tushare_market import Feed, TODAY
    main = run_path(str(Path(__file__).resolve().parents[1] / 'scripts/01_fetch.py'))['main']
    monkeypatch.setitem(main.__globals__, 'CACHE_DIR', tmp_path)
    monkeypatch.setitem(main.__globals__, 'is_today_closed', lambda day: day == TODAY)
    recorded = []
    monkeypatch.setitem(main.__globals__, 'run_record', lambda: recorded.append(True) or 0)
    monkeypatch.setattr(ds, 'RAW_DIR', tmp_path)
    monkeypatch.setattr(tf, '_MIN_INTERVAL', 0.)
    monkeypatch.setenv('TUSHARE_TOKEN', 'offline-test-credential')
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2025, 1, 13, 16, tzinfo=tz)
    monkeypatch.setattr(market, 'datetime', Clock)
    metadata = Feed()
    target = TODAY.strftime('%Y%m%d')
    metadata.tables['suspend_d'] = [('600000.SH', target, 'S', None)] if case == 'halt' else []
    names = market.load_roster(metadata, TODAY, today=TODAY)
    pd.DataFrame([dict(code=k, name=v, kind='stock') for k, v in names.items()]).to_csv(tmp_path / 'master_list.csv', index=False)
    def post(url, *, json, **kwargs):
        api, fields, params = json['api_name'], json['fields'].split(','), json['params']
        if case == 'denied' and api == 'daily':
            return SimpleNamespace(status_code=403)
        if api in ('daily', 'index_daily', 'adj_factor'):
            bar = dict(ts_code=params['ts_code'], trade_date=target, open=10., close=10., high=10., low=10., vol=20., amount=20., adj_factor=2.)
            omit = case in ('halt', 'missing') and params['ts_code'] == '600000.SH'
            items = [] if omit else [[bar[f] for f in fields]]
        else:
            items = metadata.query(api, fields=fields, **params).values.tolist()
        return SimpleNamespace(status_code=200, json=lambda: dict(code=0, data=dict(fields=fields, items=items)))
    monkeypatch.setattr(tf.requests, 'post', post)
    monkeypatch.setattr(sys, 'argv', ['01_fetch.py', '--source', 'tushare', '--start', str(TODAY), '--record', '--workers', '1'])
    success = case in ('ok', 'halt')
    assert (main() == 0) == success and bool(recorded) == success
    stats = pd.read_csv(tmp_path / 'fetch_stats.csv').set_index('code')
    assert stats.at['sh600000', 'status'] == {'ok':'full', 'halt':'suspended', 'missing':'missing_target', 'denied':'error'}[case]
    assert 'offline-test-credential' not in caplog.text + stats.to_string()
    if case == 'ok':
        assert ds.load_cached('sh600000').iloc[0].amount == 20000.


@pytest.mark.parametrize('evidence', ['source', 'calendar'])
@pytest.mark.parametrize('existing', [False, True])
def test_proven_halt_conflicts_with_fallback_trade(tmp_path, monkeypatch, existing, evidence):
    monkeypatch.setattr(ds, 'RAW_DIR', tmp_path)
    path = ds._cache_path(STOCK)
    before = None
    if existing:
        path.parent.mkdir(); seed(path.parent, days=(FRI, MON)); before = path.read_bytes()
    primary = bars(STOCK, [FRI])
    cal = calendar()
    if evidence == 'source':
        primary.attrs['halt_dates'] = {str(MON)}
    else:
        cal.halted[MON] = frozenset({STOCK})
    monkeypatch.setattr(ds, 'fetch_kline', lambda *a, **kw: primary)
    feed = SimpleNamespace(fetch_kline=lambda *a, **kw: bars(STOCK, [FRI, MON, TUE]))
    stat = ds.download_all([STOCK], Config(start_date=str(FRI)), calendar=cal, sources=fs.Sources('auto', feed)).iloc[0]
    assert stat.status == 'invalid' and not stat.fresh and '停牌' in stat.detail
    assert (path.read_bytes() if path.exists() else None) == before


@pytest.mark.parametrize('force', [False, True])
@pytest.mark.parametrize('gap', ['confirmed', 'unconfirmed', 'traded', 'no_anchor'])
def test_old_halt_bar_omitted_by_tushare(tmp_path, monkeypatch, force, gap):
    from datetime import timedelta
    wed = TUE + timedelta(days=1)
    monkeypatch.setattr(ds, 'RAW_DIR', tmp_path)
    path = ds._cache_path(STOCK)
    path.parent.mkdir()
    old = bars(STOCK, [FRI, MON, TUE]); old.loc[1, ['volume', 'amount']] = 0.
    if gap == 'traded':
        old.loc[1, ['volume', 'amount']] = [10., 1000.]
    if gap == 'no_anchor':
        old[['volume', 'amount']] = 0.
    old.to_csv(path, index=False)
    before = path.read_bytes()
    cal = ds.MarketCalendar(pd.DatetimeIndex([FRI, MON, TUE, wed]), {MON:frozenset({STOCK} if gap != 'unconfirmed' else ())})
    rows = bars(STOCK, [FRI, TUE, wed] if gap != 'no_anchor' else [wed]); rows.adj_factor = 2.
    feed = SimpleNamespace(fetch_kline=lambda *a, **kw: rows)
    stat = ds.download_all([STOCK], Config(start_date=str(FRI)), force=force, calendar=cal,
                           sources=fs.Sources('tushare', feed, 'tushare')).iloc[0]
    if gap == 'confirmed':
        assert stat.fresh and stat.status == ('full' if force else 'incremental')
        out = pd.read_csv(path); assert out.source.tolist() == ['baostock'] * 3 + ['tushare']
        assert out.volume.tolist() == old.volume.tolist() + [rows.volume.iat[-1]]
        assert out.adj_factor.tolist() == [1., 1., 1., 1.]
    else:
        assert not stat.fresh and path.read_bytes() == before
