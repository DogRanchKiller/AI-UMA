from contextlib import nullcontext
from datetime import date
from types import SimpleNamespace

from ashare import bars
from ashare import sources
import pytest


def test_baostock_wrong_symbol_not_written(monkeypatch):
    def query(code, fields, **kwargs):
        data = {'date':'2026-12-04', 'code':'sz.000002', 'open':'15', 'high':'16', 'low':'14',
                'close':'15', 'preclose':'15', 'volume':'100', 'amount':'1500', 'tradestatus':'1'}
        ticks = iter([True, False])
        return SimpleNamespace(error_code='0', next=lambda:next(ticks), get_row_data=lambda:[data[k] for k in fields.split(',')])
    monkeypatch.setattr(bars, 'bs_session', lambda:nullcontext(SimpleNamespace(query_history_k_data_plus=query)))
    done = set()
    got = bars._baostock_days(['sh600001'], date(2026,12,4), date(2026,12,4), print, completed=done)
    assert got.empty and not done


def test_disconnect_keeps_rows_and_progress_together(monkeypatch):
    day = date(2026, 12, 4)
    codes = ['sh600001', 'sh600002']
    fail = True
    def query(code, fields, **kw):
        if fail and code == 'sh.600002':
            raise OSError('断线')
        ticks = iter([True, False])
        return SimpleNamespace(error_code='0', next=lambda: next(ticks), get_row_data=lambda:
                               [code, str(day), '10', '11', '9', '10', '10', '100', '1000', '1'])
    monkeypatch.setattr(sources, 'kline', lambda *a: (_ for _ in ()).throw(ValueError()))
    monkeypatch.setattr(bars, 'bs_session', lambda: nullcontext(SimpleNamespace(query_history_k_data_plus=query)))
    done = set()
    assert bars.fetch_days(codes, day, day, completed=done).code.tolist() == [codes[0]]
    assert done == {codes[0]}
    fail = False
    assert bars.fetch_days(sorted(set(codes)-done), day, day, completed=done).code.tolist() == [codes[1]]
    assert done == set(codes)


def test_whole_day_goes_straight_to_baostock(monkeypatch):
    """电脑漏开一个交易日，要补几千只：不逐只请求东财，全用 BaoStock。"""
    day = date(2026, 12, 4)
    codes = [f'sh{600000 + n}' for n in range(bars.EM_MAX + 1)]
    def query(code, fields, **kw):
        ticks = iter([True, False])
        return SimpleNamespace(error_code='0', next=lambda: next(ticks), get_row_data=lambda:
                               [code, str(day), '10', '11', '9', '10', '10', '100', '1000', '1'])
    monkeypatch.setattr(sources, 'kline', lambda *a: pytest.fail('整天补日线不该请求东财'))
    monkeypatch.setattr(bars, 'bs_session', lambda: nullcontext(SimpleNamespace(query_history_k_data_plus=query)))
    done, logs = set(), []
    assert bars.fetch_days(codes, day, day, logs.append, completed=done).code.tolist() == codes
    assert done == set(codes) and '直接用 BaoStock' in logs[0]


@pytest.mark.parametrize('second,status,rows,completed', [('10.32', '1', 1, True), ('10.33', '1', 0, False),
                                                          ('10.32', '0', 0, False)])
def test_bs_same_day_twice(monkeypatch, second, status, rows, completed):
    # 同一天回两行：一样的折成一行；不一样的（含一行停牌一行有成交）这只不收、不记完成，别的股票照常（Beryl、Jet 12-10）
    day = date(2026, 12, 4)
    def query(code, fields, **kw):
        pairs = [('10.32', '1'), (second, status)] if code == 'sh.600000' else [('10.30', '1')]
        lines = [[code, str(day), '10.27', '10.40', '10.20', c, '10.27', '100', '1000', s] for c, s in pairs]
        ticks = iter([True] * len(lines) + [False])
        return SimpleNamespace(error_code='0', next=lambda: next(ticks), get_row_data=lambda: lines.pop(0))
    monkeypatch.setattr(bars, 'bs_session', lambda: nullcontext(SimpleNamespace(query_history_k_data_plus=query)))
    done = set()
    got = bars._baostock_days(['sh600000', 'sh600001'], day, day, print, completed=done)
    assert (got.code == 'sh600000').sum() == rows and ('sh600000' in done) == completed and 'sh600001' in done


@pytest.mark.parametrize('high,prev,volume,status,ipo,expected', [
    ('9','10','100','1',False,None), ('inf','10','100','1',False,None),
    ('11','','100','1',False,None), ('11','','100','1',True,1),
    ('','','','0',False,0), ('','','0','1',False,0)])
def test_bs_trade_and_verified_exceptions(monkeypatch, high, prev, volume, status, ipo, expected):
    day, code = date(2026, 12, 4), 'sh600001'
    ticks = iter([True, False])
    rs = SimpleNamespace(error_code='0', next=lambda: next(ticks), get_row_data=lambda:
                         ['sh.600001',str(day),'10',high,'9','10',prev,volume,'1000',status])
    monkeypatch.setattr(bars, '_ipo_date', lambda *_: day if ipo else date(2000, 1, 1))
    monkeypatch.setattr(bars, 'bs_session', lambda: nullcontext(SimpleNamespace(query_history_k_data_plus=lambda *a, **k: rs)))
    done = set()
    got = bars._baostock_days([code], day, day, print, completed=done)
    assert done == (set() if expected is None else {code}) and len(got) == (expected or 0)
