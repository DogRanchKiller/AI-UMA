from datetime import datetime, timedelta
import json

from ashare import minute, wealth_market


def test_clock_range_and_future_even_without_flag():
    t = datetime.fromisoformat('2026-12-17T09:30:00+08:00')
    end = t+timedelta(milliseconds=250)
    clock = minute._clock_record(t, end, 'Thu, 17 Dec 2026 01:30:00 GMT', ['sh600001'])
    assert clock['offset_seconds'] == [-.25, 1.0]
    assert minute._clock_record(t, end, None, [])['offset_seconds'] is None
    q = dict(issues=[], quote_at='20261217093001', collected_at=end.isoformat(), price=10, amount=100, volume=10)
    assert wealth_market.quote(q, t) == (None, ['未来报价'])


def test_gap_cannot_be_filled_by_later_data(tmp_path):
    day, code = '2026-12-17', 'sh600001'
    folder = tmp_path/day
    (folder/'slots').mkdir(parents=True)
    def save(name, **record):
        (folder/name).write_text(json.dumps(dict(day=day, **record)), encoding='utf8')
    save('plan.json', codes=[code], reconstructed=False)
    save('radar-base.json', prior='2026-12-16', start=0, groups=[], history={})
    q = dict(issues=[], quote_at='20261217093100', collected_at=day+'T09:31:03+08:00',
             name='甲', preclose=10, price=10, amount=100, volume=10)
    save('slots/0931.json', minute='09:31', source='腾讯', rows={code:q})
    first = wealth_market.audit(folder, '0930', [code])
    assert first['groups']['D1持仓'][code][:3] == [1,0,1]
    assert 'slots/0931.json' not in first['files'] and not first['signals']
    assert first['gaps'][0]['price'] is None
    later = wealth_market.audit(folder, '0931')
    assert later['summary']['slots']['coverage'] == .5
    assert later['gaps'] == first['gaps']
