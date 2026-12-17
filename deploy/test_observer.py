from datetime import datetime, timedelta
import json
import os
import sys

import pytest

from deploy import hk_probe, observer, recover_hk


NOW = datetime(2026, 12, 18, 9, 34, tzinfo=hk_probe.BJ)
DUE = '2026-12-18T09:26:00+08:00'


def sample(plan, root, clock=NOW):
    records = hk_probe.collect(plan, root, root, root)
    records['00'] = [clock.isoformat()] * 2
    return records


def test_outage_restart_duplicate_and_clock(tmp_path):
    plan = {'01': DUE}
    path = tmp_path/'alerts.json'
    proof = tmp_path/'automation/2026-12-18/0926-auction.json'
    proof.parent.mkdir(parents=True)

    def check(records):
        checks = observer.assess(NOW, plan, records)
        checks.pop('calendar')
        return observer.record(path, NOW, checks)

    assert check(sample(plan, tmp_path)) == ['首报 竞价任务']
    proof.write_text(json.dumps(dict(job='auction', code=0, start=DUE.replace('18T', '17T'), end=DUE)))
    assert not check(sample(plan, tmp_path))
    proof.write_text(json.dumps(dict(job='auction', code=0, start=DUE, end=DUE)))
    assert check(None) == ['首报 香港连接']
    assert not check(None)
    late = sample(plan, tmp_path, NOW - timedelta(minutes=4))
    assert check(late) == ['恢复 香港连接', '首报 两端时钟偏差超过两分钟']
    assert not check(late)
    assert check(sample(plan, tmp_path)) == ['恢复 两端时钟偏差超过两分钟', '恢复 竞价任务']
    assert not check(sample(plan, tmp_path))
    assert len(json.loads(path.read_bytes())['events']) == 6


def test_failed_transport_then_reconnect(tmp_path, monkeypatch):
    monkeypatch.setattr(observer.exchange_calendar, 'coverage_warning', lambda day: '')
    path = tmp_path/'watch.json'
    offline = [sys.executable, '-c', 'raise SystemExit(255)']
    assert observer.run(offline, path) == ['首报 香港连接']
    assert observer.run(offline, path) == []
    assert observer.record(path, NOW, observer.assess(NOW, {}, sample({}, tmp_path))) == ['恢复 香港连接']


@pytest.mark.parametrize('bad', ['2026-12-17T09:27:30+08:00', '2026-12-18T09:50:00+08:00', None, '无日期'])
def test_stale_and_future_proofs(tmp_path, bad):
    plan = {'01': DUE}
    records = sample(plan, tmp_path)
    records['01'] = [DUE, bad]
    assert not observer.assess(NOW, plan, records)['01']
    records['01'] = [DUE.replace('18T', '17T'), DUE]
    assert not observer.assess(NOW, plan, records)['01']


def test_quote_and_wechat(tmp_path):
    plan = observer.schedule(NOW)
    folder = tmp_path/'minute/2026-12-18/slots'
    folder.mkdir(parents=True)
    wx = tmp_path/'analysis-20261218-preopen.json'
    receipt = dict(status='accepted', has_msgid=True, errcode=0, time='2026-12-18T01:45:00+08:00', finish=DUE)
    wx.write_text(json.dumps(receipt))
    slot = dict(day='2026-12-18', minute='09:32', rows={'x': {'quote_at': '20261217093201'}})
    (folder/'0932.json').write_text(json.dumps(slot))
    result = sample(plan, tmp_path)
    assert result['08'][1] is None and result['09'][1] is None
    receipt['time'] = receipt['finish'] = '2026-12-18T08:46:00+08:00'
    wx.write_text(json.dumps(receipt))
    slot['rows']['x']['quote_at'] = '20261218093210'
    (folder/'0932.json').write_text(json.dumps(slot))
    result = sample(plan, tmp_path)
    assert result['08'][1] == '2026-12-18T09:32:10+08:00' and result['09'][1] == receipt['finish']


def test_market_and_wealth(tmp_path):
    now = NOW.replace(hour=22, minute=50)
    assert '10' not in observer.schedule(now) and '10' in observer.schedule(now, True)
    plan = {k:v for k,v in observer.schedule(now).items() if k in ('07', '14')}
    folder = tmp_path/'daily/2026-12-18'
    folder.mkdir(parents=True)
    marker = folder/'published.txt'
    marker.write_text('已发布', encoding='utf8')
    done = tmp_path/'2026-12-18/final.done'
    done.parent.mkdir()
    done.write_text('2026-12-17 final old')
    (folder/'market.csv').write_text('trade_date\n2026-12-18\n2026-12-17\n')
    result = sample(plan, tmp_path, now)
    assert result['07'][1] is None and result['14'][1] is None
    (folder/'market.csv').write_text('trade_date\n2026-12-18\n')
    done.write_text('2026-12-18 final ok')
    for p in (done, marker):
        os.utime(p, (now.timestamp(),)*2)
    checks = observer.assess(now, plan, sample(plan, tmp_path, now))
    assert checks['07'] and checks['14']


def test_recovered_equity(tmp_path):
    ledger = dict(days=['2026-12-17'], last_settled='2026-12-17', account=dict(id='A1', capital=20000),
                  blocked=None, code_changed=False, agent=dict(equity=[20001]),
                  verdict=dict(account=dict(equity=20001, n=1, vs_capital=1)))
    (tmp_path/'ledger.json').write_text(json.dumps(ledger))
    (tmp_path/'settled.csv').write_text('day,equity\n2026-12-17,20000\n')
    with pytest.raises(ValueError, match='逐日权益'):
        recover_hk.check_book(tmp_path, 'A1', '2026-12-17')
    (tmp_path/'corrections.csv').write_text('day,now\n2026-12-17,20001\n')
    assert recover_hk.check_book(tmp_path, 'A1', '2026-12-17')['days'] == 1
    with pytest.raises(ValueError, match='结算日'):
        recover_hk.check_book(tmp_path, 'A1', '2026-12-18')
