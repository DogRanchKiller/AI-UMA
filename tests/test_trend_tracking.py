import csv
import gzip
import json

from ashare.trend_tracking import build


CODE = 'sh600000'
DAY = '2026-12-11'
NEXT = '2026-12-14'
ANCHOR = dict(day=DAY, code=CODE, name='浦发银行', level=20., adj=1.)
KEY = DAY + '/' + CODE


def _csv(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def _bars(root, *rows):
    with gzip.open(root / 'bars.csv.gz', 'wt', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(['date', 'code', 'close', 'low', 'volume', 'adj'])
        writer.writerow([DAY, CODE, 20.60, 20.10, 100, 1])
        writer.writerows((day, CODE, close, low, 100, adj) for day, close, low, adj in rows)


def _slot(root, sub, hm, price, issue=None):
    q = dict(quote_at='20261214' + hm.replace(':', '') + '10', collected_at=f'{NEXT}T{hm}:12+08:00',
             issues=[issue] if issue else [], price=price, volume=100, amount=1000, preclose=10.30, name='浦发银行')
    path = root / 'minute' / NEXT / sub / (hm.replace(':', '') + '.json')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(dict(day=NEXT, minute=hm, source='腾讯', rows={CODE: q})), encoding='utf-8')


def test_replay_is_cut_off_and_first_failure_survives_recovery(tmp_path):
    _bars(tmp_path, (NEXT, 20.15, 19.9, 1), ('2026-12-15', 19.99, 19.60, 1),
          ('2026-12-16', 21, 20, 1))
    _csv(tmp_path / 'minute' / NEXT / 'detail.csv', [
        dict(day=day, code=CODE, minute=hm, price=p, issues=issue, preclose=20.6)
        for day, hm, p, issue in [(NEXT, '10:02', 20, ''), (NEXT, '10:00', 19.9, ''),
                                 (NEXT, '09:35', 19.50, '过期报价'), ('2026-12-15', '09:34', 19, ''),
                                 (NEXT, '09:30', 20, ''), (NEXT, '11:00', 20.2, ''), (NEXT, '12:00', 19, '')]])
    future = dict(ANCHOR, day='2026-12-15', level=19.5)
    early = build(tmp_path, NEXT, [ANCHOR, future])
    assert list(early) == [KEY]
    row, = early[KEY]['rows']
    assert row[:7] == [NEXT, '20.00', '缺档', '首见 10:00 19.90', '首见 10:02 20.00', '20.15', '盘中跌破后收回']
    assert '09:30 20.00' in row[7] and '11:00 20.20' in row[7] and '4/242' in row[7]
    late = build(tmp_path, '2026-12-16', [ANCHOR, future])
    assert late[KEY]['rows'][0] == row
    assert late[KEY]['rows'][1][6] == '收盘失守'
    assert late[KEY]['rows'][2][6] == '未跌破'
    assert '已见收盘失守 2026-12-15' in late[KEY]['summary']
    assert late['2026-12-15/' + CODE]['rows'][0][1] == '19.50'
    assert build(tmp_path, DAY, [ANCHOR])[KEY]['rows'] == []


def test_ex_rights_auction_live_slots_and_later_close(tmp_path):
    _bars(tmp_path)
    folder = tmp_path / 'daily' / NEXT
    _csv(folder / 'auction.csv', [dict(code=CODE, close=10.30, pct=0, amount=1000)])
    auction, = build(tmp_path, NEXT, [ANCHOR])[KEY]['rows']
    assert auction[1] == '10.00' and '09:25–09:30 10.30' in auction[2]
    assert auction[5:7] == ['—', '待收盘']
    _slot(tmp_path, 'slots', '09:30', 9.95)
    _slot(tmp_path, 'slots', '09:31', 10.2, '过期报价')
    _slot(tmp_path, 'slots', '09:32', 10)
    _slot(tmp_path, 'slots', '09:33', 9.99)
    live, = build(tmp_path, NEXT, [ANCHOR])[KEY]['rows']
    assert live[2] == auction[2]
    assert live[3:6] == ['首见 09:30 9.95', '首见 09:32 10.00', '—']
    assert live[6] == '待收盘，末档低于平台' and '3/242' in live[7]
    _csv(folder / 'market.csv', [dict(code=CODE, trade_date=NEXT, close=9.98, low=9.9, preclose=10.3)])
    closed, = build(tmp_path, NEXT, [ANCHOR])[KEY]['rows']
    assert closed[:5] == live[:5]
    assert closed[5:7] == ['9.98', '收盘失守']


def test_rotation_and_missing_factor_across_gap(tmp_path):
    _bars(tmp_path, ('2026-12-16', 10, 9.96, 2))
    _slot(tmp_path, 'radar', '10:30', 9.97)
    _slot(tmp_path, 'radar', '11:00', 10.1)
    _csv(tmp_path / 'daily/2026-12-15/market.csv', [
        dict(code=CODE, trade_date='2026-12-15', close=10, low=9.96, preclose=10)])
    item = build(tmp_path, '2026-12-16', [ANCHOR])[KEY]
    a, b, c = item['rows']
    assert '10:30' in a[3] and '11:00' in a[4] and a[6] == '收盘缺档'
    assert b[1] == '待核' and b[6] == '复权因子缺档'
    assert c[1] == '10.00' and c[3:8] == ['日低 9.96，时刻未知', '收盘已收回，时刻未知',
                                         '10.00', '盘中跌破后收回', '分钟缺档']
    assert '缺档' in item['summary']


def test_unrounded_level_and_unconfirmed_low(tmp_path):
    _bars(tmp_path, (NEXT, 10, 10, 2), ('2026-12-15', 10.1, '', 2))
    a, b = build(tmp_path, '2026-12-15', [dict(ANCHOR, level=20.001)])[KEY]['rows']
    assert a[6] == '收盘失守'
    assert b[6] == '收盘守住，最低价缺档'


def test_suspension_and_stale_snapshots(tmp_path):
    _slot(tmp_path, 'slots', '15:00', 20, '停牌')
    _csv(tmp_path / 'daily' / NEXT / 'market.csv', [dict(code=CODE, trade_date=DAY, close=21, low=18)])
    _csv(tmp_path / 'daily' / NEXT / 'auction.csv', [dict(code=CODE, close=20, amount=0)])
    row, = build(tmp_path, NEXT, [ANCHOR])[KEY]['rows']
    assert row[2:] == ['无有效报价', '—', '—', '—', '停牌', '分钟缺档']


def test_later_anchor_cannot_restore_old_factor_after_gap(tmp_path):
    _bars(tmp_path)
    for day in ('2026-12-15', '2026-12-16'):
        _csv(tmp_path / 'daily' / day / 'market.csv', [
            dict(code=CODE, trade_date=day, close=10.2, low=10, preclose=10.2)])
    later = dict(ANCHOR, day='2026-12-15', level=10, adj=2)
    both = build(tmp_path, '2026-12-16', [ANCHOR, later])
    assert both[KEY] == build(tmp_path, '2026-12-16', [ANCHOR])[KEY]
    assert both[KEY]['rows'][-1][6] == '复权因子缺档'
    assert both['2026-12-15/' + CODE]['rows'][-1][6] == '未跌破'


def test_ambiguous_auction_does_not_take_preclose_from_later_snapshot(tmp_path):
    _bars(tmp_path)
    folder = tmp_path / 'daily' / NEXT
    _csv(folder / 'auction.csv', [dict(code=CODE, close=300, pct=0, amount=1000)])
    bid = build(tmp_path, NEXT, [ANCHOR])[KEY]['rows'][0][2]
    assert '平台待核' in bid
    _csv(folder / 'market.csv', [dict(code=CODE, trade_date=NEXT, close=300, low=300, preclose=300)])
    assert build(tmp_path, NEXT, [ANCHOR])[KEY]['rows'][0][2] == bid


def test_open_recovery_precedes_second_break_and_uses_original_close(tmp_path):
    _csv(tmp_path / 'daily' / NEXT / 'auction.csv', [dict(code=CODE, close=9.99, pct=-3.01, amount=2000)])
    _slot(tmp_path, 'slots', '09:30', 10.05)
    _slot(tmp_path, 'slots', '09:31', 9.98)
    _slot(tmp_path, 'slots', '09:32', 10.03)
    row, = build(tmp_path, NEXT, [dict(ANCHOR, close=20.60)])[KEY]['rows']
    assert row[1] == '10.00' and '低于平台' in row[2]
    assert row[3:5] == ['首见 09:31 9.98', '竞价后首见 09:30 10.05']
