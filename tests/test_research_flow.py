import gzip
import hashlib
import json

import pytest

from ashare import minute, paths, research_evidence, research_flow as flow, sources


DAY = '2026-12-18'
CODE = 'sh603200'


def _save(root, log, name, url, data):
    raw = json.dumps(data).encode()
    (root / name).write_bytes(gzip.compress(raw) if name.endswith('.gz') else raw)
    record = dict(file=name, status=200, received=DAY+'T15:30:00+08:00', url=url+CODE,
                  sha256=hashlib.sha256(raw).hexdigest())
    (root / log).write_text(json.dumps(record), encoding='utf8')


def test_dated_flow_is_separate_from_missing_noon_and_closing_auction(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(paths, 'DAILY', tmp_path / 'daily')
    root = tmp_path / 'research-evidence' / DAY / 'flow-check'
    root.mkdir(parents=True)
    snap = tmp_path / 'supplement-close' / (DAY+'-sources') / 'flow' / 'raw'
    snap.mkdir(parents=True)
    raw = json.dumps([dict(symbol=CODE, trade='10', amount='800000', netamount='25000')]).encode()
    (snap / 'sina_1.json').write_bytes(raw)
    receipt = dict(page=1, http=200, at=DAY+'T16:00:00+08:00', sha256=hashlib.sha256(raw).hexdigest(),
                   url=sources.SINA_FLOW+'?num=1000&sort=symbol&asc=1&bankuai=&shichang=hs_a&page=1')
    (snap / 'sina_receipt.json').write_text(json.dumps([receipt]), encoding='utf8')
    hist = [dict(opendate=DAY, trade='10', netamount='25000')]
    _save(root, 'receipts.jsonl', f'sina-{CODE}.json.gz', flow.URL, hist)
    ticks = [dict(opendate=DAY, ticktime=t, trade=10, inamount=v, outamount=20000, netamount=v-20000)
             for t, v in [('11:30:00', 5000), ('14:58:00', 45000)]]
    _save(root, 'ticks.jsonl', f'ticks-{CODE}.json.gz', flow.TICKS, ['2', ticks])
    series = [t.replace(':', '') + ' 10 800 800000' for t in minute.SLOTS[:-1]] + ['1500 11 1000 1020000']
    qq = {'code': 0, 'data': {CODE: {'data': {'date': '20261218', 'data': series}}}}
    _save(root, 'tencent.jsonl', f'tencent-{CODE}.json', research_evidence.MINUTE_URL, qq)
    rows = {CODE: dict(noon=None, flows=[None, None, None])}
    quotes = {CODE: dict(close=11, amount=1020000, volume=1000)}
    flow.attach(DAY, quotes, rows)
    notes = rows[CODE].pop('flowCheck')
    assert rows[CODE]['noon'] is None and rows[CODE]['flows'] == [None, None, None]
    assert rows[CODE]['noonReplay'] == -15000 and rows[CODE]['tail'] == 'early'
    assert any('11:30' in line and '-1.50 万元' in line for line in notes)
    assert any('14:58' in line and '14:59' in line and '不能当作全日净额' in line for line in notes)
    assert any('三日数据待核' in line for line in notes)
    (root / f'ticks-{CODE}.json.gz').write_bytes(gzip.compress(b'[]'))
    flow.attach(DAY, quotes, rows)
    assert '午间资金待核。' in rows[CODE]['flowCheck']
    assert 'noonReplay' not in rows[CODE]
    assert flow.collect(DAY, quotes) == 0


def test_reject_mixed_dates_and_duplicate_history():
    row = dict(opendate=DAY, trade=10, netamount=100)
    with pytest.raises(ValueError, match='股票不符'):
        flow._history(json.dumps([dict(row,symbol='sh600000')]), [DAY], CODE)
    with pytest.raises(ValueError):
        flow._history(json.dumps([row, row]), [DAY])
    with pytest.raises(ValueError):
        flow._clock(DAY, json.dumps([1, [dict(row, opendate='2026-12-17', ticktime='11:30:00')]]))


def test_historical_price_alone_does_not_confirm_cutoff(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(paths, 'DAILY', tmp_path/'daily')
    root = tmp_path/'research-evidence'/DAY/'flow-check'
    root.mkdir(parents=True)
    _save(root, 'receipts.jsonl', f'sina-{CODE}.json.gz', flow.URL, [dict(opendate=DAY,trade=10,netamount=800)])
    rows = {CODE:dict(minute=dict(price1459=10), noon=235)}
    flow.attach(DAY, {CODE:dict(close=11,amount=1020000)}, rows)
    assert rows[CODE]['priceOnly1459'] and 'tail' not in rows[CODE]
    assert any('14:59' in note and '无法确认' in note for note in rows[CODE]['flowCheck'])
    assert '午间资金待核。' not in rows[CODE]['flowCheck']


def test_corrupt_compressed_flow_does_not_hide_other_sources(tmp_path):
    name = f'sina-{CODE}.json.gz'
    _save(tmp_path, 'receipts.jsonl', name, flow.URL, [])
    raw = (tmp_path/name).read_bytes()
    (tmp_path/name).write_bytes(raw[:10]+b'\xff'*32)
    assert list(flow._originals(tmp_path, DAY, 'receipts', 'sina', flow.URL, {CODE})) == []
