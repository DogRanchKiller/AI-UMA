"""把 desk_review 的真实输出交给私站页面脚本，检查今天、消息、成绩的文字。"""
from hashlib import sha256
import json
import shutil
import subprocess

import pytest

from ashare import assets
from ashare.wealth_policy import assess
from test_wealth_policy import AT, CASH, DAY, INPUT, PLAN, QUOTE, desk

pytestmark = pytest.mark.skipif(not shutil.which('node'), reason='需要 Node 运行私站页面脚本')
C = 'sh600001'
DOM = r"""
const node = () => ({dataset:{}, style:{}, addEventListener(){}, querySelector:()=>null, querySelectorAll:()=>[],
  setAttribute(){}, removeAttribute(){}, append(){}, replaceChildren(){}});
const nodes = {};
const document = {...node(), getElementById:id=>nodes[id]??=node(), querySelector:()=>node(), body:node(), documentElement:node()};
const window = node(), location = {hash:'', search:''};
const addEventListener = () => {};
globalThis.BroadcastChannel = undefined;
"""
SETUP = r"""
const assert = require('node:assert/strict');
own = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
data = {summary:{}, cards:[], personalBook:true};
const plain = html => html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ');
"""


def run(tmp_path, own, script):
    own = own | dict(opened_at=AT, state=dict(version=0), events=[])
    code = DOM + '\n'.join(assets.text(f'wealth-{n}.js') for n in ('desk','book','own','workspace')) + SETUP + script
    file = tmp_path/'page.cjs'
    file.write_text(code, encoding='utf8')
    done = subprocess.run([shutil.which('node'), str(file)], input=json.dumps(own), capture_output=True, encoding='utf8')
    assert not done.returncode, done.stderr[-1500:]


def test_desk_respects_first_and_keeps_only_unsent_draft_between_pulses(tmp_path):
    run(tmp_path,dict(research_status='缺资料',plans=[]),r"""
desk.code='sh600000';desk.phase='竞价揭晓';desk.tape={samples:{sh600000:'quote1'}};
own.pulse={id:'v1',at:own.opened_at,watch:{},sectors:[],gaps:[],first:null,ranked:[{code:desk.code,reason:'仅供观察',qualified:false}]};
assert.match(plain(deskBrief({profit:null},desk.phase,'')),/本档暂无首选/);
const before=deskThread();before.topic='plan';before.turns.push({q:'为何换股'});before.draft='还未发送';
own.pulse.id='v2';const after=deskThread();assert.notEqual(before,after);
assert.equal(after.draft,'还未发送');assert.equal(after.topic,'');assert.deepEqual(after.turns,[]);
desk.tape.samples.sh600000='quote2';assert.notEqual(after,deskThread());
own.pulse.first=desk.code;own.pulse.ranked[0].qualified=true;
assert.match(plain(deskBrief({profit:null},desk.phase,'')),/仅供观察/);
""")


def test_desk_parallel_versions_and_empty_sample_reload(tmp_path):
    run(tmp_path,dict(plans=[]),r"""
const code='sh600000',base=own,host=byId('own'),pending={};
view='home';host.contains=()=>false;
Object.assign(data,{marketDay:'2026-12-30',marketIndex:true,groups:{short:[code]}});
openingMarket=()=>'行情';ownPages.home=()=>`简报 ${own.pulse?.id} 分时 ${desk.tape?.pulse}`;
globalThis.fetch=url=>new Promise(resolve=>pending[url]=body=>resolve({ok:true,json:async()=>body}));
const tick=()=>new Promise(setImmediate);
const book=id=>({...base,pulse:id?{id,ranked:[]}:null});
const tape=pulse=>({pulse,phase:'尾盘',samples:{[code]:'empty'}});
(async()=>{
  for(const first of ['/office','/book']){
    own=undefined;desk.tape=null;desk.stale=false;
    const loading=renderOwn();
    pending[first](first==='/office'?tape('v2'):book('v1'));await tick();
    assert.equal(desk.stale,false);assert.equal(desk.tape?.pulse,first==='/office'?'v2':undefined);
    if(first==='/office') pending['/book'](book('v1'));else pending['/office'](tape('v2'));
    await loading;await tick();assert.match(host.innerHTML,/已暂停问答.*重新读取/);
    assert.equal(desk.tape,null);assert.doesNotMatch(host.innerHTML,/v1|v2/);
  }
  const retry=renderBook();pending['/office'](tape('v2'));await tick();assert.equal(desk.tape,null);
  pending['/book'](book('v2'));await retry;await tick();assert.match(host.innerHTML,/简报 v2 分时 v2/);
  const old=deskThread();old.turns.push({q:'旧问题'});old.topic='trend';old.draft='草稿';
  const same=loadDeskTape();pending['/office'](tape('v2'));await same;assert.equal(deskThread(),old);
  const change=loadDeskTape();pending['/office'](tape('v3'));await change;
  await deskSend('追问');assert.equal(desk.stale,true);assert.equal(desk.threads.size,0);
  own=book('v3');alignDeskTape(tape('v3'));assert.equal(deskThread().draft,'草稿');
  assert.equal(deskThread().topic,'');assert.deepEqual(deskThread().turns,[]);
  own=book(null);alignDeskTape(tape(undefined));assert.equal(desk.stale,false);
})().catch(e=>{console.error(e);process.exit(1)});
""")


def review(tmp_path, receipt=None, trade=None, **plan):
    root = tmp_path/'ai_million'
    (root/'delivery').mkdir(parents=True, exist_ok=True)
    if receipt:
        path = root/'delivery'/(sha256(b'p1').hexdigest()+'.json')
        path.write_text(json.dumps(dict(time=AT, finish=AT) | receipt))
    if trade:
        book = dict(trades=[dict(code=C, message_id='p1', action='买入', finish=AT, fee=500) | trade],
                    days=[], positions={}, pending=[])
        (root/'account.json').write_text(json.dumps(book))
    return desk(tmp_path, dict(action='买入', target_pct=10) | plan, {C:QUOTE})


@pytest.mark.parametrize('receipt,label', [
    (None,'未发送'), (dict(status='blocked'),'发送前受阻'), (dict(status='rejected',errcode=40003),'明确拒绝'),
    (dict(status='unknown'),'结果未知'), (dict(status='accepted',errcode=0),'已受理')])
def test_message_states_never_claim_receipt(tmp_path, receipt, label):
    own = review(tmp_path, receipt)
    run(tmp_path, own, f"const label={json.dumps(label)};" + r"""
const text = plain(ownMessages());
assert.ok(text.includes(label), text);
assert.doesNotMatch(text, /已收到|已送达|已读|undefined|null|虚构|演练/);
assert.equal(text.includes('实收 未确认'), ['结果未知','已受理'].includes(label));
assert.equal(text.includes('错误码 40003'), label==='明确拒绝');
assert.equal(text.includes('入账待核'), label==='已受理');
assert.match(text, /盘前/);
assert.match(plain(ownToday()), new RegExp('微信 '+label));
""")


def test_session_check_keeps_page_offline_and_leaves_only_when_expired(tmp_path):
    run(tmp_path, review(tmp_path), r"""
const app = byId('app'), hint = node(), retry = node(), left = [], timers = [];
const offline = {...node(), open:false, querySelector:s=>s==='p'?hint:retry,
  showModal(){this.open=true}, close(){this.open=false}};
document.createElement = () => offline;
location.replace = url => left.push(url);
globalThis.setTimeout = (fn, ms) => timers.push([fn, ms]);
globalThis.clearTimeout = () => {};
byId('trial-refresh').disabled = true;
renderOwn = () => {};
let reply, reads = 0;
globalThis.fetch = async () => reply();
resumeBook = () => reads++;
const settle = () => new Promise(setImmediate);
const good = () => ({ok:true, status:200, json:async()=>({remaining:600})});
(async () => {
  reply = good; watchSession(); await settle();
  assert.deepEqual([app.hidden, offline.open, left.length, reads], [false, false, 0, 0]);
  for (const fail of [()=>{throw TypeError('offline')}, ()=>({ok:false, status:502})]) {
    reply = fail; timers.at(-1)[0](); await settle();
    assert.deepEqual([app.hidden, offline.open, left.length], [true, true, 0]);
    assert.match(hint.textContent, /已隐藏.*重试/);
    assert.equal(timers.at(-1)[1], 60000);
    offline.open = false; offline.onclose(); assert.ok(offline.open);
    const before = reads;
    reply = good; retry.onclick(); await settle();
    assert.deepEqual([app.hidden, offline.open, left.length, reads], [false, false, 0, before+1]);
  }
  reply = () => ({ok:false, status:401}); timers.at(-1)[0](); await settle();
  assert.deepEqual(left, ['/desk.html']);
  let drop;
  reply = () => new Promise((_, no) => drop = no); timers.at(-1)[0]();
  document.createElement = () => ({...node(), submit(){}}); byId('lock').onclick();
  drop(TypeError('aborted')); await settle();
  assert.deepEqual([offline.open, left.length], [false, 1]);
})().catch(e => {console.error(e); process.exit(1)});
""")


def test_background_session_check_never_reveals_account(tmp_path):
    run(tmp_path, review(tmp_path), r"""
const app = byId('app'), left = [], live = new Map(), on = {}, asked = [];
const offline = {...node(), open:false, querySelector:node, showModal(){this.open=true}, close(){this.open=false}};
document.createElement = () => offline;
document.addEventListener = window.addEventListener = (name, fn) => on[name] = fn;
location.replace = url => left.push(url);
let id = 0;
globalThis.setTimeout = (fn, ms) => (live.set(++id, [fn, ms]), id);
globalThis.clearTimeout = key => live.delete(key);
byId('trial-refresh').disabled = true;
renderOwn = () => {};
globalThis.fetch = () => new Promise((yes, no) => asked.push({yes, no}));
const settle = () => new Promise(setImmediate);
const good = {ok:true, status:200, json:async()=>({remaining:600})};
const minute = () => [...live.values()].filter(t => t[1]===60000);
const back = hidden => {document.hidden = hidden; on.visibilitychange()};
(async () => {
  watchSession(); asked[0].yes(good); await settle();
  assert.deepEqual([app.hidden, minute().length], [false, 1]);
  // 后台不再定时核对
  back(true);
  assert.deepEqual([app.hidden, minute().length], [true, 0]);
  // 返回后等核对成功才显示
  back(false); await settle();
  assert.deepEqual([app.hidden, asked.length], [true, 2]);
  asked[1].yes(good); await settle(); assert.equal(app.hidden, false);
  // 在途成功或失败在后台晚到，返回后旧响应也不算数
  for (const late of [r => r.yes(good), r => r.no(TypeError('offline')), r => r.yes({ok:false, status:502})]) {
    minute()[0][0](); const old = asked.at(-1);
    back(true); late(old); await settle();
    assert.deepEqual([app.hidden, offline.open, minute().length], [true, false, 0]);
    back(false); asked.at(-1).yes(good); await settle(); assert.equal(app.hidden, false);
  }
  minute()[0][0](); const old = asked.at(-1);
  back(true); back(false); old.yes(good); await settle(); assert.equal(app.hidden, true);
  asked.at(-1).yes(good); await settle(); assert.equal(app.hidden, false);
  // 解析正文途中切后台
  let body;
  minute()[0][0](); asked.at(-1).yes({ok:true, status:200, json:()=>new Promise(yes => body = yes)}); await settle();
  back(true); body({remaining:600}); await settle(); assert.equal(app.hidden, true);
  back(false); asked.at(-1).yes(good); await settle();
  // 往返缓存
  on.pagehide(); assert.deepEqual([app.hidden, minute().length], [true, 0]);
  on.pageshow({persisted:true}); await settle(); assert.equal(app.hidden, true);
  asked.at(-1).yes(good); await settle(); assert.equal(app.hidden, false);
  // 返回后会话已失效：全程不显示，直接去登录
  back(true); back(false); asked.at(-1).yes({ok:false, status:401}); await settle();
  assert.deepEqual([app.hidden, left], [true, ['/desk.html']]);
  // 到期计时在后台仍有效
  back(true); [...live.values()].find(t => t[1]===600000)[0](); assert.equal(left.length, 2);
})().catch(e => {console.error(e); process.exit(1)});
""")


def test_staying_on_page_rereads_book_quietly(tmp_path):
    run(tmp_path, review(tmp_path), r"""
const live = new Map(), on = {}, urls = [], status = byId('status');
document.createElement = () => ({...node(), open:false, querySelector:node, showModal(){this.open=true}, close(){this.open=false}});
document.addEventListener = window.addEventListener = (name, fn) => on[name] = fn;
let id = 0, book, signals = [];
globalThis.setTimeout = (fn, ms) => (live.set(++id, [fn, ms]), id);
globalThis.clearTimeout = key => live.delete(key);
byId('trial-refresh').disabled = true;
globalThis.fetch = async (url, init) => {
  urls.push(url); signals.push(init.signal);
  return url==='/session' ? {ok:true, status:200, json:async()=>({remaining:600})} : book();
};
const settle = () => new Promise(setImmediate);
const minute = async () => {[...live.values()].find(t => t[1]===60000)[0](); await settle(); await settle()};
const first = own, next = {...own, research:'新的判断'};
byId('own').contains = () => false;
(async () => {
  view = 'home'; sheet.open = false; watchSession(); await settle();
  assert.deepEqual(urls, ['/session']);
  book = async () => ({ok:true, json:async()=>next}); await minute();
  assert.deepEqual(urls, ['/session','/session','/book']);
  assert.ok(signals.every(s => s instanceof AbortSignal));
  assert.equal(own, next); assert.ok(!status.textContent);
  book = async () => ({ok:false, status:502}); await minute();
  assert.equal(own, next); assert.match(status.innerHTML, /没取到最新账本.*请勿按旧数据操作.*重试/);
  book = async () => ({ok:true, json:async()=>first}); await minute();
  assert.equal(own, first);
  // 表单打开或页面在后台时不重读
  const reads = () => urls.filter(u => u==='/book').length, before = reads();
  sheet.open = true; await minute(); assert.equal(reads(), before);
  sheet.open = false; document.hidden = true; on.visibilitychange(); await settle();
  assert.equal(reads(), before); assert.ok(![...live.values()].some(t => t[1]===60000));
})().catch(e => {console.error(e); process.exit(1)});
""")


@pytest.mark.parametrize('first', [True, False])
@pytest.mark.parametrize('status', [200, 502])
def test_book_arriving_after_logout_is_dropped(tmp_path, status, first):
    run(tmp_path, review(tmp_path), f"const status={status}, first={json.dumps(first)};" + r"""
const on = {}, asked = [], left = [], fresh = {...own, research:'迟到的判断'};
let gone = false, submitted = 0;
const find = document.getElementById;
document.getElementById = id => gone ? null : find(id);
document.body.replaceChildren = () => {gone = true};
document.createElement = () => ({...node(), open:false, querySelector:node, showModal(){this.open=true}, close(){this.open=false}, submit(){submitted++}});
document.addEventListener = window.addEventListener = (name, fn) => on[name] = fn;
location.replace = url => left.push(url);
globalThis.setTimeout = () => 0; globalThis.clearTimeout = () => {};
byId('trial-refresh').disabled = true; byId('own').contains = () => false;
globalThis.fetch = url => url==='/session' ? Promise.resolve({ok:true, status:200, json:async()=>({remaining:600})}) : new Promise(yes => asked.push(yes));
const settle = () => new Promise(setImmediate);
const reply = {ok:status===200, status, json:async()=>fresh};
(async () => {
  view = 'home'; sheet.open = false; if(first) own = undefined;
  const before = own; watchSession(); await settle();
  const late = renderOwn(); const host = byId('own'), html = host.innerHTML;
  byId('lock').onclick(); assert.deepEqual([gone, submitted], [true, 1]);
  asked[0](reply); await late;
  assert.equal(own, before); assert.equal(host.innerHTML, html);
  // 跳转前切回前台或地址变化，都不再核对或重画
  on.visibilitychange(); route(); await settle();
  assert.deepEqual([asked.length, left], [1, []]);
  on.pageshow({persisted:true}); assert.deepEqual(left, ['/desk.html']);
  // 页面仍在时照常显示
  gone = false; const live = renderOwn(); asked[1]({ok:true, json:async()=>fresh}); await live;
  assert.equal(own, fresh); assert.match(byId('own').innerHTML, /迟到的判断|今天/);
})().catch(e => {console.error(e); process.exit(1)});
""")


def test_session_reply_after_expiry_is_dropped(tmp_path):
    run(tmp_path, review(tmp_path), r"""
const timers = [], asked = [], left = [];
let gone = false;
const find = document.getElementById;
document.getElementById = id => gone ? null : find(id);
document.body.replaceChildren = () => {gone = true};
document.createElement = () => ({...node(), open:false, querySelector:node, showModal(){this.open=true}, close(){this.open=false}});
location.replace = url => left.push(url);
globalThis.setTimeout = (fn, ms) => timers.push([fn, ms]); globalThis.clearTimeout = () => {};
byId('trial-refresh').disabled = true; renderOwn = () => {};
globalThis.fetch = () => new Promise((yes, no) => asked.push({yes, no}));
const settle = () => new Promise(setImmediate);
const good = {ok:true, status:200, json:async()=>({remaining:600})};
(async () => {
  for (const late of [r => r.yes(good), r => r.no(TypeError('offline'))]) {
    gone = false; timers.length = asked.length = left.length = 0;
    watchSession(); asked[0].yes(good); await settle();
    timers.find(t => t[1]===60000)[0](); timers.find(t => t[1]===600000)[0]();
    late(asked[1]); await settle();
    assert.deepEqual([gone, left], [true, ['/desk.html']]);
  }
})().catch(e => {console.error(e); process.exit(1)});
""")


def test_plan_expires_while_page_stays_open(tmp_path):
    run(tmp_path, review(tmp_path), r"""
const until = new Date(Date.parse(own.opened_at.slice(0,19)+'Z')+60000).toISOString().slice(0,19)+'+08:00';
const real = Date.now; ownRead = real();
assert.equal(past(until), false);
Date.now = () => ownRead+59000; assert.equal(past(until), false);
Date.now = () => ownRead+60000; assert.equal(past(until), true);
Date.now = () => ownRead-3600000; assert.equal(past(until), false);
""")


def test_only_reads_have_a_time_limit(tmp_path):
    run(tmp_path, review(tmp_path), r"""
const signals = [];
globalThis.fetch = async (url, init) => (signals.push(init.signal), {ok:true, json:async()=>({})});
(async () => {
  await requestBook({op:'read'}); await requestBook({op:'confirm'}); await requestBook('a,b', true);
  assert.deepEqual(signals.map(Boolean), [true, false, false]);
})().catch(e => {console.error(e); process.exit(1)});
""")


def test_message_shows_receipt_only_when_recorded(tmp_path):
    own = review(tmp_path, dict(status='accepted', errcode=0))
    own['reminders'][0]['received'] = DAY+'T10:05:00+08:00'
    run(tmp_path, own, "assert.match(plain(ownMessages()), /实收 已收到 12-17 10:05/);")


def test_expired_provisional_and_masked_messages(tmp_path):
    expired = review(tmp_path, until=DAY+'T10:00:00+08:00', check='09:50')
    run(tmp_path, expired, r"""
assert.match(plain(ownMessages()), /已过期.*原定检查 09:50/);
assert.doesNotMatch(plain(ownMessages()), /下次检查/);
""")
    trade = dict(qty=0, unfilled=None, provisional=True, booking_state='暂估', reason='推送价待核')
    run(tmp_path, review(tmp_path, dict(status='accepted',errcode=0), trade), r"""
assert.match(plain(ownMessages()), /已受理 暂估.*模拟入账 暂估，推送价待核/);
""")
    own = review(tmp_path, dict(status='accepted',errcode=0), dict(qty=700, booking_state='部分入账', reason='盘口不足'))
    run(tmp_path, own, r"""
assert.match(plain(ownMessages()), /部分入账 700 股，盘口不足/);
masked = true;
assert.doesNotMatch(plain(ownMessages()), /700/);
""")


def test_missing_comparisons_and_results_stay_unknown(tmp_path):
    run(tmp_path, review(tmp_path), r"""
const text = plain(ownResults());
for (const name of ['A1','A2','D1']) assert.ok(text.includes(name), text);
assert.match(text, /没取到已核日结/);
assert.doesNotMatch(text, /0\.00|undefined|null/);
own.comparisons[0] = {account:'A1', day:'2026-12-16', status:'已结算', equity:2012250, total_return:.006125, reason:null};
assert.match(plain(ownComparisons()), /A1 截至 12-16.*20,122\.50.*\+0\.61%/);
own.plans = []; own.reminders = [];
for (const [status, reason] of [['主动空仓','保留现金'],['研究失败','研究失败']]) {
  own.research_status = status; own.research = reason;
  assert.ok(plain(ownToday()).includes(status));
  assert.ok(plain(ownMessages()).includes(status+'，当日没有提醒'));
}
""")


def test_returns_round_like_public_page(tmp_path):
    values = [s*n/800 for n in range(400) for s in (1,-1)] + [n/99999 for n in range(-3000,3000,7)] + [.01005,-.01015,.00532]
    own = dict(values=values, signed=[f'{v*100:+.2f}%' for v in values], plain=[f'{v:.2%}' for v in values])
    run(tmp_path, own, r"""
assert.deepEqual([-.00125,.00125,-.00375,.00375].map(percent), ['-0.12%','0.12%','-0.38%','0.38%']);
own.values.forEach((v,i) => {
  assert.equal(plain(gain(v)).trim(), v===0 ? '+0.00%' : own.signed[i]);
  if (v) assert.equal(percent(v), own.plain[i]);
});
assert.equal(gain(null), '待核');
""")


@pytest.mark.parametrize('until,expired', [('10:13:04',True), ('10:13:05',True), ('10:13:06',False)])
def test_notice_expires_at_the_exact_second(tmp_path, until, expired):
    own = review(tmp_path, until=f'{DAY}T{until}+08:00')
    card = assess(**INPUT | dict(plan=PLAN | dict(until=f'{DAY}T{until}'), events=[CASH]))['regular']
    assert (card['reason']=='本版已过期，需重新复评') == expired
    run(tmp_path, own, f'const expired={json.dumps(expired)};' + r"""
assert.equal(plain(ownMessages()).includes('已过期'), expired);
assert.equal(plain(planRow(own.plans[0])).includes('原定检查'), expired);
""")
