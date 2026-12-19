"""用匿名账本直接执行研究页使用的浏览器脚本。"""
import subprocess
from pathlib import Path


def test_scout_account_and_selection():
    script = r'''
const fs = require('node:fs'), assert = require('node:assert/strict');
const day = '2026-12-17', prev = '2026-12-16', code = 'sh600000', other = 'sz000001';
const D = {readOnlyJournal:true,day,read:(_,fallback)=>fallback};
global.window = {desk:D}; global.document = {getElementById:()=>null};
for (const name of ['journal','trade-cost','scout-account']) {
  require('node:vm').runInThisContext(fs.readFileSync(`ashare/assets/${name}.js`,'utf8'));
}
const fund = {type:'入金',amount:20000,date:prev};
const buy = {type:'买入',code,qty:100,price:10,fee:5,date:day};
const book = (...rows) => D.reviewBook([fund,...rows],day,[prev,day],{[code]:{close:10,rawCents:[1000,1000]}});
const input = {orders:[],confirmed:true,available:'watch',delay:'15',stops:{[code]:9.5},rates:['0.5','1.5','2']};
const order = {code,stage:'部分成交',qty:'200',filled:'100',price:'10',stop:'9.5'};
const acc = (b,orders=[],extra={})=>D.scoutAccount(b,{...input,orders,...extra},prev);
const now = Date.parse(day+'T17:00:00+08:00');
const p = {rank:1,price:1000,fee:1200,stop:950,minutes:20,until:day+'T18:00:00+08:00',monitor:true,add:false,reasons:[]};
const scan = {mode:'seal',changed:[],invalid:0,states:{[code]:{ready:true},[other]:{ready:true}},
  candidates:[{code,industry:'甲'},{code:other,industry:'乙'}],eligibility:{reasons:[],checked:new Date(now).toISOString(),
  refresh:new Date(now+120000).toISOString(),plans:{[code]:p,[other]:{...p,rank:2,monitor:false}}}};
const select = (account,extra={},hidden=[],s=scan,t=now)=>D.scoutChoices(s,account,{...input,...extra},new Set(hidden),t);
const normal = acc(book());
assert.deepEqual(normal.limits,[10000,30000,40000]);
assert.equal(select(normal).personal.code,code);
assert.equal(select(normal).personal.loss,6200);
assert.equal(select(normal).personal.cash,101200);
assert.equal(select(normal,{},['行业/甲']).market.code,code);
assert.equal(select(normal,{},['行业/甲']).personal.code,other);
assert.equal(select(normal,{},[code,other]).personal,undefined);
assert.equal(select(normal,{available:'brief'}).personal.code,other);
for(const extra of [{available:'busy'},{available:''},{delay:'21'},{hiddenUnknown:true}]) {
  assert.equal(select(normal,extra).personal,undefined);
}
assert.equal(select(normal,{},[],scan,now+120000).market,undefined);
const refresh = {...scan,eligibility:{...scan.eligibility,refresh:new Date(now+61*60000).toISOString()}};
assert.equal(select(normal,{},[],refresh,now+46*60000).personal,undefined);
assert.equal(select(normal,{},[],refresh,now+60*60000).market,undefined);
for (const change of [{mode:'replay'},{invalid:1},{changed:['market.csv']},{states:{}},{eligibility:{plans:{},reasons:[]}}]) {
  const r=select(normal,{},[],{...scan,...change});
  assert.equal(r.market,undefined); assert.equal(r.personal,undefined);
}
for (const account of [acc(D.reviewBook([],day,[day],{})),acc(book(),[],{confirmed:false}),acc(book(),[],{later:true}),
    acc(book(),[],{rates:[1,2,5.01]}),acc(book(buy),[],{stops:{}}),acc(book(),[{...order,stage:'未知',price:'',filled:0}]),acc(book(),[],{markConflict:true}),
    acc(book({date:day,type:'对账',code,qty:0,amount:5000}))]) {
  const r = select(account); assert.equal(r.market.code,code); assert.equal(r.personal,undefined);
}
for (const stage of ['未知','部分成交','撤单中']) {
  const a = acc(book(buy),[{...order,stage}]);
  // 持仓与剩余委托各计卖出费 549 分，剩余委托另计买费 501 分。
  assert.equal(a.orders,100501); assert.equal(a.free,1798999); assert.equal(a.used,11599);
  assert.equal(a.held.get(code).sellable,0); assert.equal(select(a).personal.code,other);
}
for (const stage of ['未知','已挂单','未成交','撤单中','正式预留']) {
  const a = acc(book(),[{...order,stage,filled:'0'}]);
  assert.equal(a.free,1799498); assert.equal(a.reserved,stage==='正式预留'?200502:0);
  assert.equal(select(a).personal.code,other);
}
for (const stage of ['准备中','失败','已撤']) assert.equal(acc(book(),[{...order,stage,filled:'0'}]).free,2000000);
const cancelled = acc(book(buy),[{...order,stage:'已撤'}]);
assert.equal(cancelled.free,1899500); assert.equal(cancelled.used,5549);
assert.equal(select(cancelled).personal.code,other);
assert.equal(acc(book(buy),[{...order,stage:'全部成交',qty:'100'}]).free,1899500);
assert.equal(acc(book(),[order]).free,null);
assert.equal(acc(book(buy),[order,order]).free,null);
const pending = acc(book({...buy,date:prev},{type:'待卖',code,qty:100,date:day}));
assert.equal(pending.free,1899500); assert.equal(pending.held.get(code).sellable,0);
assert.equal(select(pending).personal.code,other);
const paused = acc(book({...buy,qty:2000,fee:0,date:prev},{type:'收盘',code,date:prev,price:9.3}));
assert.match(paused.reasons.join(),/7%/); assert.equal(select(paused).personal,undefined);
const tooMuch = (price,stop)=>select(normal,{},[],{...scan,eligibility:{...scan.eligibility,plans:{[code]:{...p,price,stop}}}}).rows[0];
assert.match(tooMuch(1000,900).personal.join(),/单笔超预算/);
assert.match(tooMuch(20000,19990).personal.join(),/现金不足/);
const heavy = acc(book({...buy,qty:500}),[],{stops:{[code]:9.51}});
const add = select(heavy,{},[],{...scan,eligibility:{...scan.eligibility,plans:{[code]:{...p,add:true}}}});
assert.match(add.rows[0].personal.join(),/单股累计超预算/); assert.equal(add.personal,undefined);
const portfolio = acc(book(),[{...order,qty:700,filled:0,stage:'正式预留'}]);
assert.match(select(portfolio).rows[1].personal.join(),/组合超预算/);
assert.equal(select(portfolio).personal,undefined);
// 个人窗口恰好耗尽时保留市场资格，快照过期再撤下市场资格。
const tight = {...scan,eligibility:{...scan.eligibility,plans:{[code]:{...p,until:new Date(now+901000).toISOString()}}}};
assert.equal(select(normal,{},[],tight).personal.startBefore,now+1000);
const late = select(normal,{},[],tight,now+1000);
assert.equal(late.personal,undefined); assert.equal(late.market.code,code);
assert.equal(select(normal,{},[],tight,now+120000).market,undefined);
// 200 股旧仓中 100 股待卖，今天另买 100 股，撤单中还剩 100 股，另有 100 股正式预留。
const mixed = book({...buy,qty:200,date:prev},buy,{type:'待卖',code,qty:100,date:day});
const orders = [{...order,stage:'撤单中'},{...order,qty:'100',filled:'0',stage:'正式预留'}];
const a = acc(mixed,orders,{rates:['1','3','5']});
const pick = select(a).personal;
assert.equal(pick.code,other);
const stress = D.scoutStress(a,pick);
assert.deepEqual([stress.value,stress.today,stress.pending,stress.buys,stress.lot],[300000,100000,100000,100000,100000]);
assert.deepEqual(stress.scenarios[1],{pct:5,held:15000,filled:20000,added:25000});
assert.equal(D.scoutStress(acc(mixed,[{...order,stage:'已撤'}])).scenarios[3].filled,30000);
assert.equal(D.scoutStress(acc(mixed,orders,{confirmed:false})),null);
assert.equal(D.scoutStress(acc(book(),[order])),null);
assert.equal(D.scoutStress(portfolio),null);

// 保护价缺失时按剩余含费成本算两条情景，不能把其中一条计入准入。
const estimate = acc(book(buy),[],{stops:{}});
assert.deepEqual(estimate.held.get(code).scenarios,[{pct:7,price:935,loss:7048},{pct:10,price:905,loss:10046}]);
assert.equal(estimate.used,null);
assert.equal(estimate.risk.has(code),false);
assert.equal(select(estimate).personal,undefined);
const breached = acc(book(buy,{date:day,type:'收盘',code,price:9.35}),[],{stops:{}});
assert.equal(breached.held.get(code).scenarios[0].loss,null);
assert.equal(breached.held.get(code).scenarios[1].loss,3546); // 差价 30 元，加卖费 5.46 元
const noQuote = D.reviewBook([fund,buy],day,[prev,day],{});
assert.equal(acc(noQuote).held.get(code).scenarios,undefined);
const preview = acc(book(buy),[order],{confirmed:false});
assert.equal(preview.held.get(code).loss,5549);
assert.equal(preview.cashKnown,true);
assert.equal(preview.orders,100501);
assert.equal(preview.free,null);
assert.equal(preview.used,null);
assert.equal(select(preview).personal,undefined);
assert.equal(acc(book(),[order],{confirmed:false}).cashKnown,false);
assert.equal(acc(book(buy),[{...order,price:''}]).cashKnown,false);

// 账本按计划编号核对余股，委托只可预填有来源的价格，不能推断原股数、状态或成交。
const own = {id:'A',code,method:'短线接力',day:prev,asof:day,due:'2026-12-18',state:'持有中',entry:10,exit:9.5};
const linked = book({...buy,plan:'A'});
const defaults = (saved,b=linked,s=scan,t=now)=>D.scoutDefaults(b,saved,s,t);
const auto = defaults([own]);
assert.equal(auto.held.get(code).stop,950);
assert.deepEqual(auto.orders.get(code),{price:1000,stop:950,source:'同日研究记录'});
assert.equal(auto.orders.has(other),false);
assert.equal(defaults([own],book(buy)).held.get(code).stop,950);
assert.equal(defaults([{...own,asof:prev}]).held.get(code).stop,950);
assert.equal(defaults([{...own,asof:prev}]).orders.has(code),false);
assert.equal(defaults([own],noQuote).held.get(code).stop,undefined);
assert.equal(defaults([own],book(buy,{date:day,type:'收盘',code,price:9.5})).held.get(code).stop,undefined);
for (const patch of [{due:day},{asof:'2026-12-18'},{state:'已失效'},{state:'已结束'},{imported:true},
                     {at:'2026-12-17T20:00:00+08:00'},{exit:9.555},{code:other},{day:'2026-12-30'}]) {
  assert.equal(defaults([{...own,...patch}]).held.get(code)?.stop,undefined);
}
assert.equal(defaults([own,{...own,id:'B',state:'已结束'}]).held.get(code).stop,undefined);
assert.equal(defaults([own,own]).orders.size,0);
assert.equal(defaults(null).held.size,0);
assert.equal(defaults([]).held.get(code).stop,undefined);
assert.equal(defaults([own],book({...buy,date:prev,plan:'A'})).held.get(code).stop,undefined);
const second = {...own,id:'B',method:'波段趋势',exit:9.7};
const conflict = defaults([own,second],book({...buy,plan:'A'},{...buy,plan:'B'}));
assert.equal(conflict.held.get(code).stop,undefined);
assert.equal(conflict.orders.get(code).price,undefined);
const live = {...scan,eligibility:{...scan.eligibility,accountDay:day}};
const marketOnly = defaults([],linked,live);
assert.equal(marketOnly.held.get(code).stop,undefined);
assert.deepEqual(marketOnly.orders.get(code),{price:1000,stop:950,source:'本批有效市场计划'});
assert.equal(defaults([second],linked,live).orders.get(code).price,undefined);
assert.equal(defaults([],linked,live,now+120000).orders.size,0);
assert.equal(defaults([own],linked,live,Date.parse('2026-12-18T00:00:00+08:00')).orders.size,0);
for (const patch of [{invalid:1},{changed:['a']},{states:{}},{mode:'replay'},
                     {eligibility:{...live.eligibility,accountDay:prev}},{eligibility:{...live.eligibility,reasons:['待核']}}]) {
  assert.equal(defaults([],linked,{...live,...patch}).orders.size,0);
}
'''
    subprocess.run(['node', '-'], input=script, encoding='utf8', check=True, cwd=Path(__file__).parents[1])
