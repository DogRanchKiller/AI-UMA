import json
from datetime import date

import pandas as pd
import pytest

from ashare import automation, brief, cloud, daily, local_backup, paths, sources
from test_live_phone import _run, node


DAY = '2026-12-04'
A, B, C = 'sh600001', 'sh600002', 'sz000001'


def page(day=DAY):
    report = dict(period='2026-09-30', published=DAY, profit=25000000, yoy=1.5)
    q = dict(name='甲', industry='银行', close=10, ma20=9, ma60=8, peer20=.1, r20=-1,
             earnings=report, valuation=dict(pe=16.8, peSource='腾讯'), candles=['不进简报'])
    stocks = {A:q, B:dict(q, name='乙', close=20, peer20=0, earnings=dict(report, published='2026-12-07')),
              C:dict(q, name='丙', close=9, industry='电力', valuation={}),
              'sh600005':dict(q, name='ST丁'), 'sz300001':q,
              'sh600007':dict(q, name='戊', ma20=None, valuation=dict(pe=-2)),
              'sh600008':dict(q, name='己', ma60=9, earnings=dict(report, yoy=0))}
    return '<script type="application/json" id="stock-data">' + json.dumps(dict(day=day, stocks=stocks)) + '</script>'


def test_brief_as_of_coverage_order_and_auction(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DAILY', tmp_path)
    picks = [dict(code=c, name=n, industry=i, close=v, list=k, boards=1) for c,n,i,v,k in
             [(C,'丙','电力',9,'first'),(B,'乙','银行',20,'ladder'),(A,'甲','银行',10,'first'),
              (C,'丙','电力',9,'pullback'),(C,'丙','电力',9,'breakout')]]
    target = tmp_path/'2026-12-07'
    daily._write_text('code,name,close,pct,amount\nsh600001,甲,10.5,5,200\nsh600002,乙,19,7,300\n'
                      'sz000001,丙,9,0,0\n', target/'auction.csv')
    (target/'auction_picks.csv').touch()
    b = brief.build(DAY, picks, {'zt':3}, page())
    assert b['target'] == target.name and b['auction'] == {A:5}
    assert b['cover'] == dict(total=5, trend=4, pe=4, reports=4, both=3)
    g = b['groups']
    assert [i['industry'] for i in g['short']] == ['银行','电力']
    assert [r['code'] for r in g['short'][0]['rows']] == [B,A]
    assert len(g['pull'][0]['rows']) == 1 and len(g['pull'][0]['rows'][0]['basis']) == 2
    for k in ('trend','value'):
        assert [r['code'] for i in g[k] for r in i['rows']] == [A]
    assert g['value'][0]['rows'][0]['basis'][0]['pe'] == 16.8
    assert '不进简报' not in json.dumps(b, ensure_ascii=False)
    for bad in (page('2026-12-03'), '', page()[:-13]):
        old = brief.build(DAY, picks, {}, bad)
        assert not old['cover']['total'] and old['poolMissing'] and not old['groups']['trend']
        assert not old['groups']['short'][0]['rows'][0]['detail']


def test_compare_deduplicates_changes_and_requires_adjacent_evidence(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DAILY', tmp_path)
    monkeypatch.setattr(paths, 'REPORTS', tmp_path/'pages')
    old = dict(day=DAY, zt=1, flow_total=7)
    now = dict(old, day='2026-12-07', previous_day=DAY)
    previous = [dict(code=A, name='甲', list='first'), dict(code=B, name='乙', list='breakout')]
    current = [dict(code=A, name='甲', list='ladder'), dict(code=C, name='丙', list='pullback'),
               dict(code=C, name='丙', list='breakout')]
    for s, pct, amount in [(old, 2, 2e8), (now, -1, 1e8)]:
        folder = paths.day_dir(s['day'])
        daily._write_text(f'code\n{A}\n', folder/'zt.csv')
        market = pd.DataFrame([dict(code=f'sh60000{i}', name='甲', volume=10, close=11, trade_date=s['day'],
                                    industry='银行' if i <= 6 else '电力', pct=10 if i == 1 else pct if i <= 6 else 1,
                                    amount=amount) for i in range(1, 8)])
        daily._write_csv(market, folder/'market.csv')
    daily._write_csv(pd.DataFrame(previous).assign(close=10, boards=1), paths.day_dir(DAY)/'picks.csv')
    universe = dict(day=DAY, lists=dict(first=[A], breakout=[B]))
    daily._write_text('<script type="application/json" id="universe">'+json.dumps(universe)+'</script>',
                      paths.REPORTS/f'{DAY}.html')
    result = brief.compare(now, old, current, daily._prior_picks(DAY), {})
    diff = result['changes']
    assert diff['added'] == [dict(code=C, name='丙', before=[], after=['pullback', 'breakout'])]
    assert diff['kept'] == [dict(code=A, name='甲', before=['first'], after=['ladder'])]
    assert [r['code'] for r in diff['exited']] == [B]
    bank = result['sectors']['银行']
    assert bank['stage'] == '同步走弱' and bank['before']['up'] == 5 and bank['after']['up'] == 0
    assert bank['after']['outside'] == 5 and bank['after']['amount'] == 6
    assert result['sectors']['电力']['stage'] == '待核'
    gap = brief.compare(dict(now, day='2026-12-08'), old, current, previous, {})
    assert not gap['previous'] and gap['changes'] is None
    daily._write_csv(pd.DataFrame(previous[:1]).assign(close=10, boards=1), paths.day_dir(DAY)/'picks.csv')
    assert daily._prior_picks(DAY) is None
    market.loc[1, 'amount'] = None
    daily._write_csv(market, folder/'market.csv')
    incomplete = brief.compare(now, old, current, None, {})
    assert incomplete['changes'] is None and incomplete['sectors']['银行']['stage'] == '待核'
    assert incomplete['sectors']['银行']['after']['amount'] is None
    missing = brief.compare(now, dict(old, pool_missing=['zt']), current, previous, {})
    assert missing['changes'] is None and missing['sectors']['银行']['before'] is None
    assert missing['sectors']['银行']['stage'] == '待核'


def test_funds_stop_at_missing_or_different_source_and_explain_splits(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DAILY', tmp_path)
    picks = [dict(code=c, name=n) for c,n in [(A,'甲'),(B,'乙'),(A,'甲')]]
    for day in ['2026-12-14', '2026-12-15', '2026-12-16']:
        folder = tmp_path/day
        folder.mkdir()
        summary = dict(day=day, flow_total=2, flow_source='新浪')
        (folder/'summary.json').write_text(json.dumps(summary))
        for prefix, amount, values in [('',100,[20,-10]),('midday_',80,[30,20])]:
            (folder/(prefix+'source.txt')).write_text(sources.SINA_SOURCE, encoding='utf8')
            pd.DataFrame(dict(code=[A,B], name=['甲','乙'], trade_date=day, pct=1, amount=amount,
                              net_main=values)).to_csv(folder/('midday.csv' if prefix else 'market.csv'),index=False)
    a,b = brief.funds(summary, picks)['rows']
    assert (a['am'], a['pm'], a['prior']) == (30, -10, [20,20])
    assert '超过午后成交额' in b['issue'] and 'pm' not in b
    (folder/'midday_source.txt').write_text('东财', encoding='utf8')
    prior = tmp_path/'2026-12-15'
    (prior/'source.txt').write_text('东财', encoding='utf8')
    (prior/'summary.json').write_text(json.dumps(dict(day=prior.name,flow_total=2)))
    result = brief.funds(summary,picks)
    assert '异源' in result['stop'] and all('异源' in r['issue'] and not r['prior'] for r in result['rows'])
    (prior/'market.csv').unlink()
    assert '缺收盘档' in brief.funds(summary,picks)['stop']
    (folder/'midday_source.txt').write_text(sources.SINA_SOURCE, encoding='utf8')
    (folder/'midday.sha256').write_text('wrong day')
    assert '午间档' in brief.funds(summary,picks)['rows'][0]['issue']


def test_after_close_records_use_trading_days_and_skip_gaps(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(paths, 'DAILY', tmp_path/'daily')
    for day, price in [(DAY, 10), ('2026-12-07', 11), ('2026-12-08', 9), ('2026-12-09', 10.5), ('2026-12-11', 11)]:
        b = brief.build(day, [], {}, page(day))
        market = pd.DataFrame([dict(code=A, close=price, preclose=10, volume=800)])
        brief.record(b, market, daily._write_text, date.fromisoformat(day))
        moves = json.loads((tmp_path/'brief'/f'{day}.json').read_bytes())['moves']
        if day == '2026-12-09':
            assert moves[DAY][A] == 3.95 and moves['2026-12-08'][A] == 5
    assert moves == {}


def test_reissue_audit_recovery_and_reject_unexpected_content(tmp_path, monkeypatch):
    root = tmp_path/'run'/'data'
    for key, path in dict(DATA=root, DAILY=root/'daily', REPORTS=root.parent/'reports', PAPER=root/'paper',
                          NOTES=root/'notes.json', SEED=root/'seed').items():
        monkeypatch.setattr(paths, key, path)
    day = date.fromisoformat(DAY)
    folder = paths.day_dir(day)
    market = pd.DataFrame([dict(code=A, name='甲', close=10, preclose=9, volume=800, trade_date=DAY)])
    daily._write_text(market.to_csv(index=False), folder/'market.csv')
    daily._write_text(json.dumps(dict(day=DAY,zt=3)), folder/'summary.json')
    daily._write_text('', paths.REPORTS/'最新.html')
    daily._write_text(page(), paths.REPORTS/'个股分析.html')
    path = root/'brief'/f'{DAY}.json'
    batch = brief.build(DAY, [], {'zt':3}, page())
    daily._write_text(f'<script id="page-data">{json.dumps(dict(day=DAY,brief=batch))}</script>', paths.REPORTS/'盘中.html')
    assert not automation._brief_check(DAY)[0]
    first = brief.build(DAY, [], {'zt':3}, page().replace('16.8', '-1'))
    brief.record(first, market, daily._write_text, day)
    assert not automation._brief_check(DAY)[0]
    brief.record(batch, market, daily._write_text, day)
    assert automation._brief_check(DAY)[0]
    raw = path.read_bytes()
    brief.record(batch, market, daily._write_text, day)
    assert path.read_bytes() == raw
    archive = brief.load(path)
    assert archive['groups']['value'] == [A] and [v['groups']['value'] for v in archive['previous']] == [[]]
    extra = path.with_name('personal.json')
    extra.touch()
    assert set(brief.archives()) == {path} and path in set(cloud._state_files(False))
    local_backup.save(DAY)
    dest = tmp_path/'recovered'
    local_backup.restore(DAY, dest)
    assert (dest/'data/brief'/path.name).read_bytes() == raw and not (dest/'data/brief'/extra.name).exists()
    path.unlink()
    with pytest.raises(ValueError, match='原档比上次少了'):
        local_backup.save(DAY)
    archive['previous'][0]['groups']['value'] = [A]
    path.write_text(json.dumps(archive))
    assert not automation._brief_check(DAY)[0]
    with pytest.raises(ValueError, match='摘要不符'):
        brief.record(batch, market, daily._write_text, day)
    path.write_text(json.dumps(dict(archive['previous'][0], journal=[])))
    with pytest.raises(ValueError, match='格式'):
        list(cloud._state_files(False))


SETUP = r'''
for (const id of ['brief-groups','brief','brief-alert','brief-more']) {
  $(id).querySelectorAll = () => []; $(id).querySelector = () => null; $(id).setAttribute = () => {};
}
const a = DATA.lists[0].code, b = DATA.lists[1].code;
const batch = {day:DATA.day, target:'2026-12-07', groups:{short:[{industry:'电力', rows:DATA.lists.map(r => ({...r,basis:[r],detail:true}))}]},
  cover:{total:2}, up:18, down:50, auction:{}, industries:{}, risks:{[b]:['乙',20,21]}};
S.data = {...DATA, brief:batch};
const lead = () => $('brief-lead').textContent, notice = () => $('brief-alert').innerHTML;
localStorage.setItem(ADV_KEY, JSON.stringify({[b]:{cost:12345}}));
const urls = []; wantBase = () => {};
async function feed(at, reply) {
  setClock('2026-12-07T'+at+':15'); get = async url => { urls.push(url); if (!reply) throw Error('网络'); return reply; };
  await run('quotes');
}
'''


@node
def test_sessions_real_script_no_stale_quotes_or_duplicate_risk(tmp_path):
    got = _run(tmp_path, SETUP + r'''
briefView(); const pre = [lead(), notice()];
await feed('09:25', qq(a,10.5,10,'20261207092508',300)+qq(b,20,20,'20261207092459',100));
const bid = lead();
await feed('09:31', qq(a,11,10,'20261207093109',400));
await feed('09:32', qq(a,10.8,10,'20261207093208',500));
briefView(); const move = [lead(),notice()];
setClock('2026-12-07T09:34:10'); briefView(); const stale = lead();
await feed('09:35', ''); const once = notice(); await feed('09:36', ''); const twice = notice();
setClock('2026-12-07T12:01:00'); briefView(); const lunch = lead();
setClock('2026-12-08T09:26:00'); briefView();
return {pre,bid,move,stale,once,twice,lunch,next:notice(),n:urls.length};
''')
    assert '等待' in got['pre'][0] and '持仓 · 乙' in got['pre'][1] and '12345' not in got['pre'][1]
    assert '竞价可比 1/2' in got['bid'] and '报价 1/2' in got['move'][0]
    assert got['move'][1].count('炸板') == 1 and '暂无有效实时报价' in got['stale']
    assert '连续取数失败' not in got['once'] and '连续取数失败' in got['twice']
    assert '午休' in got['lunch'] and '未更新' in got['next'] and '炸板' not in got['next'] and got['n'] == 5


@node
def test_online_brief_routing_market_turn_and_fallback(tmp_path):
    got = _run(tmp_path, SETUP + r'''
setClock('2026-12-07T10:02:05');
Object.assign(S.flow, {day:today(), at:Date.now(), rows:[{hm:'09:46',main:2*CFG.turn},{hm:'10:02',main:-CFG.turn}]});
briefView(); briefView();
const body = $('brief-groups').innerHTML, changes = notice();
$('view-f').dataset = {};
$('brief').click({target:{closest:s=>s==='[data-stock]'?{dataset:{stock:a}}:null}});
S.data = DATA; briefView();
return [body, changes, $('view-f').dataset.stock, $('brief').hidden, urls];
''', online=True)
    assert '#v=个股分析' in got[0] and '个股分析.html' not in got[0]
    assert got[1].count('转为净流出') == 1 and got[2:] == [A,True,[]]


@node
def test_industry_rotation_and_invalidated_conditions_only_once(tmp_path):
    got = _run(tmp_path, SETUP + r'''
const pools = S.pools;
batch.industries = {x:'家电',y:'家电',z:'银行',w:'银行'};
function snapshot(at, codes) {
  setClock('2026-12-07T'+at+':10');
  Object.assign(pools,{at:Date.now(), day:today(), data:{zt:codes.map(code=>({code})),zb:[],dt:[]}});
  remember('pools'); briefView();
}
snapshot('09:35',['x','y','z']); snapshot('09:40',['z','w','x','y']);
const tied = notice();
snapshot('09:46',['z','w','x']);
Object.assign(S.quotes, {at:Date.now(),day:today(),excluded:new Set([a])});
briefView();briefView();
const changed=notice();
setClock('2026-12-07T15:45:00');
S.data = {...DATA, day:today(), brief:{...batch,day:today(),target:'2026-12-08',risks:{}}};
briefView();return [tied,changed,notice(),$('brief-title').textContent];
''')
    assert '领先行业' not in got[0] and got[1].count('由家电变为银行') == 1
    assert got[1].count('不符合观察范围') == 1 and got[2:] == ['', '收盘简报']


@node
def test_reversal_repeat_delayed_pool_failure_and_recovery(tmp_path):
    got = _run(tmp_path, SETUP + r'''
const series = [];
for (const [i,price] of [11,10.8,11,10.8,10.7].entries()) {
  const time = '100'+i+'09';
  await feed('10:0'+i,qq(a,price,10,'20261207'+time,1000+i).replace('~'+price+'~'+price+'~'+price+'/','~11~'+price+'~'+price+'/'));
  if(i===2) Object.assign(S.pools,{day:today(),at:Date.now()-55000,data:{zt:[],dt:[],zb:[{code:a,name:'旧池'}]}});
  briefView();series.push(notice());
}
await feed('10:05',''); const gap=notice();
await feed('10:06',qq(a,11,10,'20261207100609',2000));
const recovered=notice();setClock('2026-12-07T10:08:00');briefView();
return {series,gap,recovered,stale:notice(),lead:lead()};
''')
    first, second, third, fourth, fifth = got['series']
    assert '炸板' not in first and '10:01 四榜 · A1 炸板' in second
    assert '10:02 四榜 · A1 回封' in third and '旧池' not in third
    assert '10:03 四榜 · A1 炸板（此前 10:01 炸板 → 10:02 回封）' in fourth and fourth == fifth
    assert '当前待核' in got['gap'] and '10:06 四榜 · A1 当前封板' in got['recovered']
    assert '当前待核' in got['stale'] and '2 只缺档' in got['lead']


@node
def test_device_ledger_partial_sale_conflict_and_private_coverage(tmp_path):
    got = _run(tmp_path, SETUP + r'''
const code='sz000009', key='ashare.decision.v1.journal', date='2026-12-03';
const rows=[{type:'入金',amount:20000,date},{type:'买入',code,qty:200,price:10,fee:1,date},
  {type:'卖出',code,qty:100,price:11,fee:1,date:DATA.day}];
localStorage.setItem(key,JSON.stringify(rows));batch.risks[code]=['账本股',10,12];
batch.groups.short[0].rows.push({code,name:'账本股',basis:[DATA.lists[0]],close:10});
await feed('10:01',qq(a,10,10,'20261207100108',500));
const open=[notice(),lead(),urls];
localStorage.setItem(ADV_KEY,JSON.stringify({[code]:{cost:12345}}));
localStorage.setItem(FOLLOW_KEY,JSON.stringify({watch:[code,code]}));briefView();const both=notice();
rows[2].qty=200;localStorage.setItem(key,JSON.stringify(rows));briefView();const closed=notice();
rows[2].date=date;localStorage.setItem(key,JSON.stringify(rows));briefView();const bad=notice();
localStorage.removeItem(ADV_KEY);localStorage.removeItem(FOLLOW_KEY);localStorage.setItem(key,'{');briefView();
return {open,both,closed,bad,broken:notice()};
''', online=True)
    alert, lead, urls = got['open']
    assert '持仓 · 账本股' in alert and '1 只持仓不在逐股报价范围' in alert
    assert '候选 3 只，逐股跟踪 2 只' in lead and '有效报价 1/2' in lead
    assert len(urls) == 1 and 'sz000009' not in urls[0] and '12345' not in str(got)
    assert got['both'].count('持仓 · 账本股') == 1
    assert '已清仓' in got['closed'] and '持仓 · 账本股' not in got['closed']
    assert '账本无法核验' in got['bad'] and '账本无法核验' in got['broken']


@node
def test_failed_original_plan_not_repeated_or_inferred_from_stale_price(tmp_path):
    got = _run(tmp_path, SETUP + r'''
S.data.planReview={day:batch.day,target:batch.target,rows:{[a]:{pre:10,prevLow:9.8,up:11}},
 auto:{plans:{[a]:{trigger:'open',giveup:'prevlow'}}}};
await feed('10:00',qq(a,9.7,10,'20261207095800',500));const stale=notice();
await feed('10:01',qq(a,9.7,10,'20261207100108',600));
await feed('10:02',qq(a,9.6,10,'20261207100208',700));return [stale,notice()];
''', online=True)
    assert '预案失效' not in got[0] and got[1].count('自动预案失效') == 1
    assert '10:01 四榜' in got[1] and '跌破前低 9.80' in got[1]


@node
def test_replay_keeps_observed_events_separate_from_live_and_marks_stale_flow(tmp_path):
    got = _run(tmp_path, SETUP + r'''
setClock('2026-12-07T10:02:05');
Object.assign(S.flow,{day:today(),at:Date.now(),rows:[{hm:'09:59',main:2*CFG.turn},{hm:'10:02',main:-CFG.turn}]});
briefView();briefView();setClock('2026-12-07T10:06:05');briefView();const late=notice();
const read=()=>{const reader=briefReview(()=>{});reader.local(today(),false);return $('replay-local').innerHTML};
const saved=read();localStorage.setItem('ashare.brief.events.v1','{');const broken=read();
return [late,saved,broken,localStorage.getItem('ashare.brief.events.v1')];
''', online=True)
    assert '当前待核' in got[0] and got[1].count('转为净流出') == 1 and '12345' not in got[1]
    assert '无法读取' in got[2] and got[3] == '{'


@node
def test_personal_center_joins_sources_without_extending_quote_or_handoff_scope(tmp_path):
    got = _run(tmp_path, SETUP + r'''
const c='sz000009', d='sh600003', date=DATA.day;
Object.assign($('watch-plans'), {querySelectorAll:()=>[], contains:()=>false});
batch.names={[a]:'甲',[b]:'乙',[c]:'丙',[d]:'丁'};
S.data.planReview={day:date,target:batch.target,id:'old',auto:{plans:{}},rows:{}};
localStorage.setItem('ashare-picks:'+date,JSON.stringify({picks:[b,b],locks:[{id:'old',at:date+'T16:00:00+08:00',codes:[b]}]}));
const plan={id:'1',code:d,asof:date,day:date,due:date,method:'波段趋势',state:'观察中',reason:'私人原因',counter:'私人反证'};
const k='ashare.decision.v1.plans';
localStorage.setItem(k,JSON.stringify([{...plan,code:a},{...plan,code:a,id:'2',state:'已结束'},{...plan,id:'3'}]));
localStorage.setItem('ashare.decision.v1.journal',JSON.stringify([{type:'入金',amount:18000,date},
 ...[b,c].map(code=>({type:'买入',date,code,qty:100,price:10,fee:1}))]));
localStorage.setItem(FOLLOW_KEY,JSON.stringify({watch:[b,b]}));
window.addEventListener=(k,cb)=>window[k]=cb;S.watch.start();
await feed('10:01',qq(a,10,10,'20261207100108',500));
const result=[$('mine-title').textContent,$('mine-list').innerHTML,S.watch.codes,urls];
localStorage.setItem(k,'{');window.storage({key:k});
return [...result,notice(),$('mine-title').textContent];
''')
    title, html, handoff, urls, broken, after = got
    assert '3 只' in title and '1 只待复核' in title
    assert html.count('data-stock="sh600002"') == 1 and '账本持仓 · 手动标持仓 · 关注 · 已选 · 事前锁定' in html
    assert '波段趋势' in html and '私人' not in html and '已结束' not in html
    assert handoff == [B] and len(urls) == 1 and all(c not in urls[0] for c in ('sz000009','sh600003'))
    assert '研究计划读取不完整' in broken and '账本无法核验' not in broken and '2 只' in after
