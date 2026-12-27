import hashlib
import json
from collections import Counter

import pandas as pd
import pytest

from ashare import __main__ as cli, paths, scorecard


def write(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False), encoding='utf-8')
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read(path):
    return json.loads(path.read_bytes())


def hashes(folder):
    return {p.relative_to(folder):hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.rglob('*') if p.is_file()}


S, T, U, V = '2026-12-14', '2026-12-15', '2026-12-16', '2026-12-17'
A, B, C, D, E, F = [f'sh60000{i}' for i in range(1, 7)]


def test_comparison_reads_only_named_accounts_in_cents(tmp_path, monkeypatch):
    from ashare import decision_sim, paper

    root = tmp_path/'data'
    for name, folder, day, value in [('A1', 'paper', S, 20001.10), ('A2', 'paper-a2', T, 19800.01)]:
        write(root/folder/'ledger.json', dict(account=dict(id=name, capital=20000), last_settled=day,
              days=[day], agent=dict(equity=[value])))
    write(root/'paper/corrections.csv', f'day,now\n{S},20001.21\n{S},20001.22\n')
    d1 = root/'decision/D1'
    write(d1/'plans'/f'{U}.json', dict(day=T, target=U, version=2, sealed=T+'T20:50+08:00', rows=[]))
    write(d1/'book'/f'{U}.json', dict(day=U, account=dict(cash=2020000, positions={}),
          equity=2020000, realized=20000, trades=[], planned=True))
    before = hashes(root)
    monkeypatch.setattr(paths, 'DATA', tmp_path/'other')
    monkeypatch.setattr(paths, 'PAPER', tmp_path/'other/paper')
    for mod, name in [(paper, 'settle'), (paper, 'order'), (paper, 'simulate'), (decision_sim, 'report'),
                      (decision_sim, '_ledger'), (decision_sim, '_execute')]:
        monkeypatch.setattr(mod, name, lambda *a, **kw: pytest.fail('只读对照不得重演'))
    original = type(root).open

    def check_open(path, mode='r', *args, **kwargs):
        assert path.relative_to(root) in before and mode in ('r', 'rb')
        return original(path, mode, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(type(root), 'open', check_open)
        rows = scorecard.comparison_accounts(root)
    assert hashes(root) == before
    assert rows == [dict(account=name, day=day, equity=equity, total_return=rate, status='已结算', reason='')
                    for name, day, equity, rate in [('A1', S, 2000122, .000061), ('A2', T, 1980001, -.0099995),
                                                     ('D1', U, 2020000, .01)]]


def test_comparison_gaps_do_not_reuse_previous_equity(tmp_path, monkeypatch):
    from datetime import datetime

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromisoformat(U+'T15:00+08:00').astimezone(tz)

    monkeypatch.setattr(scorecard, 'datetime', Clock)
    root = tmp_path/'missing'
    assert all(r['equity'] is r['day'] is r['total_return'] is None and r['reason']
               for r in scorecard.comparison_accounts(root))
    assert not root.exists()
    write(root/'paper/ledger.json', '{')
    write(root/'paper-a2/ledger.json', dict(account=dict(id='A2', capital=20000), days=[S], agent=dict(equity=[20000])))
    d1 = root/'decision/D1'
    page = d1/'book'/f'{U}.json'
    book = dict(day=U, account=dict(cash=2000000, positions={}), equity=2000000, realized=0, trades=[])
    write(page, book)
    write(d1/'plans'/f'{V}.json', dict(day=U, target=V, version=2, sealed=U+'T20:50+08:00', rows=[]))
    a1, a2, current = scorecard.comparison_accounts(root)
    assert a1['equity'] is None and '格式' in a1['reason']
    assert a2['total_return'] == current['total_return'] == 0 and current['day'] == U
    for change, reason in [({'paused': T}, '停采'), ({'equity': None}, '估值'), ({'planned': True}, '缺原封存预案')]:
        write(page, book | change)
        d = scorecard.comparison_accounts(root)[2]
        assert d['day'] == U and d['equity'] is d['total_return'] is None and reason in d['reason']
    write(page, book)
    write(d1/'plans'/f'{T}.json', dict(day=S, target=T, version=2, sealed=S+'T20:50+08:00', rows=[]))
    assert scorecard.comparison_accounts(root)[2] == dict(account='D1', day=T, equity=None, total_return=None,
                                                         status='未结算', reason='到期预案缺账页')


def paper_order(root, day, top, buys):
    pack = root/'inputs'/day
    files = {name:write(pack/name, text) for name, text in [
        ('picks.csv', 'code,list\n'+''.join(f'{code},first\n' for code in [A,B,C,D,E,F])),
        ('复盘.md', '复盘'), ('state.json', {}), ('holdings.csv', 'code\n')]}
    manifest = write(pack/'manifest.json', dict(files=files))
    order = dict(signal_day=day, action='trade' if buys else 'none', top5=top,
                 buys=[dict(code=code, shares=100) for code in buys])
    draft = write(root/'drafts'/f'{day}.json', '  '+json.dumps(order)+'\n')
    write(root/'orders'/f'{day}.json', dict(order=order, inputs_sha256=manifest, order_sha256=draft,
                                          received_at=day+'T18:00:00+08:00'))
    write(root/'orders'/f'{day}.receipt.json', dict(pushed=True, commit='abc', local_time=day+'T18:05:00+08:00'))


@pytest.fixture
def sample(tmp_path, monkeypatch):
    root = tmp_path/'state'/'data'
    monkeypatch.setattr(paths, 'DATA', root)
    monkeypatch.setattr(paths, 'DAILY', root/'daily')
    write(root.parent/'handover.json', dict(paused_sessions=[U]))
    write(root/'frozen_track.csv', 'date,side,status\n2026-12-14,calendar,已观察\n')
    write(root/'info.csv', 'code,name\n'+''.join(f'{c},测试\n' for c in [A,B,C,D,E,F]))
    rows = []
    # A 次日 100 开，之后 105 收；B 次日开盘涨停；C 次日缺档；其余横盘。
    for code in [A,B,C,D,E,F]:
        for day in pd.bdate_range(end=V, periods=35).strftime('%Y-%m-%d'):
            if code == C and day == T:
                continue
            op = 110 if code == B and day == T else 100
            close = 105 if code == A and day == U else 100
            rows.append(dict(code=code, date=day, open=op, close=close, high=max(op,close), low=100,
                             volume=10, preclose=100, adj=1))
    pd.DataFrame(rows).to_csv(root/'bars.csv.gz', index=False)
    for folder in ['paper', 'paper-a2']:
        p = root/folder
        first = folder == 'paper'
        write(p/'account.json', dict(start=S, capital=20000, created_at=S+'T18:00+08:00', version=2))
        trades = []
        if first:
            for i, (code, buy, sell, pnl, flags) in enumerate([
                    (A, 34.73, 36.44, 159.11, []), (B, None, None, None, []),
                    (D, 100, 100, -11.89, ['除权，按昨收折算']), (E, 100, None, None, [])]):
                trades.append(dict(code=code, leg_id=f'{S}:{i}', target_day=T, shares=100,
                                   buy_price=buy, sell_price=sell, buy_fee=5.03 if buy else None,
                                   sell_fee=6.86 if sell else None, sell_day=U if sell else None,
                                   status='买到' if buy else '没买到：开盘涨停', sell_reason='到期', flags=flags, pnl=pnl))
        paper_order(p, S, [A,B,C] if first else [A], [A,B,D,E] if first else [])
        if first:
            paper_order(p, V, [F], [])
        write(p/'ledger.json', dict(days=[T,U,V], orders=[], missed=[S], agent=dict(trades=trades,
              equity=[20000,20000,20100], positions=[dict(code=E, last_close=99)] if first else [])))
        write(p/'settled.csv', f'day,equity\n{T},20000\n{U},20000\n{V},20100\n')
        write(p/'corrections.csv', f'day,now\n{U},17000\n{U},19000\n')
    for day, target, action, price in [(S,T,'建仓',10000), (T,U,'清仓',None), (U,V,'清仓',None)]:
        d = root/'decision/D1'
        leg = dict(code=A, action=action, qty=100)
        write(d/'plans'/f'{target}.json', dict(day=day, target=target, version=1, sealed=day+'T20:00', rows=[leg]))
        trade = dict(leg, fee=0, opening=9500, reason='开盘跌停')
        if price:
            trade.update(price=price, fee=500, reason='')
        write(d/'book'/f'{target}.json', dict(day=target, account=dict(positions={A:dict(mark=9900)}),
              paused=T if target == U else None, equity=1999500, trades=[trade]))
    items = [dict(code=c, lists=['ladder' if c==C else 'first']) for c in [A,B,C,D,E,F]]
    write(root/'recs'/f'{S}.json', dict(day=S, target=T, forward=True, made=T+' 09:14', items=items))
    file = root/'daily'/S/'picks.csv'
    digest = write(file, f'code,list\n{A},first\n')
    write(root/'backup-receipts'/f'{S}.json', dict(day=S, at=S+'T20:00', files={f'daily/{S}/picks.csv':digest}, pushed=True))
    write(root/'ai-runs'/V/'picks.json', dict(at=V+'T18:00', packet=dict(date=V,chosen=[]),rule=dict(version=1)))
    return root


def test_cli_reproducible_read_only_ledger_and_pairs(sample, tmp_path):
    before = hashes(sample.parent)
    for out in (tmp_path/'one', tmp_path/'two'):
        assert cli.main(['scorecard','--out',str(out)]) == 0
    assert hashes(tmp_path/'one') == hashes(tmp_path/'two')
    assert hashes(sample.parent) == before
    d = read(out/'scorecard.json')
    assert d['issues'] == [] and d['cost'] == .003 and d['stress_cost'] == .007
    assert d['inputs']['../handover.json'] == before[(sample.parent/'handover.json').relative_to(sample.parent)]
    a, b, c, e = [r for r in d['trades'] if r['source']=='A1']
    assert (a['evidence'], a['status'], a['original'], a['net'], a['stress']) == ('external','成交',.045747,.046237,.042237)
    assert (b['status'], b['net']) == ('买不进', None)
    assert c['return_reason'] == '除权待核' and c['net'] is c['stress'] is None and c['original'] == -.001188
    assert (e['status'], e['mark'], e['net']) == ('未结算',99,None)
    acct = d['accounts']['A1']
    assert (acct['filled'], acct['held'], acct['equity'], acct['cumulative'], acct['max_drawdown']) == (3,1,20100,.005,-.05)
    assert acct['curve'][U] == 19000 and U not in d['accounts']['D1']['curve']
    assert [(r['status'],r['reason']) for r in d['trades'] if r['source']=='D1'] == [
        ('未结算','在持'), ('缺数','停采，指令作废'), ('卖不出','开盘跌停')]
    assert d['accounts']['D1']['filled'] == 1 and d['accounts']['D1']['equity'] == 19995
    assert [r['status'] for r in d['nights'] if r['source']=='A1'] == ['有单','缺单','停采','主动空仓']
    assert d['nights'][-1]['status'] == '主动空仓'
    assert [(r['code'],r['status'],r['net']) for r in d['picks'] if r['source']=='A1'] == [
        (A,'成交',.047), (B,'买不进',None), (C,'缺数',None), (F,'未结算',None)]
    assert d['picks'][2]['reason'] == '次日没有该股行情'
    pairs = {(p['source'],p['signal_day'],p['control']): p for p in d['pairs']}
    p = pairs['A1',S,'主板随机']
    # 1 / 6 缺数，即使没有尚在持有的股票，主板随机也要等。
    assert p['left']['mean'] == .047 and p['right']['mean'] is p['diff'] is None
    assert p['status'] == p['right']['status'] == '未结算' and p['right']['provisional'] == 0
    assert p['partial'] and not p['complete'] and p['right']['missing'] == [C]
    same = pairs['A1',S,'同批候选']
    assert same['right']['mean'] == .0095 and same['diff'] == .0375 and same['partial'] and not same['complete']
    latest = pairs['A1',V,'主板随机']['right']
    assert latest['counts'] == {'未结算':6} and latest['mean'] is None and not latest['marks']
    assert pairs['A1',V,'规则名单']['status'] == '没有事前对照'
    p = pairs['A2',S,'规则名单']
    assert [r['code'] for r in p['right']['seats']] == [A,B,D,E,F] and p['complete']
    assert d['answers'][1]['results'][1]['conclusion'] == '不能判断（已有 1 / 20 批）'
    attr = d['attribution']['detail'][0]
    assert attr['selection'] is attr['random'] is None and attr['reason'] == '主板随机：未结算' and attr['x'] == 105
    assert d['attribution']['missed'][0]['code'] == B
    md = (out/'成绩单.md').read_text(encoding='utf-8')
    assert '+4.57%|+4.62%|+4.22%' in md and all(a['text'] in md for a in d['answers'])
    assert all(a['text'].startswith('A1 不能判断（已有 ') for a in d['answers'])


@pytest.mark.parametrize('stamp', ['09:15', '09:16'])
def test_late_hash_failures_and_review_only(sample, stamp):
    path = sample/'recs'/f'{S}.json'
    write(path, dict(read(path), made=T+' '+stamp))
    write(sample/'paper'/'inputs'/S/'复盘.md', '已变')
    write(sample/'paper-a2'/'drafts'/f'{S}.json', '{}')
    write(sample/'daily'/S/'picks.csv', f'code,list\n{B},ladder\n')
    write(sample/'ai-runs'/T/'picks.json', dict(at=T+'T18:00', packet=dict(date=T, chosen=[F]),
                                              rule=dict(version=1), sha256='wrong'))
    assert scorecard.run() == 0
    d = read(sample/'scorecard/scorecard.json')
    rows = [p for p in d['picks'] if p['source']!='D1' and p['signal_day']!=V]
    assert all(not p['eligible'] and p['evidence']=='none' for p in rows)
    assert len({p['source'] for p in rows}) == 5
    assert not [p for p in d['pairs'] if p['signal_day']==S and p['source']!='D1']
    assert not d['attribution']['detail']


def test_missing_draft_no_receipt_and_unopened(sample):
    (sample/'paper'/'drafts'/f'{S}.json').unlink()
    (sample/'backup-receipts'/f'{S}.json').unlink()
    config = sample/'paper-a2'/'account.json'
    write(config, dict(read(config), start='2026-12-10', created_at='2026-12-11T19:01'))
    (sample.parent/'handover.json').replace(sample.parent.parent/'handover.json')
    assert scorecard.run() == 0
    d = read(sample/'scorecard/scorecard.json')
    assert '../../handover.json' in d['inputs']
    assert d['trades'][0]['eligible'] and '草稿未留存，未核' in d['trades'][0]['proof']
    assert Counter(r['status'] for r in d['nights'] if r['source']=='A2')['未开户'] == 2
    pick = next(p for p in d['picks'] if p['source']=='四榜')
    assert '本机备份仓库另有提交凭据，未纳入' in pick['proof'] and not pick['eligible']
    review = (sample/'scorecard/成绩单.md').read_text(encoding='utf-8').split('### 只供回看')[1]
    assert f'四榜 {S}：1 只，没有备份回执' in review and A not in review and '|' not in review


@pytest.mark.parametrize('size,expected,selection', [(201,-.001693,.048693), (200,-.001687,.048687), (199,None,None)])
def test_random_one_percent_only(sample, size, expected, selection):
    # 1 只缺数、1 只开盘涨停、1 只两天连板仍未卖。其余仅 A 涨 5%，F 暂计涨 21%。
    # 201 只时 199 只计收益；200 只时 198 只计收益；199 只时超出 1%。
    path = sample/'bars.csv.gz'
    bars = pd.read_csv(path)
    bars.loc[(bars.code==F) & (bars.date==U), ['high','close']] = 110
    bars.loc[(bars.code==F) & (bars.date==V), ['preclose','open','low','high','close']] = [110,110,110,121,121]
    extra = [f'sh600{i:03}' for i in range(7,size+1)]
    flat = bars[bars.code==D]
    pd.concat([bars, *(flat.assign(code=c) for c in extra)]).to_csv(path, index=False)
    with (sample/'info.csv').open('a', encoding='utf-8') as info:
        info.writelines(f'{c},测试\n' for c in extra)
    # 四榜也只有一只未结算，比例低于 1%，但名单一方不能暂计。
    digest = write(sample/'daily'/S/'picks.csv', 'code,list\n'+''.join(f'{c},first\n' for c in [F,*extra]))
    proof = sample/'backup-receipts'/f'{S}.json'
    write(proof, dict(read(proof), files={f'daily/{S}/picks.csv':digest}))
    assert scorecard.run() == 0
    d = read(sample/'scorecard/scorecard.json')
    pairs = {(p['source'],p['control']):p for p in d['pairs'] if p['signal_day']==S}
    p = pairs['A2','主板随机']
    market = p['right']
    assert market['counts'] == {'未结算':1, '缺数':1, '买不进':1, '成交':size-3}
    assert market['missing'] == [C] and market['mean'] == expected
    attr = d['attribution']['detail'][0]
    assert attr['random'] == expected and attr['selection'] == selection
    assert pairs['四榜','主板随机']['left']['mean'] is None and pairs['四榜','主板随机']['status']=='未结算'
    assert pairs['A2','同批候选']['status'] == pairs['A2','规则名单']['status'] == '未结算'
    if expected is None:
        assert market['status']=='未结算' and not market['marks'] and market['provisional']==0
        assert not p['complete'] and p['diff'] is None
    else:
        assert market['status']=='到期' and market['provisional']==1 and not market['partial']
        assert market['marks']==[dict(code=F,date=V,close=121,opening=100)]
        assert p['complete'] and p['diff']==selection and p['end']==attr['end']==V
        assert '随机暂计 1 只，缺数 1 只' in (sample/'scorecard/成绩单.md').read_text(encoding='utf-8')


def test_market_mark_after_split_keeps_raw_quotes(sample):
    path = sample/'bars.csv.gz'
    bars = pd.read_csv(path, dtype={'high':float, 'close':float})
    bars.loc[(bars.code==F) & (bars.date==U), ['high','close']] = 110
    # 末日一拆二，复权后 121，原价 60.5；198 只有收益，其中 A +5%、F +21%，各扣 0.3%。
    bars.loc[(bars.code==F) & (bars.date==V), ['preclose','open','low','high','close','adj']] = [55,55,55,60.5,60.5,2]
    extra = [f'sh600{i:03}' for i in range(7,201)]
    flat = bars[bars.code==D]
    pd.concat([bars, *(flat.assign(code=c) for c in extra)]).to_csv(path, index=False)
    with (sample/'info.csv').open('a', encoding='utf-8') as info:
        info.writelines(f'{c},测试\n' for c in extra)
    assert scorecard.run() == 0
    d = read(sample/'scorecard/scorecard.json')
    market = next(p['right'] for p in d['pairs'] if p['signal_day']==S and p['control']=='主板随机')
    assert market['mean'] == -.001687
    assert market['marks'] == [dict(code=F,date=V,close=60.5,opening=100)]


def test_wait_for_last_control_stock(sample):
    path = sample/'bars.csv.gz'
    bars = pd.read_csv(path)
    bars.loc[(bars.code==F) & (bars.date==U), ['high','close']] = 110
    bars.loc[(bars.code==F) & (bars.date==V), ['preclose','open','low','high','close']] = [110,110,110,121,121]
    bars.to_csv(path, index=False)
    assert scorecard.run() == 0
    d = read(sample/'scorecard/scorecard.json')
    p = next(p for p in d['pairs'] if p['source']=='A2' and p['control']=='规则名单')
    assert p['left']['mean'] == .047 and p['right']['counts']['未结算'] == 1
    assert p['status']=='未结算' and p['diff'] is p['right']['mean'] is None
    assert d['answers'][1]['results'][1]['n'] == 0


def test_one_bad_source_and_missing_registration(sample):
    (sample.parent/'handover.json').unlink()
    write(sample/'paper/ledger.json', 'bad')
    assert cli.main(['scorecard']) == 2
    d = read(sample/'scorecard/scorecard.json')
    assert len(d['issues']) == 2 and 'handover.json' in d['issues'][0] and 'A1' in d['issues'][1]
    assert d['accounts']['D1']['filled'] == 1 and not any(r['status']=='停采' for r in d['nights'])


def test_realized_d1_sale_and_forward_evidence(sample):
    book = sample/'decision/D1/book'/f'{V}.json'
    d = read(book)
    d['account']['positions'] = {}
    d['trades'][0].update(price=9500, fee=600, realized=-51100, reason='')
    write(book, d)
    rec = sample/'recs'/f'{S}.json'
    write(rec, dict(read(rec), forward=False))
    proof = sample/'paper/orders'/f'{S}.receipt.json'
    write(proof, dict(read(proof), local_time=T+'T09:16+08:00'))
    assert scorecard.run() == 0
    report = read(sample/'scorecard/scorecard.json')
    sale = report['trades'][-1]
    assert (sale['status'], sale['pnl'], sale['original'], sale['net'], sale['stress']) == (
        '成交', -511, -.051074, -.053, -.057)
    assert report['trades'][0]['evidence'] == 'internal'
    assert all(r['status']=='没有事前对照' for r in report['pairs'] if r['control']=='规则名单')
    assert all(not r['eligible'] for r in report['picks'] if r['source']=='规则名单')


def test_hard_failures_do_not_publish(sample, monkeypatch, tmp_path):
    out = tmp_path/'out'
    for name in ('paper-a2','paper-x','decision','daily','recs','ai-runs','backup-receipts'):
        assert scorecard.run(sample/name/'out') == 1 and not (sample/name/'out').exists()
    ledger = sample/'paper/ledger.json'
    with monkeypatch.context() as mp:
        render = scorecard._markdown
        def change(d):
            ledger.write_bytes(ledger.read_bytes()+b' ')
            return render(d)
        mp.setattr(scorecard, '_markdown', change)
        assert scorecard.run(out) == 1 and not out.exists()
    with monkeypatch.context() as mp:
        # 此处要有已到期的主板随机，才会执行归因等式核对。
        write(sample/'info.csv', 'code,name\n'+''.join(f'{c},测试\n' for c in [A,B,D,E,F]))
        real = scorecard._returns
        def wrong(*args):
            rec = real(*args)
            if rec['net'] is not None:
                rec['net'] = .25
            return rec
        mp.setattr(scorecard, '_returns', wrong)
        assert scorecard.run(out) == 1 and not out.exists()
    with monkeypatch.context() as mp:
        text = iter(['甲','乙'])
        mp.setattr(scorecard, '_markdown', lambda d:next(text))
        assert scorecard.run(out) == 1 and not list(out.iterdir())


def test_twenty_complete_batches_and_overlap():
    rows = [dict(complete=True, diff=.01, target_day=i, end=i+1) for i in range(20)]
    assert scorecard._verdict(rows[:-1])['interval'] is None
    assert scorecard._verdict(rows[:-1])['warning'] == ''
    result = scorecard._verdict(rows)
    assert result['conclusion']=='好过' and result['warning']=='批次有重叠，区间偏窄'
    assert scorecard._verdict([dict(r,diff=-.03) for r in rows])['conclusion']=='不如'
    assert scorecard._verdict([dict(r,diff=.01 if i%2 else -.01) for i,r in enumerate(rows)])['conclusion']=='看不出差别'
