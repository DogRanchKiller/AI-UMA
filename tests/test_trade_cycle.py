"""完整的合成研究、双回执、影子成交与跨日退出。"""
from datetime import timedelta
import json

import pytest

from ashare import (ai_relay, evo_governance, evo_research, evo_store, evo_trials, evolution,
                    paths, scout_eligibility as gate, trade_cycle, trade_review, trading)
from test_evolution import NOW, _register, _samples, book
from test_scout_eligibility import CODE, DAY, _slot, setup
from test_trading import ACCOUNT, POLICY, ExportFileAdapter, readback, save


def _approved(book):
    v = _register(book)
    v.update(registered='2026-10-01', training=_samples(-140, 60), independent=_samples(-70, 20),
             forward=_samples(-40, 20), active=True, limited=True, level=6, groups=['电子'],
             signal_day=DAY, signals=[CODE], pending=dict(day=DAY, at=NOW.isoformat(), codes=[CODE],
                                                       stage='forward', tags=['普涨'], label='前向影子'))
    v['review'] = dict(version=v['version'], passed=True, at='2026-12-01', reviewer='复核', trusted=True,
                       reason='验证通过', samples=evo_governance.evidence(v))
    report = book.reports[DAY]
    report.update(blocked=False)
    evolution._advance(book, report, NOW, [])
    assert report['selected'] == [v['version']]
    book.save(NOW, '晚间', ['隔离验证'])
    return v


def _sync(root, now):
    journal = trading.Journal(root, now)
    journal.sync(ExportFileAdapter(save(root/'account.json', dict(ACCOUNT, asof=now.isoformat()))))
    return journal


@pytest.fixture
def market(setup, book):
    batch, clock, *_ = setup
    gate.record('plan', batch)
    _approved(book)
    root = paths.DATA/'trading'
    save(root/'policy.json', POLICY)
    journal = _sync(root, clock[0])
    quote = dict(code=CODE, name='甲股', asof=clock[0].isoformat(), prev=1200, last=1201,
                 tradable=True, flow_ok=True, conflict=False)
    return journal, dict(day=DAY, version=batch['version'], quotes={CODE:quote}), clock


def _tick(j, bid=1201, ask=1202):
    j.now += timedelta(seconds=1)
    return dict(code=CODE, asof=j.now.isoformat(), bid=bid, bid_qty=100, ask=ask, ask_qty=100)


@pytest.mark.parametrize('issue', ['none','partial','stale','no_flow','repeated','duplicate','missing','status',
                                   'mismatch','withdraw','lost_flow','crossed','limit','late'])
def test_sina_watch_cli(market, monkeypatch, capsys, issue):
    from ashare import link_quotes
    j, request, clock = market
    class Clock:
        now = staticmethod(lambda tz: clock[0])
        fromisoformat = staticmethod(type(j.now).fromisoformat)
    monkeypatch.setattr(trading, 'datetime', Clock)
    packet = dict(day=DAY, version=request['version'], watch=[CODE], flows={CODE:dict(asof=j.now.isoformat(),ok=True)})
    if issue == 'no_flow':
        packet['flows'] = {}
    calls = []
    def get(provider, url):
        calls.append((provider,url))
        assert (provider,url) == ('sina', 'https://hq.sinajs.cn/list='+CODE)
        at = clock[0]
        if issue == 'stale':
            at -= timedelta(seconds=61)
        if issue == 'repeated':
            at = j.now
        if issue == 'late' and len(calls) > 1:
            clock[0] += timedelta(minutes=2)
        v = ['甲股','12.000','12.000','12.010','12.100','11.500','12.000','12.020','100000','1201000',
             '1300','12.000'] + ['0']*8 + ['237','12.020'] + ['0']*8 + [str(at.date()),at.strftime('%H:%M:%S'),'00','']
        if issue == 'crossed':
            v[6] = v[11] = '12.030'
        if issue == 'status':
            v[32] = '03'
        if issue == 'mismatch':
            v[3] = '12.040'
        if len(calls) > 1:
            if issue == 'partial':
                v[20] = '37'
            if issue == 'withdraw':
                v[7] = v[21] = '12.030'
            if issue == 'limit':
                v[7] = v[21] = v[20] = '0'
        text = 'var hq_str_'+CODE+'="'+','.join(v)+'";'
        return type('Reply',(),{'content':text.encode('gbk')*(0 if issue=='missing' else 2 if issue=='duplicate' else 1)})
    monkeypatch.setattr(link_quotes,'_get',get)
    path = save(j.root/'watch.json',packet)
    args = ['manage',str(path),'--sina','--submit-shadow']
    invalid = issue in ('stale','duplicate','missing','status','crossed')
    assert trading.main(args) == int(invalid)
    state = trading.Journal(j.root,clock[0]).state
    if invalid or issue in ('no_flow','mismatch'):
        assert state['order'] is None and not state['plan']
        return
    assert state['order']['status'] == 'submitted'
    clock[0] += timedelta(seconds=1)
    if issue == 'lost_flow':
        save(path,dict(packet,flows={}))
    assert trading.main(args) == 0 and len(calls) == 2
    order = trading.Journal(j.root,clock[0]).state['order']
    expected = {'none':('filled',200),'partial':('partial',37),'repeated':('submitted',0),'late':('expired',0)}
    assert (order['status'],order['filled']) == expected.get(issue,('cancelled',0))
    assert CODE not in capsys.readouterr().out


@pytest.mark.parametrize('change', ['pause', 'freeze', 'permission', 'broken', 'normal'])
def test_stream_reloads_state_and_odd_lot_exit(market, monkeypatch, capsys, change):
    j, request, clock = market
    class Clock:
        now = staticmethod(lambda tz: clock[0])
        fromisoformat = staticmethod(type(j.now).fromisoformat)
    monkeypatch.setattr(trading, 'datetime', Clock)
    snapshot = save(j.root/'batch.json',readback(clock[0]))
    class Frames:
        def isatty(self):
            return False

        def __iter__(self):
            yield json.dumps(dict(request=request, tick=None))
            clock[0] += timedelta(seconds=1)
            if change == 'pause':
                trading.Journal(j.root,clock[0]).record('手动暂停', paused=True, plan=None)
            batch = readback(clock[0])
            if change == 'freeze':
                batch['cash']['rows'][0]['available'] = 0
            if change == 'permission':
                batch['cash']['rows'][0]['permissions'] = []
            save(snapshot,batch)
            if change == 'broken':
                yield '{"tick":null,"tick":null,"request":null}'
            tick = dict(code=CODE,asof=clock[0].isoformat(),bid=1201,bid_qty=100,ask=1202,ask_qty=37)
            yield json.dumps(dict(request=None, tick=tick))
    monkeypatch.setattr(trading.sys,'stdin',Frames())
    args = ['manage','-','--readback',str(snapshot),'--submit-shadow']
    assert trading.main(args) == int(change == 'broken')
    output = capsys.readouterr().out
    assert 'acct-' not in output and CODE not in output
    j = trading.Journal(j.root,clock[0])
    if change == 'broken':
        assert j.state['order']['status'] == 'submitted' and j.state['shadow']['reserved'] > 0
        return
    assert [json.loads(s)['frame'] for s in output.splitlines()] == [1,2]
    if change != 'normal':
        assert j.state['order']['status'] == 'cancelled' and j.state['order']['filled'] == 0
        return
    assert j.state['order']['filled'] == 37
    j.match(_tick(j),cancel=True)
    request['quotes'][CODE].update(last=1150)
    assert 'T+1' in trade_cycle.manage(j,dict(request=request,tick=None),submit=True)
    j = _sync(j.root,j.now+timedelta(days=3))
    request['quotes'][CODE].update(asof=j.now.isoformat())
    trade_cycle.manage(j,dict(request=request,tick=None),submit=True)
    assert j.state['order']['qty'] == 37 and j.state['order']['side'] == 'sell'
    j.match(_tick(j,1150,1151))
    assert j.state['shadow']['qty'] == 0 and j.state['shadow']['cash'] == 997055


def test_manage_sync_failure_alert_and_restart(market, monkeypatch, capsys):
    from ashare import trade_notice
    j, request, clock = market
    class Clock:
        now = staticmethod(lambda tz: clock[0])
        fromisoformat = staticmethod(type(j.now).fromisoformat)
    monkeypatch.setattr(trading, 'datetime', Clock)
    notifications = []
    def notify(journal):
        notifications.append(list(journal.pending.values()))
        return dict(status='submitted', pending=len(journal.pending))
    monkeypatch.setattr(trade_notice, 'dispatch', notify)
    snapshot = j.root/'batch.json'
    frame = save(j.root/'frame.json',dict(request=request,tick=None))
    args = ['manage',str(frame),'--readback',str(snapshot),'--submit-shadow','--notify']
    broken = readback(j.now)
    broken['orders']['complete'] = False
    save(snapshot,broken)
    assert trading.main(args) == 1
    assert notifications[-1][-1] == '账户核对失败'
    assert not trading.Journal(j.root,j.now).state['order']
    clock[0] += timedelta(seconds=1)
    save(snapshot, readback(clock[0]))
    assert trading.main(args) == 0
    recovered = trading.Journal(j.root,clock[0])
    assert recovered.state['order']['status'] == 'submitted' and not recovered.state['sync_error']
    assert len(notifications) == 2 and len(recovered.pending) == len(notifications[-1])
    assert 'acct-SAMPLE' not in capsys.readouterr().out


def test_buy_partial_cancel_reboot_sell_feedback_and_ack(market, book, monkeypatch):
    j, request, clock = market
    frame = dict(request=request, tick=None)
    assert trade_cycle.readiness(j)['eligible'] == 1
    assert trade_cycle.manage(j, frame, submit=True) == '已进入影子回读'
    assert j.state['order']['qty'] == 200 and not j.state['order']['filled']
    frame['tick'] = _tick(j)
    clock[0] = j.now
    trade_cycle.manage(j, frame, submit=True)
    assert j.state['order']['status'] == 'partial' and j.state['shadow']['reserved'] >= 120200
    with pytest.raises(ValueError):
        j.match(frame['tick'])
    j.match(_tick(j), cancel=True)
    assert j.state['shadow']['cash'] == 879299 and j.state['shadow']['reserved'] == 0
    request['quotes'][CODE]['last'] = 1150
    assert 'T+1' in trade_cycle.manage(j, frame, submit=True)
    assert not trade_cycle._portfolio(j, request['quotes'])[0]['positions'][0]['sellable']
    j = _sync(j.root, j.now + timedelta(days=3))
    request['quotes'][CODE].update(asof=j.now.isoformat(), flow_ok=False)
    request.update(day=None, version=None)
    assert trade_cycle.manage(j, frame, submit=True) == '已进入影子回读'
    assert j.state['order']['side'] == 'sell' and j.state['order']['qty'] == 100
    j.match(_tick(j, 1150, 1151))
    assert j.state['shadow']['cash'] == 993740 and not j.state['shadow']['qty']
    assert not j.state['account']['positions'] and j.state['account']['cash'] == 1000000
    j = trading.Journal(j.root, j.now.replace(hour=15))
    assert '收盘' in trade_cycle.manage(j, frame)
    seq = j.seq
    trade_cycle.manage(j, frame)
    assert j.seq == seq
    result = trade_review.summarize(j)
    assert '-62.60 元' in result['scores']['影子卖出已实现盈亏']
    assert CODE not in json.dumps(result)
    report = evolution._inspect(book, j.now, '收盘')
    assert report['scores']['影子卖出已实现盈亏'] == result['scores']['影子卖出已实现盈亏']
    assert any(c['title'] == '影子卖出已实现亏损' for c in book.cases.values())
    assert '影子卖出' not in json.dumps(evo_research.packet(book), ensure_ascii=False)
    with monkeypatch.context() as m:
        class Clock:
            now = staticmethod(lambda tz: j.now)
            fromisoformat = staticmethod(type(j.now).fromisoformat)
        m.setattr(trading, 'datetime', Clock)
        assert trading.main(['ack',str(seq)]) == 0
        assert trading.main(['ack',str(seq)]) == 1
    assert seq not in trading.Journal(j.root, j.now).pending


@pytest.mark.parametrize('change', ['withdraw','slot','pause','strategy'])
def test_recheck_at_submit(market, setup, book, change):
    j, request, clock = market
    assert trade_cycle.cycle(j, request) == '已封存影子计划'
    clock[0] = j.now = j.now + timedelta(seconds=1)
    if change == 'withdraw':
        gate.record('plan', dict(setup[0], plans={}))
    elif change == 'slot':
        _slot(ask=12.03)
    elif change == 'strategy':
        gate.record('strategy', dict(id='test', name='测试策略', revision='v1', group='突破', status='paused', reason='停用'))
    else:
        evo_research.control(book,j.now,'pause',next(iter(book.versions)),'停用')
    with pytest.raises(ValueError, match='重新研究'):
        j.shadow()
    assert not j.state['order'] and not j.state['plan']


@pytest.mark.parametrize('change', ['ok','withdraw','timeout','pass','weaken'])
def test_ai_market_only_and_recheck(market, monkeypatch, setup, change):
    j, request, clock = market
    def ask(instruction, packet, **kwargs):
        assert set(packet) == {'day','version','target','candidates'}
        assert 'acct-' not in json.dumps(packet) and 'cash' not in json.dumps(packet)
        clock[0] += timedelta(seconds=121 if change == 'timeout' else 1)
        if change == 'withdraw':
            gate.record('plan', dict(setup[0],plans={}))
        if change == 'pass':
            return dict(code=None, stop=0, why='放弃', invalid='行情变化')
        return dict(code=CODE, stop=1100 if change=='weaken' else 1151, why='比较结果', invalid='破位')
    monkeypatch.setattr(ai_relay, 'ask', ask)
    if change == 'weaken':
        with pytest.raises(ValueError,match='保护价'):
            trade_cycle.cycle(j,request,ai=True,submit=True)
    else:
        trade_cycle.cycle(j,request,ai=True,submit=True)
    assert bool(j.state['order']) == (change == 'ok')
    assert not j.state['plan']


def test_conflict_requires_fresh_programmatic_receipt(market):
    j, request, _ = market
    trade_cycle.cycle(j,request,submit=True)
    j.match(_tick(j))
    row = {k:j.state['order'][k] for k in ('id','code','side','price','qty','status','filled','fills','asof')}
    with pytest.raises(ValueError):
        j.reconcile(report=dict(row,filled=0))
    assert j.state['report_error']
    assert '保留占用' in trade_cycle.manage(j, dict(request=request,tick=_tick(j)))
    row.update(asof=j.now.isoformat(),status='cancelled')
    j.reconcile(report=row)
    seq = j.seq
    j.reconcile(report=row)
    assert not j.state['report_error'] and j.seq == seq and j.state['shadow']['qty'] == 100


@pytest.mark.parametrize('change', ['withdraw','pause','policy','expire'])
def test_open_order_no_fill_after_withdrawal(market, setup, change):
    j, request, clock = market
    trade_cycle.cycle(j, request, submit=True)
    tick = _tick(j)
    clock[0] = j.now
    if change == 'withdraw':
        gate.record('plan', dict(setup[0],plans={}))
    elif change == 'pause':
        j.record('手动暂停', paused=True, plan=None)
    elif change == 'policy':
        save(j.root/'policy.json',dict(POLICY,max_order=0))
    if change == 'expire':
        j.now += timedelta(minutes=1)
        trade_cycle.manage(j,dict(request=None,tick=None))
        assert j.state['order']['status'] == 'expired'
    else:
        j.match(tick)
        assert j.state['order']['status'] == 'cancelled'
    assert not j.state['shadow']['reserved'] and not j.state['order']['filled']


def test_unrelated_control_and_expired_review(book, monkeypatch):
    v = _approved(book)
    report = book.reports[DAY]
    other = evolution._register(book,evo_trials.templates([])[1],report,'作者',NOW,[])
    _sync(paths.DATA/'trading',NOW)
    evo_research.control(book,NOW,'pause',other,'暂停其他策略')
    assert report['selected'] == [v['version']]
    from ashare import evo_market, evo_health
    monkeypatch.setattr(evo_market, 'analyze', lambda day: dict(day=day, tags=['普涨'], summary=[]))
    monkeypatch.setattr(evo_health, 'inspect_day', lambda day: {})
    report = evolution.refresh(book, NOW, '事件')
    assert report['selected'] == [v['version']]
    request = evo_research.packet(book,v['version'])
    evo_research._receive(book,NOW+timedelta(seconds=121),request,dict(passed=True,reason='通过'),'复核',True,[])
    assert report['blocked'] and not report['selected'] and '过期' in report['scores']['账户核对']


@pytest.mark.parametrize('change', ['weak', 'limit', 'missing', 'outflow', 'wrongday'])
def test_previous_close_exit_verified_again_at_submit(book, monkeypatch, change):
    import pandas as pd
    from ashare import bars
    monkeypatch.setattr(paths, 'BARS', paths.DATA/'bars.csv.gz')
    now = (NOW+timedelta(days=1)).replace(hour=10)
    j = trading.Journal(paths.DATA/'trading', now)
    held = dict(code=CODE, name='甲股', qty=200, sellable=200, cost=1000, mark=1000)
    account = dict(ACCOUNT, asof=now.isoformat(), positions=[held], equity=1200000)
    j.sync(ExportFileAdapter(save(j.root/'account.json',account)))
    save(j.root/'policy.json',POLICY)
    days = pd.bdate_range(end=DAY,periods=10).strftime('%Y-%m-%d')
    prices = pd.DataFrame(dict(date=days,code=CODE,open=10.,close=10.,high=10.,low=10.,preclose=10.,
                               volume=1000,amount=100000,adj=1.))
    if change == 'weak':
        prices.loc[9,['close','low','high','volume']] = [9.9,9.8,10.4,3000]
    if change == 'limit':
        prices.loc[9,['close','high']] = [11,11]
    bars.save(prices)
    folder = paths.DAILY/DAY
    save(folder/'summary.json',dict(day=DAY))
    if change != 'missing':
        (folder/'source.txt').write_text('东财',encoding='utf8')
    prices.tail(1).assign(name='甲股',trade_date=DAY,net_main=-1000).to_csv(folder/'market.csv', index=False)
    prev = int(round(prices.close.iloc[-1]*100))
    quote = dict(code=CODE, name='甲股', asof=now.isoformat(), prev=prev, last=prev,
                 tradable=True, flow_ok=True, conflict=False)
    if change == 'wrongday':
        quote.update(prev=1001)
    request = dict(day=None, version=None, quotes={CODE:quote})
    trade_cycle.cycle(j, request)
    plan = j.state['plan']
    if change in ('limit','missing','wrongday'):
        assert not plan
        return
    assert plan['plan']['side'] == 'sell' and plan['plan']['qty'] == 100
    assert '主力净流出' in plan['decision']['evidence']
    if change == 'weak':
        assert all(k in plan['decision']['evidence'] for k in ('长上影','放量滞涨','破前低','破5日线'))
    (folder/'rebuild_snapshot.pending').touch()
    with pytest.raises(ValueError, match='重新研究'):
        j.shadow()
    assert not j.state['order']
