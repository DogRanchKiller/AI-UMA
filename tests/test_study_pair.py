"""离线页使用的持仓、换股与共同下跌试算。"""
from pathlib import Path
import subprocess


def test_partial_switch_fees_and_locked_exposure():
    script = r'''
const fs = require('node:fs'), assert = require('node:assert/strict');
for (const name of ['trade-cost','study-pair']) {
  require('node:vm').runInThisContext(fs.readFileSync(`ashare/assets/${name}.js`,'utf8'));
}
const a = {code:'sh600000', close:10}, b = {code:'sz000001', close:12.5};
const run = fields => studyStress(a,b,{cash:'300',qty:'500',pending:'100',today:'200',
  dropA:'7',dropB:'10',sale:'100',...fields});
const r = run({});
assert.deepEqual([r.sellable,r.pending,r.today,r.hold,r.locked,r.frozen],[200,100,200,35000,14000,7000]);
assert.deepEqual([r.need,r.balance,r.combined],[125501,-95501,undefined]);
assert.deepEqual([r.saleFee,r.proceeds,r.afterSale,r.reduced,r.switched],[551,99449,3948,28551,41552]);
assert.equal(run({cash:'1255.00'}).combined,undefined);
assert.equal(run({cash:'1255.01'}).combined,48001);
const unknown = run({cash:''});
assert.deepEqual([unknown.balance,unknown.afterSale,unknown.switched],[undefined,undefined,undefined]);
assert.equal(run({sale:'',dropB:''}).hold,35000);
assert.equal(run({dropA:'',dropB:''}).hold,undefined);
assert.equal(run({dropA:'0.05'}).hold,0);
for (const fields of [{sale:'201'},{pending:'301'},{today:''},{qty:'-1'},{qty:'2e5'},
                     {cash:'0.009'},{dropA:'100.01'},{dropB:'-5'}]) assert.ok(run(fields).error);
assert.ok(studyStress(a,a,{}).error);
'''
    subprocess.run(['node', '-e', script], cwd=Path(__file__).resolve().parents[1], check=True)
