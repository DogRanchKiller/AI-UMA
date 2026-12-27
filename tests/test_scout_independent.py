import json
from datetime import datetime

import pytest

from ashare import (daily, decision_auto, decision_feed as feed, discover, evidence,
                    paths, scout_archive as store, web_decision)


DAY, TARGET = '2026-12-23', '2026-12-24'
A, B, C = 'sh600001', 'sh600002', 'sz000001'


@pytest.fixture
def market(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'HOME', tmp_path)
    monkeypatch.setattr(paths, 'DATA', tmp_path/'data')
    monkeypatch.setattr(paths, 'DAILY', paths.DATA/'daily')
    monkeypatch.setattr(paths, 'REPORTS', tmp_path/'reports')
    for flag in ('private_jobs', 'formal', 'research_jobs'):
        (tmp_path/f'{flag}_enabled').touch()
    clock = [datetime.fromisoformat(DAY+'T16:35:30+08:00')]
    monkeypatch.setattr(store, '_now', lambda: clock[0])

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0].astimezone(tz)

    monkeypatch.setattr(feed, 'datetime', Clock)
    stocks = {c: dict(name=name, industry='银行', pct=10, close=10, ma20=9, ma60=8, r20=13,
                      peer20=5, atr=.5, vx=1.2, new60=False, retest=False)
              for c, name in zip((A, B, C), '甲乙丙')}
    desk = dict(day=DAY, stocks=stocks, breadth=dict(n=3, above20=3, above60=3, high60=3, low60=0),
                overhead={A: dict(days=120, above=0, wall=None)})
    data = dict(desk=desk, dates=[DAY], price={}, market={DAY: dict(complete=True, lists=dict.fromkeys(stocks, '首板'))})
    flows = {c: dict(net=1e7, pm=6e6, amount=1e8, floatEstimate=1e9) for c in stocks}
    monkeypatch.setattr(evidence, 'flows', lambda day: flows)
    universe = {c: dict(name=q['name'], industry='银行', close=10, current_industry=True, bar_ok=True,
                        net=1e7, pm=6e6, groups=['首板']) for c, q in stocks.items()}
    scan = dict(day=DAY, universe=universe, industries=[], gaps=[], lists_ok=True, flow_source='东财',
                candidates=[dict(code=c, group='首板', reason='首板', risk='待复核') for c in stocks])
    monkeypatch.setattr(store.scout, 'build', lambda day: scan)
    report = dict(period='2026-09-30', published='2026-10-30', profit=1e8)
    batch = dict(day=DAY, updated=DAY+'T16:35', reports={A: report, C: dict(report, profit=-1)},
                 news={c: dict(rows=[]) for c in stocks}, quotes={c: dict(pe=16, pb=2) for c in stocks}, funds={})
    daily._write_text(json.dumps(batch), paths.DATA/'decision'/f'{DAY}.json')
    return data, clock


def test_daily_feed_seals_when_d1_stops_at_gap(market, monkeypatch):
    from ashare.lab import __main__ as lab

    data, clock = market
    root = paths.DATA/'decision/D1'
    book = dict(day='2026-12-17', account=dict(cash=2000000, positions={}), equity=2000000, realized=0)
    plan = dict(version=2, day=book['day'], target='2026-12-18', sealed='2026-12-17T20:50:00+08:00', rows=[])
    daily._write_text(json.dumps(book), root/'book/2026-12-17.json')
    daily._write_text(json.dumps(plan), root/'plans/2026-12-18.json')
    original = {p: p.read_bytes() for p in root.rglob('*.json')}
    check = feed.d1_continuity(DAY)
    assert check['last_book'] == '2026-12-17' and check['pending'] == check['plan'] == '2026-12-18'
    assert 'daily/2026-12-18/market.csv' in check['issue']
    assert not (paths.DATA/'scout').exists()
    monkeypatch.setattr(feed.sys, 'argv', ['decision_feed'])
    monkeypatch.setattr(daily, 'load_info', lambda: None)
    monkeypatch.setattr(daily, 'log', lambda line: None)
    monkeypatch.setattr(discover, 'build', lambda _: data)
    monkeypatch.setattr(decision_auto, 'decide', lambda *_: pytest.fail('市场扫描不得构造账户'))
    monkeypatch.setattr(lab, 'refresh', lambda **kw: (_ for _ in ()).throw(ValueError('离线')))
    monkeypatch.setattr(web_decision, 'page', lambda study: '')
    monkeypatch.setattr(web_decision, 'markdown', lambda study: '')

    def preview(discovery, *, update):
        assert not update and store.first_seal(DAY)['independent']
        return dict(day=DAY, stocks={}, simulation=dict(plan=dict(day=DAY, target=TARGET, rows=[]),
                                                       issue=check['issue'], sessions=1))

    monkeypatch.setattr(feed, 'settle', preview)
    monkeypatch.setattr(feed, 'research', lambda *_: None)
    monkeypatch.setattr(web_decision, 'build_from_settlement', lambda data, settled: settled)
    with monkeypatch.context() as patch:
        patch.setattr(feed, 'refresh', lambda *_: feed.read(DAY))
        feed.main()
    record = store.first_seal(DAY)
    assert record['target'] == TARGET and not record['changed']
    assert record['market'][A]['eligible'] and record['market'][A]['entry']['ratio'] >= 1
    assert not store.packet(record, A)['gaps']
    assert '可见财报' in record['market'][B]['reasons'] and record['market'][B]['status'] == '待核'
    assert record['market'][C]['status'] == '放弃' and '归母利润非正' in store.packet(record, C)['gaps']
    assert not store.results(record, clock[0].date())['states']
    assert not {'qty', 'held', 'account', 'budget', 'action'} & record['market'][A].keys()
    assert store.freeze(DAY, 'seal') == record['version']
    # 第二次补数仅保留补查，不能替换第一次研究时可见的财报或生成第二版。
    clock[0] = clock[0].replace(hour=20, minute=55)
    monkeypatch.setattr(feed.allocation, 'build', lambda _: dict(funds=[]))
    monkeypatch.setattr(feed.net, 'get_json', lambda *a, **kw: dict(stockList=[]))
    monkeypatch.setattr(feed, '_quotes', lambda *_: {})
    monkeypatch.setattr(feed, '_announcements', lambda *_: {A: dict(rows=[])})
    monkeypatch.setattr(feed, '_sina_report', lambda *_: dict(profit=123))
    monkeypatch.setattr(feed.time, 'sleep', lambda _: None)
    feed.main()
    assert store.first_seal(DAY) == record
    assert len(list((paths.DATA/'scout'/DAY).glob('*/scan.json'))) == 1
    assert len(list((paths.DATA/'decision/supplements'/DAY).glob('*.json'))) == 1
    assert original == {p: p.read_bytes() for p in root.rglob('*.json')}


def test_preopen_projects_only_eligible_unchanged_seal(market):
    data, _ = market
    summary = paths.day_dir(DAY)/'summary.json'
    daily._write_text(json.dumps(dict(day=DAY)), summary)
    feed._seal_scan(DAY, print, data)
    rows = store.preopen_observations(DAY, TARGET)
    assert [r['code'] for r in rows] == ['600001']
    assert rows[0]['low'] == 10 and rows[0]['high'] == 10.2 and rows[0]['evidence']
    assert store.preopen_observations(DAY, '2026-12-25') == []
    daily._write_text(json.dumps(dict(day=DAY, latest=True)), summary)
    assert store.preopen_observations(DAY, TARGET) == []


def test_normal_plan_keeps_original_business_evidence_and_checks_version(market):
    data, _ = market
    row = dict(code=A, name='甲', close=1000, why=['原预案业务依据'], caution=[], against=[], missing=[], qty=200)
    plan = dict(day=DAY, target=TARGET, version=2, rows=[row], sealed=DAY+'T16:35:00+08:00')
    daily._write_text(json.dumps(plan), paths.DATA/'decision/D1/plans'/f'{TARGET}.json')
    version = feed._seal_scan(DAY, print, data)
    saved = store.load(DAY, version)
    assert not saved['independent'] and saved['market'][A]['eligible']
    assert store.packet(saved, A)['company']['why'] == ['原预案业务依据']
    assert 'qty' not in saved['companies'][A]
    source = paths.DATA/'decision'/f'{DAY}.json'
    source.write_bytes(source.read_bytes()+b' ')
    assert store.first_seal(DAY)['changed'] == [f'decision/{DAY}.json']
    with pytest.raises(ValueError, match='原件变动'):
        feed._seal_scan(DAY, print, data)
    assert len(list((paths.DATA/'scout'/DAY).glob('*/scan.json'))) == 1


def test_rejects_outside_window_and_crossing_deadline(market, monkeypatch):
    data, clock = market
    for stamp in (DAY+'T14:59:59+08:00', DAY+'T21:38:00+08:00', TARGET+'T16:00:00+08:00'):
        clock[0] = datetime.fromisoformat(stamp)
        with pytest.raises(ValueError, match='21:38'):
            feed._seal_scan(DAY, print, data)
    clock[0] = datetime.fromisoformat(DAY+'T21:37:59+08:00')
    encode = store._encode

    def delayed(item):
        clock[0] = clock[0].replace(minute=38)
        return encode(item)

    monkeypatch.setattr(store, '_encode', delayed)
    with pytest.raises(ValueError, match='21:38'):
        feed._seal_scan(DAY, print, data)
    assert not (paths.DATA/'scout').exists()


def test_wrong_d1_version_and_future_feed_cannot_qualify(market):
    data, clock = market
    clock[0] = clock[0].replace(hour=15, minute=0, second=0)
    with pytest.raises(ValueError, match='补数时间'):
        feed._seal_scan(DAY, print, data)
    assert store.first_seal(DAY) is None
    clock[0] = clock[0].replace(hour=17)
    row = dict(code=A, name='甲', close=1000, why=['不可采用'], caution=[], against=[], missing=[])
    plan = dict(day=DAY, target=TARGET, version=3, rows=[row], sealed=DAY+'T16:35:00+08:00')
    daily._write_text(json.dumps(plan), paths.DATA/'decision/D1/plans'/f'{TARGET}.json')
    version = feed._seal_scan(DAY, print, data)
    saved = store.load(DAY, version)
    assert not saved['market'][A]['eligible'] and '冲突' in saved['company_issue']
    assert '不可采用' not in str(store.packet(saved, A))
