import json
from datetime import datetime

import pytest

from ashare import daily, decision_auto as auto, decision_sim as sim, paths, user_picks


A, B = 'sh600001', 'sz000001'
FRI, MON, TUE, WED = '2026-12-11', '2026-12-14', '2026-12-15', '2026-12-16'


@pytest.fixture(autouse=True)
def local(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(paths, 'DAILY', tmp_path/'daily')
    monkeypatch.setattr(paths, 'REPORTS', tmp_path/'reports')


def desk(day, close=10):
    q = dict(name='甲', industry='银行', pct=10, close=close, ma20=9, ma60=8, r20=13, peer20=5,
             atr=.5, vx=1.2, lists='首板', new60=False, retest=False)
    report = dict(period='2026-09-30', published='2026-10-30', profit=1e8)
    feed = dict(complete=True, updated=day+'T16:35', reports={A:report}, values={A:dict(pe=16,pb=2)}, news={A:dict(rows=[])})
    return dict(day=day, fallback=False, candidates=[A], stocks={A:q}, feed=feed,
                flows={A:dict(net=1e7, amount=1e8, floatEstimate=1e9)},
                overhead={A:dict(days=120, above=0, wall=None)},
                breadth=dict(n=1, above20=1, above60=1, high60=1, low60=0), allocation=dict(funds=[]))


def run(d, at='21:00', update=True):
    return sim.report(d, update=update, now=datetime.fromisoformat(d['day']+'T'+at+'+08:00'))


def market(day, prior, op, close):
    folder = paths.day_dir(day)
    folder.mkdir(parents=True, exist_ok=True)
    (folder/'market.csv').write_text('trade_date,code,name,preclose,open,high,low,close,volume\n'
        f'{day},{A},甲,{prior},{op},{max(op,close)},{min(op,close)},{close},2000\n', encoding='utf8')
    return folder


def test_preview_expiry_coverage_and_missing():
    d = desk(FRI)
    assert run(d, '16:35')['plan']['target'] == MON
    assert not run(d, update=False)['plan'].get('sealed')
    late = sim.report(d, update=True, now=datetime.fromisoformat(MON+'T09:01+08:00'))
    assert late['issue'] and late['plan']['rows'][0]['qty'] == 0
    assert not sim._root().exists()
    d['feed']['news'][A]['rows'] = [dict(day=MON, title='未来公告')]
    assert run(d, update=False)['plan']['counts'] == {'待核':1}
    d['feed']['news'][A]['rows'] = [dict(day=FRI, title='股东减持')]
    assert run(d, update=False)['plan']['counts'] == {'等待':1}
    assert run(desk('2027-12-31'))['issue']
    assert not sim._root().exists()


@pytest.fixture(params=[False, True], ids=['normal', 'core'])
def writable(request, tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'HOME', tmp_path)
    (tmp_path/'private_jobs_enabled').touch()
    if request.param:
        (tmp_path/'core_only_enabled').touch()


def test_weekend_cannot_backfill_and_monday_only_seals_next_session(writable, monkeypatch):
    from ashare import decision_feed, evidence

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock.astimezone(tz)

    monkeypatch.setattr(sim, 'datetime', Clock)
    monkeypatch.setattr(evidence, 'flows', lambda day: desk(day)['flows'])

    def settle(day, when, update=True):
        nonlocal clock
        clock = datetime.fromisoformat(when)
        data = dict(desk=desk(day), dates=[day], price={}, market={day:dict(lists={A:'首板'}, complete=True)})
        return decision_feed.settle(data, update=update)['simulation']

    clock = datetime.fromisoformat('2026-12-10T20:45+08:00')
    sim.report(desk('2026-12-10'), update=True, now=clock)
    market(FRI, 10, 10, 10)
    friday = settle(FRI, FRI+'T16:35+08:00')
    assert friday['account']['positions'][A]['days'] == 1
    root = sim._root()
    original = {p:p.read_bytes() for p in root.rglob('*.json')}
    preview = settle(FRI, '2026-12-12T10:00+08:00', update=False)
    assert not preview['issue'] and preview['plan'] == friday['plan'] and 'sealed' not in preview['plan']
    assert {p:p.read_bytes() for p in root.rglob('*.json')} == original
    for when in (FRI+'T16:00+00:00', '2026-12-12T10:00+08:00', '2026-12-13T21:00+08:00'):
        late = settle(FRI, when)
        assert late['issue'] == '不补录过期预案' and 'sealed' not in late['plan']
        assert all(row['qty'] == 0 for row in late['plan']['rows'])
        assert {p:p.read_bytes() for p in root.rglob('*.json')} == original

    market(MON, 10, 10, 10)
    monday = settle(MON, MON+'T16:35+08:00')
    book = root/'book'/f'{MON}.json'
    settled = json.loads(book.read_bytes())
    assert settled['planned'] is False and settled['trades'] == []
    assert settled['account']['positions'][A]['days'] == 2
    assert settled['account']['cash'] == friday['account']['cash'] and settled['equity'] == friday['equity']
    assert 'sealed' not in monday['plan']
    original[book] = book.read_bytes()
    target = root/'plans'/f'{TUE}.json'
    settle(MON, MON+'T20:44+08:00')
    settle(MON, MON+'T20:45+08:00', update=False)
    assert not target.exists()
    plan = settle(MON, MON+'T20:45+08:00')['plan']
    assert plan['target'] == TUE and plan['sealed'] == MON+'T20:45:00+08:00'
    original[target] = target.read_bytes()
    assert settle(MON, MON+'T21:40+08:00')['plan'] == plan
    assert {p:p.read_bytes() for p in root.rglob('*.json')} == original


def test_normal_settle_command_catches_up_book_but_not_plan(tmp_path, monkeypatch):
    import sys
    from ashare import decision_feed, discover, evidence, web_decision

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromisoformat('2026-12-12T10:00+08:00').astimezone(tz)

    class BeforeRender(BaseException):
        pass

    def observe(data, settled):
        result.update(settled['simulation'])
        raise BeforeRender

    monkeypatch.setattr(paths, 'HOME', tmp_path)
    (tmp_path/'private_jobs_enabled').touch()
    monkeypatch.setattr(paths, 'LOG', tmp_path/'run.log')
    run(desk('2026-12-10'), '20:45')
    market(FRI, 10, 10, 10)
    data = dict(desk=desk(FRI), dates=[FRI], price={}, market={FRI:dict(lists={A:'首板'}, complete=True)})
    monkeypatch.setattr(daily, 'load_info', lambda: {})
    monkeypatch.setattr(discover, 'build', lambda _: data)
    monkeypatch.setattr(evidence, 'flows', lambda _: data['desk']['flows'])
    monkeypatch.setattr(sim, 'datetime', Clock)
    monkeypatch.setattr(decision_feed, 'datetime', Clock)
    monkeypatch.setattr(sys, 'argv', ['decision_feed', 'settle'])
    monkeypatch.setattr(web_decision, 'build_from_settlement', observe)
    result = {}
    with pytest.raises(BeforeRender):
        decision_feed.main()
    root = sim._root()
    assert (root/'book'/f'{FRI}.json').is_file() and result['fills'] == 1
    assert not (root/'plans'/f'{MON}.json').exists() and not (root/'book'/f'{MON}.json').exists()
    assert result['issue'] == '不补录过期预案' and 'sealed' not in result['plan']


def test_reuses_v1_sunday_seal_without_rewriting(writable):
    d = desk(FRI)
    plan = run(d, update=False)['plan']
    plan.update(version=1, sealed='2026-12-13T20:45:00+08:00', dataTime=d['feed']['updated'])
    path = sim._root()/'plans'/f'{MON}.json'
    sim._save(path, plan)
    original = path.read_bytes()
    assert sim.report(d, update=True, now=datetime.fromisoformat('2026-12-13T21:00+08:00'))['plan'] == plan
    market(MON, 10, 10, 10)
    assert run(desk(MON), '16:35')['fills'] == 1
    assert path.read_bytes() == original


def test_forward_only_fills_blocked_exit_and_replay():
    d = desk(FRI)
    plan = run(d)['plan']
    assert plan['rows'][0]['budget'] == 204502 and sim.watch(MON) == [A]
    d['flows'][A]['net'] = -1
    assert run(d)['plan'] == plan
    assert run(desk(MON))['issue'] and not sim.watch(TUE)
    folder = market(MON, 10, 10, 9.3)
    (folder/'auction.csv').write_text(f'code,pct\n{A},0\n',encoding='utf8')
    slot = paths.DATA/'minute'/MON/'slots'
    slot.mkdir(parents=True)
    (slot/'0930.json').write_text(json.dumps(dict(day=MON,minute='09:30',rows={A:dict(price=10,issues=[])})))
    m = run(desk(MON, 9.3))
    assert m['account']['cash'] == 1799498 and m['equity'] == 1985498
    assert m['pnl'] == '尚无卖出，持仓浮盈亏 -145.02 元'
    assert m['history'][0]['checks'][A] == dict(auction=0,samples=1,low=10,high=10)
    assert m['plan']['rows'][0]['action'] == '清仓'
    assert run(desk(MON, 9.3)) == m
    market(TUE, 9.3, 8.37, 8.5)
    t = run(desk(TUE, 8.5))
    assert t['history'][0]['trades'][0]['reason'] == '开盘跌停'
    assert t['portfolio']['remaining'] == 1799498
    assert t['portfolio']['current'] == t['plan']['risk']['risk'] > 40000
    assert '仍有持仓' in t['portfolio']['label']
    assert t['plan']['rows'][0]['qty'] == 200 and t['comparison'][0]['n'] == 0
    market(WED, 8.5, 8.6, 8.8)
    w = run(desk(WED, 8.8))
    assert w['fills'] == 2 and not w['account']['positions'] and w['fees'] == 1090
    assert w['equity'] == 1970910 and w['realized'] == -29090
    assert w['pnl'] == '已实现盈亏 -290.90 元'
    assert run(desk(WED, 8.8), update=False) == w


def test_review_replays_fees_even_if_final_balance_is_correct():
    from ashare import sim_review
    run(desk(FRI))
    market(MON, 10, 10, 9.3)
    run(desk(MON, 9.3))
    checks = {'D1结算':dict(ok=True)}
    assert '持仓浮盈亏 -145.02 元' in sim_review.write(MON, checks)
    path = sim._root()/'book'/f'{MON}.json'
    book = json.loads(path.read_bytes())
    book['trades'][0]['fee'] += 1
    path.write_text(json.dumps(book), encoding='utf8')
    before = path.read_bytes()
    text = sim_review.write(MON, checks)
    assert '重放不符' in text and '持仓浮盈亏' not in text and not checks['D1结算']['ok']
    assert path.read_bytes() == before


@pytest.mark.parametrize('op,reason', [(11,'开盘涨停'), (10.21,'开盘超出预案区间'), (0,'停牌、缺档或报价不适用')])
def test_no_fill(op,reason):
    run(desk(FRI))
    folder = market(MON,10,op,10)
    with (folder/'market.csv').open('a',encoding='utf8') as f:
        f.write(f'{MON},{B},乙,12,12,12,12,12,1000\n')
    result = run(desk(MON))
    assert result['history'][0]['trades'][0]['reason'] == reason
    original = result['history'][0]['original'][A]
    assert original['sealed'].startswith(FRI) and original['high'] == 1020
    assert 'original' not in json.loads((sim._root()/'book'/f'{MON}.json').read_text('utf8'))
    assert result['equity'] == 2000000 and not result['fills']


def test_review_only_after_close_keeps_missed_order_despite_later_price():
    run(desk(FRI))
    market(FRI, 9.8, 9.9, 10)
    folder = market(MON, 10, 10.3, 10)
    lists = {'first': [A]}
    uni = dict(day=FRI, lists=lists, id=user_picks.universe_id(lists))
    auto_plan = dict(plans={A: dict(trigger='board', price=11, giveup='one_word', mood='flat')})
    daily._write_text(''.join(f'<script type="application/json" id="{k}">{json.dumps(v)}</script>'
                              for k, v in [('universe', uni), ('plan-auto', auto_plan)]), paths.REPORTS/f'{FRI}.html')
    picks = paths.day_dir(FRI)/'picks.csv'
    daily._write_text(f'list,code,name\nfirst,{A},甲\n', picks)
    daily._write_text(f'code,name,close,pct,amount,trade_date\n{A},甲,10.3,3,100,{MON}\n', folder/'auction.csv')
    daily._write_text('day,code,minute,quote_at,price,preclose,issues,error\n'
                      f'{MON},{A},09:30,20261214093010,10.3,10,,\n'
                      f'{MON},{A},13:10,20261214131010,10,10,,\n'
                      f'{MON},{A},13:11,20261215131110,11,10,,\n', paths.DATA/'minute'/MON/'detail.csv')
    h = run(desk(MON))['history'][0]
    assert '开盘超出' in h['trades'][0]['reason'] and not h['trades'][0].get('price')
    q = h['review'][A]
    assert '首板 · 触板 11.00' in q['board'] and '未到价' in q['board']
    assert '竞价 10.30' in q['snapshots'] and '无法核对午间涨幅' in q['snapshots']
    assert '上午 1/121 档 · 下午 1/121 档' in q['minutes'] and '10.00–10.30' in q['minutes']
    early = run(desk(MON), '14:59', update=False)
    assert early['history'] == [] and not early['sessions'] and not early['fills']
    assert run(desk(MON), '15:00', update=False)['history'][0] == h
    daily._write_text(f'list,code,name\nfirst,{B},乙\n', picks)
    wrong = run(desk(MON), update=False)['history'][0]
    assert '版本不符' in wrong['review'][A]['board'] and wrong['original'] == h['original']
    assert wrong['trades'] == h['trades']


def test_before_close_seal_cannot_create_a_book():
    plan = run(desk(FRI))['plan']
    sim._save(sim._root()/'plans'/f'{MON}.json', dict(plan, sealed=FRI+'T09:00:00+08:00'))
    market(MON, 10, 10, 10)
    with pytest.raises(ValueError, match='封存时窗'):
        run(desk(MON))
    assert not (sim._root()/'book'/f'{MON}.json').exists()


def test_review_missing_or_mismatched_seal_preserves_book():
    assert run(desk(FRI), update=False)['history'] == []
    plan = run(desk(FRI))['plan']
    market(MON, 10, 10, 10)
    settled = run(desk(MON))
    file = sim._root()/'plans'/f'{MON}.json'
    book = sim._root()/'book'/f'{MON}.json'
    before = book.read_bytes()
    for change in [dict(sealed=FRI+'T14:59:59+08:00'), dict(sealed='2026-12-13T16:00:00+00:00'),
                   dict(target=TUE), dict(rows=[dict(plan['rows'][0], qty=100)]),
                   dict(rows=[dict(plan['rows'][0], low=1001)])]:
        sim._save(file, dict(plan, **change))
        h = run(desk(MON), update=False)['history'][0]
        assert not h['original'] and h['trades'] == settled['history'][0]['trades']
    file.unlink()
    replay = run(desk(MON), update=False)
    assert replay['fills'] == 1 and replay['equity'] == settled['equity']
    q = replay['history'][0]['review'][A]
    assert '无法匹配四榜' in q['board'] and '无法对照开盘' in q['snapshots']
    assert '上午无有效档' in q['minutes'] and '下午无有效档' in q['minutes']
    assert book.read_bytes() == before


def test_budget_sector_and_partial_exit():
    d = desk(FRI)
    d['candidates'].append(B)
    d['stocks'][B] = dict(d['stocks'][A], name='乙')
    d['breadth'].update(n=2, above20=2, above60=2)
    d['flows'][B] = dict(d['flows'][A], net=1e6)
    d['overhead'][B] = d['overhead'][A]
    for key in ('reports','values','news'):
        d['feed'][key][B] = d['feed'][key][A]
    p = run(d)['plan']
    assert p['counts'] == {'建仓':1, '等待':1} and '行业' in p['rows'][1]['reason']
    market(MON,10,10.2,10.3)
    m = desk(MON,10.3)
    m['feed']['complete'] = False
    assert run(m,'16:35')['plan']['counts'] == {'持有':1}
    m['feed']['complete'] = True
    m['breadth']['above20'] = 0
    assert run(m)['plan']['rows'][0]['qty'] == 100
    market(TUE,10.3,10.5,10.4)
    t = run(desk(TUE,10.4))
    assert t['account']['positions'][A]['qty'] == 100
    assert t['comparison'][0]['n'] == 1 and t['comparison'][0]['net'] == pytest.approx(1.906, abs=.01)
    assert t['account']['cash'] + t['account']['positions'][A]['cost'] == auto.CAPITAL + t['realized']


def test_cutoffs_and_partial_market_do_not_commit_wrong_day():
    d = desk(FRI)
    assert run(d, '14:59')['issue'] and not sim.watch(MON)
    assert not run(d, '20:44')['plan'].get('sealed')
    plan = run(d, '20:45')['plan']
    late = sim.report(d, update=True, now=datetime.fromisoformat(MON+'T01:25+00:00'))
    assert late['plan'] == plan and '开盘已过' in late['status'] and not late['sessions']
    folder = market(MON,10,10,10)
    summary = folder/'summary.json'
    summary.write_text(json.dumps(dict(day=MON,partial_snapshot=True)))
    assert run(desk(MON))['issue'] and not sim.watch(TUE)
    assert not (sim._root()/'book'/f'{MON}.json').exists()
    summary.write_text(json.dumps(dict(day=MON,partial_snapshot=False)))
    assert run(desk(MON))['fills'] == 1


def test_add_once_then_exit_with_missing_fundamentals():
    run(desk(FRI))
    market(MON,10,10,10.7)
    d = desk(MON,10.7)
    d['stocks'][A]['new60'] = True
    add = run(d)['plan']
    assert add['counts'] == {'加仓':1} and add['rows'][0]['qty'] == 100
    assert add['risk']['weight'] == 16.26  # 3,273 元 / 含买费净值 20,134.98 元
    market(TUE,10.7,10.8,11.5)
    d = desk(TUE,11.5)
    d['stocks'][A]['new60'] = True
    result = run(d)
    pos = result['account']['positions'][A]
    assert pos['qty'] == 300 and pos['added'] and pos['stop'] == 1004
    assert result['plan']['counts'] == {'持有':1}
    market(WED,11.5,11.4,11.3)
    d = desk(WED,11.3)
    d['feed']['reports'].clear()
    row = run(d)['plan']['rows'][0]
    assert row['action'] == '清仓' and row['qty'] == 300 and '可见财报' in row['missing']


def test_gap_after_no_fill_keeps_comparison_horizon_and_allows_next_plan():
    run(desk(FRI))
    market(MON,10,10.3,10.5)
    result = run(desk(MON,10.5),'16:35')
    assert result['history'][0]['trades'][0]['opening'] == 1030
    market(WED,10.5,10.6,10.7)
    result = run(desk(WED,10.7))
    assert not result['issue'] and result['plan'].get('sealed')
    assert result['comparison'] == [dict(days=1,group='买入未成交',n=0,total=1,sessions=0,net=None)]


def test_open_position_stops_on_market_gap_and_rejects_changed_basis():
    run(desk(FRI))
    market(MON,10,10,10)
    run(desk(MON),'16:35')
    market(WED,9.5,9.5,9.6)
    assert TUE in run(desk(WED,9.6))['issue']
    market(TUE,9.4,9.5,9.5)
    result = run(desk(WED,9.6))
    assert result['equity'] is None and result['plan']['risk']['risk'] is None
    assert 'remaining' not in result['portfolio'] and '待核' in result['portfolio']['label']
    assert result['plan']['counts'] == {'待核':1} and result['fills'] == 1


@pytest.mark.parametrize('adj, prev', [(2, 10.4), (2.1, 10.4), (2, 10.3)])
def test_registered_pause_voids_orders_and_resumes_on_verified_basis(tmp_path, monkeypatch, adj, prev):
    from ashare import bars, sim_review
    run(desk(FRI))
    market(MON,10,10,10.2)
    held = run(desk(MON,10.2))
    assert held['plan']['target'] == TUE and held['account']['positions'][A]['days'] == 1
    monkeypatch.setattr(paths, 'HOME', tmp_path/'state')
    (tmp_path/'handover.json').write_text(json.dumps(dict(paused_sessions=[TUE])), encoding='utf8')
    path = sim._root()/'plans'/f'{TUE}.json'
    plan = json.loads(path.read_text(encoding='utf8'))
    plan['rows'][0].update(action='加仓', qty=100)
    path.write_text(json.dumps(plan), encoding='utf8')
    sealed = path.read_bytes()
    rows = [dict(date=d, code=A, open=c, high=c, low=c, close=c, preclose=c, volume=1, amount=1, adj=k)
            for d,c,k in ((MON,10.2,2), (TUE,10.4,2), (WED,10.5,adj))]
    monkeypatch.setattr(paths, 'BARS', tmp_path/'bars.csv.gz')
    bars.save(bars.pd.DataFrame(rows))
    market(WED,prev,prev,10.5)
    monkeypatch.setattr(paths, 'private_jobs', lambda: True)
    result = run(desk(WED,10.5))
    first, last = [json.loads((sim._root()/'book'/f'{d}.json').read_text(encoding='utf8')) for d in (TUE,WED)]
    assert path.read_bytes() == sealed and not result['issue'] and result['sessions'] == 2
    assert first['paused'] == MON and first['equity'] == held['equity'] and first['account'] == held['account']
    assert [(t['reason'], t['fee']) for t in first['trades']] == [('停采，当日不交易，指令作废', 0)]
    assert sim_review.balanced(first, TUE) and last['account']['positions'][A]['days'] == 2
    good = adj == 2 and prev == 10.4
    assert sim_review.balanced(last, WED) is good
    assert (result['equity'] is None) is not good
    if good:
        assert result['equity'] == held['equity'] + 30*held['account']['positions'][A]['qty']


def test_unregistered_gap_or_existing_close_still_blocks(tmp_path, monkeypatch):
    run(desk(FRI))
    market(MON,10,10,10.2)
    run(desk(MON,10.2))
    monkeypatch.setattr(paths, 'HOME', tmp_path/'state')
    monkeypatch.setattr(paths, 'private_jobs', lambda: True)
    market(WED,10.4,10.4,10.5)
    assert TUE in run(desk(WED,10.5))['issue']
    (tmp_path/'handover.json').write_text(json.dumps(dict(paused_sessions=[TUE])), encoding='utf8')
    folder = paths.day_dir(TUE)
    folder.mkdir()
    (folder/'summary.json').write_text('{}', encoding='utf8')
    assert TUE in run(desk(WED,10.5))['issue']


def test_minute_capture_uses_only_sealed_codes(monkeypatch):
    monkeypatch.setattr(sim.user_picks, '_downloads', lambda: None)
    folder = paths.day_dir(MON)
    folder.mkdir(parents=True)
    (folder/'auction_picks.csv').write_text(f'list,code,name\nfirst,{B},乙\n',encoding='utf8')
    run(desk(FRI),'16:35')
    assert not sim.watch(MON)
    run(desk(FRI))
    clock = datetime.fromisoformat(MON+'T09:30+08:00')
    plan = sim.minute._plan(clock.date(), scheduled=clock)
    assert plan['codes'] == [A,B] and plan['extra'] == 1


def test_entry_strength_divergence_stretched_peer_and_coverage():
    d = desk(FRI)
    d['flows'][A].update(am=7e6, pm=3e6, amAmount=95e6, floatValue=2e9)
    d['stocks'][A].update(r20=41)
    for code in ('sh600002','sh600003','sh600004','sh600005','sh600006'):
        d['stocks'][code] = dict(d['stocks'][A], pct=-1)
    d['breadth'].update(n=6, above20=6, above60=6)
    r = run(d, update=False)['plan']['rows'][0]
    assert r['qty'] == 0 and '行业偏弱' in r['reason'] and '不判加速' in r['entry']['pace']
    assert r['entry']['size'] == .005 and r['entry']['share'] == .1
    d['overhead'].clear()
    assert run(d, update=False)['plan']['counts'] == {'待核':1}


def test_wall_and_fees_can_veto_entry_without_preventing_exit():
    d = desk(FRI)
    d['overhead'][A].update(wall=11, above=30)
    r = run(d, update=False)['plan']['rows'][0]
    assert r['entry']['target'] == 1100 and r['entry']['gain'] < r['entry']['loss'] and not r['qty']
    run(desk(FRI))
    market(MON,10,10,9.2)
    d = desk(MON,9.2)
    d['overhead'].clear()
    d['flows'].clear()
    assert run(d)['plan']['counts'] == {'清仓':1}


def test_strategy_first_and_one_choice_reject_absolute_net_ranking():
    d = desk(FRI)
    c = 'sz000002'
    for code in (B,c):
        d['candidates'].append(code)
        d['stocks'][code] = dict(d['stocks'][A], name=code, industry=code)
        d['overhead'][code] = d['overhead'][A]
        for key in ('reports','values','news'):
            d['feed'][key][code] = d['feed'][key][A]
    d['stocks'][c].update(lists='', new60=True)
    d['breadth'].update(n=3, above20=3, above60=1)
    d['flows'][A].update(net=5e7, amount=1e9, floatEstimate=1e10, am=4e7, pm=1e7, amAmount=5e8)
    d['flows'][B] = dict(net=2e7, amount=1e8, floatEstimate=1e9, am=5e6, pm=15e6, amAmount=5e7)
    d['flows'][c] = dict(net=1e6, amount=1e8, floatEstimate=1e10)
    d['stocks'][c].update(close=18, ma20=17, atr=.9)
    d['stocks'][A].update(close=12, ma20=11, atr=.65)
    plan = run(d)['plan']
    assert plan['single'] == B
    assert {r['code']:r['qty'] for r in plan['rows']} == {A:0,B:200,c:100}
    # 先留出第二种策略的 1,836 元，再用剩余仓位给第一种补一手，两笔各收一次佣金。
    assert plan['risk']['gross'] == 387600 and plan['risk']['reserved'] == 388604
    assert plan['version'] == 2 and run(d)['plan'] == plan


def test_old_seal_uses_identical_inputs_for_trial_and_keeps_original_orders():
    d = desk(FRI)
    original = run(d, update=False)['plan']
    original.update(version=1, sealed=FRI+'T21:00:00+08:00',dataTime=d['feed']['updated'])
    path = sim._root()/'plans'/f'{MON}.json'
    sim._save(path, original)
    before = path.read_bytes()
    d['overhead'][A]['wall'] = 10.3
    s = run(d)
    assert s['trial']['counts'] == {'等待':1} and s['plan'] == original
    assert s['portfolio']['remaining'] == 1795498 and s['portfolio']['reasons'] == []
    assert s['portfolio']['headroom'] == 80000 - original['risk']['risk']
    assert sim.watch(MON) == [A] and path.read_bytes() == before
    d['flows'][A]['net'] += 1
    assert not run(d)['trial']
    market(MON,10,10,10)
    assert run(desk(MON))['fills'] == 1


def test_cash_only_rejections_and_unavailable_data():
    d = desk(FRI)
    d['flows'][A]['net'] = -1
    result = run(d, update=False)['portfolio']
    assert '继续空仓' in result['label'] and result['remaining'] == 2000000
    assert result['headroom'] == result['limit'] == 80000
    assert result['reasons'] == [('主力未净流入', 1)]
    d['flows'].clear()
    assert '待核' in run(d, update=False)['portfolio']['label']
    early = run(d, '14:59')['portfolio']
    assert '尚未收盘' in early['label'] and 'remaining' not in early


@pytest.mark.parametrize('cash,qty', [(102501,100), (102500,0)])
def test_reserve_includes_fee_and_never_spends_pending_sale(cash, qty):
    account = dict(cash=cash, positions={A:dict(mark=1000,qty=500,cost=400000,sector='甲',method='波段趋势')})
    sell = dict(code=A, action='清仓', qty=500)
    buy = dict(code=B, action='建仓', qty=0, entry=dict(score=1,ratio=1), close=1000, sector='乙', method='短线接力')
    risk = auto._allocate([sell,buy], account, {'limit':100})
    assert buy['qty'] == qty and account['cash'] == cash
    if qty:
        assert risk['reserved'] == cash
    else:
        assert '现金' in buy['reason'] and risk['reserved'] == 0
