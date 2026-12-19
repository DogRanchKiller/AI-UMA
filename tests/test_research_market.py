import hashlib
import json

import pytest

from ashare import minute, paths, research_evidence, research_market


def test_odd_lot_requires_matching_independent_volume_and_amount():
    day, code = '2026-12-18', 'sz000045'
    points = [t.replace(':','')+' 10 100 100000' for t in minute.SLOTS]
    raw = json.dumps(dict(code=0, data={code: dict(data=dict(date='20261218', data=points))}))
    quote = dict(close=10, volume=101, amount=100500)
    market = dict(shares=10050, five=dict(total=100500))
    detail = research_evidence._minutes(day, code, quote, raw, market)
    assert detail['lotMatch'] and detail['volumeDiff'] and detail['delta'] == -500
    for other in [None, dict(shares=10060, five=dict(total=100600)), dict(shares=10050, five=dict(total=100501))]:
        with pytest.raises(ValueError, match='成交量不一致'):
            research_evidence._minutes(day, code, quote, raw, other)


def test_cross_check_requires_date_prices_shares_and_receipt(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    day, code = '2026-12-18', 'sz000045'
    folder = tmp_path/'research-evidence'/day/'market'
    folder.mkdir(parents=True)
    quote = dict(name='深纺织A', open=10, high=10, low=10, close=10, preclose=10, volume=48, amount=48000)
    last = dict(quote, date=day, code='sz.000045', tradestatus='1', adjustflag='3', volume='4800', peTTM='-5')
    bars = [dict(last, time='20261218'+stamp+'00000', volume='100', amount='1000')
            for stamp in research_market.ENDS]
    record = dict(day=day, code=code, source='BaoStock', received=day+'T16:00:00+08:00', daily=[last],
                  five=bars, reports={}, dividends=[], adjustments=[])

    def load(damage=False):
        raw = json.dumps(record).encode()
        (folder/(code+'.json')).write_bytes(raw+(b' ' if damage else b''))
        receipt = dict(code=code, sha256=hashlib.sha256(raw).hexdigest())
        (folder/'receipts.jsonl').write_text(json.dumps(receipt), encoding='utf8')
        rows = {code:{}}
        research_market.attach(day, {code:quote['name']}, {code:quote}, rows)
        return rows[code].get('market')

    checked = load()
    assert checked['five'] == dict(total=48000, morning=24000, afternoon=24000, noon=10)
    assert '市盈率非正' in checked['valuation']
    assert load(damage=True) is None
    record['received'] = '2099-01-01T10:00:00+08:00'
    assert load() is None
    record['received'] = day+'T16:00:00+08:00'
    bars[23]['close'] = 990
    assert 'five' not in load()
    bars[23]['close'] = 10
    bars[-1]['time'] = bars[-2]['time']
    assert 'five' not in load()
    for key, value in [('volume','4950'), ('date','2026-12-17'), ('code','sz.000046'), ('close',11), ('amount',49000)]:
        record['daily'] = [last | {key:value}]
        assert load() is None


def test_operating_data_requires_same_period_and_release():
    row = dict(code='sz.000045', statDate='2026-09-30', pubDate='2026-10-27', liabilityToAsset='0.25')
    record = dict(reports=dict(balance=[row]), dividends=[], adjustments=[])
    def read(period, publication):
        return research_market._company('2026-12-18', 'sz000045', record, (period, publication))
    assert '25.00%' in read('2026-09-30','2026-10-27')['operating']
    assert 'operating' not in read('2026-09-30','2026-10-26')
    assert 'operating' not in read('2026-06-30','2026-10-27')


def test_history_only_reads_exact_day_and_excludes_later_session():
    code = 'sh600877'
    points = [t.replace(':','')+' 10 100 100000' for t in minute.SLOTS]
    days = [dict(date='20261218',data=['1500 14.16 900 1200000']), dict(date='20261217',data=points)]
    quote = dict(close=10, amount=100000, volume=100)
    def read():
        raw = json.dumps(dict(code=0, data={code:dict(data=days)}))
        return research_evidence._minutes('2026-12-17',code,quote,raw)
    assert read()['noon'] == 10
    days.append(days[-1])
    with pytest.raises(ValueError):
        read()


def test_next_quote_requires_confirmed_ex_dividend_and_consistent_price(monkeypatch):
    import pandas as pd
    from ashare import recovered_recap
    code = 'sh600132'
    quote = dict(code=code, name='XD重庆啤', preclose=43.19, open=43, close=43.17)
    monkeypatch.setattr(recovered_recap, 'snapshot', lambda day:(pd.DataFrame([quote]),None,None))
    cash = {}
    monkeypatch.setattr(research_market, 'attach', lambda day, names, quotes, rows:rows[code].update(market=cash))
    def follow(prices):
        rows = {code:dict(close=44.49)}
        research_market.follow('2026-12-18',rows,{code:'重庆啤酒'},dict(day='2026-12-18', prices=prices))
        return rows[code].get('after')
    assert follow({}) is None
    cash['cash'] = '1.30'
    assert follow({})['pct'] == -0.05
    assert follow({code:44.49}) is None
    cash['cash'] = '1.00'
    assert follow({}) is None
