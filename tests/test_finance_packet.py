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


def test_disclosures_keep_original_time_and_expire(home):
    folder = home/'decision'
    folder.mkdir()
    day = '2026-12-24'
    report = dict(source='新浪', period='2026-09-30', published='2026-10-25', profit=0)
    news = dict(source='巨潮', rows=[dict(day='2026-12-18',title='过期'),dict(day=day,title='项目进展')])
    prior = dict(day=day, updated=day+'T19:40', reports={CODE:report}, quotes={CODE:dict(pe=10)}, news={CODE:news}, funds={})
    path = folder/(day+'.json')
    path.write_text(json.dumps(prior))
    scan = dict(day=DAY,universe={CODE:{}})
    stock = finance.build(scan,NOW)['stocks'][CODE]
    assert stock['financial']['received'] == day+'T19:40:59.999999+08:00'
    assert stock['financial']['value']['profit'] == 0 and 'valuation' not in stock
    assert stock['titles']['value'] == [dict(day=day,title='项目进展')]
    report['available_at'] = DAY+'T20:00:00+08:00'
    news['conflict'] = True
    path.write_text(json.dumps(prior))
    assert finance.build(scan,NOW)['stocks'][CODE] == {}


def test_independent_close_rejects_conflict_and_late_receipt(home, monkeypatch):
    from ashare import active_research, link_store
    monkeypatch.setattr(link_store, 'now', lambda: NOW.isoformat())
    codes = [CODE,'sz000001','sz000002','sz000003']
    q = dict(name='甲', close=10, volume=100, pct=1, quote_source='腾讯',
             available_at=DAY+'T15:00:00+08:00', collected_at=NOW.isoformat())
    scan = dict(day=DAY, universe={c:dict(q) for c in codes})
    scan['universe'][codes[2]]['close'] = 9.99
    with link_store.database() as db:
        rows = [dict(code=c,name='甲',trade_date=DAY,received_at=NOW.isoformat(),quote_time='15:00:00',
                     open=10,high=10.2,low=9.8,close=10,preclose=9.9,volume=100,amount=100000) for c in codes]
        original = link_store.put(db, rows)
        rows[0]['volume'] = 100.5
        rows[1]['amount'] = 100001
        rows[3]['received_at'] = NOW.replace(second=19).isoformat()
        other = link_store.put(db, rows)
        link_store.publish(db,dict(day=DAY,slot='close',mode='live',completed=NOW.isoformat(),
            evidence={'quote/tencent/0':original,'quote/sina/1':other},snapshot=dict(quotes=scan['universe'],expected=4)))
    assert finance.build(scan,NOW.replace(second=17))['comparison'] is None
    bound = finance.bind(scan,NOW)
    packet = finance.read(bound,NOW)
    assert packet['comparison']['paired'] == 3 and packet['comparison']['conflicts'] == 2
    assert packet['coverage']['in_universe']['paired'] == 1
    assert packet['stocks'][CODE]['independent']['source'] == '新浪'
    assert 'independent' not in packet['stocks'][codes[3]]
    def review(prompt, batch):
        assert set(batch['stocks']) == {CODE,codes[3]}
        return dict(reason='缺资料',ranked=[],empty='缺资料',excluded={CODE:'缺财报',codes[3]:'缺对照'})
    study = active_research.discover(bound, packet, review)
    assert study['comparable'] == 2 and study['excluded'][codes[2]] == '行情冲突待核'


def test_unified_industry_receipt_and_valuation(home, monkeypatch):
    from ashare import daily, finance_collect, scout, sources
    import pandas as pd
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.replace(hour=20, minute=16)
    for module in (finance_collect, daily, sources, scout):
        monkeypatch.setattr(module, 'datetime', Clock)
    monkeypatch.setattr(paths, 'unified', lambda:True)
    fields = ['1']*51
    fields[1:7] = ['甲','600000','10','9.9','10','100']
    fields[30],fields[35],fields[39],fields[46] = '20261225154000','10/100/100000','-15.4','1.2'
    monkeypatch.setattr(sources, 'qq_lines', lambda codes:[(CODE,fields)])
    folder = paths.day_dir(DAY)
    data = sources.snapshot_qq([CODE])
    daily._write_snapshot(data,folder/'market.csv',folder/'source.txt',sources.QQ_SOURCE)
    (folder/'summary.json').write_text(json.dumps(dict(day=DAY,flow_total=1)))
    at = Clock.now()
    scan = scout.build(DAY)
    finance.evo_store.seal(home/'automation'/DAY/'2015-scout-local.json',dict(scan,ready=True,at=at.isoformat()))
    monkeypatch.setattr(scout, '_industry_snapshot', lambda *a:pd.DataFrame(
        [dict(updateDate='2026-09-30',industry='银行')],index=[CODE]))
    finance_collect.collect(DAY,'industry')
    assert not scout.build(DAY,industry_at=NOW)['universe'][CODE]['current_industry']
    final = scout.build(DAY,industry_at=at)
    row = finance.build(final,at)['stocks'][CODE]
    assert row['industry']['value'] == '银行' and row['quote']['value']['amount'] == 100000
    assert row['valuation']['value'] == {'pe':-15.4,'pb':1.2}
    feed = dict(day=DAY,updated=DAY+'T20:15',quotes={CODE:dict(pe=21)},reports={},news={})
    conflict = finance.build(final,at,feed=feed)
    assert 'valuation' not in conflict['stocks'][CODE] and 'quote' in conflict['stocks'][CODE]
    path = home/'research-evidence'/DAY/'industry.json'
    path.write_text(json.dumps(dict(json.loads(path.read_bytes()), labels={CODE:'其他'})))
    assert not scout.build(DAY,industry_at=at)['universe'][CODE]['current_industry']
