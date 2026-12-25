import json
from datetime import datetime

import pandas as pd
import pytest

from ashare import minute, paths, radar, scout_archive as store, scout_monitor
from test_scout import DAY, LEADER, PEER, _bars, archive
from test_scout_independent import A, B, C, DAY as MARKET_DAY, TARGET, market


D1, D2, D3 = '2026-12-18', '2026-12-21', '2026-12-22'


@pytest.fixture
def sealed(archive, monkeypatch):
    monkeypatch.setattr(paths, 'REPORTS', paths.DATA / 'reports')
    monkeypatch.setattr(store, '_now', lambda: datetime.fromisoformat(DAY + 'T16:20:00+08:00'))
    _bars().to_csv(paths.DATA / 'bars.csv.gz', index=False)
    version = store.freeze(DAY, 'seal')
    monkeypatch.setattr(store, '_now', lambda: datetime.fromisoformat(D3 + 'T17:00:00+08:00'))
    return version


def _slot(folder, sub, hm, rows):
    stamp = folder.name.replace('-', '') + hm.replace(':', '') + '05'
    quotes = {c: dict(name=name, price=price, preclose=pre, quote_at=stamp, issues=[],
                      collected_at=f'{folder.name}T{hm}:10+08:00', volume=100, amount=100000)
              for c, name, pre, price in rows}
    radar._save(dict(day=folder.name, minute=hm, source='腾讯', rows=quotes),
                folder / sub / (hm.replace(':', '') + '.json'))


def _close(day, previous, price):
    folder = paths.day_dir(day)
    folder.mkdir(parents=True)
    pd.DataFrame([dict(code=LEADER, name='甲', trade_date=day, preclose=previous, open=previous,
                       close=price, volume=100)]).to_csv(folder / 'market.csv', index=False)


def test_update_uses_real_seal_without_d1_and_only_current_quotes(sealed):
    assert not (paths.DATA / 'decision').exists()
    _close(D1, 12, 12.5)  # 盘中回放不能读到同日收盘。
    folder = paths.DATA / 'minute' / D1
    plan = dict(day=D1, codes=[LEADER])
    base = dict(day=D1, prior=DAY, start=0, names={PEER: '乙'}, groups=[[PEER]], history={})
    for hm, price in [('09:30', 12), ('09:31', 11.99), ('09:32', None), ('09:33', 12.2)]:
        _slot(folder, 'slots', hm, [] if price is None else [(LEADER, '甲', 12, price)])
        _slot(folder, 'radar', hm, [(PEER, '乙', 10, 10.2)])
    radar.update(folder, plan, base, minute.SLOTS[:3])
    path = folder / 'scout-monitor.json'
    batch, = json.loads(path.read_bytes())['batches']
    assert batch['version'] == sealed and batch['order'] == [LEADER, PEER]
    assert [(r['at'], r['observe'], r['backup'], r['waiting']) for r in batch['changes']] == [
        ('09:30', LEADER, PEER, None), ('09:31', PEER, None, None), ('09:32', None, None, LEADER)]
    row = batch['stocks'][LEADER]
    assert row['current']['state'] == '等待' and row['current']['price'] is None
    assert row['events'][1]['state'] == '价格失效' and row['events'][1]['price'] == 11.99
    assert [p['issue'] for p in row['results']] == ['等待收盘', '未到期', '未到期']
    radar.update(folder, plan, base, minute.SLOTS[:4])
    batch, = json.loads(path.read_bytes())['batches']
    assert batch['queue']['observe'] == LEADER
    assert batch['stocks'][LEADER]['current']['quote_at'] == '20261218093305'
    assert sealed not in (paths.REPORTS / '消息中心.html').read_text('utf8')
    assert sealed not in (folder / 'radar.json').read_text('utf8')


def test_cross_session_close_and_missing_rotation(sealed):
    _close(D1, 12, 12.6)
    _close(D2, 12.6, 11.4)
    _close(D3, 11.4, 12)
    folder = paths.DATA / 'minute' / D3
    _slot(folder, 'radar', '11:30', [(LEADER, '甲', 11.4, 12.2)])
    base = dict(day=D3, prior=D2, start=0, names={LEADER: '甲'}, groups=[[LEADER], []], history={})
    monitor = scout_monitor.Monitor(D3)
    radar.replay(folder, dict(day=D3, codes=[]), base, ['11:30', '13:00'], monitor=monitor)
    batch, = monitor.finish('13:00')['batches']
    assert batch['stocks'][LEADER]['last']['price'] == 12.2
    assert batch['queue']['waiting'] == LEADER and batch['stocks'][LEADER]['current']['price'] is None
    assert batch['stocks'][LEADER]['results'][2]['issue'] == '等待收盘'
    radar.review(folder, dict(day=D3, codes=[]), minute.SLOTS, pd.DataFrame(), [D1, D2, D3])
    result = json.loads((folder / 'scout-monitor.json').read_bytes())
    batch, = result['batches']
    assert result['closed'] and batch['horizon'] == 3 and batch['version'] == sealed
    assert [(p['day'], p['pct']) for p in batch['stocks'][LEADER]['results']] == [(D1, 5), (D2, -5), (D3, 0)]
    assert batch['stocks'][PEER]['current']['state'] == '等待'


def test_no_replay_substitution_or_changed_prices(sealed):
    store.freeze(DAY, 'replay')
    _close(D1, 11, 11.1)
    batch, = scout_monitor.Monitor(D1, closed=True).finish(None)['batches']
    assert batch['version'] == sealed and batch['queue']['waiting'] == LEADER
    assert '昨收不衔接' in batch['stocks'][LEADER]['current']['issue']
    (paths.day_dir(DAY) / 'source.txt').write_text('更改', encoding='utf8')
    result = scout_monitor.Monitor(D1).finish('09:30')
    assert not result['batches'] and '变动' in result['gaps'][DAY]
    file = paths.DATA / 'scout' / DAY / sealed / 'scan.json'
    file.write_bytes(file.read_bytes() + b' ')
    assert not scout_monitor.Monitor(D1).batches
    file.unlink()
    assert scout_monitor.Monitor(D1).gaps[DAY] == '缺事前封存'


def test_missing_session_does_not_shift_or_hide_later_raw_prices(sealed):
    _close(D2, 12.4, 12.6)
    batch, = scout_monitor.Monitor(D2, closed=True).finish(None)['batches']
    row = batch['stocks'][LEADER]
    assert row['results'][0]['issue'] == '缺收盘档'
    assert row['results'][1]['price'] == 12.6 and row['results'][1]['pct'] == 5
    assert row['current']['state'] == '等待' and batch['queue']['observe'] is None


def test_independent_market_ceiling_and_rejected_stocks(market):
    data, clock = market
    version = store.freeze(MARKET_DAY, 'seal', discovery=data)
    clock[0] = datetime.fromisoformat(TARGET + 'T09:32:00+08:00')
    folder = paths.DATA / 'minute' / TARGET
    for hm, price in [('09:30', 10.20), ('09:31', 10.21)]:
        _slot(folder, 'slots', hm, [(A, '甲', 10, price), (B, '乙', 10, 10), (C, '丙', 10, 10)])
    monitor = scout_monitor.Monitor(TARGET)
    base = dict(day=TARGET, prior=MARKET_DAY, start=0, names={}, groups=[], history={})
    radar.replay(folder, dict(day=TARGET, codes=[A, B, C]), base, minute.SLOTS[:2], monitor=monitor)
    batch, = monitor.finish('09:31')['batches']
    assert batch['version'] == version and batch['order'] == [A]
    assert [r['observe'] for r in batch['changes']] == [A, None]
    assert batch['stocks'][A]['current']['issue'] == '超过封存上限'
    assert batch['stocks'][A]['current']['pct'] == 2.1
    assert not (paths.DATA / 'decision/D1').exists()
