from contextlib import nullcontext
from datetime import date
from types import SimpleNamespace

from ashare import bars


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
