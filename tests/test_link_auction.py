import json

import pytest

from ashare import link_auction, paths, sources


DAY = '2026-12-17'


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(paths, 'DAILY', tmp_path / 'daily')
    d = paths.day_dir(DAY)
    d.mkdir(parents=True)
    return d


def test_daily_final_and_exact_slot_only(folder):
    assert link_auction.run(DAY)['count'] == 0
    (folder / 'auction.csv').write_text('code,name,pct,close,amount\nsh600000,浦发银行,1,10,123000\n'
                                       'sz000001,*ST示例,0,10,7000\nsz300001,示例,1,2,1000\n', encoding='utf-8-sig')
    (folder / 'market.csv').write_text('trade_date,code,name,open,close\n2026-12-17,sh600000,浦发银行,10,10.5\n',
                                       encoding='utf-8')
    slots = paths.DATA / 'minute' / DAY / 'slots'
    slots.mkdir(parents=True)
    quote = dict(quote_at='20261217093510', collected_at='2026-12-17T09:35:12+08:00', price=10.2, issues=[])
    for hm in ('0935', '0945'):
        snap = dict(day=DAY, minute='09:' + hm[2:], source='腾讯', rows={'sh600000': quote})
        (slots / f'{hm}.json').write_text(json.dumps(snap), encoding='utf-8')
    report = link_auction.run(DAY)
    assert report['count'] == 1 and report['coverage']['auction'] == 0
    stock = report['stocks']['sh600000']
    assert stock['final']['amount'] == 123000 and 'phases' not in stock
    perf = stock['performance']
    assert perf['auction_to_open_pct'] == 0 and perf['open_to_close_pct'] == 5
    assert perf['09:35']['change_pct'] == 2 and '09:45' not in perf
    json.dumps(report, allow_nan=False)


def test_go_stock_auction_and_ticks_by_event_time(folder):
    detail = [dict(time='09:25:00', price='10.00', matched='220', unmatched='0', flag='买盘'),
              dict(time='09:19:59', price='10.10', matched='100', unmatched='35', flag='买盘'),
              dict(time='09:20:00', price='9.90', matched='110', unmatched='30', flag='卖盘'),
              dict(time='09:24:59', price='10.00', matched='200', unmatched='5', flag='卖盘')]
    ticks = [dict(tradeDate='20261216', time='09:31', price=10, vol=20, buyOrSell=0),
             dict(day='2026-12-18', time='09:32', price=10, vol=5000, buyOrSell=0),
             dict(time='09:31', price=10.2, vol=10, buyOrSell=1),
             dict(time='09:30', price=10, vol=40, num=4, buyOrSell=0),
             dict(time='09:30', price=9.8, vol=70, buyOrSell=2)]
    f = folder / 'tdx.json'
    f.write_text(json.dumps(dict(code='600000.SH', day=DAY, auction=detail, ticks=ticks)), encoding='utf-8')
    report = link_auction.run(DAY, file=f)
    stock = report['stocks']['sh600000']
    phases = stock['phases']
    assert phases['before_0920']['count'] == 1 and phases['after_0920']['count'] == 2
    assert phases['unmatched_change'] == -40 and phases['after_0920']['matched_change'] == 90
    assert stock['final']['price'] == 10
    assert stock['performance']['tick_ranges']['09:30'] == dict(low_pct=-2, high_pct=0)
    flow = stock['flow']
    assert flow['threshold'] == 40000 and flow['ticks'] == 3
    assert flow['minutes']['09:30']['neutral'] == 7000 and flow['big_net'] == 40000
    assert flow['minutes']['09:31']['cum_delta'] == 3000
    assert sum(report['issues'].values()) == 1


def test_import_requires_consistent_dates(folder):
    f = folder/'unsafe.json'
    f.write_text(json.dumps([dict(code='sh600000', close=10, amount=20000, pct=1),
        dict(code='sh600000', day=DAY, tradeDate='20261218', time='09:31', price=10, vol=50, action=1)]))
    result = link_auction.run(DAY, file=f)
    assert not result['stocks'] and sum(result['issues'].values()) == 2


def test_csv_volume_units_fallback_and_invalid_values(folder):
    f = folder / 'ticks.csv'
    f.write_text('code,day,time,price,vol,buyorsell,unit\n'
                 '000001,2026-12-17,09:32,10,50000,1,股\n'
                 '000001,2026-12-17,09:32,NaN,40,1,手\n'
                 '000001,2026-12-17,09:33,10,Infinity,1,手\n'
                 '000001,2026-12-17,12:30,10,5,1,手\n'
                 '600000,2026-12-16,10:00,10,1,0,手\n'
                 '600000,2026-12-17,09:30,10,11,0,手\n', encoding='utf-8')
    report = link_auction.run(DAY, file=f)
    flow = report['stocks']['sz000001']['flow']
    assert flow['fallback'] and flow['big_net'] == -500000 and flow['ticks'] == 1
    assert report['stocks']['sh600000']['flow']['threshold'] == 10000
    json.dumps(report, allow_nan=False)


def test_capture_and_import_five_levels(folder, monkeypatch):
    fields = [''] * 50
    fields[1:3] = ['浦发银行', '600000']
    fields[9:29] = ['10', '10', '9.99', '20', '9.98', '30', '9.97', '40', '9.96', '50',
                    '10.01', '10', '10.02', '10', '10.03', '10', '10.04', '10', '10.05', '10']
    fields[30] = '20261217161500'
    monkeypatch.setattr(sources, 'qq_lines', lambda codes: [(codes[0], fields)])
    assert not link_auction.collect_five('2026-12-18', ['sh600000'])
    rows = link_auction.collect_five(DAY, ['sh600000'])
    class Clock(link_auction.datetime):
        @classmethod
        def now(cls, tz):
            return cls(2026,12,17,10,tzinfo=tz)
    monkeypatch.setattr(link_auction, 'datetime', Clock)
    assert not link_auction.collect_five(DAY,['sh600000'],slot='intraday')
    tdx = dict(rows[0], servertime='9:21:01.500', code='600000')
    del tdx['time'], tdx['source']
    missing = tdx.copy()
    del missing['ask_vol5']
    f = folder / 'quotes.json'
    f.write_text(json.dumps(rows + [tdx, missing]), encoding='utf-8')
    report = link_auction.run(DAY, file=f)
    book, closing = report['stocks']['sh600000']['books']
    assert book['bid_lots'] == 150 and book['ask_lots'] == 50
    assert book['imbalance'] == 0.5 and book['spread'] == 0.01
    assert closing['after_close'] and closing['source'] == '腾讯'
    assert sum(report['issues'].values()) == 1
