import json
from datetime import datetime

import pytest

from ashare import finance_packet as finance, paths

DAY = '2026-12-25'
CODE = 'sh600000'
NOW = datetime.fromisoformat(DAY+'T15:00:18+08:00')


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(paths, 'DAILY', tmp_path/'daily')
    return tmp_path


def test_late_revision_and_quote_replay(home):
    file = home/'minute'/DAY/'slots/1500.json'
    file.parent.mkdir(parents=True)
    q = dict(price=10, quote_at='20261225150015', collected_at=NOW.isoformat(), ask=0)
    file.write_text(json.dumps(dict(day=DAY,minute='15:00',source='腾讯',rows={CODE:q})))
    scan = dict(day=DAY, market_sha256='v1')
    early = finance.bind(scan, NOW.replace(second=17))
    late = finance.bind(scan, NOW)
    assert finance.read(early, NOW)['coverage']['minute'] == 0
    file.write_bytes(b'{}')
    saved = finance.read(late, NOW)
    book = saved['stocks'][CODE]['minute']['value']
    assert book['price'] == 10 and book['bid'] is None and book['ask'] == 0
    assert finance.build(scan, NOW)['coverage']['minute'] == 0
    with pytest.raises(ValueError, match='时点'):
        finance.read(late, NOW.replace(second=17))
    with pytest.raises(ValueError, match='版本'):
        finance.read(dict(late, market_sha256='v2'), NOW)
    with pytest.raises(ValueError, match='版本'):
        finance.read(dict(late, universe={CODE:dict(close=99)}), NOW)
    (home/'finance-packets'/DAY/(late['finance_version']+'.json')).write_text(json.dumps(dict(saved, world={})))
    with pytest.raises(ValueError, match='版本'):
        finance.read(late, NOW)


def test_cutoff_conflicts_and_missing_sources(home):
    file = home/'decision'/(DAY+'.json')
    file.parent.mkdir()
    file.write_text(json.dumps(dict(day=DAY,updated=DAY+'T15:00',quotes={CODE:dict(pe=12)},news={},funds={},
                                    reports={CODE:dict(source='新浪',period='2026-09-30',published='2026-12-26',profit=500)})))
    stock = dict(quote_source='腾讯', available_at=NOW.isoformat(), collected_at=NOW.isoformat(),
                 close=12,pct=1,volume=200,current_industry=False,industry='旧分类')
    flow = dict(kind='全天净额',source='新浪',visible=NOW.isoformat(),fact=0)
    scan = dict(day=DAY, universe={CODE:stock}, research=dict(candidates=[dict(code=CODE,sources=[flow])]))
    packet = finance.build(scan, NOW)
    assert set(packet['stocks'][CODE]) == {'quote','flow'}
    assert packet['stocks'][CODE]['flow']['value'] == dict(net=0,pm=None)
    assert packet['coverage']['rates']['industry'] == 0 and packet['coverage']['history_days'] == 0
    assert 'PMI' in packet['missing'] and packet['world'] == {}
    later = NOW.replace(minute=1)
    assert set(finance.build(scan, later)['stocks'][CODE]) == {'quote','flow','valuation'}
    stock['conflict'] = True
    assert set(finance.build(scan, later)['stocks'][CODE]) == {'conflict'}


def test_receipts_keep_zero_and_do_not_backdate_flow(home, monkeypatch):
    import pandas as pd
    from ashare import daily, scout
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.replace(minute=5)
    monkeypatch.setattr(daily, 'datetime', Clock)
    folder = paths.day_dir(DAY)
    data = pd.DataFrame([dict(code=CODE, name='甲', close=10, volume=100, pct=2, amount=100000,
                              net_main=0, trade_date=DAY, industry='银行')])
    daily._write_snapshot(data, folder/'market.csv', folder/'source.txt', '东财')
    (folder/'summary.json').write_text(json.dumps(dict(day=DAY, flow_source='东财', flow_total=1)))
    stamp = datetime.fromisoformat(json.loads((folder/'market.receipt.json').read_bytes())['received'])
    scan = scout.build(DAY)
    assert 'flow' not in finance.build(scan, NOW)['stocks'][CODE]
    packet = finance.build(scan, stamp)
    assert packet['stocks'][CODE]['flow']['value'] == dict(net=0,pm=None)
    assert packet['stocks'][CODE]['industry']['value'] == '银行'
    assert packet['stocks'][CODE]['flow']['published'] is None
    assert 'quote' not in packet['stocks'][CODE]
    (folder/'market.csv').write_bytes(b'changed')
    assert 'flow' not in finance.build(scan, stamp)['stocks'][CODE]
