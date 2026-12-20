import json
import struct
from contextlib import contextmanager
from datetime import date, datetime
from types import SimpleNamespace

import pandas as pd
import pytest

from ashare import link_bars, sources


def test_p0_minute_replay(tmp_path):
    path = tmp_path / 'pc-live.json'
    path.write_text(json.dumps({
        'minute': {'at': '2026-12-17T09:35:59+08:00', 'rows': [
            ['202612160930', '9', '9', '9', '9', '1000'],
            ['202612170930', '10.35', '10.35', '10.35', '10.35', '1508.00'],
            ['202612170931', '10.35', '10.31', '10.35', '10.30', '5976.00'],
            ['202612170932', '10.31', '10.31', '10.33', '10.30', '4508.00'],
            ['202612170933', '10.31', '10.30', '10.31', '10.29', '0'],
            ['202612170934', '10.30', '10.31', '10.31', '10.30', '20'],
            ['202612170935', '10.31', '10.34', '10.36', '10.31', '10'],
            ['202612170936', '10.31', '10.34', '10.36', '10.31', '99']]},
        'ths': {'at': '2026-12-17T09:35:59+08:00', 'rows': [
            [1797471000000, 10.35, 10.35, 10.35, 10.35, 150800, 1560780],
            [1797471060000, 10.35, 10.36, 10.30, 10.31, 597600, 6169046]]}}))
    out = link_bars.run('2026-12-17', codes=['sh600000', 'sz000001'], file=path)
    json.dumps(out, allow_nan=False)
    assert out['missing_codes'] == ['sz000001']
    one, five, ths, incomplete = out['series']
    assert one['forming'] == 1 and len(one['rows']) == 6
    assert five['rows'] == [dict(time='09:35', open=10.35, high=10.36, low=10.29,
                                 close=10.34, volume=1202200, amount=None)]
    assert ths['rows'][1]['time'] == '09:31' and ths['rows'][1]['volume'] == 597600
    assert incomplete['gaps'] == ['09:35'] and not incomplete['rows']
    assert out['reconciled']['sh600000/5']['selected'] == {'09:35': 1}
    assert out['reconciled']['sh600000/1']['conflicts'][0]['fields'] == ['high']


def test_explicit_code_never_reassigned(tmp_path):
    path = tmp_path/'probe.json'
    path.write_text(json.dumps({'minute': {'code':'sz000001', 'at':'2026-12-17T09:35:59+08:00',
        'rows':[['202612170930',10,10,10,10,12]]}}))
    out = link_bars.run('2026-12-17', codes=['sh600000'], file=path)
    assert out['missing_codes'] == ['sh600000'] and not out['series']


def test_baostock_gaps_and_nonfinite(tmp_path):
    path = tmp_path / 'pc-check.json'
    def row(t, amount):
        return ['2026-12-16', '20261216'+t+'00000', 'sh.600000', '10.31', '10.34',
                '10.28', '10.31', '2507067', amount]
    path.write_text(json.dumps({'bs': {'code': '0', 'login': '0', 'rows': [
        row('0935', '25833952'), row('0940', 'NaN'), row('0945', '25833952'),
        row('0945', '25833953'), row('1300', '25833952')]}}))
    out = link_bars.run('2026-12-16', file=path)
    json.dumps(out, allow_nan=False)
    s, = out['series']
    assert s['minutes'] == 5 and s['expected'] == 48 and not s['derived']
    assert s['invalid'] == 3 and s['gaps'][:2] == ['09:40', '09:45']
    assert len(s['rows']) == 1 and s['rows'][0]['volume'] == 2507067


def test_web_time_and_failure_isolation(monkeypatch):
    def fail(*args, **kwargs):
        raise OSError('offline')

    def get(url, **kwargs):
        data = '0930,10.50,3173100,10.5,302200;1300,10.41,5111020,10.499,490700;'
        data += '1301,10.41,5111020,10.499,490700;1530,10.41,27066,10.447,2600'
        content = 'callback(' + json.dumps({'hs_600000': {'date': '20261218', 'data': data}}) + ')'
        return SimpleNamespace(content=content.encode(), raise_for_status=lambda: None)

    @contextmanager
    def session():
        def query(symbol, fields, **kwargs):
            assert symbol == 'sh.600000' and kwargs['frequency'] == '5' and kwargs['adjustflag'] == '3'
            rows = [['2026-12-18', '20261218093500000', symbol, 10.5, 10.57, 10.46, 10.51, 3344500, 35126458]]
            return SimpleNamespace(error_code='0', get_data=lambda: pd.DataFrame(rows))
        yield SimpleNamespace(query_history_k_data_plus=query)

    monkeypatch.setattr(link_bars.net, 'get_json', fail)
    monkeypatch.setattr(link_bars.net, '_session', lambda _: SimpleNamespace(get=get))
    monkeypatch.setattr(link_bars.bars, 'bs_session', session)
    out = link_bars.run('2026-12-18', codes=['sh600000'], online=True)
    assert out['issues'] == ['qq sh600000 OSError']
    one, _, bs = out['series']
    assert [r['time'] for r in one['rows']] == ['09:30', '13:01']
    assert one['rows'][0]['open'] is None and one['rows'][0]['volume'] == 302200
    assert bs['rows'][0]['amount'] == 35126458


@pytest.mark.parametrize('suffix', ['lc1', 'lc5'])
def test_tdx_native_minutes(tmp_path, suffix):
    path = tmp_path / ('sh600000.' + suffix)
    times = [571, 572, 573, 574, 575] if suffix == 'lc1' else [575]
    path.write_bytes(b''.join(struct.pack('<HHfffffII', 46272, t, 10.31, 10.34, 10.28, 10.31,
                                          1031.0, 100, 0) for t in times))
    out = link_bars.run('2026-12-16', file=path)
    five = out['series'][-1]
    assert five['minutes'] == 5 and five['rows'][0]['time'] == '09:35'
    assert five['rows'][0]['volume'] == len(times)*100
    assert five['rows'][0]['amount'] == len(times)*1031 and five['rows'][0]['close'] == 10.31
    assert five['derived'] == (suffix == 'lc1')
    assert link_bars.run('2026-12-15', file=path)['status'] == 'missing'


def test_tdx_quote_time_and_units(tmp_path, monkeypatch):
    monkeypatch.delenv('ASHARE_TDX_SNAPSHOT', raising=False)
    empty = link_bars.tdx(['sh600000'])
    assert empty.empty and empty.attrs['reason']
    assert set(empty.columns) == set(sources.snapshot_qq([]).columns) | {'quote_time'}
    path = tmp_path / 'quote.txt'
    path.write_text('代码\t名称\t日期\t时间\t今开\t最高\t最低\t现价\t昨收\t总量\t金额(元)\n'
                    '600000\t浦发银行\t2026-12-16\t10:19:05\t10\t11\t10\t11\t10\t120.01\t125000\n'
                    '000001\t平安银行\t2026-12-16\t10:19:01\t11\t11\t11\t11\t11\t12\t13200\n'
                    '600001\t无时标\t2026-12-16\t\t10\t11\t10\t11\t10\t120\t125000\n'
                    '600002\t旧报价\t2026-12-15\t10:19:01\t10\t11\t10\t11\t10\t120\t125000\n'
                    '600003\t停牌\t2026-12-16\t10:19:01\t10\t10\t10\t10\t10\t0\t0\n'
                    '600004\t未来\t2026-12-16\t10:20:00\t10\t11\t10\t11\t10\t120\t125000\n', encoding='gbk')
    monkeypatch.setenv('ASHARE_TDX_SNAPSHOT', str(path))
    token = sources.snapshot_request.set((None, datetime(2026, 12, 16, 10, 19, 20)))
    try:
        df = link_bars.tdx(['sh600000', 'sz000001', 'sh600001', 'sh600002', 'sh600003', 'sh600004'])
    finally:
        sources.snapshot_request.reset(token)
    assert df.code.tolist() == ['sh600000', 'sz000001'] and df.attrs['partial']
    assert df.quote_time.tolist() == ['10:19:05', '10:19:01']
    assert df.iloc[0].trade_date == date(2026, 12, 16) and df.iloc[0].volume == 120.01
    assert df.iloc[0].amount == 125000 and df.iloc[0].pct == 10 and df.net_main.isna().all()
