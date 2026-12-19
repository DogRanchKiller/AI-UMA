import json
from datetime import datetime, timedelta

import pytest

from ashare import overseas, paths


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(paths, 'SEED', tmp_path / 'seed')
    monkeypatch.setattr(overseas, '_now', lambda: datetime.fromisoformat('2026-12-22T10:00+08:00'))
    monkeypatch.setattr(overseas.requests, 'get', lambda *a, **kw: pytest.fail('离线生成不得联网'))
    root = tmp_path / 'overseas'
    root.mkdir()
    return root


def test_uses_previous_local_close_and_same_sample_baseline(cache):
    paths.SEED.mkdir()
    (paths.SEED / 'sh000300.csv').write_text(
        'date,open,close\n2026-12-16,100,100\n2026-12-17,102,110\n2026-12-18,99,110\n'
        '2026-12-21,200,300\n')
    (cache / 'KOSPI.csv').write_text(
        'date,open,close\n2026-12-15,100,100\n2026-12-16,100,110\n2026-12-17,110,100\n'
        '2026-12-18,100,103\n2026-12-21,100,70\n')
    result = overseas.build('2026-12-18')
    assert '2026-12-21' in result['summary']
    row = next(r for r in result['rows'] if 'KOSPI' in r['title'])
    assert '2026-12-18 +3.00%' in row['title']
    assert '涨后 1 日，均开 +2.00%、均收 +10.00%' in row['detail']
    assert '跌后 1 日，均开 -10.00%、均收 +0.00%' in row['detail']
    assert '基准 2 日，均开 -4.00%、均收 +5.00%' in row['detail']
    assert row['movement'] == 'up'
    assert '+6.00 个百分点' in row['take'] and '样本偏少' in row['take']
    assert '涨后 1 日' in row['take'] and '基准（2 日）' in row['take']
    assert '历史回看' in result['summary']


@pytest.mark.parametrize('day,ready', [('2026-12-18', '2026-12-19T05:30'), ('2026-07-17', '2026-07-18T04:30')])
def test_refresh_excludes_unfinished_us_day_and_keeps_cache(cache, monkeypatch, day, ready):
    at = datetime.fromisoformat(ready + '+08:00')
    prev = (at - timedelta(days=2)).date().isoformat()
    first = (at - timedelta(days=3)).date().isoformat()
    rows = [(first, 100, 100), (prev, 100, 102), (day, 102, 104)]
    monkeypatch.setattr(overseas, '_now', lambda: at - timedelta(minutes=1))
    monkeypatch.setattr(overseas, '_fetch', lambda symbol, now: rows)
    overseas.refresh()
    path = cache / 'us.INX.csv'
    assert day not in path.read_text()
    assert day in (cache / 'KOSPI.csv').read_text()
    assert any('标普' in gap and day in gap and '待确认' in gap for gap in overseas.build(day)['gaps'])
    monkeypatch.setattr(overseas, '_now', lambda: at)
    overseas.refresh()
    saved = path.read_text()
    assert day in saved
    rows.append((day, 100, 42))
    assert '失败' in overseas.refresh()['美国标普 500']
    assert path.read_text() == saved


def test_holiday_and_missing_previous_close_do_not_bridge(cache):
    (cache / 'us.INX.csv').write_text(
        'date,open,close\n2026-09-30,99,100\n2026-10-05,100,101\n2026-10-07,101,102\n')
    (cache / 'sh000300.csv').write_text(
        'date,open,close\n2026-09-28,100,100\n2026-09-30,101,102\n2026-10-08,105,103\n')
    before = overseas.build('2026-09-30')
    assert '2026-10-08' in before['summary']
    assert any('标普' in g and '2026-10-06' in g and '缺档' in g for g in before['gaps'])
    after = overseas.build('2026-10-08')
    row = next(r for r in after['rows'] if '标普' in r['title'])
    assert '基准 0 日' in row['detail'] and '跳过 1 日' in row['detail']


def test_missing_cache_is_read_only(cache):
    result = overseas.build('2026-12-18')
    assert '0/5' in result['summary']
    assert any('沪深 300' in g for g in result['gaps'])
    assert all(r['movement'] is None and '待核' in r['take'] for r in result['rows'])
    missing = overseas.latest('2026-12-18')
    assert missing['asof'] == '2026-12-18' and '指数档 待核' in missing['summary']
    assert not list(cache.iterdir())


def test_latest_advances_only_after_verified_close_without_changing_build(cache, monkeypatch):
    (cache / 'sh000300.csv').write_text(
        'date,open,close\n2026-12-16,100,100\n2026-12-17,102,100\n2026-12-18,96,100\n'
        '2026-12-21,200,300\n')
    (cache / 'KOSPI.csv').write_text(
        'date,open,close\n2026-12-15,100,100\n2026-12-16,100,110\n2026-12-17,110,100\n'
        '2026-12-18,100,96\n2026-12-21,100,103\n')
    (cache / 'hkHSI.csv').write_text('date,open,close\n2026-12-17,100,100\n2026-12-18,110,100\n')
    monkeypatch.setattr(overseas, '_now', lambda: datetime.fromisoformat('2026-12-18T15:29+08:00'))
    assert overseas.latest('2026-12-17')['asof'] == '2026-12-17'
    monkeypatch.setattr(overseas, '_now', lambda: datetime.fromisoformat('2026-12-18T17:00+08:00'))
    result = overseas.latest('2026-12-17')
    assert result['asof'] == '2026-12-18'
    assert '个股档 2026-12-17' in result['summary'] and '指数档 2026-12-18' in result['summary']
    assert '2026-12-21' in result['summary'] and '历史回看' not in result['summary']
    korea = next(r for r in result['rows'] if 'KOSPI' in r['title'])
    assert korea['movement'] == 'down' and '-3.00 个百分点' in korea['take']
    hk = next(r for r in result['rows'] if '恒生' in r['title'])
    assert hk['movement'] == 'flat' and '平盘' in hk['take']
    historical = overseas.build('2026-12-17')
    old = next(r for r in historical['rows'] if 'KOSPI' in r['title'])
    assert '2026-12-17' in old['title'] and '样本不足' in old['take']
    assert '基准 1 日' in old['detail']


def test_latest_rejects_non_session_and_unverified_year(cache, monkeypatch):
    (cache / 'sh000300.csv').write_text(
        'date,open,close\n2026-09-30,100,100\n2026-10-01,100,101\n2027-01-06,100,102\n')
    monkeypatch.setattr(overseas.calendar, 'HOLIDAYS', {2026: overseas.calendar.HOLIDAYS[2026]})
    monkeypatch.setattr(overseas, '_now', lambda: datetime.fromisoformat('2027-01-07T10:00+08:00'))
    result = overseas.latest('2026-09-29')
    assert result['asof'] == '2026-09-30'
    assert '历史回看' in result['summary'] and '2026-10-08' in result['summary']


def test_new_york_close_without_system_timezones(monkeypatch):
    name, _, clock = overseas._MARKETS['us.INX']
    monkeypatch.setitem(overseas._MARKETS, 'us.INX', (name, None, clock))
    for day, hour in [('2026-03-06', 5), ('2026-03-09', 4), ('2026-10-30', 4), ('2026-11-02', 5)]:
        ready = overseas._ready('us.INX', datetime.fromisoformat(day).date())
        assert (ready.hour, ready.minute) == (hour, 30)


def _quote(code, stamp, price, previous):
    fields = ['200', '指数', code, str(price), str(previous)] + [''] * 25 + [stamp, '']
    return f'v_us{code}="{"~".join(fields)}";\n'


@pytest.mark.parametrize('day,clock,offset', [('2026-12-18', '02:37', '-05:00'),
                                              ('2026-07-17', '01:37', '-04:00')])
def test_intraday_is_separate_from_research_and_expires(cache, monkeypatch, day, clock, offset):
    friday = datetime.fromisoformat(day).date()
    at = datetime.fromisoformat(f'{friday + timedelta(days=1)}T{clock}+08:00')
    monkeypatch.setattr(overseas, '_now', lambda: at)
    prev = (friday - timedelta(days=1)).isoformat()
    rows = [((friday - timedelta(days=2)).isoformat(), 99, 99), (prev, 99, 100), (day, 100, 101)]
    monkeypatch.setattr(overseas, '_fetch', lambda symbol, now: rows)
    response = overseas.requests.Response()
    response.status_code = 200
    response._content = (_quote('.INX', day + ' 13:36:59', 102, 100) +
                         _quote('.IXIC', day + ' 13:36:55', 99, 100)).encode('gbk')
    urls = []

    def get(url, **kwargs):
        urls.append(url)
        return response

    monkeypatch.setattr(overseas.requests, 'get', get)
    assert '102.00' in overseas.refresh()['美股盘中']
    path = cache / 'us-intraday.json'
    saved = json.loads(path.read_text())
    assert urls == [saved['source']] == ['https://qt.gtimg.cn/q=us.INX,us.IXIC']
    assert saved['captured'] == at.isoformat()
    assert saved['quotes']['us.INX']['time'] == day + 'T13:36:59' + offset
    assert day not in (cache / 'us.INX.csv').read_text()
    result = overseas.latest(prev)
    assert result['asof'] == day and '3/5' in result['summary']
    assert any(f'美东 {day} 13:36:59' in g and '102.00' in g and '+2.00%' in g for g in result['gaps'])
    assert any('纳斯达克' in g and '盘中' in g and '-1.00%' in g for g in result['gaps'])
    assert f'{clock[:2]}:51:55 前参考' in result['gaps'][0]
    history = overseas.build(day)
    assert '盘中' not in str(history) and history['rows'] == result['rows']
    assert '盘中' not in str(overseas.latest((friday + timedelta(days=3)).isoformat()))
    monkeypatch.setattr(overseas, '_now', lambda: at + timedelta(minutes=15))
    assert '盘中' not in str(overseas.latest(day))
    monkeypatch.setattr(overseas, '_now', lambda: at + timedelta(hours=3))
    assert '美股盘中' not in overseas.refresh() and len(urls) == 1
    closed = overseas.latest(day)
    assert '盘中' not in str(closed) and '5/5' in closed['summary']
    assert closed['rows'][0]['movement'] == 'up' and '+1.00%' in closed['rows'][0]['title']


@pytest.mark.parametrize('stamp,price,previous', [
    ('2026-12-17 13:36:50', 99, 100), ('2026-12-18 13:21:59', 99, 100),
    ('2026-12-18 13:37:01', 99, 100), ('2026-12-18 13:36:50', 99, 101),
    ('2026-12-18 13:36:50', 'nan', 100),
])
def test_invalid_quote_does_not_replace_pair(cache, monkeypatch, stamp, price, previous):
    monkeypatch.setattr(overseas, '_now', lambda: datetime.fromisoformat('2026-12-19T02:37+08:00'))
    monkeypatch.setattr(overseas, '_fetch', lambda symbol, now: [('2026-12-16', 99, 99), ('2026-12-17', 99, 100)])
    response = overseas.requests.Response()
    response.status_code = 200
    response._content = (_quote('.INX', '2026-12-18 13:36:59', 102, 100) +
                         _quote('.IXIC', stamp, price, previous)).encode('gbk')
    monkeypatch.setattr(overseas.requests, 'get', lambda *a, **kw: response)
    path = cache / 'us-intraday.json'
    path.write_text('{}')
    assert '失败' in overseas.refresh()['美股盘中']
    assert path.read_text() == '{}'
    assert '盘中' not in str(overseas.latest('2026-12-18'))
