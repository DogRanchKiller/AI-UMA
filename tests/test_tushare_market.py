from datetime import date, datetime, timezone

import pandas as pd
import pytest

from ashare import tushare_market as market
from ashare.config import Config


DAY = date(2025, 1, 10)
TODAY = date(2025, 1, 13)


class Feed:
    def __init__(self):
        self.calls = []
        self.tables = {
            ('SSE', 'L'): [('600000.SH', '今名', 'L', '20000101', None),
                           ('601000.SH', '新股', 'L', '20250113', None)],
            ('SZSE', 'L'): [('000001.SZ', '深股', 'L', '20080101', '')],
            ('SSE', 'P'): [('600001.SH', '暂停上市', 'P', '20080101', None)],
            ('SZSE', 'D'): [('000002.SZ', '已退', 'D', '20080101', '20250112')],
            'bak_basic': [('600000.SH', '20250110', '昔名'), ('601000.SH', '20250110', '预发行'),
                          ('000001.SZ', '20250110', '深股'), ('600001.SH', '20250110', '暂停上市'),
                          ('000002.SZ', '20250110', '退市整理')],
        }

    def query(self, api_name, *, fields, **p):
        self.calls.append((api_name, p))
        if api_name == 'trade_cal':
            rows = [('SSE', d.strftime('%Y%m%d'), int(d.weekday() < 5)) for d in
                    pd.date_range(p['start_date'], p['end_date'])[::-1]]
        else:
            key = (p['exchange'], p['list_status']) if api_name == 'stock_basic' else api_name
            rows = self.tables.get(key, [])
            if isinstance(rows, Exception):
                raise rows
            if 'limit' in p:
                rows = rows[p['offset']:p['offset'] + p['limit']]
        return pd.DataFrame(rows, columns=fields)


def test_roster_uses_dated_names_and_listing_intervals(monkeypatch):
    monkeypatch.setattr(market, '_PAGE', 2)
    f = Feed()
    assert market.load_roster(f, TODAY, today=TODAY) == {
        'sh.600000': '今名', 'sh.601000': '新股', 'sz.000001': '深股', 'sh.600001': '暂停上市'}
    assert all(api == 'stock_basic' for api, _ in f.calls)
    assert market.load_roster(f, DAY, today=TODAY) == {
        'sh.600000': '昔名', 'sz.000001': '深股', 'sh.600001': '暂停上市', 'sz.000002': '退市整理'}
    assert [p['offset'] for api, p in f.calls if api == 'bak_basic'] == [0, 2, 4]


@pytest.mark.parametrize('problem', ['missing', 'duplicate', 'date', 'name', 'unknown', 'empty_exchange', 'denied'])
def test_roster_never_substitutes_current_names(problem):
    f = Feed()
    rows = f.tables['bak_basic']
    if problem == 'missing':
        rows.pop()
    elif problem == 'duplicate':
        rows.append(rows[0])
    elif problem == 'empty_exchange':
        f.tables[('SZSE', 'L')] = []
    elif problem == 'denied':
        f.tables['bak_basic'] = RuntimeError('无权限')
    elif problem == 'unknown':
        rows.append(('600999.SH', '20250110', '未知'))
    else:
        rows[0] = ('600000.SH', '20250109' if problem == 'date' else '20250110', '')
    with pytest.raises((ValueError, RuntimeError)):
        market.load_roster(f, DAY, today=TODAY)


def test_delisting_boundary_and_repeated_page_fail_closed(monkeypatch):
    f = Feed()
    with pytest.raises(ValueError, match='退市边界'):
        market.load_roster(f, date(2025, 1, 12), today=TODAY)
    monkeypatch.setattr(market, '_PAGE', 1)

    class Repeating(Feed):
        def query(self, api_name, *, fields, **params):
            params['offset'] = 0
            return super().query(api_name, fields=fields, **params)

    with pytest.raises(ValueError, match='重复'):
        market.load_roster(Repeating(), TODAY, today=TODAY)


def test_daily_suspension_requires_unambiguous_full_day():
    f = Feed()
    f.tables['suspend_d'] = [('600000.SH', '20250110', 'S', None), ('000001.SZ', '20250110', 'S', ''),
                             ('600001.SH', '20250110', 'S', '09:30-10:30'),
                             ('600002.SH', '20250110', 'R', None), ('600002.SH', '20250110', 'S', None),
                             ('600003.SH', '20250110', 'S', None), ('600003.SH', '20250110', 'R', None)]
    assert market.confirmed_halts(f, DAY) == frozenset({'sh600000', 'sz000001'})
    assert f.calls == [('suspend_d', {'trade_date': '20250110'})]
    f.tables['suspend_d'][0] = ('600000.SH', '20250109', 'S', None)
    with pytest.raises(ValueError):
        market.confirmed_halts(f, DAY)


@pytest.mark.parametrize(('time', 'expected'), [('06:59:59', DAY), ('07:00:00', TODAY)])
def test_calendar_bounds_chunks_and_roster_permission(time, expected):
    f = Feed()
    f.tables[('SSE', 'L')] = RuntimeError('无权限')
    now = datetime.fromisoformat('2025-01-13T' + time).replace(tzinfo=timezone.utc)
    cal = market.resolve_calendar(f, Config(start_date='2023-01-01'), now=now)
    assert cal.target == expected and cal.covered_from == date(2023, 1, 1) and cal.stocks == {}
    assert sum(api == 'trade_cal' for api, _ in f.calls) == 3
    assert not cal.is_halted('sh600000', DAY) and not cal.is_halted('sz000001', DAY)
    assert sum(api == 'suspend_d' for api, _ in f.calls) == 1


@pytest.mark.parametrize('problem', ['missing', 'duplicate', 'bad_flag', 'wrong_exchange', 'closed'])
def test_calendar_rejects_incomplete_or_invalid_day(problem):
    class Broken(Feed):
        def query(self, api_name, *, fields, **params):
            df = super().query(api_name, fields=fields, **params)
            assert api_name == 'trade_cal'
            if problem == 'missing':
                return df.iloc[1:]
            if problem == 'duplicate':
                df.loc[0, 'cal_date'] = df.loc[1, 'cal_date']
            if problem == 'wrong_exchange':
                df.loc[0, 'exchange'] = 'SZSE'
            if problem == 'bad_flag':
                df.loc[0, 'is_open'] = -1
            if problem == 'closed':
                df['is_open'] = 0
            return df
    with pytest.raises(ValueError):
        market.resolve_calendar(Broken(), Config(start_date='2025-01-01'), now=datetime(2025, 1, 13, 15))
