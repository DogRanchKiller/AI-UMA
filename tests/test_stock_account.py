"""个股与概览共用真实账本重放，避免给同一笔原仓重复分配计划风险。"""
import shutil
import subprocess

import pytest


@pytest.mark.skipif(not shutil.which('node'), reason='需要 Node 执行浏览器脚本')
def test_account_caps_conflict_and_stale_plan():
    subprocess.run(['node', '-e', r'''
const assert = require('node:assert/strict');
const day='2026-12-17', code='sz000001', now=new Date('2026-12-17T18:00:00+08:00');
const data={day, bookDates:[day], nextSession:'2026-12-18', prices:{}, stocks:{[code]:{close:10}}};
global.window={desk:{readOnlyJournal:true,bookDates:data.bookDates}};
global.document={getElementById:()=>null};
for (const file of ['trade-cost','journal','stock-account','stock-entry'])
  require('node:vm').runInThisContext(require('fs').readFileSync(`ashare/assets/${file}.js`,'utf8'));
const plan={code,day,method:'波段趋势',asof:day,due:'2026-12-21',state:'持有中',entry:10,exit:9,risk:300};
const journal=[{date:day,type:'入金',amount:100000},{date:day,type:'买入',code,qty:300,price:10,fee:5}];
const records={plans:[plan],journal};
const run=()=>stockAccount(data,code,key=>records[key],null,now);
const a=run();
assert.equal(a.cash,96995);assert.equal(a.budget,0);assert.equal(entryBudget(a).max,0);
assert.match(a.holding,/剩余可卖 0 股/);
plan.entry=11;plan.exit=10.1;assert.match(run().blocked,/失效价/);
plan.due=day;assert.equal(run().entry,10);
records.sizing={day,rows:[],keep:96500};assert.equal(run().cash,495);assert.equal(entryBudget(run()).max,0);
records.sizing={day,rows:[],weight:0};assert.equal(run().cap,0);
records.sizing.day='2026-12-16';assert.match(run().blocked,/草稿日期/);assert.equal(run().cash,undefined);
records.sizing.day=day;
const old=stockAccount(data,code,key=>records[key],null,new Date('2026-12-18T15:00:00+08:00'));
assert.match(old.blocked,/行情日期/);assert.equal(old.budget,undefined);assert.match(old.holding,/剩余可卖 0 股/);
records.sizing.paused=true;assert.match(run().blocked,/暂停/);
journal.push({date:day,type:'收盘',code,price:12});assert.throws(run,/冲突/);
'''], check=True, timeout=15)
