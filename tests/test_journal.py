"""匿名交割记录直接跑浏览器账本；不依赖行情文件或真实的浏览器存储。"""
import subprocess
from pathlib import Path


def test_journal_replay_and_storage():
    script = r'''
const assert = require('node:assert/strict');
const fs = require('node:fs'), vm = require('node:vm');
const source = fs.readFileSync('ashare/assets/journal.js', 'utf8');
const dates = ['2026-12-09','2026-12-10','2026-12-11'], [a,b,c] = dates;
const code = 'sh600009', stock = {close:19, series:[999, 999, 999]};
const store = new Map();
let writable = true;
function page() {
  const desk = {day:c, dates, code, stocks:{[code]:stock}, esc:v => String(v ?? ''), methods:['波段趋势'],
    read:(k,f) => store.has(k) ? structuredClone(store.get(k)) : f,
    save:(k,v) => writable && !!store.set(k,structuredClone(v))};
  const fields = {}, root = {scrollIntoView(){}, insertAdjacentHTML(_,s){this.innerHTML+=s},
    querySelector(k){return fields[k] ??= {scrollIntoView(){}}}};
  const document = {getElementById:() => root, addEventListener(){}};
  vm.runInNewContext(source, {document,window:{desk,confirm:()=>true}});
  const click = (journal, value = '') => root.onclick({target:{closest:() => ({dataset:{journal},value})}});
  return {click, html:() => root.innerHTML, account:() => structuredClone(desk.account()),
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
delete stock.rawCents;
stock.close = null;
assert.match(p.load([deposit,buy]),/已导入/);
assert.equal(p.account().equity,null);
assert.equal(p.account().peak,null);
assert.match(p.html(),/缺收盘价 3 天/);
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
assert.equal(p.account().equity,10516.93);
assert.match(p.html(),/\+516\.93/);
assert.match(p.html(),/现金和个股股数/);
assert.match(p.load([{date:a,type:'未成交',code,note:'排不到'}]),/已导入/);
assert.equal(p.account(),null);
'''
    result = subprocess.run(['node', '-'], input=script, cwd=Path(__file__).resolve().parents[1],
                            capture_output=True, encoding='utf-8', timeout=20)
    assert result.returncode == 0, result.stderr
