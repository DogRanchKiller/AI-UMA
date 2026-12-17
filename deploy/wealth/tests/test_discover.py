import json
import shutil
import subprocess
from datetime import date

import pandas as pd
import pytest

from ashare import __main__ as cli
from ashare import assets, bars, daily, discover, live, paths, sources, web_discover, web_stock
from helpers import make_bars, trading_days


@pytest.fixture
def archive(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(paths, 'DAILY', tmp_path / 'daily')
    monkeypatch.setattr(paths, 'REPORTS', tmp_path / 'reports')
    monkeypatch.setattr(daily, 'INFO', tmp_path / 'info.csv')
    days = trading_days(7)
    codes = ['sh600001', 'sh600002', 'sz000001', 'sz000002']
    info = pd.DataFrame({'code': codes, 'name': ['甲', '乙', '丙', '丁'], 'industry': ['电力'] * 4})
    info.to_csv(daily.INFO, index=False)
    a = make_bars(codes[0], [10, 10.1, 10.2, 10.3, 10.4, 5.46, 5.5], days=days)
    a.loc[5:, 'adj'] = 2.
    a.loc[5, 'preclose'] = 5.2
    b = make_bars(codes[1], [10, 10.1, 10.2, 10.3, 10.4, 10.3, 10.2], days=days)
    c = make_bars(codes[2], [10, 10.1, 10.2, 10.3, 10.2, 10.3, 10.4], days=days)
    d = make_bars(codes[3], [10, 10.1, 10.2, 10.3, 10.4, 10.6], days=days[:5] + days[6:])
    frame = pd.concat([a, b, c, d], ignore_index=True)
    frame.loc[frame.date == days[0], 'preclose'] = 9.9
    bars.save(frame, tmp_path / 'bars.csv.gz')
    for i, day in enumerate(days):
        folder = paths.day_dir(day)
        folder.mkdir(parents=True)
        snap = frame[frame.date == day].merge(info, on='code')
        snap['trade_date'] = day
        snap['pct'] = ((snap.close / snap.preclose - 1) * 100).round(2)
        snap['net_main'] = 0
        snap['vol_ratio'] = 1.6
        snap.loc[snap.code == codes[0], 'industry'] = None
        snap.loc[snap.code == codes[1], 'net_main'] = None
        snap.to_csv(folder / 'market.csv', index=False)
        (folder / 'source.txt').write_text('东财', encoding='utf-8')
        (folder / 'summary.json').write_text(json.dumps(dict(day=day, zt=0)), encoding='utf-8')
        (folder / 'zt.csv').write_text('code\n', encoding='utf-8')
        (folder / 'zt.empty').touch()
        pick = 'breakout,sh600002\n' if i == 2 else 'pullback,sh600001\n' if i == 5 else ''
        (folder / 'picks.csv').write_text('list,code\n' + pick, encoding='utf-8')
    return days, info


def test_snapshot_scope_and_unconfirmed_sources(archive):
    days, info = archive
    folder = paths.day_dir(days[4])
    (folder / 'source.txt').write_text(sources.SINA_SOURCE, encoding='utf-8')
    (folder / 'zt.empty').unlink()
    x = pd.read_csv(folder / 'market.csv')
    others = x.assign(code=['sz300001', 'sh600005', 'sh600006', 'sh600007'], name=['创业板', 'ST乙', '丙', '丁'])
    others.loc[2, 'trade_date'] = days[3]
    others.loc[3, 'volume'] = 0
    pd.concat([x, others]).to_csv(folder / 'market.csv', index=False)
    data = discover.build(info, through=days[4])
    assert data['dates'] == days[:5] and data['price']['sh600001'][-1] == 10.4
    m = data['market'][days[4]]
    assert set(m['rows']) == set(info.code) and m['fallback'] == 1
    assert m['flow'] == '' and m['rows']['sh600001'][5] is None
    assert m['zt'] is None and not m['complete']
    assert data['market'][days[3]]['zt'] == []


def test_broken_pool_conflict_needs_limit_price_and_does_not_invalidate_quotes(archive):
    days, info = archive
    folder = paths.day_dir(days[-1])
    snap = pd.read_csv(folder / 'market.csv')
    snap.loc[0, ['preclose', 'close']] = [10.05, 11.06]
    snap.loc[1, 'pct'] = 1.0  # 价格实际下跌，不能从涨幅字段反推涨停
    snap.to_csv(folder / 'market.csv', index=False)
    (folder / 'zb.csv').write_text('code\nsh600001\nsh600002\n')
    data = discover.build(info)
    assert len(data['errors']) == 1 and '甲收盘到涨停价' in data['errors'][0]
    assert 'sh600001' not in data['changes'][days[-1]]
    (folder / 'zb.csv').write_text('missing\n')
    data = discover.build(info)
    assert data['errors'] == [f'{days[-1]} 炸板池无法核对'] and len(data['market'][days[-1]]['rows']) == 4


def test_missing_snap_and_pool_do_not_become_market_evidence(archive):
    days, info = archive
    (paths.day_dir(days[2]) / 'picks.csv').unlink()
    (paths.day_dir(days[5]) / 'published.txt').write_text('待发布', encoding='utf-8')
    (paths.day_dir(days[6]) / 'summary.json').write_text(json.dumps(dict(day=days[6], partial_snapshot=True, zt=0)))
    data = discover.build(info)
    assert data['dates'] == days
    assert not data['market'][days[2]]['complete']
    assert days[5] not in data['market'] and 'rows' not in data['market'][days[6]]
    assert any('最近有效快照' in s for s in data['errors'])


def test_bad_archive_cannot_label_a_stock_as_absent(archive):
    days, info = archive
    d = paths.day_dir(days[-1])
    (d/'zt.csv').write_text('code\nsh600001\n')
    (d/'summary.json').write_text(json.dumps(dict(day=days[-1], zt=1)))
    (paths.day_dir(days[1])/'summary.json').write_text('[]')
    for rows in ('', 'first,600001\n', 'first,sh600001\n' * 2):
        (d/'picks.csv').write_text('list,code\n' + rows)
        assert not discover._archive(days[-1], {'zt': 1})['complete']
    (d/'picks.csv').write_text('list,code\nfirst,sh600001\nbreakout,sh600001\n')
    data = discover.build(info)
    assert data['market'][days[-1]]['complete'] and days[1] not in data['market']


def test_invalid_adjusted_history_is_a_gap_not_a_return(archive):
    days, info = archive
    path = paths.DATA / 'bars.csv.gz'
    frame = bars.load(path).astype({'volume': float, 'adj': float, 'close': float})
    for code, column in zip(info.code, ('adj', 'close', 'volume')):
        frame.loc[(frame.code == code) & (frame.date == days[-1]), column] = float('inf')
    history = discover._history(frame, days, set(info.code))
    assert [history['price'][c][-1] for c in info.code] == [None, None, None, 10.6]
    json.dumps(history, allow_nan=False)


@pytest.mark.skipif(not shutil.which('node'), reason='需要 Node 运行离线页计算脚本')
def test_research_asof_adjustment_contrast_and_gaps(archive):
    days, info = archive
    data = discover.build(info)
    script = assets.text('daily-change.js') + '\n' + assets.text('discover-research.js') + r'''
const assert = require('node:assert/strict');
const data = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
const r = research(data), d = data.dates[4], a = 'sh600001', b = 'sh600002', stop = 'sz000002';
const rows = r.snapshot(d), groups = r.breadth(d);
assert.equal(r.changes[d][a][0], 10.2);
assert.equal(r.changes[data.dates[5]][a][5], 5.15);
assert.equal(r.changes[data.dates[5]][a][6], null);
assert.equal(r.changes[data.dates[5]][stop], undefined);
assert.equal(r.trend(data.dates[5],stop), null);
assert.equal(r.trend(data.dates[6],stop).short, '待核');
assert.equal(r.trend(data.dates[5],a).short, '上行'); // 除权后复权涨幅为正
assert.equal(r.trend(data.dates[5],a).mid, '待核');
assert.match(dailyChange(r.changes[data.dates[6]][stop]).title, /历史不足/);
assert.doesNotMatch(dailyChange(r.changes[data.dates[6]][stop]).brief, /站上|跌破/);
let raw = JSON.stringify({saved:[{title:'样本'}],watch:[b]});
const localStorage = {getItem:()=>raw, setItem:(k,v)=>{raw=v;}};
const joined = toggleFollow([], a);
assert.deepEqual(joined, {saved:true, codes:[b,a]});
assert.deepEqual(JSON.parse(raw).saved,[{title:'样本'}]);
const watch = trackedRows([a], joined.codes, c=>({name:c,pct:1,values:r.changes[d][c]}), String);
assert.equal(watch.match(/data-tracked=/g).length, 2);
assert.equal(watch.match(/持仓 · 关注/g).length, 1);
localStorage.setItem = ()=>{throw Error('只读')};
assert.deepEqual(toggleFollow(joined.codes, b), {saved:false,codes:[a]});
assert.equal(groups.get('电力').up, 3);
assert.equal(groups.get('电力').n, 4);
assert.equal(groups.get('电力').covered, 3);
assert.equal(groups.get('电力').inRate, 0);
assert.equal(groups.get('电力').pairs, 0);
data.market[d].morning = {[a]:-25, [b]:20, [stop]:35};
const money = r.breadth(d, false, 60).get('电力');
assert.deepEqual([money.eligible, money.covered, money.pairs, money.amIn, money.pmIn], [4,3,2,1,1]);
delete data.market[d].morning;
const f = {preset:'streak', min:'', ratio:'', list:'absent'};
assert.deepEqual(r.screen(rows, f, groups).yes.map(x=>x.code), [a, stop]);
assert.deepEqual(r.screen(rows, {...f, flow:'in'}, groups).missing.map(x=>x.code), [b]);
assert.equal(r.chart(a, d).at(-1).price, 10.4);
assert.equal(r.listed(a, d), '');
const past = r.reverse(d, 1, 5);
assert.equal(past.hits.length, 1);
assert.equal(past.hits[0].stage, '后来上榜');
assert.deepEqual(past.baseline.map(x=>[x.hits,x.total]), [[1,3],[0,0],[1,3],[0,0]]);
assert.deepEqual(past.later.map(x=>[x.hits,x.total]), [[1,1],[0,2],[0,0]]);
assert.deepEqual(r.peers(past.hits[0], past.rest).map(s=>s.code), [b]);
assert.deepEqual(past.gap.map(x=>x.code), [stop]);
assert.equal(r.reverse(d, 3, 5), null);
const out = r.follow(d, [a, stop]);
assert.equal(out[0].n, 1);
assert.ok(Math.abs(out[0].mid - 5) < 1e-9);
assert.equal(out[1].n, 2);
assert.equal(out[2], null);
delete data.market[data.dates[1]];
assert.equal(r.screen(r.snapshot(d), f, groups).yes.length, 0);
data.market[data.dates[5]].lists = {};
data.market[data.dates[5]].complete = false;
assert.equal(r.reverse(d, 1, 5).hits[0].stage, '名单不全');
data.market[data.dates[6]].lists[a] = '突破';
const gap = r.reverse(d, 2, 5);
assert.equal(gap.hits[0].debut, '');
assert.equal(gap.hits[0].stage, '名单不全');
assert.equal(gap.baseline[2].total, 4);
assert.equal(gap.later[2].total, 4);
data.market[d].complete = false;
assert.equal(r.reverse(d, 2, 5).baseline[3].total, 4);
'''
    result = subprocess.run(['node', '-e', script], input=json.dumps(data), capture_output=True, encoding='utf-8')
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(not shutil.which('node'), reason='需要 Node 运行离线页计算脚本')
def test_trend_stage_levels_funds_and_asof():
    script = assets.text('discover-research.js') + r'''
const assert = require('node:assert/strict');
const dates = Array.from({length:12}, (_, i) => String(i));
const price = {a:[10,11,12,13,14,15,15,14,14,14,13,100]};
const changes = {10:{a:{11:-1}}, 9:{a:{11:1}}};
const horizons = ['r20','ma20','r60','ma60','low20','high20','cross'];
const row = ['甲','电力',-7,13,1,50,true,30,12,-5,14,9,16,0];
const market = {9:{flow:'东财',rows:{a:['甲','电力',1,14,1,80]}},10:{flow:'东财',previous:'9',rows:{a:row}}};
const r = research({dates, market, price, changes, horizons});
const t = r.trend('10','a');
assert.equal(t.stage,'中期上行，短线回调');
assert.equal(t.long,'下行');
assert.equal(t.pace,'由涨转跌');
assert.equal(t.divergence,true);
assert.equal(t.continuous,true);
assert.deepEqual([t.support,t.resistance],[9,16]);
price.a[11] = null;
assert.deepEqual(r.trend('10','a'),t);
market[9].flow='新浪';
assert.equal(r.trend('10','a').continuous,false);
market[10].flow='新浪';
assert.equal(r.trend('10','a').continuous,false);
row[5]=null;
assert.equal(r.trend('10','a').divergence,false);
row[12]=12.5; row[13]=1;
const breakout = r.trend('10','a');
assert.equal(breakout.stage,'收盘突破前 20 日高点');
assert.deepEqual([breakout.support,breakout.resistance],[12.5,null]);
row[13]=0; row[11]=14; row[12]=16; row[7]=-1; row[8]=15;
const broken = r.trend('10','a');
assert.deepEqual([broken.support,broken.resistance],[null,14]);
assert.equal(broken.stage,'收盘跌破前 20 日低点');
row[11]=13; row[8]=13;
assert.equal(r.trend('10','a').mid,'震荡');
delete market[10].rows;
assert.equal(r.trend('10','a'),null);
'''
    result = subprocess.run(['node', '-e', script], capture_output=True, encoding='utf-8')
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(not shutil.which('node'), reason='需要 Node 运行离线页计算脚本')
def test_five_setups_independent_asof_and_audited_flows(archive):
    _, info = archive
    a, b, c, d = info.code
    days = trading_days(36, date(2026, 7, 1))
    day, previous, future = days[-2], days[-3], days[-1]
    frames = []
    for code, tail in [(a, [10, 10.1, 10.2, 10.3, 10.4, 11.44]), (b, [10]*6),
                       (c, [12, 12, 12, 12, 11.52, 11.7]), (d, [11, 11, 10, 10, 10, 9.5])]:
        frames.append(make_bars(code, [9]*29 + tail + [6], days=days, volumes=[1000]*34 + [1500, 8000]))
    frame = pd.concat(frames, ignore_index=True)
    bars.save(frame, paths.DATA / 'bars.csv.gz')
    for i, when in enumerate((previous, day, future)):
        folder = paths.day_dir(when)
        folder.mkdir(parents=True)
        snap = frame[frame.date == when].merge(info, on='code')
        snap['trade_date'] = when
        snap['pct'] = ((snap.close / snap.preclose - 1) * 100).round(2)
        snap['net_main'] = [-100, 100, -100 if i == 0 else 100, 0]
        snap.to_csv(folder/'market.csv', index=False)
        (folder/'source.txt').write_text('东财', encoding='utf-8')
        (folder/'summary.json').write_text(json.dumps(dict(day=when, zt=2, previous_day=days[days.index(when)-1])))
        (folder/'zt.csv').write_text(f'code,boards,industry\n{a},3,电力\n{b},2,电力\n', encoding='utf-8')
    data = discover.build(info)
    assert data['market'][day] == discover.build(info, through=day)['market'][day]
    assert data['market'][day]['ladder'][b] == ['电力', 2, 3]
    script = assets.text('discover-research.js') + r'''
const assert=require('node:assert/strict'), data=JSON.parse(require('fs').readFileSync(0,'utf8'));
const R=research(data), day=R.days.at(-2), m=R.market[day], prev=R.market[m.previous];
const [a,b,c,d]=Object.keys(m.rows), row=code=>R.snapshot(day).find(r=>r.code===code);
const select=preset=>R.screen(R.snapshot(day),{preset,min:'',ratio:''},R.breadth(day));
assert.deepEqual(row(a).hits,['leader','steady','platform']);
assert.deepEqual(row(b).hits,['flatIn']);
assert.deepEqual(row(c).hits,['returnIn']);
assert.equal(row(c).dip,-4);
assert.deepEqual(row(d).checks,{leader:false,steady:false,flatIn:false,returnIn:false,platform:false});
assert.equal(row(a).rising,true); assert.equal(row(b).rising,false);
assert.deepEqual(select('setups').yes.map(r=>r.code),[a,b,c]);
assert.deepEqual(select('setups').no.map(r=>r.code),[d]);
for(const k of Object.keys(R.setups)) assert.equal(select(k).yes.length,1);
m.ladder[b][1]=3; assert.equal(row(b).checks.leader,true);
m.zt=null; delete m.ladder; assert.equal(row(a).checks.leader,null);
prev.flow='新浪'; assert.equal(row(c).checks.returnIn,null);
m.flow='新浪'; assert.equal(row(c).checks.returnIn,null); assert.equal(row(b).checks.flatIn,true);
m.flow=prev.flow='东财'; prev.rows[c][5]=0; assert.equal(row(c).checks.returnIn,false);
prev.rows[c][5]=-100; delete m.previous; assert.equal(row(c).checks.returnIn,null);
m.rows[b][5]=null; assert.equal(row(b).checks.flatIn,null);
m.sessions=4; assert.equal(select('setups').missing.length,4);
assert.deepEqual(row(a).checks,{leader:null,steady:null,flatIn:null,returnIn:null,platform:null});
'''
    result = subprocess.run(['node','-e',script], input=json.dumps(data), capture_output=True, encoding='utf-8')
    assert result.returncode == 0, result.stderr
    folder = paths.day_dir(day)
    snap = pd.read_csv(folder/'market.csv')
    snap.loc[1, 'net_main'] = snap.loc[1, 'amount'] + 1
    snap.to_csv(folder/'market.csv', index=False)
    assert discover._snapshot(day, {}, info.set_index('code').industry, [])['rows'][b][5] is None
    (folder/'zt.csv').write_text(f'code,boards,industry\n{a},3,电力\n{b},,电力\n', encoding='utf-8')
    assert 'ladder' not in discover._archive(day, {'zt': 2})


def test_offline_page_navigation_and_failed_refresh(archive, monkeypatch):
    days, info = archive
    calls = []
    monkeypatch.setattr(daily, 'write_history_page', lambda *, local_only: calls.append(local_only))
    assert cli.main(['discover']) == 0 and calls == [True]
    page = daily._pages()['发现']
    assert 'data-v="发现" aria-current=page' in page and 'id="discover-data"' in page
    shell = live.page(online=True)
    assert 'href="#v=发现"' in shell and 'id="discover-data"' not in shell
    stock_page = daily._pages()['个股分析']
    local = (paths.REPORTS/'个股分析.html').read_text('utf8')
    assert web_stock.LOCAL_RECORD in local and web_stock.LOCAL_RECORD not in stock_page
    assert 'function stockFile(' in stock_page
    assert 'href="#v=个股分析"' in shell and 'id="stock-data"' not in shell
    report = json.loads(stock_page.split('id="stock-data">')[1].split('</script>')[0])
    assert report['day'] == days[-1] and set(report['stocks']) == set(info.code)
    assert report['stocks']['sh600002']['nets'] == [None] * 5
    assert report['stocks']['sh600001']['nets'] == [0] * 5
    assert report['stocks']['sz000002']['nets'][-2] is None
    assert report['stocks']['sz000002']['events'] is None
    assert report['groups']['电力']['zt'] == 0 and report['groups']['电力']['n'] == 4
    assert report['stocks']['sz000002']['rank'] == 1
    assert not {'simulation', 'account', 'holdings', 'insights'} & report.keys()
    data = discover.build(info)
    data['market'][days[0]]['rows']['sh600001'][0] = '</script>甲'
    assert '</script>甲' not in web_discover.page(data)
    monkeypatch.setattr(paths, 'DAILY', paths.DATA / 'missing')
    assert cli.main(['discover']) == 1 and daily._pages()['发现'] == page


def test_file_keeps_earliest_pick_separate_from_publication_and_missing_days(archive):
    days, info = archive
    code = 'sh600002'
    (paths.day_dir(days[3])/'picks.csv').unlink()
    folder = paths.day_dir(days[5])
    (folder/'published.txt').write_text('已发布', encoding='utf8')
    (folder/'picks.csv').write_text(f'list,code\npullback,{code}\n', encoding='utf8')
    (paths.day_dir(days[6])/'picks.csv').write_text(f'list,code\nbreakout,{code}\n', encoding='utf8')
    result = web_stock.build(discover.build(info, through=days[5]))['timeline']
    assert result['gaps'] == [days[3]]
    assert result['rows'][code] == [dict(day=days[2], label='突破', published=False),
                                    dict(day=days[5], label='回调', published=True)]
    assert result['briefs'] == 0 and not result['first']


@pytest.mark.skipif(not shutil.which('node'), reason='需要 Node 检验真实分组与筛选函数')
def test_stock_comparison_ex_self_and_aligned_outside():
    script = assets.text('stock-compare.js') + '\n' + assets.text('discover-research.js') + r'''
const assert = require('node:assert/strict');
const one = {industry:'酒', theme:{group:'g'}, nets:[0], close:10, high20:11,
  earnings:{period:'2026-09-30',source:'甲',label:'净利润',yoy:77}};
const stocks = {a:{...one,pct:99},b:{...one,pct:-1,earnings:{...one.earnings,yoy:0}},
  c:{...one,pct:3,theme:{group:'h'},earnings:{...one.earnings,period:'2026-06-30'}},
  d:{...one,pct:5,industry:null,nets:[null],earnings:{...one.earnings,label:'归母净利润'}}};
const {rows,groups}=stockComparison(stocks,'a',new Set(['a','b','d','missing']));
assert.deepEqual(groups.map(g=>g[1]),[['b','c'],['b','d'],['b','d']]);
assert.deepEqual(rows[0].peers,[{n:2,mid:1},{n:2,mid:2},{n:2,mid:2}]);
assert.deepEqual(rows.at(-1).peers[1],{n:1,mid:0});
assert.deepEqual(rows.find(r=>r.unit==='money').peers[2],{n:1,mid:0});
assert.deepEqual(stockComparison(stocks,'d',new Set(['d'])).rows[0].peers[2],{n:0,mid:null});
const firm={industry:'电力',quality:{period:'2026-09-30',roe:0.1,pe:20},valuation:{pe:10,peSource:'腾讯'},r20:-8,r60:1};
const study=stockResearch({x:firm,y:{...firm,r20:0,quality:{...firm.quality,roe:0,pe:30},valuation:{pe:90,peSource:'财报估算'}},
  z:{...firm,r20:6,quality:{...firm.quality,period:'2026-06-30'},valuation:{pe:-2,peSource:'腾讯'}},
  w:{...firm,industry:'银行'}},'x',[{days:20,start:'2026-11-18'},{days:60}]);
assert.deepEqual(study.map(r=>[r.value??null,r.mid,r.n]).slice(0,6),
  [[-8,3,2],[null,null,0],[10,null,0],[20,30,1],[10,0,1],[null,null,0]]);
const q=(w,m)=>['甲','酒',1,10,1,0,false,w,m];
const m={complete:true,lists:{b:'首板'},rows:{a:q(1,2),b:q(3,4),c:q(-1,1),d:q(null,1)}};
const R=research({dates:['d'],market:{d:m},horizons:['week','month'],volume:{},price:{}});
const run=preset=>R.screen(R.snapshot('d'),{preset,list:'out',min:'',ratio:''},R.breadth('d'));
assert.deepEqual(run('aligned').yes.map(r=>r.code),['a']);
assert.deepEqual(run('diverged').yes.map(r=>r.code),['c']);
assert.deepEqual(run('aligned').missing.map(r=>r.code),['d']);
m.complete=false;
assert.deepEqual(run('aligned').yes,[]);
'''
    result = subprocess.run(['node', '-e', script], capture_output=True, encoding='utf-8', timeout=15)
    assert result.returncode == 0, result.stderr


def test_stock_quality_is_separate_and_as_of_day_end(archive):
    days, info = archive
    day = days[-1]
    a, b, c, d = info.code
    folder = paths.DATA/'research/factor-study/quality'
    folder.mkdir(parents=True)
    pd.DataFrame([
        [a,'2024-09-30','2024-10-31',40,1,None], [a,'2025-09-30','2025-10-31',80,.4,.06],
        [a,'2025-09-30',day,90,.5,0], [a,'2025-09-30','2026-01-14',900,99,.7],
        [b,'2025-09-30','2025-10-30',10,-2,None], [c,'2024-12-31','2025-04-01',11,2,.5],
        [d,'2025-09-30','2025-11-31',10,1,.1],
    ], columns=['code','period','published','net_profit','eps_ttm','roe']).to_csv(folder/'visible.csv.gz',index=False)
    feed = dict(day=day, updated=day+'T18:00', news={}, reports={a:dict(source='新浪',period='2025-12-31',
                published='2026-01-14',profit=9,ttm=1)}, quotes={b:dict(pe=23)})
    result = web_stock.build(discover.build(info), dict(feed=feed,flows={}))
    stocks = result['stocks']
    assert stocks[a]['quality'] == dict(period='2025-09-30',published=day,roe=0,eps_ttm=.5,pe=11)
    assert stocks[a]['earnings']['yoy'] == 125 and stocks[a]['screens'][1] is None and not stocks[a]['valuation']
    assert 'pe' not in stocks[b]['quality'] and stocks[b]['valuation']['pe'] == 23
    assert stocks[c]['quality'] is None and stocks[d]['quality'] is None
    assert result['coverage'] == dict(pe=1,listed=0,reported=1,gap=1,estimates=1,gapEstimates=1,hit=0)


def test_stock_matched_windows_use_original_before_auction(archive):
    from ashare import brief, stock_file
    _, info = archive
    a, b, c, d = info.code
    dates = trading_days(21)
    start, day = dates[0], dates[-1]
    desk = dict(bookDates=dates, stocks={k:dict(rawCents=[1000]*21) for k in (a,b,c)})
    stocks = {a:dict(r20=12), b:dict(r20=-2), c:dict(r20=None)}
    folder = paths.DATA/'brief'
    folder.mkdir()
    def read(stamp):
        first = dict(day=start, recorded=stamp, ratios={k:1 for k in info.code}, moves={}, source='0'*64,
                     groups=dict(short=[],pull=[],trend=[a,c,d],value=[c]))
        revised = dict(first, recorded=dates[1]+'T14:00:00', groups=dict(first['groups'],trend=[b]), previous=[first])
        revised['sha256'] = brief._digest(revised)
        (folder/f'{start}.json').write_text(json.dumps(revised))
        return stock_file.timeline(day,desk,{},stocks)
    result = read(dates[1]+'T09:14:59')
    assert result['first'][b]['trend'] == start  # 档案最早记录按末版；到期对照只读事前首版。
    row = result['due'][0]
    assert row['start'] == start and row['trend'] == dict(mid=12,n=1,total=3)
    assert row['value'] == dict(mid=None,n=0,total=1) and row['market'] == dict(mid=5,n=2,total=4)
    assert all('issue' in r for r in result['due'][1:])
    for stamp in (dates[1]+'T09:15:00',start+'T14:59:59','2026-02-10T15:30:00'):
        assert 'trend' not in read(stamp)['due'][0]
    desk['bookDates'] = ['2025-12-31'] + dates[:7] + dates[8:]
    assert 'start' not in read(start+'T15:00:00')['due'][0]


def test_decision_then_stock_keeps_original_quotes(archive):
    from ashare import web_decision

    days, info = archive
    day, code = days[-1], 'sh600001'
    feed = dict(day=day, updated=day+'T18:00', news={}, reports={}, funds={}, quotes={code:dict(pe=12.34,pb=1.5)})
    folder = paths.DATA/'decision'
    folder.mkdir(exist_ok=True)
    (folder/f'{day}.json').write_text(json.dumps(feed),encoding='utf8')
    data = discover.build(info)
    report = web_stock.build(data, web_decision.build(data))
    assert report['disclosureVersion'] == web_stock.disclosure_version(feed)
    assert report['stocks'][code]['valuation'] == dict(pe=12.34,peSource='腾讯',pb=1.5,pbSource='腾讯')


def test_stock_disclosure_cutoff_and_missing_pool(archive):
    days, info = archive
    day = days[-1]
    (paths.day_dir(day) / 'zt.empty').unlink()
    code = 'sh600001'
    rows = [dict(day=d, title=t, url='') for d, t in [(day, '部分限售股上市流通'),
            (days[-2], '股票交易异常波动公告'), ('2099-01-01', '业绩预亏')]]
    feed = dict(day=day, updated=day+'T18:00', start=days[0],
                news={code:dict(source='巨潮', rows=rows), 'sz000001':dict(source='巨潮', rows=[])},
                reports={code:dict(period=days[0], published='2099-01-01', profit=100)})
    report = web_stock.build(discover.build(info), dict(feed=feed, flows={}, simulation={'account':{}}))
    q = report['stocks'][code]
    assert q['earnings'] is None and q['profile'] is None
    assert report['groups']['电力']['zt'] is None and q['lists'] is None
    assert [r['tags'] for r in q['events']['rows']] == [['解禁'], ['异常波动']]
    assert not q['events']['complete']
    assert report['stocks']['sz000001']['events']['rows'] == []
    assert report['stocks']['sz000002']['events'] is None


def test_stock_asof_and_conflicting_evidence(archive):
    days, info = archive
    data = discover.build(info)
    day, code = days[-1], 'sh600001'
    folder = paths.DATA/'research/factor-study/quality'
    folder.mkdir(parents=True)
    pd.DataFrame([
        [code,'2025-09-30','2025-10-31',80,.04], [code,'2025-09-30','2026-01-14',900,.09],
        ['sh600002','2024-12-31','2025-04-10',0,0], ['sz000001','2025-09-30',day,30,.02],
    ], columns=['code','period','published','net_profit','roe']).to_csv(folder/'visible.csv.gz', index=False)
    report = dict(period='2025-09-30', published='2025-10-30', source='新浪', profit=-10, revenue=800, ocf=0)
    feed = dict(day=day, updated=day+'T15:33:00Z', start='2026-01-07', reports={code:report}, quotes={code:dict(pe=-13.2)},
                news={code:dict(source='巨潮',rows=[dict(day=day,title='业绩预亏',url='')]),
                      'sz000001':dict(source='巨潮',rows=[])})
    flow = dict(net=0, am=20, pm=-20, source='东财', amount=100, amAmount=40, ft=-10)
    study = dict(day=day, feed=feed, flows={code:flow})
    view = web_stock.build(data, study)
    q = view['stocks'][code]
    assert view['updated'] == '23:33' and q['events']['complete']
    assert q['valuation'] == {'pe':-13.2,'peSource':'腾讯'}
    assert view['disclosureVersion'] != web_stock.disclosure_version(dict(feed,quotes={}))
    assert q['events']['rows'][0]['tags'] == ['业绩', '风险提示']
    assert (q['am'], q['pm'], q['ft'], q['nets'][-1]) == (20, -20, -10, 0)
    assert q['earnings']['profit'] == -10 and q['earnings']['ocf'] == 0
    assert q['earnings']['consolidated'] == dict(published='2025-10-31',profit=80)
    assert view['stocks']['sh600002']['earnings']['stale']
    assert view['stocks']['sz000001']['earnings']['roe'] == 2
    assert view['stocks']['sz000001']['events']['complete']
    for stamp in (None, '2026-01-13T16:01:00Z', '2026-01-14T00:01', '2026-01-12T23:59'):
        feed['updated'] = stamp
        q = web_stock.build(data, study)['stocks'][code]
        assert q['events'] is None and q['earnings']['profit'] == 80
        assert not q['valuation']
    feed.update(updated=day+'T17:00', day='2026-01-14')
    assert web_stock.build(data, study)['stocks'][code]['events'] is None
    feed.update(day=day, failures=['巨潮公告 ValueError'])
    assert not web_stock.build(data, study)['stocks'][code]['events']['complete']
    study['simulation'] = dict(trial=True)
    assert web_stock.build(data, study)['stocks'][code]['events'] is None


def test_stock_split_rejects_mismatch_and_impossible_amounts(archive):
    days, info = archive
    data = discover.build(info)
    day, code = days[-1], 'sh600001'
    data['market'][day]['previous'] = days[-3]
    base = dict(net=0, source='东财', am=10, pm=-10, amount=100, amAmount=40)
    for changed in [dict(source='新浪'),dict(net=-1),dict(am=50, pm=-50),dict(amAmount=91),
                    dict(pm=10),dict(issue='成交额倒退'),dict(am=None)]:
        study = dict(feed=dict(day=day), flows={code:{**base, **changed}})
        view = web_stock.build(data, study)
        q = view['stocks'][code]
        assert not view['linked'][-1] and q['nets'][-1] == 0
        assert q['am'] is q['pm'] is None and q['splitIssue']
