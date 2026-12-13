"""用页面的实际引擎核对资金与份额，样本只读本地快照。"""
import json
from pathlib import Path
import shutil
import subprocess

import pytest

from ashare import allocation


def test_as_of():
    assert not allocation.build('2023-12-31')['funds']
    old = allocation.build('2025-01-23')['funds'][0]
    assert old['rows'][-1][0] == '2025-01-23'
    assert old['dividends'][-1] == ['2025-01-20', '2025-01-21', '2025-01-24', .142]
    assert not old['weights'] and not old['pcf']
    assert not allocation.build('2026-12-01')['funds'][0]['weights']
    funds = allocation.build('2026-12-11')['funds']
    assert [len(f['rows']) for f in funds] == [713, 713]
    assert [len(f['weights'][0]['members']) for f in funds] == [50, 300]
    assert [f['rows'][-1][1:] for f in funds] == [[3.412, 3.41, 7833.59], [4.067, 4.064, 6013.65]]
    assert [f['pcf'][0][3] for f in funds] == [500000, 900000]


@pytest.mark.skipif(not shutil.which('node'), reason='需 Node 运行实际配置脚本')
def test_allocation_engine():
    src = r'''
const assert = require('node:assert/strict');
const {validate,compare} = require('./ashare/assets/allocation.js');
const {funds,day} = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
const cfg = {initial:2000, monthly:0, weight:100, band:5, period:3, parts:2,
             fee:0, minimum:0, spread:0, interest:0, lot:100};
for (const f of funds) {
  validate(f,day);
  const {results,flows,stats} = compare(f,f.rows,{...cfg,initial:20000,monthly:1000,weight:60,minimum:5,fee:2,spread:1,interest:1});
  assert.equal(flows.length,36);
  assert.ok(stats.error > 0 && stats.error < .001);
  for (const r of results) {
    assert.equal(r.capital,5500000);
    assert.deepEqual(r.ledger.filter(x=>x.deposit).map(x=>[x.d,x.deposit]),flows);
    let cash = 0, shares = 0;
    for (const x of r.ledger) {
      cash += x.deposit + x.posted + x.income - x.gross - x.cost;
      shares += x.qty;
      assert.equal(shares,x.shares);
      assert.equal(cash,x.cash);
      assert.ok(x.cash>=0 && x.shares>=0 && x.qty%100===0);
    }
  }
}
const rows = [['2024-01-02',10,10,100],['2024-01-03',9,9,100],['2024-01-04',9,9,100]];
const f = {...funds[0],rows,pcf:[],weights:[],dividends:[['2024-01-02','2024-01-03','2024-01-04',1]]};
const {results:[hold],stats} = compare(validate(f,day),rows,cfg);
assert.deepEqual(hold.ledger.map(x=>[x.cash,x.due,x.value]),[[0,0,200000],[0,20000,200000],[20000,0,200000]]);
assert.equal(hold.paid,20000);
assert.equal(hold.drawdown,0);
assert.equal(stats.gap,0);
assert.equal(stats.error,0);
assert.equal(compare(f,rows.slice(1),cfg).results[0].paid,0);
const noPay = {...f,dividends:[['2024-01-02','2024-01-03',null,1]]};
assert.equal(compare(noPay,rows,cfg).results[0].due,20000);
const partial = {...f,dividends:null};
assert.equal(compare(partial,rows,cfg).stats.gap,undefined);
const rr = [['2024-01-02',10],['2024-01-03',8],['2024-02-01',8],['2024-02-02',10]];
const [h,dca] = compare(partial,rr,{...cfg,monthly:1000}).results;
assert.equal(h.recovered,null);
assert.ok(Math.abs(h.drawdown+.2)<1e-9);
assert.equal(h.cash,100000);
assert.equal(dca.shares,300);
assert.equal(compare(partial,rr,cfg).results[0].recovered,'2024-02-02');
const up = [['2024-01-02',10],['2024-01-03',20],['2024-02-01',20],['2024-04-01',20]];
const [, , calendar, band] = compare(partial,up,{...cfg,initial:20000,weight:50,minimum:5}).results;
assert.deepEqual(calendar.ledger.map(x=>x.qty),[1000,0,0,-200]);
assert.deepEqual(band.ledger.map(x=>x.qty),[1000,0,-200,0]);
assert.equal(band.cash,1399000);
assert.equal(band.costs,1000);
assert.equal(compare(partial,rr,{...cfg,initial:1000,minimum:5}).results[0].shares,0);
const stop = [['2024-01-02',10,null,null,false],['2024-01-03',8]];
assert.equal(compare(partial,stop,cfg).results[0].trades,0);
for (const bad of [{rows:[rows[0],rows[0]]},{rows:[rows[0],['2024-02-30',2]]},
                   {rows:[rows[0],['2024-01-03',-2]]},{priceType:'adjusted'},
                   {benchmark:'价格指数'},{dividends:[...f.dividends,...f.dividends]},
                   {pcf:[['2024-01-02','是',false,100]]},
                   {weights:[{...funds[0].weights[0],members:[['000001','甲',80]]}]}]) {
  assert.throws(()=>validate({...f,...bad},day));
}
'''
    subprocess.run(['node', '-e', src], cwd=Path(__file__).parents[1], check=True,
                   input=json.dumps(allocation.build('2026-12-11'), allow_nan=False), encoding='utf-8')
