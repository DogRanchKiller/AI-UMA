import json
from datetime import date

import pandas as pd

from ashare import brief, daily, paths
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
