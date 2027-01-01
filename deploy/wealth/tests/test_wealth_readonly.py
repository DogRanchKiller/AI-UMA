"""实际登录页会同时包含只读行情和旧演练预算。"""
import shutil

import pytest

from ashare import assets
from test_wealth_own import review, run


@pytest.mark.skipif(not shutil.which('node'), reason='需要 Node 运行私站页面脚本')
def test_market_login_renders_home_without_replay(tmp_path):
    run(tmp_path, review(tmp_path), assets.text('wealth-exception.js') + r"""
const payload={
  personalBook:true, privateGate:true, marketOnly:true, ledger:true, budgets:[{}],
  cards:[{at:'2026-12-25T15:00:00',label:'收盘对账'}],marketIndex:true,marketDay:'2026-12-25',
  groups:{short:['sh600001']},summary:{sh600001:['样例','行业',1.23,null]},quoteVersion:'test'
};
const calls=[], book=own;
own=undefined;
globalThis.fetch=async (path,options)=>{
  calls.push(path);
  const op=options.body && JSON.parse(options.body).op;
  const tape={day:'2026-12-25',phase:'休市',routine:{},rows:{sh600001:[]},refs:{},quoteVersion:'test'};
  // 香港只读服务对演练请求返回 HTTP 200 和业务错误，不能用断网替代。
  const result=path==='/book'&&op==='read'?book:path==='/session'?{remaining:600}:
    path==='/office'&&op==='desk-tape'?tape:path==='/market-index.json'?
      {quoteVersion:'test',marketDay:payload.marketDay,summary:payload.summary}:{error:'行情只读，暂未开放写入'};
  return {ok:true,status:200,clone(){return this},json:async()=>result};
};
document.body.classList={remove(){}};
document.createElement=()=>({...node(),querySelector:node});
byId('title').focus=()=>{};
byId('stock-search').querySelector=()=>({value:''});
byId('own').contains=()=>false;
byId('trial-refresh').disabled=true;
for(const id of ['updates','push-controls','trial-toggle']) nodes[id]=false;
globalThis.scrollTo=globalThis.setTimeout=()=>{};
(async()=>{
  const ready=openDesk(payload);
  assert.match(byId('own').innerHTML,/样例[\s\S]*\+1\.23%/);
  assert.doesNotMatch(byId('own').innerHTML,/个人账本未开账/);
  await ready;
  await new Promise(setImmediate);
  assert.equal(byId('title').textContent,'今天');
  assert.match(byId('caption').textContent,/香港行情 · 只读 · 收盘资料 2026-12-25/);
  assert.match(byId('own').innerHTML,/市场与资金/);
  assert.match(byId('own').innerHTML,/休市简报/);
  assert.equal(byId('lock').textContent,'退出');
  byId('mask').onclick();
  await new Promise(setImmediate);
  assert.ok(calls.includes('/session') && calls.includes('/book'));
  assert.ok(!calls.includes('/exception'));
})().catch(e=>{console.error(e);process.exit(1)});
""")
