"""匿名交割记录直接跑浏览器账本；不依赖行情文件或真实的浏览器存储。"""
import subprocess
from pathlib import Path


def test_journal_replay_and_storage():
    script = r'''
const assert = require('node:assert/strict');
const fs = require('node:fs'), vm = require('node:vm');
const source = ['journal-core','journal'].map(n=>fs.readFileSync(`ashare/assets/${n}.js`,'utf8')).join('\n;\n');
const sizing = ['trade-cost','sizing'].map(n=>fs.readFileSync(`ashare/assets/${n}.js`,'utf8')).join('\n;\n');
const dates = ['2026-12-09','2026-12-10','2026-12-11'], [a,b,c] = dates;
const code = 'sh600009', stock = {close:19, series:[999, 999, 999]};
const store = new Map();
let writable = true;
function page(stocks = {[code]:stock}, market = dates) {
  const desk = {day:c, dates:market, bookDates:dates, code, stocks, top:[], esc:v => String(v ?? '').replaceAll('<','&lt;'), methods:['波段趋势'],
    read:(k,f) => store.has(k) ? structuredClone(store.get(k)) : f,
    save:(k,v) => writable && !!store.set(k,structuredClone(v))};
  const fields = {}, root = {scrollIntoView(){}, insertAdjacentHTML(_,s){this.innerHTML+=s},
    querySelector(k){return fields[k] ??= {scrollIntoView(){}}}};
  const risk = {addEventListener(){},querySelector:()=>({})};
  const document = {getElementById:id => id==='risk'?risk:root, addEventListener(){}};
  vm.runInNewContext(sizing, {document,window:{desk}});
  vm.runInNewContext(source, {document,window:{desk,confirm:()=>true}});
  if (!store.has('journal')) {
    assert.equal(desk.ledgerIssues()[0], '尚无可核入金记录');
    assert.equal(desk.ledgerConflicts().length, 0);
  }
  const click = (journal, value = '') => root.onclick({target:{closest:() => ({dataset:{journal},value})}});
  return {click, html:() => root.innerHTML, account:() => structuredClone(desk.account()),
    risk:()=>desk.accountRisk(desk.account(),{fall:7,gap:10,cap:400}),
    load(rows) {
      root.querySelector('#journal-json').value = JSON.stringify(rows);
      click('import');
      return fields['#journal-message'].textContent;
    }};
}
const deposit = {date:a,type:'入金',amount:10000};
const buy = {date:a,type:'买入',code,qty:200,price:20.30,fee:5.03,ref:20,method:'波段趋势',plan:'P1'};
const sell = {date:b,type:'卖出',code,qty:100,price:22,fee:6.12,ref:22.10};
const mark = (date,price) => ({date,type:'收盘',code,price});
const base = (date,level) => ({date,type:'基准',index:'全收益',level});
let p = page();
assert.equal(p.account(),null);
p.click('demo');
assert.match(p.html(), /假设示例/);
assert.match(p.html(),/含费胜率<\/span><b>50.00%/);
assert.match(p.html(),/持有交易日<\/span><b>1.5/);
assert.equal(p.account(),null);
assert.equal(store.size,0);
p.click('demo');
const ledger = [deposit,buy,mark(a,20.3),{date:b,type:'待卖',code,qty:200},sell,mark(b,21),
  {date:b,type:'红利',amount:30,code,method:'波段趋势',plan:'P1'},
  {date:c,type:'红利税',amount:3,code,method:'波段趋势',plan:'P1'},
  {date:c,type:'出金',amount:500},base(a,100),base(c,105),
  {date:c,type:'对账',amount:7655.85,code,qty:100}];
assert.match(p.load(ledger),/已导入/);
p = page();
const acc = p.account();
assert.equal(acc.cash,7655.85);
assert.equal(acc.equity,9555.85);
assert.equal(acc.pending[code],100);
assert.deepEqual(acc.positions,[{code,qty:100,price:20.3,fee:2.51,date:a}]);
assert.match(p.html(),/待卖：sh600009 100 股/);
assert.match(p.html(),/1 条现金和个股余额相符/);
assert.match(p.html(),/多付或少收 70.00 元/);
assert.match(p.html(),/\+161\.36/);
assert.match(p.html(),/-132\.51/);
assert.match(p.html(),/-444\.15/);
assert.match(p.html(),/\+55\.85/);
assert.match(p.html(),/P1/);
assert.match(p.html(),/波段趋势/);
assert.match(p.load([deposit,buy,{...buy,date:b},{...sell,qty:201}]),/T\+1.*200 股/);
assert.match(p.load([deposit,buy,{type:'待卖',date:a,code,qty:100}]),/T\+1/);
store.set('plans',[{id:'later',code,asof:'2026-12-13'}]);
assert.match(p.load([deposit,{...buy,plan:'later'}]),/保存日晚于流水/);
assert.match(p.load([deposit,{...buy,price:50}]),/现金不足/);
assert.match(p.load([deposit,{...buy,fee:''}]),/实际税费/);
assert.match(p.load([{...deposit,date:'2026-02-30'}]),/日期/);
assert.match(p.load([deposit,{...buy,code:'sz300001'}]),/主板/);
assert.match(p.load([deposit,buy,mark(a,21),mark(a,22)]),/收盘价/);
assert.deepEqual(p.account(),acc);
p.click('remove',1);
assert.deepEqual(p.account(),acc);
writable = false;
assert.match(p.load([deposit]),/未保存/);
assert.deepEqual(p.account(),acc);
writable = true;
assert.match(p.load([deposit,buy]),/已导入/);
assert.equal(p.account().peak,null);
assert.equal(p.account().equity,9734.97);
assert.match(p.html(),/缺收盘价 2 天/);
assert.match(p.html(),/缺 2026-12-09 出入金日点位/);
p.click('undo');
assert.deepEqual(page().account(),acc);
stock.rawCents = [2030, 2100, 1900];
assert.match(p.load([deposit,buy]),/已导入/);
assert.equal(p.account().peak,10134.97);
assert.equal(p.account().equity,9734.97);
assert.match(p.load([deposit,{...buy,qty:5800,price:1,fee:5.51},{...sell,qty:2500,price:1,fee:0}]),/已导入/);
assert.equal(p.account().positions[0].fee,3.13);
delete stock.rawCents;
stock.close = null;
assert.match(p.load([deposit,buy]),/已导入/);
assert.equal(p.account().equity,null);
assert.equal(p.account().peak,null);
assert.match(p.html(),/缺收盘价 3 天/);
assert.match(p.html(),/组合权重和压力情景待核/);
assert.match(p.html(),/失效价待核 · 1 批/);
assert.doesNotMatch(p.html(),/0 批收盘触及/);
assert.doesNotMatch(p.html(),/全仓跳空/);
assert.match(p.load([deposit,{...buy,price:10,fee:0,qty:1000},mark(a,11),
  {...deposit,date:b},{...buy,date:b,price:10,fee:0,qty:1000},mark(b,10.50),mark(c,9.45),
  base(a,100),base(b,110),base(c,99)]),/已导入/);
assert.equal(p.account().equity,18900);
assert.equal(p.account().peak,21000);
assert.match(p.html(),/-1\.00%/);
assert.match(p.html(),/-10\.00%/);
assert.match(p.html(),/-1100\.00/);
assert.match(p.load([deposit,buy,{...buy,date:b,price:21,plan:'P2'},
  {...sell,date:c,qty:300,fee:7.01},{...sell,date:c,qty:100,fee:6}]),/已导入/);
assert.deepEqual(p.account().positions,[]);
assert.equal(p.account().cash,10516.93);
assert.match(p.html(),/盈利 2 笔、亏损 0 笔、持平 0 笔/);
assert.match(p.html(),/持有交易日<\/span><b>1.5/);
assert.equal(p.account().equity,10516.93);
assert.match(p.html(),/当前空仓/);
assert.match(p.html(),/已清仓记录 · 1 轮/);
assert.match(p.html(),/\+516\.93/);
assert.match(p.html(),/现金和个股股数/);
assert.match(p.load([{date:a,type:'未成交',code,note:'排不到'}]),/已导入/);
assert.equal(p.account(),null);
const other='sh600004', market=Array.from({length:8},(_,i)=>'2026-12-0'+(i+1)).concat(dates);
const series=[10,11,10,11,10,11,10,11,10,11,10];
const stocks = {[code]:{close:25,industry:'航空',series,rawCents:[1000,1000,2500]},
  [other]:{close:10,industry:'航空',series:[...series],rawCents:[1000,1000,1000]}};
const original = {code,id:'P1',asof:a,reason:'旧版<证据>',counter:'反证甲',leave:'退出甲',variable:'油价',exit:10};
store.set('plans',[original,{...original,id:'P2',asof:c,reason:'事后理由',exit:5},{...original,id:'P3',code:other}]);
store.set('sizing',{rows:[],by:{[code]:{driver:'草稿因素',mark:99}}});
const first = {...buy,price:10,fee:0}, reopened = {...first,date:c,qty:100};
p=page(stocks,market);
assert.match(p.load([deposit,first,{...sell,qty:200,price:10,fee:0},{...first,date:b},
  {...first,code:other,plan:'P3',qty:100,date:b},reopened,mark(c,10),{date:c,type:'待卖',code,qty:100}]),/已导入/);
const originalHTML = p.html();
assert.equal(p.risk().equity,1000000);
assert.equal(p.risk().rows.find(x=>x.before.code===code).before.value,300000);
assert.equal(page(stocks,market).html(),originalHTML);
for (const s of ['持仓 2 只 · 占总资产 40.00% · 较上日 +10.00 个百分点','航空 40.00% · 1 对高联动',
    '3 批收盘触及失效价（可核 3/3 批）','驱动 · 油价','200 → 300 股','已清仓记录 · 1 轮','旧版&lt;证据>',
    '退出：退出甲','T+1 锁定 100 股 · 待卖 100 股 · 可再报卖 100 股','当日锁定及待卖冻结合计约 2,000.00 元'])
  assert.ok(originalHTML.includes(s),s);
assert.match(originalHTML,/全仓下跌 10%<\/th><td>400.00<\/td><td>4.00%<\/td><td>9,600.00/);
assert.doesNotMatch(originalHTML,/事后理由|草稿因素|旧版<证据>/);
stocks[other].series[5]=null;
assert.match(page(stocks,market).html(),/联动待核 · 1 对[\s\S]*<td>8<\/td><td>—<\/td>/);
stocks[other].series=market.map(()=>10);
assert.match(page(stocks,market).html(),/联动待核 · 1 对[\s\S]*<td>10<\/td><td>—<\/td>/);
assert.equal(store.get('sizing').by[code].mark,99);
'''
    result = subprocess.run(['node', '-'], input=script, cwd=Path(__file__).resolve().parents[1],
                            capture_output=True, encoding='utf-8', timeout=20)
    assert result.returncode == 0, result.stderr
