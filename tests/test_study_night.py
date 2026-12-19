"""用实际计费脚本核对隔夜压力，不依赖浏览器或行情。"""
from pathlib import Path
import subprocess


def run_js(checks):
    script = r'''
const fs = require('node:fs'), assert = require('node:assert/strict');
global.window = global;
for (const name of ['trade-cost','study-orders','study-switch','study-night']) {
  require('node:vm').runInThisContext(fs.readFileSync(`ashare/assets/${name}.js`,'utf8'));
}
const run = fields => studyNight({a:1000,b:1250,old:300,today:200,pending:100,bought:100,
  drop:'7.5',protect:'9.70',exit:'100',...fields});
'''
    subprocess.run(['node', '-e', script + checks], cwd=Path(__file__).resolve().parents[1], check=True)


def test_partial_protection_and_unsold_limit_down():
    run_js(r'''
const {lines} = run({});
assert.ok(lines.every(line => typeof line === 'string' && line.length));
const text = lines.join('\n');
for (const expected of [
  '今天可卖 200 股，另有 100 股待卖冻结', 'T+1 限制原股加仓 200 股、新股已买 100 股',
  '卖费 5.50 元，净回款 964.50 元', '原股仍按 500 股计风险，假设回款不增加实有余额',
  '原股 9.25 元，新股 11.56 元', '冻结部分账面损失 75.00 元',
  '未加仓 324.01 元，已加仓 479.03 元', '未加仓 284.51 元，已加仓 439.53 元',
  '少损失 39.50 元', '隔夜持股市值减少 394.00 元', '缺口为 180.00 元',
  '跌停（各跌 10%）且卖不出', '未加仓 430.01 元，已加仓 635.03 元',
  '未加仓 365.51 元，已加仓 570.53 元', '隔夜持股市值减少 525.00 元',
  '缺口为 280.00 元'
]) assert.ok(text.includes(expected), expected);
''')


def test_no_fill_and_cent_rounding():
    run_js(r'''
const locked = run({pending:300,bought:0,exit:'0',drop:'0.05'}).lines.join('\n');
assert.ok(locked.includes('今天可卖 0 股'));
assert.ok(locked.includes('卖费 0.00 元，净回款 0.00 元'));
assert.ok(locked.includes('未加仓 0.00 元，已加仓 5.02 元'));
assert.ok(locked.includes('未加仓 300.00 元，已加仓 505.02 元'));
const flat = run({today:0,bought:0,pending:0,exit:'300',drop:'0'}).lines.join('\n');
assert.ok(flat.includes('多损失 96.49 元'));
assert.ok(flat.includes('隔夜持股市值减少 0.00 元'));
assert.ok(run({exit:'200'}).lines);
''')


def test_invalid_inputs_and_frozen_shares():
    run_js(r'''
for (const fields of [{old:-1},{today:1.2},{pending:-1},{pending:301},{bought:'100'},
    {a:0},{b:1.25},{old:Number.MAX_SAFE_INTEGER},{exit:'201'},{exit:'-1'},
    {exit:''},{exit:'1.5'},{exit:0},{protect:'0'},{protect:'9.999'},{protect:'1e2'},
    {drop:'100.01'},{drop:'-1'},{drop:''},{drop:'2.123'}]) {
  const result = run(fields);
  assert.ok(result.error && !result.lines, JSON.stringify(fields));
}
''')


def test_switch_execution_prices_and_fees_carry_into_night_once():
    run_js(r'''
const r = studySwitch({qty:500,a:1000,b:1250,cash:'300',
  orders:'S 卖 300 10 部分成交\nB 买 200 12.5 撤单中\nC 买 100 12.5 全部成交',
  events:'S A 100 10.10 5.51\nB A 100 12.4 5.01\nC D 100 12.5 5.01\nC D 100 12.5 5.01'});
assert.equal(r.actual,447);
const text = run({old:500-r.sold,pending:r.pending,bought:r.bought,actual:r.actual,
  today:100,exit:'0',drop:'5'}).lines.join('\n');
assert.ok(text.includes('今天可卖 200 股，另有 200 股待卖冻结'));
assert.ok(text.includes('未加仓 319.53 元，已加仓 374.54 元'));
assert.ok(text.includes('未加仓 645.53 元，已加仓 750.54 元'));
''')
