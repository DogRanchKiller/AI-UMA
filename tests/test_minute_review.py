import csv
import json
from datetime import date

import pandas as pd

from ashare import bars, minute, paths
from test_minute import A, B, DAY, archive, at, quote
from test_sources import qq


def sample(qq, hm, *, day=DAY, sec=15, **fields):
    fields.setdefault('stamp', f'{day:%Y%m%d}' + hm.replace(':', '') + '08')
    qq[0].append((200, quote(A, hm, **fields)))
    assert '已采集' in minute.capture(clock=lambda: at(hm, sec, day))


def table(name):
    with (paths.DATA / 'minute' / name).open(encoding='utf-8-sig', newline='') as f:
        return list(csv.DictReader(f))


def daily(rows):
    b = pd.DataFrame(rows, columns=['date', 'code', 'close', 'low', 'adj'])
    b['open'] = b['high'] = b['preclose'] = b.close
    b['volume'], b['amount'] = 1000, 1000000
    bars.save(b, paths.DATA / 'bars.csv.gz')


def test_seal_break_reseal_needs_observed_book_and_counts_first_only(archive, qq):
    for hm, price, ask, size in [('09:30', 10.9, 11, 1), ('09:31', 11, 0, 0),
                                 ('09:32', 11, 11, 10), ('09:33', 10.94, 10.95, 3),
                                 ('09:34', 11, 0, 0), ('09:35', 10.8, 10.81, 1), ('09:36', 11, 0, 0)]:
        sample(qq, hm, price=price, ask=ask, ask_vol=size, up=11)
    check = minute.check()
    assert [(e['kind'], e['minute']) for e in check['events']] == [
        ('封住涨停', '09:31'), ('炸板', '09:32'), ('回封', '09:34')]
    assert check['comparable']['book'] == 6
    events = table('events.csv')
    assert events[1]['quote_at'] == '20261211093208' and events[1]['collected_at'].endswith('09:32:15+08:00')
    assert '有卖单' in events[1]['basis'] and events[1]['status_1'] == '未到期'
    assert len(events) == 3 and table('quality.csv')[0]['events'] == '3'
    assert '回封 1 只' in (paths.REPORTS / '盘中变化.md').read_text(encoding='utf-8')


def test_no_book_event_through_unknown_gap_lunch_suspension_or_closing_auction(archive, qq):
    sealed = dict(price=11, ask=0, ask_vol=0)
    for hm, fields in [('09:30', {}), ('09:31', dict(price=11, ask=0)), ('09:32', sealed),
                       ('09:33', dict(price=11, ask=11, ask_vol=0)), ('09:34', {}),
                       ('09:35', dict(price=11, ask=0, ask_vol='NaN')), ('09:36', sealed),
                       ('09:38', {}), ('09:39', dict(status='S')), ('09:40', sealed),
                       ('09:41', dict(sec=55, stamp='20261211094150')), ('11:30', sealed),
                       ('13:00', {}), ('14:56', {}), ('14:57', sealed), ('15:00', {})]:
        sample(qq, hm, up=11, **fields)
    c = minute.check()
    assert c['issues']['间隔过长'] == c['issues']['停牌'] == 1
    assert c['comparable']['intervals'] == 6 and not c['comparable']['book']
    assert not c['events'] and not table('events.csv')


def test_earlier_low_ex_date_crossing_does_not_use_current_close_or_bridge_gap(archive, qq):
    daily([('2026-12-10', A, 20, 19, 1)])
    for hm, price in [('10:20', 10), ('10:22', 9.45), ('10:23', 9.60), ('10:24', 9.50), ('10:25', 9.49)]:
        sample(qq, hm, price=price, preclose=10)
    events = minute.check()['events']
    assert [(e['kind'], e['minute']) for e in events] == [('跌破昨低', '10:25')]
    assert '9.5000' in events[0]['basis']
    daily([('2026-12-10', A, 20, 19, 1), (str(DAY), A, 10.85, 9.3, 2)])
    assert minute.check()['events'] == events
    daily([('2026-12-09', A, 20, 19, 1), ('2026-12-10', B, 10, 9, 1)])
    assert not minute.check()['events']


def test_volume_uses_elapsed_time_and_prior_only_and_resets_on_gaps(archive, qq):
    for i in range(6):
        sample(qq, f'10:0{i}', price=15, vol=1000 * (i + 1), amount=1_500_000 * (i + 1))
    # 多了 30 秒的区间，成交量虽为基准的 4 倍，成交速度不到 3 倍。
    sample(qq, '10:06', price=15, vol=10000, amount=15_000_000, stamp='20261211100638', sec=40)
    sample(qq, '10:08', price=15, vol=30000, amount=45_000_000)
    sample(qq, '10:09', price=15, vol=50000, amount=75_000_000)
    assert not minute.check()['events']
    for i in range(6):
        sample(qq, f'13:0{i}', price=15, vol=50100 + 100 * i, amount=75_150_000 + 150000 * i)
    sample(qq, '13:06', price=15, vol=51000, amount=76_500_000)
    sample(qq, '13:07', price=15, vol=55000, amount=82_500_000)
    events = minute.check()['events']
    assert [(e['minute'], e['kind']) for e in events] == [('13:07', '短时放量')]
    assert '25.00 倍' in events[0]['basis']


def test_late_moves_use_five_continuous_intervals_and_do_not_repeat(archive, qq):
    for i, price in enumerate([10, 10, 10, 10, 10, 10.2, 10.3, 9.8]):
        sample(qq, f'14:3{i}', price=price)
    events = minute.check()['events']
    assert [(e['minute'], e['kind']) for e in events] == [('14:35', '尾盘急涨'), ('14:37', '尾盘急跌')]
    assert '+2.00%' in events[0]['basis'] and '-2.00%' in events[1]['basis']


def test_market_days_stop_missing_repair_and_history_replay(archive, qq):
    mon, tue, wed = (date(2026, 12, i) for i in (14, 15, 16))
    rows = [(str(DAY), A, 10.8, 10, 1), (str(wed), A, 5.61, 5.5, 2)]
    daily(rows)
    sample(qq, '09:30', price=10.9, up=11)
    sample(qq, '09:31', price=11, up=11, ask=0, ask_vol=0)
    minute.check()
    assert table('events.csv')[0]['status_1'] == '未到期'
    for day in (mon, wed):
        d = paths.day_dir(day)
        d.mkdir()
        (d / 'auction_picks.csv').write_text(f'list,code,name\nfirst,{A},甲\n', encoding='utf-8')
    sample(qq, '15:00', day=mon, status='S')
    minute.check(now=at('16:10', day=mon))
    e = table('events.csv')[0]
    assert e['day_1'] == str(mon) and e['status_1'] == '停牌' and not e['pct_1'] and e['status_2'] == '未到期'
    (paths.day_dir(wed) / 'summary.json').write_text(json.dumps(
        dict(day=str(wed), previous_day=str(tue), missing_bar_days=[str(tue)])), encoding='utf-8')
    minute.check(now=at('16:10', day=wed))
    e = table('events.csv')[0]
    assert e['day_2'] == str(tue) and e['status_2'] == '缺数' and not e['pct_2']
    assert e['day_3'] == str(wed) and e['status_3'] == '有效' and float(e['pct_3']) == 2
    assert table('quality.csv')[2]['status'] == '未核对'
    daily(rows + [(str(tue), A, 5.5, 5.4, 2)])
    minute.check(now=at('18:30', day=wed))
    e = table('events.csv')[0]
    assert e['status_2'] == '有效' and float(e['pct_2']) == 0
    outputs = [archive.parent / 'events.csv', archive.parent / 'quality.csv',
               paths.REPORTS / '分钟核对.md', paths.REPORTS / '盘中变化.md']
    before = [p.read_bytes() for p in outputs]
    assert '2026-12-16 盘中变化' in before[-1].decode() and '无法判断' in before[-1].decode()
    minute.check(DAY, now=at('18:30', day=wed))
    assert before == [p.read_bytes() for p in outputs]


def test_missed_first_check_and_twenty_day_window_keep_full_history(archive, qq):
    sample(qq, '09:30', price=10.9, up=11)
    sample(qq, '09:31', price=11, up=11, ask=0, ask_vol=0)
    days = pd.bdate_range(DAY, periods=21).date
    daily([(str(d), A, 11, 10, 1) for d in days])
    last = paths.day_dir(days[-1])
    last.mkdir()
    (last / 'auction_picks.csv').write_text(f'list,code,name\nfirst,{A},甲\n', encoding='utf-8')
    now = at('16:10', day=days[-1])
    minute.check(now=now)
    quality = table('quality.csv')
    assert len(quality) == 21 and quality[0]['status'] == '未核对' and not quality[0]['coverage']
    assert quality[-1]['status'] == '日终回查' and float(quality[-1]['coverage']) == 0
    report = paths.REPORTS / '盘中变化.md'
    before = report.read_bytes()
    assert f'近 20 个交易日 · {days[1]} 起' in before.decode() and '19 天未核对' in before.decode()
    minute.check(DAY, now=now)
    assert report.read_bytes() == before
    assert table('quality.csv')[0]['status'] == '已核对' and table('events.csv')[0]['kind'] == '封住涨停'
