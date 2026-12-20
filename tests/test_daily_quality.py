from datetime import date, timedelta

import pandas as pd
import pytest

from ashare import bars, daily, paths, recap, sources, themes, track
from test_daily import env, _snap, _use, _at, _pool_has, HIST, TODAY, CODES
from test_sources import ROW

REAL_POOL = sources.pool


def test_old_empty_reply_needs_current_access_to_requested_day(env, monkeypatch):
    day = date(2026,9,1)
    empty = {'rc':0,'data':{'tc':0,'qdate':20261204,'pool':[]}}
    valid = {'rc':0,'data':{'tc':1,'qdate':20261204,'pool':[ROW]}}
    # env 平时替换业务源；这里还原真实 pool 解析，只有 HTTP 回包是假的。
    monkeypatch.setattr(sources,'pool',REAL_POOL)
    monkeypatch.setattr(sources,'get_json',lambda *_:empty)
    assert daily._pools(day,None)['dt'] is None
    monkeypatch.setattr(sources,'get_json',lambda url,p: valid if url.endswith('getTopicZTPool') else empty)
    assert daily._pools(day,None)['dt'].empty
    (paths.day_dir(day)/'dt.csv').unlink()
    monkeypatch.setattr(sources,'get_json',lambda *_:empty)
    assert daily._pools(day,None,missing_only=True)['dt'] is None


@pytest.mark.parametrize('cached_zt,rc', [(True, 0), (False, 0), (True, 102)])
def test_dirty_zt_verifies_old_empty_dt_without_saving_dirty_rows(env, monkeypatch, cached_zt, rc):
    day = date(2026, 11, 27)
    directory = paths.day_dir(day)
    daily._write_csv(pd.DataFrame(columns=['code']), directory/'dt.csv')
    if cached_zt:
        daily._write_csv(pd.DataFrame({'code': ['sh600002']}), directory/'zt.csv')
        daily._write_text('重建', directory/'zt_rebuilt')
    dirty = {'rc': rc, 'data': {'qdate': 20261204, 'tc': 2, 'pool': [ROW, ROW]}}
    empty = {'rc': 0, 'data': {'qdate': 20261204, 'tc': 0, 'pool': []}}
    monkeypatch.setattr(sources, 'pool', REAL_POOL)
    monkeypatch.setattr(sources, 'POOL_WAIT', 0)
    monkeypatch.setattr(sources, 'get_json', lambda url, _: dirty if url.endswith('getTopicZTPool') else empty)
    pools = daily._pools(day, None, missing_only=True)
    if rc == 0:
        assert pools['dt'] is not None and pools['dt'].empty
    else:
        assert pools['dt'] is None
    assert (directory/'dt.empty').is_file() == (rc == 0)
    if cached_zt:
        assert pd.read_csv(directory/'zt.csv').code.tolist() == ['sh600002']
    else:
        assert not (directory/'zt.csv').exists()


def test_market_written_before_interruption_is_never_downgraded(env, monkeypatch):
    directory = paths.day_dir(TODAY)
    daily._write_csv(_snap(),directory/'market.csv'); saved=(directory/'market.csv').read_bytes()
    monkeypatch.setattr(daily,'take_snapshot',lambda *a:(_snap().assign(net_main=None),'腾讯（无主力资金、无行业）'))
    monkeypatch.setattr(daily,'_catch_up',lambda *a,**kw:None)
    daily.close(now=_at(TODAY,18)); assert (directory/'market.csv').read_bytes()==saved


def test_timed_out_backfill_still_publishes_current_day(env, monkeypatch):
    missing=HIST[-1]; b=bars.load(); bars.save(b[b.date!=missing]); _use(monkeypatch,_snap())
    clock=[0]; monkeypatch.setattr(daily,'monotonic',lambda:clock[0]); monkeypatch.setattr(bars,'monotonic',lambda:clock[0])
    def slow(*args,**kw):
        assert (paths.day_dir(TODAY)/'market.csv').exists(); clock[0]=901
        return pd.DataFrame(columns=bars.COLS[:-1])
    monkeypatch.setattr(bars,'fetch_days',slow)
    daily.close(now=_at(TODAY,15,40))
    summary=daily._summaries(str(TODAY),1)[0]
    assert summary['y_zt'] is None and missing in summary['source']
    assert (paths.REPORTS/'最新.md').exists()


def test_mixed_snapshot_and_partial_flow(env, monkeypatch):
    snap = _snap(net=(1e8, None, None)); mixed = snap.copy(); mixed.loc[0, 'trade_date'] = HIST[-1]
    _use(monkeypatch, mixed); monkeypatch.setattr(sources, 'snapshot_qq', lambda codes: snap)
    assert daily.take_snapshot()[1].startswith('腾讯')
    assert len(bars.from_snapshot(mixed,TODAY)) == 2
    s = recap.build(HIST[-1], daily._features(bars.load()), {}, snap)['summary']
    assert s['net_main'] is None and not s.get('flow_in') and '1/3' in s['source']


@pytest.mark.parametrize('reply', [{'rc':102,'data':None},{'data':None},{'rc':0,'data':None},{'rc':0,'data':{'pool':[]}}])
def test_pool_error_not_zero(monkeypatch, reply):
    monkeypatch.setattr(sources,'get_json',lambda *_:reply)
    with pytest.raises(sources.PoolError): sources.pool('zb',TODAY)


def test_pool_confirmed_zero(monkeypatch):
    monkeypatch.setattr(sources,'get_json',lambda *_:{'rc':0,'data':{'tc':0,'pool':[], 'qdate':int(TODAY.strftime('%Y%m%d'))}})
    got, df = sources.pool('dt',TODAY); assert got is None and df.empty and df.attrs['empty_pool']


def test_missing_market_day_vs_suspension(env):
    b = bars.load(); missing = date.fromisoformat(HIST[-1]); snap = bars.from_snapshot(_snap().assign(preclose=11), TODAY)
    old = b[b.date != str(missing)]; calendar = [missing,TODAY]
    assert bars.upsert(old,snap,calendar=calendar).groupby('code').tail(1).adj.isna().all()
    halted = b[~((b.date == str(missing)) & (b.code == CODES[0]))]
    assert bars.upsert(halted,snap,calendar=calendar).adj.notna().all()


def test_incomplete_index_cannot_bridge_a_confirmed_session(env):
    first, last = date(2026,12,15), date(2026,12,17)
    row = bars.load().tail(1).assign(date=str(first), close=10.0)
    next_row = row.assign(date=str(last), preclose=11., close=11.)
    out = bars.upsert(row.assign(adj=1.), next_row, calendar=[first,last])
    assert list(out.date) == [str(first),str(last)]
    assert out.iloc[0].adj == 1 and pd.isna(out.iloc[1].adj)


def test_formal_catchup_preserves_missing_snapshot(env,monkeypatch,tmp_path):
    missing, saved = date(2026,12,17), date(2026,12,18)
    monkeypatch.setattr(paths, 'HOME', tmp_path)
    (tmp_path/'formal_enabled').touch()
    monkeypatch.setattr(sources, 'trade_days', lambda *_: [missing, saved])
    daily._write_csv(_snap(saved), paths.day_dir(saved)/'market.csv')
    rebuilt = []
    monkeypatch.setattr(daily, '_reprocess', lambda days, **kw: rebuilt.extend(days))
    daily._catch_up(date(2026,12,21))
    assert rebuilt == [saved]


def test_partial_calendar_at_new_year(env,monkeypatch):
    day = date(2027,1,5); latest = day - timedelta(days=1)
    daily._write_text('{"day":"2027-01-04"}',paths.day_dir(latest)/'summary.json')
    cal = sources.TradeDays([date(2026,12,31)], date(2026,12,31))
    monkeypatch.setattr(sources,'trade_days',lambda *_:cal)
    monkeypatch.setattr(daily,'_reprocess',lambda *a,**kw:[])
    assert daily._catch_up(day) == latest
    daily._write_csv(_snap(day),paths.day_dir(day)/'market.csv')
    monkeypatch.setattr(daily,'_request_refresh',lambda:None)
    daily.add_note('noon','测试',_at(day,11,35))


def test_partial_publish_resumes_without_snapshot(env,monkeypatch):
    _use(monkeypatch,_snap()); _pool_has(monkeypatch,TODAY,_snap())
    monkeypatch.setattr(daily,'_catch_up',lambda *a,**kw:None)
    with monkeypatch.context() as m:
        m.setattr(daily,'write_doc_pages',lambda *a: (_ for _ in ()).throw(OSError('中断')))
        with pytest.raises(OSError): daily.close(now=_at(TODAY,15,40))
    monkeypatch.setattr(daily,'take_snapshot',lambda *a:pytest.fail('不应重取快照'))
    assert daily.close(now=_at(TODAY,18)) == TODAY


def test_budget_limits_requests_but_returns_progress(monkeypatch):
    calls=[]; clock=[0]
    def fetch(code,*args):
        calls.append(code); clock[0]+=1; return bars.from_snapshot(_snap().iloc[:1], TODAY)
    monkeypatch.setattr(sources,'kline',fetch); monkeypatch.setattr(bars,'monotonic',lambda:clock[0])
    assert len(bars.fetch_days(CODES,TODAY,TODAY,deadline=2))==2 and calls==CODES[:2]


def test_short_history_skips_new_ipo(env,monkeypatch):
    b=bars.load(); last=b[b.date==HIST[-1]]; meta=_snap().assign(name=['旧股','新股','N首日'])
    monkeypatch.setattr(bars,'ipo_date',lambda code:date.fromisoformat(HIST[0] if code==CODES[0] else HIST[-1]))
    monkeypatch.setattr(bars,'_baostock_days',lambda codes,*a,**k:b[b.code.isin(codes) & (b.date<HIST[-1])])
    new=bars.short_history(last,meta,date.fromisoformat(HIST[0]),float('inf'),print)
    assert set(new.code)=={CODES[0]} and min(new.date)==HIST[0]


def test_late_noon_and_auction_name(env,monkeypatch):
    _use(monkeypatch,_snap());
    with pytest.raises(daily.Skip): daily.midday(now=_at(TODAY,12,59),clock=lambda:_at(TODAY,13))
    prev=date.fromisoformat(HIST[-1]); _pool_has(monkeypatch,prev,_snap(day=prev))
    daily._reprocess([prev])
    _use(monkeypatch,_snap().assign(name=['*ST甲','乙','丙']))
    daily.auction(clock=lambda:_at(TODAY,9,26)); assert daily._read_csv(paths.day_dir(TODAY)/'auction_picks.csv').empty


def test_settled_track_survives_window(env):
    f=daily._features(bars.load()); p=pd.DataFrame([dict(date=HIST[0],list='first',code=CODES[0],name='甲',net_am=0,net_pm=0)])
    old=track.evaluate(p,f); track.save_track(old)
    newer=daily._features(bars.load().query('date > @HIST[4]'))
    result=track.evaluate_current(p,newer,bars.load()); assert result.rule.item()==old.rule.item()


def test_late_theme_refreshes_local_picks(env,monkeypatch):
    _use(monkeypatch,_snap()); _pool_has(monkeypatch,TODAY,_snap()); daily.close(now=_at(TODAY,15,40))
    previous=themes.annotate
    def annotate(day,lists):
        previous(day,lists); lists['first']['reason']='晚到题材'
    monkeypatch.setattr(themes,'annotate',annotate); monkeypatch.setattr(daily,'_record_themes',lambda day:True)
    monkeypatch.setattr(daily,'take_snapshot',lambda *a:pytest.fail('题材刷新不取快照'))
    daily.close(now=_at(TODAY,18)); assert '晚到题材' in daily._read_csv(paths.day_dir(TODAY)/'picks.csv').reason.values


def test_old_pool_cannot_rename_stock(env):
    daily._update_info(_snap().assign(name=['ST甲','乙','丙']),day=TODAY)
    daily._update_info(_snap(),overwrite=False,day=date.fromisoformat(HIST[-1]))
    assert daily.load_info().set_index('code').loc[CODES[0],'name']=='ST甲'


def test_previous_verified_pool_and_dt_source(env):
    f=daily._features(bars.load()); d=HIST[-1]; prev=HIST[-2]
    f=f[~((f.date==prev)&(f.code==CODES[0]))].copy(); f.loc[f.date==d,'dt']=True
    prior_day=date.fromisoformat(prev)
    prior=_snap(prior_day).iloc[:1].assign(boards=1)
    daily._write_csv(prior,paths.day_dir(prior_day)/'zt.csv')
    pool=dict(yzt=prior.assign(trade_date=d,y_boards=1,pct=3.82),dt=prior.iloc[:0]); r=daily.process_day(date.fromisoformat(d),f,pools=pool)
    assert r['summary']['y_zt_avg']==3.82 and r['fate'].fate.item()=='其他'
    assert r['summary']['fate_dt_source']=='跌停池'


def test_close_keeps_raw_snapshot_but_never_upserts_invalid_bars(env, monkeypatch):
    snap = _snap()
    snap.loc[0, 'high'] = snap.loc[0, 'low'] - 1
    snap.loc[1, 'open'] = float('inf')
    _use(monkeypatch, snap)
    monkeypatch.setattr(daily, '_catch_up', lambda *a, **kw: None)
    daily.close(now=_at(TODAY, 15, 40))
    assert daily._read_csv(paths.day_dir(TODAY) / 'market.csv').code.tolist() == CODES
    current = bars.load()
    assert current.loc[current.date.eq(str(TODAY)), 'code'].tolist() == CODES[2:]
    assert '2 行价格或成交量无效' in paths.LOG.read_text(encoding='utf8')
    # 之后的按快照补缺同样不能把坏行补进来。
    repaired = daily.ensure_bars(TODAY)
    assert set(repaired.loc[repaired.date.eq(str(TODAY)), 'code']) == {CODES[2]}


def test_recent_summaries_ignore_auction_only_directories(env):
    for day in ('2026-03-02', '2026-03-04'):
        daily._write_text('{"day":"' + day + '"}', paths.day_dir(day) / 'summary.json')
    daily._write_text('code', paths.day_dir('2026-03-03') / 'auction.csv')
    assert [s['day'] for s in daily._summaries('2026-03-04', 2)] == ['2026-03-02', '2026-03-04']
