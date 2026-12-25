from datetime import datetime

import pytest

from ashare import link_router as router, link_store as store, market_links, paths


DAY = '2026-12-16'
CLOCK = datetime.fromisoformat(DAY+'T15:03:00')
A, B, C = 'sh600000', 'sz000001', 'sz000002'


def quote(code, **kw):
    return {**dict(code=code, name='报价', trade_date=DAY, quote_time='15:00:00', close=10,
                   open=10.1, high=10.3, low=9.9, preclose=10.05, amount=100000, volume=100), **kw}


def broken(codes):
    raise ConnectionError('network timeout')


def test_fill_and_circuit_recovers(tmp_path):
    with store.database(tmp_path) as db:
        calls = []
        feeds = [('eastmoney', broken), ('tencent', lambda codes: [quote(A), quote(B), quote(B)]),
                 ('sina', lambda codes: calls.append(codes) or [quote(B),quote(C,trade_date='2026-12-15')])]
        for _ in range(2):
            result = router.route(store.Recorder(db, DAY), [A,B,C], feeds, cutoff=CLOCK)
            assert result['missing']==[C] and result['quotes'][B]['provider']=='sina'
            assert result['rejected']['tencent'][B]=='重复代码'
        assert calls == [[B,C],[B,C]]
        again = [('eastmoney',lambda codes:[quote(A)])]
        paused = router.route(store.Recorder(db, DAY), [A], again, cutoff=CLOCK)
        assert paused['steps'][0]['outcome']=='paused' and paused['missing']==[A]
        db.execute("UPDATE attempts SET completed='2020-01-01T15:00:00+08:00'")
        success = router.route(store.Recorder(db, DAY), [A], again, cutoff=CLOCK)
        assert success['received']==1 and store.health(db)['quote/eastmoney']['calls']==3


def test_wrong_units_stale_halted_future_and_ipo():
    rows = [quote(A,volume=10000),quote(B,quote_time='15:03:01'),quote(C,amount=0,volume=0)]
    accepted, rejected = router.check(rows,{A,B,C},DAY,CLOCK,'close')
    assert not accepted and '股数' in rejected[A] and '未来' in rejected[B] and '停牌' in rejected[C]
    ok, bad = router.check([quote(A, name='N样本', preclose=0),quote(B,quote_time=None),
                            quote(C,quote_time='11:30:00')], {A,B,C}, DAY, CLOCK, 'close')
    assert ok[A]['preclose'] is None and set(bad)=={B,C}
    instant = CLOCK.replace(hour=10,minute=0)
    assert not router.check([quote(A,quote_time='09:58:59')], {A},DAY,instant,'intraday')[0]


def test_disagreement_and_failure_are_visible(tmp_path):
    with store.database(tmp_path) as db:
        result = router.route(store.Recorder(db,DAY),[A],[('sina',lambda c:[quote(A)]),
                              ('tdx',lambda c:[quote(A,close=10.1)])],compare=True,cutoff=CLOCK)
        assert result['conflicts'][0]['fields']==['close'] and result['quotes'][A]['close']==10
        failed = router.route(store.Recorder(db,DAY),[A],[('sina',broken),('tdx',broken)],cutoff=CLOCK)
        assert failed['missing']==[A] and failed['received']==0


def test_offline_repair_and_receipt_integrity(tmp_path, monkeypatch):
    monkeypatch.setattr(paths,'DAILY',tmp_path/'daily')
    monkeypatch.setattr(paths,'DATA',tmp_path)
    folder = paths.day_dir(DAY)
    folder.mkdir(parents=True)
    market = folder/'market.csv'
    market.write_text('code,name,trade_date,close,open,low,high,preclose,volume,amount\n'
                      f'{A},样本,{DAY},10,10,10,10,10,100,100000\n', encoding='utf8')
    with store.database(tmp_path) as db:
        key, report = market_links.collect(db,DAY,codes=[A,B],quotes_only=True)
        assert store.read(db,key)['snapshot']['missing']==[B]
        second, _ = market_links.collect(db,DAY,codes=[A,B],resume=key,quotes_only=True)
        assert store.read(db,second)['snapshot']['quotes'][A]['shares']==10000
        with pytest.raises(ValueError, match='同日'):
            market_links.collect(db,'2026-12-17',codes=[A],resume=key,quotes_only=True)
        market.write_bytes(b'broken')
        with pytest.raises(ValueError, match='变化'):
            market_links.collect(db,DAY,codes=[A],resume=key,quotes_only=True)
        db.execute('UPDATE objects SET content=(SELECT content FROM objects WHERE digest=?) WHERE digest=?',
                   (key,next(iter(report['evidence'].values()))))
        with pytest.raises(ValueError,match='摘要'):
            store.read(db,key)


def test_online_receipt_and_manual_status(tmp_path, monkeypatch, capsys):
    import json
    from ashare import link_quotes, run_status, viz

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return CLOCK.replace(tzinfo=tz)

    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(paths, 'DAILY', tmp_path/'daily')
    monkeypatch.setattr(market_links, 'datetime', Clock)
    monkeypatch.setattr(router, 'live_feeds', lambda slot: [('tencent', broken), ('sina', lambda codes:[quote(A)])])
    monkeypatch.setattr(link_quotes,'coverage',lambda p:dict(unique=2,codes=[A,B if p=='sina' else C]))
    assert market_links.main([DAY, '--online', '--codes', A, '--quotes-only','--coverage']) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt['issues'] == ['quote/tencent','榜单覆盖差异'] and receipt['received'] == 1
    assert receipt['listings']['differences'] == [B,C]
    node = next(n for n in viz.pipeline(run_status.status(), None, None)['nodes'] if n['id']=='market-links')
    assert node['state'] == 'err' and 'quote/tencent' in node['detail']
    assert not paths.DAILY.exists()


def test_close_check_compares_then_only_fills_gaps(tmp_path, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return CLOCK.replace(tzinfo=tz)

    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(paths, 'DAILY', tmp_path/'daily')
    monkeypatch.setattr(market_links, 'datetime', Clock)
    monkeypatch.setattr(router, 'universe', lambda *args: ([A,B], '主板'))
    calls = []
    def first(codes):
        calls.append(('腾讯', codes))
        return [quote(B if codes == [B] else A)]
    def second(codes):
        calls.append(('新浪', codes))
        return [quote(A, close=10.1)]
    monkeypatch.setattr(router, 'live_feeds', lambda slot: [('腾讯', first), ('新浪', second)])
    with store.database(tmp_path) as db:
        original, a = market_links.close_check(db, DAY)
        assert a['snapshot']['missing'] == [B] and a['snapshot']['conflicts'][0]['code'] == A
        key, b = market_links.close_check(db, DAY)
        assert b['resume'] == original and b['snapshot']['received'] == 2
        assert 'quote/新浪' in b['issues'] and '报价缺口' not in b['issues']
        assert b['snapshot']['conflicts'] == a['snapshot']['conflicts']
        assert market_links.close_check(db, DAY)[0] == key
        assert calls == [('腾讯', [A,B]), ('新浪', [A,B]), ('腾讯', [B])]
        with pytest.raises(ValueError, match='当日收盘'):
            market_links.close_check(db, '2026-12-15')


def test_received_after_window_and_undated_samples(tmp_path):
    with store.database(tmp_path) as db:
        rec = store.Recorder(db, DAY)
        sample = lambda codes: [quote(A,quote_time='09:25:01')]
        res = router.route(rec,[A],[('sina',sample)],slot='auction',cutoff=CLOCK.replace(hour=9,minute=28),
                           clock=lambda: CLOCK.replace(hour=9,minute=30))
        assert res['missing'] == [A] and rec.events[0]['outcome']=='failed'
        rec.call('collect/flows', lambda:dict(sources={'qq':dict(day=None)},gaps={}),
                 assess=lambda data:market_links._quality('flows',data))
        assert store.health(db)['collect/flows']['observations']==1
        assert store.health(db)['collect/flows']['complete']==0


def test_batch_receive_time_and_expiry(tmp_path):
    at = CLOCK.replace(hour=10,minute=0)
    first = quote(A,quote_time='10:00:05',received_at=at.isoformat())
    second = quote(B,quote_time='10:00:04')
    with store.database(tmp_path) as db:
        times = iter([at.replace(second=6),at.replace(minute=1,second=6)])
        x = router.route(store.Recorder(db,DAY),[A,B],[('qq',lambda c:[first,second])],
                         slot='intraday',cutoff=at,clock=lambda:next(times))
        assert '未来' in x['rejected']['qq'][A] and '汇总' in x['rejected']['qq'][B]
        assert x['missing']==[A,B] and x['coverage']==0


def test_no_trade_does_not_pause_feed(tmp_path):
    with store.database(tmp_path) as db:
        for _ in range(2):
            res = router.route(store.Recorder(db,DAY),[B],[('qq',lambda c:[quote(B,amount=0,volume=0)])],cutoff=CLOCK)
            assert res['missing']==[B]
        assert router.route(store.Recorder(db,DAY),[A],[('qq',lambda c:[quote(A)])],cutoff=CLOCK)['received']==1


def test_resume_keeps_conflicts_and_scope(tmp_path,monkeypatch):
    monkeypatch.setattr(paths,'DATA',tmp_path)
    monkeypatch.setattr(paths,'DAILY',tmp_path/'daily')
    monkeypatch.setattr(router,'archived_feeds',lambda day:[('left',lambda c:[quote(A)]),
                                                            ('right',lambda c:[quote(A,close=10.1)])])
    with store.database(tmp_path) as db:
        key, old = market_links.collect(db,DAY,codes=[A,B],compare=True,quotes_only=True)
        with pytest.raises(ValueError,match='范围'):
            market_links.collect(db,DAY,codes=[A],resume=key,quotes_only=True)
        key2,_ = market_links.collect(db,DAY,resume=key,quotes_only=True)
        new = store.read(db,key2)
        assert new['snapshot']['conflicts']==old['snapshot']['conflicts'] and '多源差异' in new['issues']
        assert new['snapshot']['missing']==[B] and set(old['evidence'].values()) <= set(new['evidence'].values())
