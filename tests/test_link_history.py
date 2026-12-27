import gzip
import hashlib
import io
import json
import os
import struct
from zipfile import ZipFile

import pytest

from ashare import link_history as history


DAY = '2026-12-18'
AT = DAY+'T18:00:00+08:00'


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(history.paths, 'DATA', tmp_path)
    monkeypatch.setattr(history.overseas, '_now', lambda: history._instant('2026-12-20T09:00:00+08:00'))
    monkeypatch.setattr(history.requests, 'get', lambda *a, **k: pytest.fail('离线不应访问网络'))
    monkeypatch.setattr(history.requests, 'post', lambda *a, **k: pytest.fail('离线不应访问网络'))
    return tmp_path


def _file(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = value if isinstance(value, bytes) else json.dumps(value).encode()
    path.write_bytes(raw)
    os.utime(path, (history._instant(AT).timestamp(),)*2)
    return hashlib.sha256(raw).hexdigest()


def _run(root, *materials):
    entries = []
    for index, (kind, content, meta) in enumerate(materials):
        p = root / f'entry{index}'
        entries.append(dict(kind=kind, path=p.name, received=AT, sha256=_file(p, content)) | meta)
    manifest = root / 'manifest.json'
    _file(manifest, {'files': entries})
    before = {p: p.stat().st_mtime_ns for p in root.rglob('*')}
    result = history.run(DAY, file=manifest)
    assert {p: p.stat().st_mtime_ns for p in root.rglob('*')} == before
    json.dumps(result, allow_nan=False)
    return result


def _pack(extra=()):
    data = io.BytesIO()
    with ZipFile(data, 'w') as z:
        for market, num in [('sh', b'600000'), ('sz', b'159919'), *extra]:
            record = bytearray(512)
            struct.pack_into('<d', record, 4, 9.98)
            struct.pack_into('<dddd', record, 12, 10., 11., 9., 10.5)
            struct.pack_into('<Q', record, 56, 999)
            struct.pack_into('<d', record, 72, 10320.25)
            z.writestr(market+'261218.cod', num.ljust(150, b'\0'))
            z.writestr(market+'261218.md1', record)
    return data.getvalue()


def test_research_daypack_keeps_beijing_out_of_main_repair(data):
    raw = _pack([('bj', b'920001')])
    assert 'bj920001' not in history._daypack(raw, DAY)
    item = _run(data, ('daypack', raw, dict(day=DAY)))['daypacks'][DAY]
    assert item['main'] == 1 and item['research_traded']['bj920'] == 1
    assert item['research_traded']['sz00'] is None
    old = _run(data, ('daypack', _pack(), dict(day=DAY)))['daypacks'][DAY]
    assert old['research_traded']['bj920'] is None


def test_repair_only_adds_missing_main_board_trades(data):
    from ashare import bars
    import pandas as pd

    _file(data/'raw/tdx-day'/f'{DAY}.zip', _pack())
    frame = pd.DataFrame([['2026-12-17','sh600000',10,10,9,9.98,10,10,9900,1]],columns=bars.COLS)
    rows, pauses = bars.daypack(frame, DAY, print)
    assert rows.values.tolist() == [[DAY,'sh600000',10.,11.,9.,10.5,9.98,9.99,10320.25]]
    assert not pauses
    complete = bars.upsert(frame,rows)
    assert bars.daypack(complete,DAY,print)[0].empty
    complete.loc[complete.date == DAY,'close'] = 10.4
    log = []
    assert bars.daypack(complete,DAY,log.append)[0].empty
    assert '未采用' in log[-1]


def test_pair_daypack_bao_exchange_and_market(data):
    _file(data/'daily'/DAY/'market.csv', b'code,trade_date,open,high,low,close,volume,amount\n'
          b'sh600000,2026-12-18,10,11,9,10.5,10,10320\n')
    bao = dict(source='BaoStock', day=DAY, code='sh600000', received=AT,
               daily=[dict(code='sh.600000', date=DAY, adjustflag='3', tradestatus='1', open=10,
                           high=11, low=9, close=10.51, volume=999, amount=10320.25)])
    sz = [dict(data=[dict(jyrq=DAY, zqdm='159919', ss='10.5000')])]
    item = _run(data, ('daypack', _pack(), dict(day=DAY)), ('baostock', bao, {}), ('szse', sz, {}))
    comparison = item['daypacks'][DAY]['comparisons']
    assert comparison['market']['paired'] == 1 and comparison['market']['differences'] == {}
    assert comparison['baostock']['differences'] == {'close': 1}
    assert item['etf']['paired'] == 1 and item['etf']['differences'] == []
    assert DAY not in item['missing_sessions']


def test_intraday_rejects_later_receipt(data, monkeypatch):
    monkeypatch.setattr(history.overseas, '_now', lambda: history._instant(DAY+'T10:00:00+08:00'))
    result = _run(data, ('daypack', _pack(), dict(day=DAY)))
    assert not result['daypacks'] and result['gaps']['after_cutoff']==1


def test_future_revision_wrong_day_and_hash(data):
    item = _run(data, ('daypack', _pack(), dict(day='2026-12-17')),
                ('daypack', _pack(), dict(day=DAY, revised_at='2026-12-18T16:00:00Z')),
                ('daypack', _pack(), dict(day=DAY, sha256='00')),
                ('szse', [dict(metadata=dict(cols=dict(dqgm='规模（2026-12-19）')),
                               data=[dict(sys_key='<u>159919</u>', dqgm='123.40')])], {}))
    assert not item['daypacks'] and not item['etf']['counts']
    assert item['gaps'] == {'after_cutoff': 1, 'invalid_import': 1, 'invalid_daypack': 1}


def test_disclosure_actual_date_and_binary_figures(data):
    root = data/'research/model-lab/sources/cninfo'
    period = '2026-09-30'
    feed = dict(hasNextPage=False, totalRows=2, prbookinfos=[
        dict(seccode='000001', f001d_0102=period, f006d_0102='2026-10-24'),
        dict(seccode='600000', f001d_0102=period, f006d_0102='2026-12-21')])
    key = period+'.json'
    digest = _file(root/key, feed)
    _file(root/'index.json', dict(url='https://www.cninfo.com.cn/new/information/getPrbookInfo',
                                  files={key: dict(rows=2, sha256=digest)}))
    _file(data/'decision'/(DAY+'.json'), dict(day=DAY, updated=AT, reports={'sz000001': dict(
        period=period, published='2026-10-24', profit=20, revenue=100)}))
    width = 314*4
    raw = bytearray(42+2*width)
    struct.pack_into('<hIhIII', raw, 0, 1, 20260930, 2, 0, width, 0)
    for i, code in enumerate((b'000001', b'600000')):
        offset = 42+i*width
        struct.pack_into('<6sBI', raw, 20+i*11, code, 0, offset)
        for n, value in [(74, 100), (96, 21), (314, 261024)]:
            struct.pack_into('<f', raw, offset+(n-1)*4, value)
    result = _run(data, ('gpcw', bytes(raw), {}))['gpcw'][0]
    assert result['cninfo_matched'] == 1 and result['fields_compared'] == 2
    assert result['sample'] == [['sz000001', 'profit', 21, 20]]


def test_report_identity_and_cutoff(data):
    raw = b'%PDF-1.5\n%%EOF'
    doc = dict(secCode='000001', announcementTime=int(history._instant(AT).timestamp()*1000),
               announcementTitle='2026年三季度报告', announcementId='42', adjunctUrl=f'finalpage/{DAY}/42.PDF')
    item = _run(data, ('pdf', raw, dict(id='42', code='sz000001')),
                ('pdf', raw, dict(id='42', code='sz000002')), ('cninfo', dict(announcements=[doc]), {}))
    assert item['cninfo']['report_pdf'] == 1 and item['gaps']['invalid_pdf'] == 1
    assert item['cninfo']['sample'][0]['sha256'] == hashlib.sha256(raw).hexdigest()


def test_overseas_close_and_snapshot_are_distinct(data):
    _file(data/'overseas/us.INX.csv', b'date,open,close\n2026-12-17,100,101\n2026-12-18,103,102\n')
    quotes = (b'var hq_str_hf_GC="3672.319,,1,1,1,1,05:59:56,1,1,0,1,1,2026-12-18,GC,0";\n'
              b'var hq_str_hf_CL="81.103,,1,1,1,1,05:59:53,1,1,0,5,4,2026-12-19,CL,0";')
    item = _run(data, ('sina', quotes, {}))
    assert item['assets']['us.INX']['close'] == 101
    assert item['assets']['hf_GC']['quote'] == 3672.319 and 'hf_CL' in item['missing']


def test_split_cash_in_one_source_and_duplicate_receipt(data):
    base = data/'research/factor-study/dividends'
    raw = b'code,ex_date,cash\nsz002043,2026-06-01,0.312\n'
    _file(base/'coverage.json', dict(sha256_csv=hashlib.sha256(raw).hexdigest(), end=DAY))
    _file(base/'events.csv.gz', gzip.compress(raw))
    _file(base/'baostock-check.csv', b'code,dividOperateDate,dividCashPsBeforeTax\n')
    bao = dict(source='BaoStock', day=DAY, code='sz002043', received=AT,
               daily=[dict(code='sz.002043', date=DAY, adjustflag='3', tradestatus='0')],
               dividends=[dict(code='sz.002043', dividOperateDate='2026-06-01', dividCashPsBeforeTax=v)
                          for v in ('0.132', '0.18')])
    result = _run(data, ('baostock', bao, {}), ('baostock', bao, {}))['rights']
    assert result['checked'] == 1 and result['differences'] == []
    assert result['split'] == [['sz002043', '2026-06-01', [.132, .18]]]
