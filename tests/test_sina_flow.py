import json

import pandas as pd
import pytest
import requests

from ashare import daily, paths, report, sources, viz, web
from test_daily import TODAY, _at, _pool_has, _snap, _summary, env


def test_parse_sina_flow():
    row = {'symbol': 'sz000001', 'trade': '9.88', 'amount': '3000.5', 'netamount': '-123.5', 'r0_net': '0'}
    frame = sources.parse_sina_flow([row, row, dict(row, symbol='sh600001', trade='-', amount='', netamount='')])
    assert frame.columns.tolist() == ['code', 'flow_close', 'flow_amount', 'net_main']
    assert frame.iloc[0].tolist() == ['sz000001', 9.88, 3000.5, -123.5]
    assert len(frame) == 2 and frame.iloc[1, 1:].isna().all()
    for bad in (None, row, [row, None], [row, {'trade': 1, 'symbol': 'sh600000', 'netamount': 1}]):
        with pytest.raises(ValueError, match='symbol、trade、amount、netamount'):
            sources.parse_sina_flow(bad)


def test_conflicting_flow_is_unknown_even_across_pages(monkeypatch):
    row = dict(symbol='sh600001', trade='10', amount='100000', netamount='3400')
    other = dict(row, netamount='-3400')
    for pair in ([row, other], [other, row]):
        assert sources.parse_sina_flow(pair).net_main.isna().all()
    page = [row, other] + [dict(row, symbol=f'sh{600002+i}') for i in range(998)]
    replies = iter([page, [row, dict(other, symbol='sh600002'), dict(row, symbol='sh600003')]])

    def get(*args, **kwargs):
        response = requests.Response()
        response.status_code, response._content = 200, json.dumps(next(replies)).encode()
        return response

    monkeypatch.setattr(requests.Session, 'get', get)
    monkeypatch.setattr(sources.time, 'sleep', lambda _: None)
    net = sources.sina_flow().set_index('code').net_main
    assert net.index.is_unique and set(net[net.isna()].index) == {'sh600001', 'sh600002'}
    assert net['sh600003'] == 3400


@pytest.mark.parametrize('end', [b'null', b'', b'""', b'[]'])
def test_sina_flow_paging_and_retry(monkeypatch, end):
    page = [{'symbol': f'sh{600000+i}', 'trade': '1', 'amount': '1', 'netamount': '0'} for i in range(1000)]
    replies = iter([b'broken', json.dumps(page).encode(), end])
    pages, sleeps = [], []

    def get(session, url, *, params, timeout):
        pages.append(params['page'])
        assert url == sources.SINA_FLOW and not session.trust_env and 'Referer' not in session.headers
        assert timeout == 10 and params['shichang'] == 'hs_a' and params['num'] == 1000
        response = requests.Response()
        response.status_code, response._content = 200, next(replies)
        return response

    monkeypatch.setattr(requests.Session, 'get', get)
    monkeypatch.setattr(sources.time, 'sleep', sleeps.append)
    assert len(sources.sina_flow()) == 1000
    assert pages == [1, 1, 2] and sleeps == [1, 1]


def test_sina_page_failure_raises(monkeypatch):
    pages = []

    def down(session, url, *, params, timeout):
        pages.append(params['page'])
        raise requests.Timeout('连接失败')

    monkeypatch.setattr(requests.Session, 'get', down)
    monkeypatch.setattr(sources.time, 'sleep', lambda _: None)
    with pytest.raises(requests.Timeout):
        sources.sina_flow()
    assert pages == [1, 1, 1]


def test_sina_session_thresholds():
    snap = pd.DataFrame({'code': range(200), 'close': 10.0, 'amount': 1e8})
    # 收盘后的新浪：现价是尾盘竞价前的（差 1.5%），成交额少 0.5%，仍算同一时段
    flow = snap.iloc[:190].rename(columns={'close': 'flow_close', 'amount': 'flow_amount'}).assign(
        flow_close=10.15, flow_amount=.995e8, net_main=1)
    flow.loc[:18, 'flow_amount'] = .8e8  # 成交额对不上的
    checked = daily._with_sina_flow(snap, flow)
    assert checked.net_main.count() == 171 and checked.net_main.iloc[:19].isna().all()
    with pytest.raises(ValueError, match='189/200'):
        daily._with_sina_flow(snap, flow.iloc[:-1])
    flow.loc[19, 'flow_close'] = float('nan')
    with pytest.raises(ValueError, match='170/190'):
        daily._with_sina_flow(snap, flow)
    # 价格差 2% 以上、或成交额是别的日子的量，都不算
    for stale in (flow.assign(flow_close=10.25), flow.assign(flow_amount=1.3e8)):
        with pytest.raises(ValueError, match='0/190'):
            daily._with_sina_flow(snap, stale)


@pytest.mark.parametrize('reply', ['ok', 'error', 'stale', 'missing'])
def test_snapshot_sina_fallback(env, monkeypatch, reply):
    snap = _snap().assign(net_main=float('nan'))
    monkeypatch.setattr(sources, 'snapshot', lambda: pd.DataFrame())
    monkeypatch.setattr(sources, 'snapshot_qq', lambda _: snap)

    def fetch():
        if reply == 'error':
            raise ConnectionError('连接失败')
        return snap[['code', 'close', 'amount']].rename(columns={'close': 'flow_close', 'amount': 'flow_amount'}).assign(
            flow_close=snap.close + int(reply == 'stale'), net_main=None if reply == 'missing' else [0, -5, 9]).iloc[::-1]

    monkeypatch.setattr(sources, 'sina_flow', fetch)
    frame, source = daily.take_snapshot(TODAY)
    if reply == 'ok':
        assert source == sources.SINA_SOURCE and frame.net_main.tolist() == [0, -5, 9]
    else:
        assert source == sources.QQ_SOURCE and frame.net_main.isna().all()
        assert '新浪资金未采用' in paths.LOG.read_text(encoding='utf-8')
        with pytest.raises(daily.Skip, match='东财不可用，午间没有主力资金数据，跳过'):
            daily.midday(clock=lambda: _at(TODAY, 11, 35))


@pytest.mark.parametrize('noon_src, close_src', [(sources.SINA_SOURCE, '东财'), ('东财', sources.SINA_SOURCE),
                                                 (sources.SINA_SOURCE, sources.SINA_SOURCE)])
def test_sina_midday_and_close(env, monkeypatch, noon_src, close_src):
    directory = paths.day_dir(TODAY)
    snap = _snap().assign(amount=6e7)
    _pool_has(monkeypatch, TODAY, snap)
    monkeypatch.setattr(daily, '_catch_up', lambda *a, **kw: None)
    noon = snap.assign(net_main=1e7)
    monkeypatch.setattr(daily, 'take_snapshot', lambda *_: (noon, noon_src))
    daily.midday(clock=lambda: _at(TODAY, 11, 35))
    assert (directory/'midday_source.txt').read_text(encoding='utf8') == noon_src
    assert daily._read_csv(directory/'midday.csv').columns.tolist() == ['code', 'name', 'pct', 'amount', 'net_main']
    monkeypatch.setattr(daily, 'take_snapshot', lambda *_: (snap, close_src))
    daily.close(now=_at(TODAY, 15, 40))
    s = _summary(TODAY)
    first = daily._read_csv(directory/'picks.csv').iloc[0]
    assert first.net_main == 5e7 and s['net_am'] is None and s['net_pm'] is None
    if noon_src == close_src:
        assert (first.net_am, first.net_pm) == (1e7, 4e7)
    else:
        assert pd.isna(first.net_am) and pd.isna(first.net_pm)
    if close_src == sources.SINA_SOURCE:
        assert s['net_main'] is None and not s.get('flow_in') and not s.get('flow_out')
        assert all(row['net'] is None for row in daily.industry_days(TODAY)['rows'])
        for ext in ['md', 'html']:
            assert report.SINA_NOTE in (paths.REPORTS/f'最新.{ext}').read_text(encoding='utf8')
        history = daily.history_rows()
        assert history[-1]['snap'] == sources.SINA_SOURCE
        assert '腾讯＋新浪' in web.history_page(history, {}, _at(TODAY, 18))
        assert '新浪' in next(n['detail'] for n in viz.pipeline({}, history[-1], False)['nodes'] if n['id'] == 'qq')
    else:
        assert s['net_main'] == .42


def test_sina_excess_retains_raw_quote_and_pick_without_net(env, monkeypatch):
    from ashare import flow_audit
    snap = _snap(net=(5e7, -4e7, 3e7))
    _pool_has(monkeypatch, TODAY, snap)
    monkeypatch.setattr(daily, '_catch_up', lambda *a, **kw: None)
    monkeypatch.setattr(daily, 'take_snapshot', lambda *_: (snap, sources.SINA_SOURCE))
    daily.close(now=_at(TODAY, 15, 40))
    folder = paths.day_dir(TODAY)
    assert daily._read_csv(folder/'market.csv').iloc[0].net_main == 5e7
    assert pd.isna(daily._read_csv(folder/'picks.csv').set_index('code').loc[snap.code.iloc[0], 'net_main'])
    batch = flow_audit.inspect(str(TODAY), 3).close
    assert not batch.issue and batch.rejected == 2 and batch.count == _summary(TODAY)['flow_count'] == 1


def test_close_ranks_saved_sina_and_keeps_eastmoney(env, monkeypatch):
    snap = _snap()
    _pool_has(monkeypatch, TODAY, snap)
    monkeypatch.setattr(daily, '_catch_up', lambda *a, **kw: None)
    directory = paths.day_dir(TODAY)
    source = directory/'source.txt'
    monkeypatch.setattr(daily, 'take_snapshot', lambda *_: (snap, sources.SINA_SOURCE))
    daily.close(now=_at(TODAY, 15, 40))
    daily._write_text('待发布', directory/'published.txt')
    monkeypatch.setattr(daily, 'take_snapshot', lambda *_: pytest.fail('补发布应重用存档'))
    daily.close(now=_at(TODAY, 17))
    assert source.read_text(encoding='utf8') == sources.SINA_SOURCE and _summary(TODAY)['net_main'] is None
    em = snap.assign(net_main=1e8)
    monkeypatch.setattr(daily, 'take_snapshot', lambda *_: (em, '东财'))
    daily.close(now=_at(TODAY, 18))
    assert source.read_text(encoding='utf8') == '东财' and _summary(TODAY)['net_main'] == 3
    extra = pd.concat([snap, snap.iloc[:1].assign(code='sh600999')], ignore_index=True)
    monkeypatch.setattr(daily, 'take_snapshot', lambda *_: (extra, sources.SINA_SOURCE))
    daily.close(force=True, now=_at(TODAY, 18))
    saved = daily._read_csv(directory/'market.csv').set_index('code')
    assert saved.loc[snap.code, 'net_main'].tolist() == [1e8]*3 and pd.isna(saved.loc['sh600999', 'net_main'])
    assert source.read_text(encoding='utf8').startswith('东财（腾讯补')
