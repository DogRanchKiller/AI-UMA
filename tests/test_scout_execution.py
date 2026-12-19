"""用合成流水核对研究页只读的逐股成交对照。"""
import subprocess
from pathlib import Path


def test_scout_execution():
    script = r'''
const fs = require('node:fs'), assert = require('node:assert/strict');
const day = '2026-12-17', prev = '2026-12-16', code = 'sh600000', other = 'sz000001', outside = 'sz000002';
const D = {readOnlyJournal:true,day,read:(_,fallback)=>fallback};
global.window = {desk:D}; global.document = {getElementById:()=>null};
for (const name of ['journal','trade-cost','scout-account']) {
  require('node:vm').runInThisContext(fs.readFileSync(`ashare/assets/${name}.js`,'utf8'));
}
const fund = {type:'入金',date:prev,amount:30000};
const buy = {type:'买入',date:day,code,price:10,qty:100,fee:5};
const quote = {close:10,rawCents:[1000,1000]};
const book = (...rows)=>D.reviewBook([fund,...rows],day,[prev,day],{[code]:quote,[outside]:quote});
const order = {code,stage:'撤单中',price:'10',stop:'9.50',qty:'200',filled:'150'};
const input = {confirmed:true,stops:{[code]:9.5},orders:[],rates:['1','3','5'],delay:'5',available:'watch'};
const now = Date.parse(day+'T10:00:00+08:00');
const plan = {rank:1,price:1000,stop:950,fee:1200,until:day+'T10:30:00+08:00',minutes:30,reasons:[]};
const eligibility = {accountDay:day,reasons:[],plans:{[code]:plan,[other]:{...plan,rank:2}},
  checked:new Date(now).toISOString(),refresh:new Date(now+120000).toISOString()};
const scan = {mode:'seal',invalid:0,changed:[],eligibility,states:{[code]:{ready:true},[other]:{ready:true}},
  candidates:[{code},{code},{code:other}]};
const run = (b,extra={},s=scan)=>{
  const i = {...input,...extra}, a = D.scoutAccount(b,i,prev);
  const before = structuredClone([s,b,a,i]);
  const picks = D.scoutChoices(s,a,i,new Set(),now);
  const lines = D.scoutExecution(s,b,a,i);
  assert.ok(lines.every(l=>typeof l==='string'));
  assert.deepEqual([s,b,a,i],before);
  assert.deepEqual(D.scoutChoices(s,a,i,new Set(),now),picks);
  return lines;
};
// 跨日卖出旧仓，今日买入两批并撤余单。重复分类和余单中的已入账量都不能再计一次。
const mixed = book({...buy,date:prev,qty:300},{...buy,type:'卖出'},
  {...buy,qty:40,price:10.25,ref:10.15,fee:2.03},{...buy,qty:110,price:9.95,fee:3.02},
  {date:day,type:'待卖',code,qty:100},{...buy,code:outside,price:8,fee:0});
const lines = run(mixed,{orders:[order,{...order,code:other,stage:'正式预留',filled:'0'}]});
assert.equal(lines.filter(l=>l.startsWith(code)).length,1);
const row = lines.find(l=>l.startsWith(code));
assert.match(row,/40 股 × 10.25 元，税费 2.03 元，较账本原计划价 10.15 元 多付 4.00 元，每股超出本批计划价 0.25 元/);
assert.match(row,/110 股 × 9.95 元，税费 3.02 元/);
assert.match(row,/2 笔共 150 股，成交均价 10.03 元，税费合计 5.05 元，含费支出 1509.55 元/);
assert.match(row,/多付 4.50 元.*超出计划一手试算 50 股/);
assert.match(row,/现持 350 股.*150 股受 T\+1.*待卖 100 股.*可卖 100 股/);
assert.match(row,/撤单中，剩余买单 50 股.*风险合计 216.94 元/);
assert.match(lines.find(l=>l.startsWith(other)),/当日无买入成交反馈.*正式预留，未计入成交/);
assert.match(lines.find(l=>l.startsWith(outside)),/未匹配到同股计划.*税费 0.00 元.*风险合计待核/);
assert.match(lines.at(-1),/卖出单独记账/);
const partial = {...order,stage:'部分成交',filled:'100'};
const paid = book({...buy,fee:5.01});
const conservative = D.scoutAccount(paid,{...input,orders:[partial]},prev);
assert.deepEqual([conservative.orders,conservative.free,conservative.used],[100501,2798998,11599]);
const same = run(paid,{orders:[partial]}).find(l=>l.startsWith(code));
assert.match(same,/若当日买入均属这笔委托.*按上限全成.*只计一次最低佣金/);
assert.match(same,/整单估费 5\.02 元，扣除已付 5\.01 元，余单含费试算 1000\.01 元，比保守预留低 5\.00 元/);
assert.match(same,/缺少委托编号.*无法确认同单.*保守预留 1005\.01 元，不释放现金或风险额度/);
// 合计金额跨过最低佣金门槛时按整单重算，不能固定减五元。
const larger = run(book({...buy,qty:1200,fee:5.12}),{orders:[{...partial,qty:'2300',filled:'1200'}]}).join();
assert.match(larger,/整单估费 5\.98 元.*余单含费试算 11000\.86 元，比保守预留低 4\.25 元/);
for (const [b,orders] of [[paid,[partial,{...partial,price:''}]], [paid,[{...partial,stage:'未知'}]],
    [paid,[{...partial,stage:'撤单中'}]], [paid,[{...partial,price:'9.99'}]], [book(buy,buy),[partial]],
    [book(buy,buy),[partial,partial]], [book({...buy,fee:6}),[partial]]]) {
  const text = run(b,{orders}).join();
  assert.match(text,/暂不合并最低佣金/);
  assert.doesNotMatch(text,/余单含费试算/);
}
const duplicate = run(book(buy),{orders:[partial,partial]}).join();
assert.match(duplicate,/1 笔共 100 股.*填报已成交 200 股超过账本.*风险合计待核/);
assert.doesNotMatch(duplicate,/超出计划一手/);
const old = run(book({...buy,date:prev}),{orders:[{...order,stage:'已撤',filled:'0'}]}).join();
assert.match(old,/无买入成交反馈.*现持 100 股/);
assert.doesNotMatch(old,/成交均价|剩余买单/);
assert.match(run(book({...buy,price:9.50})).join(),/少付 50.00 元.*触及或低于计划保护价/);
assert.match(run(book(buy),{orders:[{...partial,price:''}]}).join(),/有委托未通过核对.*风险合计待核/);
assert.match(run(book(buy),{},{...scan,states:{}}).join(),/逐股复核未通过/);
assert.doesNotMatch(run(book(buy),{},{...scan,states:{}}).join(),/同股数较本批/);
for (const b of [undefined,D.reviewBook([],day,[day],{})]) assert.match(run(b).join(),/本人真实账本/);
for (const extra of [{confirmed:false},{markConflict:true},{later:true}]) assert.doesNotMatch(run(book(buy),extra).join(),/成交均价/);
assert.match(run(book(buy,{type:'对账',date:day,code,qty:10,amount:100})).join(),/对账差异/);
for (const change of [{mode:'replay'},{mode:'preview'},{invalid:1},{changed:['market.csv']},
    {eligibility:{...eligibility,accountDay:prev}},{eligibility:{...eligibility,plans:{}}}]) {
  const text = run(book(buy),{},{...scan,...change}).join();
  assert.match(text,/回看|待核|没有可核的原计划/);
  assert.doesNotMatch(text,/成交均价|含费支出|现持/);
}
'''
    subprocess.run(['node', '-'], input=script, encoding='utf8', check=True, cwd=Path(__file__).parents[1])
