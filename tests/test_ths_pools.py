import json
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import pytest

from ashare import bars, daily, net, paths, sources
from helpers import make_bars
from test_daily import env, HIST, TODAY, _at, _pool_has, _snap, _summary, _use


DATA = Path(__file__).parent / 'data' / 'ths_20261204'
DAY = date(2026, 12, 4)


def _fixture(name):
    return json.loads((DATA / f'{name}.json').read_text(encoding='utf-8'))


def _reply(rows, *, total=None, page=1):
    total = len(rows) if total is None else total
    return {'status_code': 0, 'data': {'date': '20261204', 'info': rows,
            'page': {'limit': 100, 'count': (total + 99) // 100, 'page': page if total else 0, 'total': total}}}


def _archived(url, params):
    endpoint = url.rsplit('/', 1)[-1]
    assert params['filter'] == 'HS' and params['date'] == '20261204'
    if endpoint == 'continuous_limit_up':
        return {'status_code': 0, 'data': _fixture(endpoint)}
    assert params['limit'] == 100 and params['page'] == 1
    return _reply(_fixture(endpoint))


def test_dec04_ths_fallback_matches_archive(env, monkeypatch):
    prev = DAY - timedelta(days=1)
    yzt = pd.read_csv(DATA / 'yzt.csv')
    prior = pd.read_csv(DATA / 'prior_zt.csv')
    daily._write_csv(prior, paths.day_dir(prev) / 'zt.csv')
    b = pd.concat([make_bars(c, [10., 10.], days=[str(prev), str(DAY)]) for c in prior.code], ignore_index=True)
    f = daily._features(b)
    directory = paths.day_dir(DAY)
    daily._write_csv(pd.DataFrame({'code': ['sh600120'], 'amount': [1138455840]}), directory / 'market.csv')
    daily._write_csv(pd.DataFrame({'code': ['sh600120'], 'name': ['浙江东方'], 'industry': ['多元金融']}), daily.INFO)

    def eastmoney(kind, day):
        if kind == 'yzt':
            return day, yzt
        if kind == 'zb':
            raise ConnectionError('东财断线')
        raise sources.PoolError('东财回包不可用')

    monkeypatch.setattr(sources, 'pool', eastmoney)
    monkeypatch.setattr(net, 'get_json', _archived)
    expected = _fixture('eastmoney')
    result = daily.process_day(DAY, f)
    summary = result['summary']
    assert [summary[k] for k in ('zt', 'zb', 'dt', 'mood', 'y_zt_avg')] == [32, 25, 57, '偏弱', -3.14]
    assert summary['pool_missing'] == []
    assert summary['pool_source'] == {'zt': '同花顺', 'zb': '同花顺', 'dt': '同花顺', 'yzt': '东财'}
    assert '涨停池、炸板池、跌停池东财没取到，用的是同花顺的' in summary['source']
    assert daily.history_rows()[-1]['source_kind'] == 'ths'
    frames = {}
    for kind in ('zt', 'zb', 'dt'):
        frames[kind] = pd.read_csv(directory / f'{kind}.csv')
        assert frames[kind].columns.tolist() == ['code', *(sources.POOL_COMMON | sources.POOLS[kind][2]).values()]
        assert set(frames[kind].code) == set(expected[kind])
        assert (directory / f'{kind}.ths').exists()
    zt = frames['zt'].set_index('code')
    assert zt.boards.to_dict() == expected['zt']
    row = zt.loc['sh600120']
    assert (row.close, row.first_seal, row.last_seal, row.breaks) == (4.6, '09:30', '14:54', 10)
    assert (row.amount, row.industry) == (1138455840, '多元金融')
    assert row.pct == pytest.approx(10.04784679, abs=.00005)
    assert row.turnover == pytest.approx(7.30361748, abs=.00005)
    assert row.seal_fund == pytest.approx(4135547, abs=1)
    assert row.float_mv == pytest.approx(15710754863.2, rel=1e-7)
    assert frames['dt'][['seal_fund', 'last_seal', 'days']].isna().all().all()

    def unexpected(*args):
        pytest.fail('missing_only 不应重取已存池子')
    monkeypatch.setattr(net, 'get_json', unexpected)
    monkeypatch.setattr(sources, 'pool', unexpected)
    saved = daily._pools(DAY, f, missing_only=True)
    assert daily.process_day(DAY, f, pools=saved)['summary']['pool_source'] == summary['pool_source']


def test_bad_ths_falls_back_to_bars_and_publishes(env, monkeypatch):
    def broken(url, params):
        if 'open_limit_pool' in url:
            return {'status_code': 7}
        data = _reply([], total=1)
        if 'limit_up_pool' in url:
            data['data']['date'] = '20250101'
        else:
            data['data']['date'] = params['date']
        return data

    monkeypatch.setattr(net, 'get_json', broken)
    f = daily._features(bars.upsert(bars.load(), bars.from_snapshot(_snap(), TODAY)))
    result = daily.process_day(TODAY, f, _snap())
    summary = result['summary']
    assert summary['pool_missing'] == list(daily.POOL_NAMES) and set(summary['pool_source'].values()) == {None}
    assert summary['zt'] == 1 and summary['zb'] is None and summary['dt'] is None
    assert '日线推算' in summary['source']
    daily.publish(TODAY, result, f)
    assert 'id="advice"' in (paths.REPORTS / '最新.html').read_text(encoding='utf-8')


@pytest.mark.parametrize('problem', ['status', 'date', 'short', 'duplicate', 'changed_total', 'wrong_page'])
def test_invalid_pages_are_not_queryable(env, monkeypatch, problem):
    rows = [dict(code=str(600000+i), name='样本', market_id=17) for i in range(101)]
    calls = []
    def fetch(url, params):
        calls.append(params['page'])
        if params['page'] == 1:
            return _reply(rows[:100], total=101)
        body = _reply(rows[-1:], total=101, page=2)
        if problem == 'status':
            body['status_code'] = 1
        elif problem == 'date':
            body['data']['date'] = '20261130'
        elif problem == 'short':
            body['data']['info'] = []
        elif problem == 'duplicate':
            body['data']['info'] = rows[:1]
        elif problem == 'changed_total':
            body['data']['page']['total'] = 100
        else:
            body['data']['page']['page'] = 1
        return body
    monkeypatch.setattr(net, 'get_json', fetch)
    monkeypatch.setattr(daily.themes, 'PAUSE', 0)
    with pytest.raises(sources.PoolError) as error:
        sources.ths_pool('zb', DAY)
    assert not error.value.queryable and calls == [1, 2]


def test_failed_eastmoney_keeps_archives_without_ths(env, monkeypatch):
    directory = paths.day_dir(DAY)
    saved = {}
    for kind in sources.THS_POOLS:
        path = directory / f'{kind}.csv'
        daily._write_csv(_snap(DAY).iloc[:1].assign(first_seal='09:35'), path)
        saved[path] = path.read_bytes()
    def unavailable(kind, day):
        raise sources.PoolError('东财取不到')
    monkeypatch.setattr(sources, 'pool', unavailable)
    monkeypatch.setattr(sources, 'ths_pool', lambda *_: pytest.fail('已有东财存档'))
    daily._pools(DAY, None)
    assert all(path.read_bytes() == content for path, content in saved.items())
    assert not list(directory.glob('*.ths'))


def test_missing_break_count_is_not_zero(monkeypatch):
    rows = [dict(code='600001', market_id=17, name='甲'),
            dict(code='600002', market_id=17, name='乙', open_num=None),
            dict(code='600003', market_id=17, name='丙', open_num=2)]
    monkeypatch.setattr(net, 'get_json', lambda *args: _reply(rows))
    values = sources.ths_pool('zb', DAY).set_index('code').breaks
    assert pd.isna(values['sh600001']) and values['sh600002'] == 0 and values['sh600003'] == 2


def test_ladder_must_belong_to_same_pool(monkeypatch):
    def fetch(url, params):
        if url.endswith('continuous_limit_up'):
            return {'status_code': 0, 'data': [{'height': 2, 'number': 1, 'code_list': [
                {'code': '600002', 'market_id': 17, 'continue_num': 2}]}]}
        return _reply([dict(code='600001', market_id=17, name='甲')])
    monkeypatch.setattr(net, 'get_json', fetch)
    with pytest.raises(sources.PoolError, match='不在涨停池'):
        sources.ths_pool('zt', DAY)


@pytest.mark.parametrize('zt_source', ['无', '存档', '同花顺'])
def test_ths_empty_requires_nonempty_zt(env, monkeypatch, zt_source):
    directory = paths.day_dir(DAY)
    if zt_source == '存档':
        daily._write_csv(_snap(DAY).iloc[:1].assign(first_seal='09:35'), directory/'zt.csv')
    def fetch(url, params):
        if zt_source == '同花顺' and url.rsplit('/', 1)[-1] in ('limit_up_pool', 'continuous_limit_up'):
            return _archived(url, params)
        return _reply([])
    monkeypatch.setattr(net, 'get_json', fetch)
    pools = daily._pools(DAY, None)
    assert pools['yzt'] is None
    if zt_source == '无':
        assert all(pools[k] is None for k in sources.THS_POOLS)
        assert not any(directory.glob('*.csv')) and not any(directory.glob('*.empty')) and not any(directory.glob('*.ths'))
        return
    for k in ('zb', 'dt'):
        assert pools[k].empty and (directory/f'{k}.empty').is_file() and (directory/f'{k}.ths').is_file()
    _pool_has(monkeypatch, DAY, _snap())
    monkeypatch.setattr(net, 'get_json', lambda *_: pytest.fail('东财已恢复'))
    daily._pools(DAY, None)
    assert not any(directory.glob('*.ths'))


@pytest.mark.parametrize('ths_available', [False, True])
def test_past_day_tries_ths_before_next_yzt(env, monkeypatch, ths_available):
    day, nxt = date.fromisoformat(HIST[-2]), date.fromisoformat(HIST[-1])
    calls = []
    def eastmoney(kind, d):
        if d == nxt and kind == 'yzt':
            calls.append('重建')
            return nxt, _snap().iloc[:1].assign(y_boards=2)
        if kind == 'zt':
            raise sources.PoolError('涨停池不完整')
        return d, _snap().iloc[:0].assign(y_boards=1)
    def ths(url, params):
        if url.endswith('continuous_limit_up'):
            return {'status_code': 0, 'data': []}
        calls.append('同花顺')
        data = _reply([dict(code='000001', name='甲', market_id=33, latest=10.)])
        data['data']['date'] = params['date']
        return data if ths_available else {'status_code': 1}
    monkeypatch.setattr(sources, 'pool', eastmoney)
    monkeypatch.setattr(net, 'get_json', ths)
    result = daily.process_day(day, daily._features(bars.load()))
    assert calls == (['同花顺'] if ths_available else ['同花顺', '重建'])
    assert result['summary']['pool_source']['zt'] == ('同花顺' if ths_available else '重建')
    directory = paths.day_dir(day)
    assert (directory/'zt_rebuilt').exists() != ths_available
    assert pd.read_csv(directory/'zt.csv').amount.item() == 1e6
    if not ths_available:
        ths_available = True
        calls.clear()
        daily._pools(day, daily._features(bars.load()))
        assert calls == ['同花顺'] and (directory/'zt.ths').is_file() and not (directory/'zt_rebuilt').exists()


@pytest.mark.parametrize('next_day', [False, True])
def test_failed_redo_is_retried(env, monkeypatch, next_day):
    snap = _snap()
    _use(monkeypatch, snap)
    _pool_has(monkeypatch, TODAY, snap)
    monkeypatch.setattr(sources, 'trade_days', lambda beg, end: [TODAY] if beg <= TODAY <= end else [])
    monkeypatch.setattr(daily.frozen, 'load', lambda: dict(date=HIST[-1], rules=[], seed=0, sample=0.))
    class FrozenDate(date):
        @classmethod
        def today(cls):
            return TODAY
    monkeypatch.setattr(daily.frozen, 'date', FrozenDate)
    base = sources.pool
    def recovered(kind, day):
        return (day, snap.iloc[:1].assign(y_boards=1)) if kind == 'yzt' else base(kind, day)
    with monkeypatch.context() as m:
        def missing(kind, day):
            if kind == 'zb':
                raise ConnectionError('炸板池没取到')
            return recovered(kind, day)
        m.setattr(sources, 'pool', missing)
        daily.close(now=_at(TODAY, 15, 40))
    assert _summary(TODAY)['pool_missing'] == ['zb']
    monkeypatch.setattr(sources, 'pool', recovered)
    with monkeypatch.context() as m:
        def locked(*args):
            raise PermissionError('track.csv')
        m.setattr(daily.track, 'record', locked)
        for minute in ([0, 30] if next_day else [0]):
            with pytest.raises(PermissionError, match='track.csv'):
                daily.close(now=_at(TODAY, 18, minute))
        assert daily._has_pools(TODAY) and _summary(TODAY)['pool_missing'] == ['zb']
    if next_day:
        tomorrow = TODAY + timedelta(days=3 if TODAY.weekday() == 4 else 1)
        monkeypatch.setattr(daily.frozen, 'date', date)
        daily._catch_up(tomorrow, pools_too=True)
    else:
        assert daily.close(now=_at(TODAY, 18, 30)) == TODAY
    summary = _summary(TODAY)
    assert summary['pool_missing'] == [] and summary['mood'] != '不明'
    ledger = pd.read_csv(paths.DATA/'frozen_track.csv')
    row = ledger[(ledger.date == str(TODAY)) & (ledger.side == 'calendar')]
    assert row.mood.tolist() == [summary['mood']] and row.source.tolist() == ['live']
