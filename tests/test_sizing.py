"""用真实按钮和输入回调核对仓位试算，不读取用户账户或当日行情。"""
import shutil
import subprocess
from pathlib import Path

import pytest


pytestmark = pytest.mark.skipif(not shutil.which('node'), reason='需要 Node 执行浏览器脚本')

HARNESS = r'''
const assert = require('node:assert/strict');
const source = ['trade-cost','sizing'].map(n=>require('fs').readFileSync(`ashare/assets/${n}.js`,'utf8')).join('\n;\n');
const a='sh600356', b='sh600126', day='2026-12-11';
const prices={sh600356:12.22,sh600126:5.92,sz000812:4.07,sh600797:8.13,
  sh603191:12.30,sh603166:13.34,sz002032:56.07,sh600729:19.92};
const top=Object.keys(prices), dates=Array.from({length:11},(_,i)=>'2026-12-'+String(i+1).padStart(2,'0'));
const stocks=Object.fromEntries(top.map(c=>[c,{name:c,industry:'测试行业',close:prices[c],series:[1,2,3,2,3,4,3,4,5,6,7]}]));
const events={}, nodes={}, data={}, node={querySelector:sel=>nodes[sel]??=Object.create(nodeProto),
  addEventListener(k,fn){events[k]=fn}};
const nodeProto={focus(){},querySelector:node.querySelector};
const document={getElementById:()=>node, addEventListener:node.addEventListener};
const desk={day,dates,code:a,top,stocks,esc:v=>String(v).replaceAll('<','&lt;'),
  save(k,v){data[k]=structuredClone(v);return true},read(k,fallback){return structuredClone(data[k]??fallback)}};
const clock=class extends Date {constructor(...args){super(...(args.length?args:['2026-12-13T08:00:00Z']))}};
const boot=()=>require('vm').runInNewContext(source,{window:{desk},document,Date:clock});
const click=id=>events.click({target:{closest:()=>({dataset:{sizeAction:id}})}});
const input=(key,value,scope=desk.code)=>events.input({target:{dataset:{scope:String(scope),key},
    type:typeof value==='boolean'?'checkbox':'number',checked:value,value:String(value)}});
const select=c=>{desk.code=c;events['desk:stock']()};
const text=id=>nodes['#sz-'+id].innerHTML.replace(/<[^>]+>/g,' ').replace(/\s+/g,' ');
const result=()=>text('result')+' '+text('detail'),total=()=>text('total');
const account=(key,v)=>input(key,v,'account');
boot();
'''


def run(script):
    result = subprocess.run(['node', '-'], input=HARNESS + script, capture_output=True,
                            cwd=Path(__file__).resolve().parents[1], encoding='utf-8')
    assert result.returncode == 0, result.stderr


def test_entry_budget_and_close_checks():
    run(r'''
const entrySource = ['trade-cost','stock-entry'].map(n=>require('fs').readFileSync(`ashare/assets/${n}.js`,'utf8')).join('\n;\n');
const {entryBudget,entryChecks} = new Function(entrySource+'\nreturn {entryBudget,entryChecks}')();
const cfg={cash:5000,cap:3000,budget:215.94,entry:10,drop:10,batch:1};
const calc=options=>entryBudget({...cfg,...options});
const x=calc({});
assert.equal(x.max,200);
assert.equal(x.chosen.full,2);
assert.equal(x.chosen.cost,201002);
assert.equal(x.chosen.pressure,21594);
assert.deepEqual(x.next.reasons,['超过单股上限','超过单笔亏损预算']);
assert.equal(calc({budget:215.93}).max,100);
assert.equal(calc({cap:2010.01}).max,100);
assert.equal(calc({cash:1005}).max,0);
assert.equal(calc({cash:1005.01}).max,100);
assert.equal(calc({budget:0}).max,0);
assert.equal(calc({batch:2}).chosen.pressure,21094);
assert.equal(calc({batch:2,shares:300}).chosen.rest,1);
assert.equal(calc({batch:2,shares:300}).chosen.reasons.length,2);
assert.equal(calc({entry:5.52,drop:10,shares:100}).chosen.pressure,6526);
assert.throws(()=>calc({shares:150}));
assert.throws(()=>calc({drop:100}));
assert.throws(()=>calc({cap:undefined}));
const q={close:10,ma20:9,r20:8,r5:2,high20:12,cross:0,vx:.9,nets:[5000],atr:.5,
  change:[9.9,9.8,9,null,9.8,9.7,null,null,null,null,'多头',1]};
const rows=overrides=>entryChecks({...q,...overrides},'新浪');
assert.equal(rows({})[0].status,'收盘条件符合');
assert.equal(rows({vx:1})[2].status,'收盘条件符合');
const br={high20:9.9,cross:1,vx:1.5};
assert.equal(rows(br)[1].status,'收盘条件符合');
assert.deepEqual(rows({...br,vx:1.499})[1].failed,['放量']);
assert.equal(rows({...br,ft:-50})[1].status,'资金分歧');
assert.equal(rows({...br,atr:null})[1].status,'空间待核');
assert.equal(rows({high20:10.08})[0].status,'空间不抵费用');
assert.ok(rows({nets:[null]}).every(r=>r.status==='证据不全'));
assert.ok(rows({nets:[0]}).every(r=>r.failed.includes('净流入')));
''')


def test_batch_and_actual_book_are_independent():
    run(r'''
desk.candidates=[...top,'sh600000'];
const cfg={cash:20000,cap:400,fall:7,gap:10};
const x=desk.batchRisk(cfg);
assert.equal(x.rows.size,8);
assert.equal(x.rows.get(a).max,300);
assert.equal(x.rows.get('sz002032').max,0);
assert.equal(x.basket.cost,1323713);
assert.equal(x.basket.plan,100840);
assert.equal(x.basket.stress,140519);
assert.throws(()=>desk.batchRisk({...cfg,gap:5}),/压力跌幅/);
const accountData={cash:1000,equity:2222,positions:[{code:a,date:day,price:12.22,qty:100,fee:5.01}]};
const risk=desk.accountRisk(accountData,cfg);
assert.equal(risk.rows[0].cut,null);
assert.equal(risk.total.stress,13257);
assert.match(risk.rows[0].add.why.join(),/现金不足/);
assert.equal(Object.keys(data).length,0);
''')


def test_report_scenarios_and_draft():
    run(r'''
assert.match(result(),/一手假设需 1,227.01 元.*96.59 \/ 132.57 元.*个人上限待核/);
assert.doesNotMatch(result()+total(),/已持 0 股|上限 0 股|20,000.00/);
account('cash',3456); input('entry',15);
const snapshot=JSON.stringify(data);
click('start');
assert.match(result(),/上限 100 股/);
for(const pair of ['130.98 310.89','251.96 611.77','372.94 912.66','493.92 1,213.55'])assert.ok(result().includes(pair),result());
input('cap',200,'demo'); assert.match(result(),/上限 0 股/);
input('cap','','demo'); assert.match(result(),/上限 300 股/);
input('risk',200,'demo'); assert.match(result(),/上限 100 股/);
account('cash',2005.01); assert.match(result(),/上限 0 股/);
account('cash',2005.02); assert.match(result(),/上限 100 股/);
click('add'); assert.match(result(),/217.03/); assert.match(result(),/716.77/);
assert.match(result(),/市值减少 300.00/);
input('stress',18,'demo'); assert.match(result(),/516.88/);
click('dip'); assert.match(result(),/810.63 → 1,316.26/);
assert.match(result(),/20.00 18.50/); assert.match(result(),/上限 0 股/);
assert.match(result(),/510.63/);
click('top');
assert.match(total(),/13,237.13 · 66.19%/);
assert.match(total(),/1,008.40 · 5.04%/);
assert.match(total(),/1,405.19 · 7.03%/);
assert.match(total(),/404.72/);
assert.equal(JSON.stringify(data),snapshot);
click('restore'); assert.match(total(),/3,456.00/);
boot(); assert.match(node.innerHTML,/data-key="entry"[^>]*value="15"/);
select(b); assert.match(node.innerHTML,/data-key="entry"[^>]*value="5.92"/);
data.plans=[{code:b,day,asof:'2026-12-13',method:'波段趋势',entry:11,exit:10,risk:123},
 {code:b,day,asof:'2026-12-13',method:'短线接力',state:'已失效',entry:10,risk:50}];
events['desk:view']({detail:'risk'});
assert.match(node.innerHTML,/带入波段趋势计划/); assert.doesNotMatch(node.innerHTML,/带入短线接力计划/);
click('plan:0');
assert.equal(data.sizing.by[b].risk,123);
''')


def test_partial_fills_sell_freeze_and_fifo():
    run(r'''
account('cash',17994.98); input('mark',21); input('exit',19.5); input('stress',19);
click('lot'); input('date','2026-12-10',0); input('price',20,0); input('qty',100,0);
input('qty',200); click('buy'); input('done',100,1);
assert.match(total(),/账面现金 15,889.96 待买冻结 2,100.02 当前可用 13,789.94/);
assert.match(result(),/已持 200 股 · 当日锁定 100 · 待卖 0 · 可再卖 100 · 待买 100/);
input('qty',100,1); click('sell'); input('qty',100,2); input('price',22,2);
assert.match(result(),/待卖 100 · 可再卖 0/);
assert.match(total(),/当前可用 15,889.96/);
input('done',50,2); assert.match(result(),/已持 150 股 · 当日锁定 100 · 待卖 50 · 可再卖 0/);
input('done',100,2); assert.match(result(),/已售批次净损益 188.86/);
assert.match(result(),/压力整笔净损益 [^元]*−?\-22.13/);
input('qty',200,2); assert.match(result(),/当天买的不能卖/);
input('qty',100,2); input('side','sell'); input('qty',100); assert.match(result(),/可再卖 0 股/);
assert.match(result(),/本次按未卖出算/); assert.match(result(),/210.99 → 210.99/);
input('blocked',true); assert.match(result(),/无法交易，仍保留全部风险/);
''')


def test_account_copy_concentration_and_correlation():
    run(r'''
const acc={positions:[{code:b,qty:100,price:5.92,fee:5.01,date:day}],cash:9408,equity:10000,peak:11000};
desk.account=()=>acc; click('account');
account('fall',7); account('gap',10); input('risk',500); input('driver','能源'); input('driver','能源',b);
assert.match(result(),/上限 0 股.*回撤暂停.*单笔计划超限/);
account('stop',12); account('peak',10000); assert.match(result(),/回撤暂停/);
assert.equal(acc.peak,11000);
acc.peak=10000; events['desk:ledger']();
input('exit',11.83);
account('sector',150); assert.match(result(),/上限 100 股/);
account('theme',100); assert.match(result(),/上限 0 股/); assert.match(result(),/驱动超限/);
account('theme',150); assert.match(total(),/驱动 · 能源 2/); assert.match(total(),/10 1.00 2/);
assert.match(total(),/全仓跳空 −5% 90.70 0.91% 9,909.30/);
assert.match(total(),/驱动 · 能源 累计跌 15% 272.10/);
assert.match(total(),/组合波动与压力情景 · 10\/10 个可比日/);
stocks[b].series[3]=null; input('risk',501); assert.match(total(),/8 — 1/);
assert.match(total(),/组合波动与压力情景 · 8\/10 个可比日 组合日波动 —/);
account('peak',11000); account('stop',9); assert.match(result(),/回撤暂停/);
account('resume',5); account('paused',true); account('peak',10700); assert.match(result(),/上限 0 股/);
account('peak',10200); assert.match(result(),/上限 0 股.*恢复须本人确认/);
account('paused',false); assert.match(result(),/上限 100 股/);
account('keep',9400); assert.match(result(),/可用现金不足/);
assert.equal(data.sizing,undefined); assert.equal(acc.peak,10000);
click('restore'); assert.match(result(),/未填现金/);
acc.positions[0].date='2026-12-10'; acc.pending={[b]:100}; select(b); click('account');
assert.match(result(),/待卖 100 · 可再卖 0/);
input('side','sell'); input('qty',100); assert.match(result(),/本次按未卖出算/);
''')


def test_automatic_ledger_reprices_without_reusing_generated_fields():
    run(r'''
const acc={positions:[{code:b,qty:100,price:3,fee:5,date:dates[0]}],cash:19400,equity:20000,
  peak:20000,marks:{[b]:6},pending:{[b]:100}};
desk.account=()=>acc;
data.plans=[{code:a,day,asof:day,method:'波段趋势',entry:12,exit:11.5,risk:65,state:'未触发'},
  {code:b,day,asof:day,method:'持有',exit:5.2,state:'持有中'}];
data.batch={cash:99999,fall:5,gap:10,cap:200};
events['desk:view']({detail:'risk'});
assert.match(result(),/未触发.*计划价 12.00.*11.50 \/ 10.80/);
assert.match(result(),/账本现金 19,400.00 账本净资产 20,000.00 .*组合已有风险 85.27/);
assert.match(result(),/上限 100 股/);
assert.doesNotMatch(result()+total(),/99,999/);
desk.ledgerConflicts=()=>['持仓收盘缺失或与账本冲突'];
events['desk:ledger']();
assert.match(node.innerHTML,/账本冲突.*风险预算待核/);
assert.doesNotMatch(node.innerHTML,/20,000\.00|85\.27|上限 100 股/);
desk.ledgerConflicts=()=>[];
events['desk:ledger']();
assert.match(result(),/账本净资产 20,000\.00 .*组合已有风险 85.27/);
input('entry',11.9); input('risk',1000); input('qty',100);
assert.match(result(),/手填价 11.90.*单股累计 1.5% 最多 65.00 元/);
select(b); assert.match(result(),/账本收盘 6.00.*本股已有风险 85.27/);
assert.match(result(),/上限 0 股.*本股有待卖股份/);
assert.match(result(),/已持 100 股.*待卖 100 · 可再卖 0/);
assert.equal(acc.positions[0].qty,100);
acc.marks[b]=6.2; acc.cash=19380; acc.pending={}; events['desk:ledger']();
assert.match(result(),/账本收盘 6.20.*组合已有风险 105.27.*待卖 0 · 可再卖 100/);
select(a); assert.match(result(),/手填价 11.90.*试买 100 股/);
input('entry',''); data.plans.push({...data.plans[0],state:'已失效'});
events['desk:view']({detail:'risk'}); assert.match(result(),/页面收盘 12.22.*11.61 \/ 11.00/);
assert.equal(data.sizing,undefined);
desk.account=()=>null; events['desk:ledger']();
assert.match(result(),/个人上限待核/); assert.doesNotMatch(result()+total(),/19,380|105.27|已持 100/);
''')


def test_automatic_budget_counts_existing_risk_and_rejects_unverified_inputs():
    run(r'''
const acc={positions:[{code:b,qty:1000,price:2,fee:5,date:day}],cash:14080,equity:20000,peak:20000};
desk.account=()=>acc; boot();
assert.match(result(),/组合已有风险 417.82.*上限 0 股.*组合计划超限/);
select(b); assert.match(result(),/单股累计超限/);
acc.positions=[]; acc.cash=20000; acc.peak=null; events['desk:ledger']();
assert.match(result(),/上限 0 股.*回撤未核/);
acc.peak=20000; acc.equity=acc.cash=18600; events['desk:ledger']();
assert.match(result(),/上限 0 股.*回撤暂停/);
acc.equity=acc.cash=20000; events['desk:ledger']();
assert.match(result(),/上限 200 股/);
input('risk',0); assert.match(result(),/上限 0 股.*单股计划超限/);
input('risk',''); input('exit',5.92); assert.match(result(),/上限 0 股.*计划退出价须低于/);
''')


def test_only_current_single_plan_is_used_automatically():
    run(r'''
const p={code:a,day,asof:day,method:'趋势',entry:10,exit:9,risk:22,due:'2026-12-14'};
for (const [list,reason] of [
  [[{...p,day:dates[0]}],/非同日行情/],
  [[{...p,due:'2026-12-13'}],/到期待核/],
  [[{...p,due:'2026-12-12'}],/到期待核/],
  [[p,{...p,method:'成长'}],/多份计划/],
  [[p,{code:a,day,method:'成长'}],/多份计划/],
  [[p,{...p,state:'已结束'}],/无对应计划/]
]) {
  data.plans=list; events['desk:view']({detail:'risk'});
  assert.match(result(),reason);
  assert.match(result(),/页面收盘 12.22.*11.36 \/ 11.00/);
  assert.doesNotMatch(node.innerHTML,/data-key="risk"[^>]*value="22"/);
}
data.plans=[p,{...p,method:'成长',state:'已失效'}]; events['desk:view']({detail:'risk'});
assert.match(result(),/计划价 10.00.*9.00 \/ 9.00/);
assert.equal(data.sizing,undefined);
''')


def test_ledger_issues_stop_new_risk_and_keep_draft_separate():
    run(r'''
account('cash',5432); input('entry',19); click('lot'); input('qty',100,0);
const draft=JSON.stringify(data.sizing);
const acc={positions:[],cash:20000,equity:20000,peak:20000};
desk.account=()=>acc;
let issues=['曾触及 7% 回撤暂停线，恢复须本人确认','对账有差异','净值或历史回撤待核'];
desk.ledgerIssues=()=>issues;
boot();
assert.match(result(),/页面收盘 12.22.*上限 0 股.*曾触及 7%.*对账有差异.*历史回撤待核/);
assert.doesNotMatch(result()+total(),/5,432.00|已持 100 股|19.00 元/);
input('qty',0); assert.match(result(),/暂停新增额度.*对账有差异/);
input('qty',''); input('entry',12); input('risk',1000); account('cash',80000);
assert.match(result(),/上限 0 股.*对账有差异/);
assert.equal(JSON.stringify(data.sizing),draft); assert.equal(acc.cash,20000);
issues=[]; events['desk:ledger']();
assert.match(result(),/手填价 12.00.*上限 100 股/);
assert.match(total(),/账面现金 20,000.00/);
click('restore'); assert.match(result(),/手填价 19.00.*已持 100 股/);
assert.match(total(),/账面现金 5,432.00/);
events['desk:ledger'](); assert.match(total(),/账面现金 5,432.00/);
assert.equal(JSON.stringify(data.sizing),draft);
''')
