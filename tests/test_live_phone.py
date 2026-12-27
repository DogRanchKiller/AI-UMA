"""盘中页自动取数时段、盘口快照、竞价、线上换版和点评：用 node 跑页面里的真函数。"""
import json
import shutil
import subprocess
from datetime import datetime

import pandas as pd
import pytest

from ashare import daily, live, paths

node = pytest.mark.skipif(not shutil.which('node'), reason='需要 Node 跑页面脚本')

LISTS = [{'code': 'sh600001', 'name': '甲', 'list': 'first', 'close': 10.0, 'amount': 2e8},
         {'code': 'sh600002', 'name': '乙', 'list': 'first', 'close': 20.0, 'amount': None}]
DATA = {'day': '2026-12-04', 'made': '12-04 18:02', 'lists': LISTS, 'days': [], 'notes': {'day': '', 'items': []}}

# 假时钟（北京时间）、假 DOM；页面脚本从 const CFG 起到 boot() 之前原样跑
PROBE = r'''
const vm = require('node:vm'), fs = require('node:fs'), els = {};
let now = Date.parse(process.argv[2] + '+08:00');
class Clock extends Date { constructor(...a) { super(...(a.length ? a : [now])); } static now() { return now; } }
const el = id => els[id] || (els[id] = {id, hidden: true, disabled: false, innerHTML: '', textContent: '', className: '',
                                        classList: {toggle() {}}, addEventListener(k, f) { this[k] = f; }});
const links = ['盘中', '复盘', '历史'].map(v => ({dataset: {v}, setAttribute() {}, removeAttribute() {}}));
const doc = {hidden: false, title: '', getElementById: el, addEventListener(k, f) { this[k] = f; },
             querySelectorAll: s => s === '.site a[data-v]' ? links : []};
const store = {};
const c = vm.createContext({Date: Clock, document: doc, location: {hash: ''}, window: {}, els, addEventListener() {},
  localStorage: {getItem: k => store[k] ?? null, setItem: (k, v) => { store[k] = v; }, removeItem: k => { delete store[k]; }},
  TextEncoder, TextDecoder, AbortController, setTimeout: () => 1, clearTimeout() {}, setInterval: () => 1,
  setClock: t => { now = Date.parse(t + '+08:00'); }, flush: () => new Promise(r => setImmediate(r))});
const ev = s => vm.runInContext(s, c);
ev(fs.readFileSync('page.js', 'utf8'));
ev(fs.readFileSync('body.js', 'utf8')).then(x => console.log(JSON.stringify(x)), e => { console.error(e); process.exitCode = 1; });
'''

# 腾讯一行：3 现价 4 昨收 5 开盘 6 量 30 时间 32 涨幅 35「价/量/成交额（元）」47/48 涨停价/跌停价
QQ = r'''
const qq = (code, price, pre, time, amount) => {
  const v = Array(52).fill('');
  Object.assign(v, {1: 'A' + code.slice(-1), 2: code.slice(2), 3: price, 4: pre, 5: price, 6: 1000, 9: price, 10: 50, 20: 0,
                    30: time, 32: ((price / pre - 1) * 100).toFixed(2), 33: price, 34: price, 35: price + '/1000/' + amount,
                    47: (pre * 1.1).toFixed(2), 48: (pre * 0.9).toFixed(2), 49: 3.5});
  return 'v_' + code + '="' + v.join('~') + '";';
};
'''


def _run(tmp_path, body, online=False, at='2026-12-07T09:20:00'):
    raw = live.page(None if online else DATA, online=online)
    (tmp_path / 'page.js').write_text(raw[raw.index('const CFG = '):raw.index('boot().catch(')], 'utf8')
    (tmp_path / 'body.js').write_text('(async () => {\n' + QQ + f'const DATA = {json.dumps(DATA)};\n' + body + '\n})()', 'utf8')
    (tmp_path / 'probe.cjs').write_text(PROBE, 'utf8')
    out = subprocess.run([shutil.which('node'), 'probe.cjs', at], cwd=tmp_path, capture_output=True, encoding='utf8')
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


# 按来源数请求：东财资金 2 个、东财池子 3 个、腾讯 1 个。9:25 以前腾讯给的还是上一个交易日收盘
COUNT_SETUP = r'''
const REQ = [];
get = async url => {
  const k = url.includes('fflow') ? 'flow' : url.includes('Pool') ? 'pools' : 'quotes';
  REQ.push(k);
  if (k === 'flow') return {data: {klines: []}};
  if (k === 'pools') return {rc: 0, data: {tc: 0, pool: [], qdate: 20261204}};
  const t = Date.now() >= Date.parse('2026-12-07T09:25:00+08:00')
    ? new Date(Date.now() + 8 * 3600e3).toISOString().replace(/\D/g, '').slice(0, 14) : '20261204150000';
  return qq('sh600001', 10.5, 10, t, 1.2e7) + qq('sh600002', 19.6, 20, t, 3e6);
};
render = () => {};
Object.assign(S, {ready: true, data: DATA});
const calls = () => REQ.splice(0).sort().join() || '-', out = {};
'''
COUNT = COUNT_SETUP + r'''
start(); await flush();
out.open = calls();
for (const t of TIMES) { setClock('2026-12-07T' + t); tick(); await flush(); out[t] = calls(); }
return out;
'''
ALL6 = 'flow,flow,pools,pools,pools,quotes'


@node
def test_link_data_time_is_separate_from_refresh_and_lunch(tmp_path):
    got = _run(tmp_path, '''
      S.data = DATA;
      Object.assign(S.pools, {day: today(), at: Date.now()});
      Object.assign(S.flow, {day: today(), at: Date.now(), rows: [{day: today(), hm: '10:06'}]});
      const late = linkState('flow');
      Object.assign(S.quotes, {day: today(), at: Date.now(), data: new Map([['sh600001', {ts: Date.now() - 180000}]])});
      const oldQuote = linkState('quotes');
      S.flow.rows = [];
      const empty = linkState('flow');
      Object.assign(S.flow, {day: '2026-12-04', rows: [{day: '2026-12-04', hm: '15:00'}]});
      const previous = linkState('flow');
      setClock('2026-12-07T12:40:00');
      Object.assign(S.flow, {day: today(), at: Date.now(), rows: [{day: today(), hm: '11:30'}]});
      const noon = linkState('flow');
      setClock('2026-12-07T13:01:00');
      const resume = linkState('flow');
      setClock('2026-12-07T13:05:00');
      const stopped = linkState('flow');
      return {late, oldQuote, empty, previous, noon, resume, stopped};''', at='2026-12-07T10:20:00')
    assert all(got[k][0] == 'warn' for k in ('late', 'oldQuote', 'empty', 'previous', 'stopped'))
    assert '10:06' in got['late'][1] and '10:20:00' in got['late'][1]
    assert got['noon'][0] == got['resume'][0] == 'ok'


@node
def test_link_checks_each_requested_stock_and_its_quote_time(tmp_path):
    got = _run(tmp_path, '''
      S.data = {...DATA, lists: [...DATA.lists, {...DATA.lists[0], list: 'breakout'}]};
      const a = qq('sh600001', 10.5, 10, '20261207101958', 1e7);
      const b = qq('sh600002', 19.6, 20, '20261207101956', 1e6);
      async function check(text) {
        get = async () => text;
        Object.assign(S.quotes, await loadQuotes(), {at: Date.now()});
        return linkState('quotes');
      }
      const fresh = await check(a + b), mixed = await check(a + b.replace('101956', '100000'));
      statusBox();
      const banner = els['status-errs'].innerHTML;
      const missing = await check(a), duplicate = await check(a + a + b);
      const invalid = await check(a + qq('sh600002', 0, 20, '20261207102000', 1e6));
      const future = await check(a + b.replace('101956', '102001'));
      const stopped = b.split('~'); stopped[40] = 'S';
      const excluded = a.replace('A1', 'ST甲');
      const paused = await check(excluded + stopped.join('~'));
      S.watch = {codes: ['sh600001', 'sh600003']};
      const watch = await check(a + b);
      const filtered = await check(a + stopped.join('~') + qq('sh600003', 5, 5, '20261207101959', 1e6).replace('A3', 'ST丙'));
      S.watch = null;
      setClock('2026-12-07T13:01:00');
      const lunch = await check(a.replace('101958', '130059') + b.replace('101956', '112900'));
      setClock('2026-12-07T13:01:01');
      const behind = linkState('quotes');
      return {fresh, mixed, banner, missing, duplicate, invalid, future, paused, watch, filtered, lunch, behind};
    ''', at='2026-12-07T10:20:00')
    assert got['fresh'][0] == got['lunch'][0] == got['filtered'][0] == 'ok'
    assert '可用 2/2' in got['fresh'][1] and '可用 1/1' in got['filtered'][1]
    assert '停牌 1' in got['filtered'][1] and '名称排除 1' in got['filtered'][1]
    assert got['paused'][0] == 'idle' and '无适用股票' in got['paused'][1]
    assert '10:00:00–10:19:58' in got['mixed'][1] and '10:20:00 取到' in got['mixed'][1]
    assert '名单行情' in got['banner'] and '#links' in got['banner']
    for key, reason in [('mixed', '滞后 1'), ('behind', '滞后 1'), ('missing', '缺报 1'), ('duplicate', '重复 1'),
                        ('invalid', '无效 1'), ('future', '无效 1'), ('watch', '可用 2/3')]:
        assert got[key][0] == 'warn' and reason in got[key][1]


@node
def test_home_uses_quote_times_even_when_pools_are_newer(tmp_path):
    got = _run(tmp_path, '''
      S.data = DATA; S.view = '今天'; S.ready = true;
      $('view-f').contentDocument = document;
      $('today-quotes').dataset = {};
      get = async () => qq('sh600001', 10.5, 10, '20261207101958', 1e7) +
                        qq('sh600002', 19.6, 20, '20261207101803', 1e6);
      Object.assign(S.quotes, await loadQuotes(), {at: Date.now(), next: Date.now() + MIN});
      tick();
      const home = $('today-quotes'), first = home.textContent;
      setClock('2026-12-07T10:20:05');
      S.pools.at = Date.now(); tick();
      const behind = home.textContent, banner = $('status-at').textContent;
      S.quotes.error = '连接中断'; statusBox();
      return {first, behind, banner, failed: home.textContent};
    ''', online=True, at='2026-12-07T10:20:00')
    assert '可用 2/2' in got['first'] and '下次取数 10:21:00' in got['first']
    for key in ('behind', 'banner'):
        assert '滞后 1' in got[key] and '10:18:03–10:19:58' in got[key]
        assert '10:20:00 取到' in got[key] and '10:20:05' not in got[key]
    assert '报价更新失败' in got['failed'] and '再试 10:21:00' in got['failed']


@node
def test_quotes_alone_fetch_auction_at_0925(tmp_path):
    x = _run(tmp_path, 'const TIMES = ["09:24:50", "09:25:04", "09:25:05", "09:25:59", "09:29:59", "09:30:05"];' + COUNT)
    assert x == {'open': '-', '09:24:50': '-', '09:25:04': '-', '09:25:05': 'quotes', '09:25:59': '-',
                 '09:29:59': '-', '09:30:05': ALL6}


@node
def test_opened_after_0925_waits_for_the_open(tmp_path):
    # 9:27 打开：打开时取过一次竞价，下一次就是 9:30:05，不在 50 秒后再取
    x = _run(tmp_path, 'const TIMES = ["09:27:50", "09:28:05", "09:30:04", "09:30:05"];' + COUNT, at='2026-12-07T09:27:00')
    assert x == {'open': 'quotes', '09:27:50': '-', '09:28:05': '-', '09:30:04': '-', '09:30:05': ALL6}


@node
@pytest.mark.parametrize(('at', 'state'), [('2026-12-05T10:10:00', '休市'), ('2026-12-07T09:00:00', '还没开盘'),
                                         ('2026-12-07T12:00:00', '午休'), ('2026-12-07T15:01:00', '已收盘')])
def test_no_automatic_quotes_outside_market_but_manual_refresh_works(tmp_path, at, state):
    x = _run(tmp_path, COUNT_SETUP + '''
      start(); await flush(); statusBox();
      out.state = els['status-text'].textContent;
      out.open = calls();
      take({}, {...DATA, lists: DATA.lists.slice(0, 1)});
      await flush(); out.changed = calls();
      els.refresh.click(); await flush(); out.manual = calls(); out.lock = els.refresh.disabled;
      tick(); await flush(); out.after = calls();
      return out;''', at=at)
    assert x == {'state': state + ' · 行情暂停自动更新', 'open': '-', 'changed': '-',
                 'manual': ALL6, 'lock': True, 'after': '-'}


@node
def test_missed_deadline_is_rechecked_on_wake_and_reopens_on_schedule(tmp_path):
    x = _run(tmp_path, COUNT_SETUP + '''
      start(); await flush(); out.open = calls();
      for (const [stamp, hidden] of [['07T11:30:05',true], ['07T11:31:05',false], ['07T13:00:04',false],
          ['07T13:00:05',false], ['07T15:00:05',true], ['07T15:30:00',false], ['12T10:00:00',false],
          ['14T09:25:05',false], ['14T09:30:05',false]]) {
        setClock('2026-12-' + stamp); document.hidden = hidden;
        document.visibilitychange(); await flush(); out[stamp] = calls();
      }
      return out;''', at='2026-12-07T11:28:05')
    assert x == {'open': ALL6, '07T11:30:05': '-', '07T11:31:05': '-', '07T13:00:04': '-', '07T13:00:05': ALL6,
                 '07T15:00:05': '-', '07T15:30:00': '-', '12T10:00:00': '-', '14T09:25:05': 'quotes', '14T09:30:05': ALL6}


@node
def test_online_page_reloads_itself_for_new_code(tmp_path):
    x = _run(tmp_path, '''
      const seen = [], store = {};
      globalThis.sessionStorage = {getItem: k => store[k] ?? null, setItem: (k, v) => { store[k] = v; }};
      Object.assign(location, {pathname: '/ashare-live/', hash: '#v=盘中', replace: u => seen.push(u)});
      render = () => {};
      // t 时刻 tick 一次；shown：刚打开或切回这一页过了几秒
      const at = (t, shown) => { setClock('2026-12-07T' + t); S.shownAt = Date.now() - shown * 1e3; tick(); return seen.length; };
      Object.assign(S, {ready: true, data: {...DATA, shell: CFG.shell}});
      const out = {same: at('11:40:00', 600)};
      S.data = {...DATA, shell: 'ffffffffffff'};
      out.unsaved = at('11:40:00', 600);               // 密钥没存在本机：重新载入会要密码，不换
      localStorage.setItem('ashare-live-key', JSON.stringify({salt: 'AAAA', iter: 1, key: 'AAAA'}));
      Object.assign(out, {trading: at('10:00:00', 600), auction: at('09:26:00', 600), back: at('10:00:00', 20),
                          again: at('11:40:00', 600)});
      store['ashare-shell-try'] = 'abcdefabcdef';      // 上一版试过的记录不挡这一版
      out.lunch = at('11:40:00', 600);
      return {...out, url: seen[0], shell: /^[0-9a-f]{12}$/.test(CFG.shell)};''', online=True)
    # 版本一样不动；密钥没存住不换；交易时间、集合竞价时正看着的不换；刚切回来 20 秒的换；同一版只试一次；午休换
    assert x == {'same': 0, 'unsaved': 0, 'trading': 0, 'auction': 0, 'back': 1, 'again': 1, 'lunch': 2,
                 'url': '/ashare-live/?v=ffffffffffff#v=盘中', 'shell': True}


@node
def test_eastmoney_every_two_minutes_quotes_every_minute(tmp_path):
    x = _run(tmp_path, 'const TIMES = ["09:31:05", "09:32:04", "09:32:05", "09:33:05", "09:34:05"];' + COUNT,
             at='2026-12-07T09:30:05')
    assert x == {'open': ALL6, '09:31:05': 'quotes', '09:32:04': '-', '09:32:05': ALL6, '09:33:05': 'quotes',
                 '09:34:05': ALL6}


@node
def test_next_trading_day_schedule(tmp_path):
    x = _run(tmp_path, '''
      const iso = ms => new Date(ms + 8 * 3600e3).toISOString().slice(0, 19);
      const fri = Date.parse('2026-12-04T15:05:00+08:00');
      return ['quotes', 'flow', 'pools'].map(k => iso(nextAt(fri, '2026-12-04', k)));''')
    assert x == ['2026-12-07T09:25:05', '2026-12-07T09:30:05', '2026-12-07T09:30:05']


@node
def test_auction_columns_only_between_0925_and_0930(tmp_path):
    x = _run(tmp_path, '''
      get = async () => qq('sh600001', 10.5, 10, '20261207092503', 1.2e7) + qq('sh600002', 19.6, 20, '20261207092503', 3e6);
      render = () => {};
      S.data = DATA;
      const look = () => ({body: els['list-body'].innerHTML, note: els['list-note'].textContent, lines: listLines()});
      setClock('2026-12-07T09:25:05'); await run('quotes'); listBox(); statusBox();
      const auc = Object.assign(look(), {status: els['status-text'].textContent});
      setClock('2026-12-07T09:30:05'); await run('quotes'); listBox();
      return {auc, open: look()};''')
    auc, opened = x['auc'], x['open']
    assert '<th>现价</th><th>竞价涨幅</th><th>占昨日成交</th><th class="c">状态</th>' in auc['body']
    rows = {r.split('</td>')[0]: r for r in auc['body'].split('<tr><td class="name">')[1:]}
    assert '<td title="竞价成交 1200万，昨日成交 2.00亿">6.0%</td>' in rows['甲']       # 1.2e7 ÷ 2e8
    assert '<td title="竞价成交 300万">—</td>' in rows['乙']                           # 名单里没有成交额
    assert '腾讯行情 09:25:05（集合竞价）' in auc['note']
    assert auc['status'] == '集合竞价已出 · 9:30 开始更新'
    assert '竞价高开 1、低开 1' in auc['lines'][0] and auc['lines'][1] == '竞价涨停 0 只，竞价跌停 0 只。'
    assert '<th>涨跌</th>' in opened['body'] and '占昨日成交' not in opened['body']
    assert '集合竞价' not in opened['note'] and '：涨 1、跌 1' in opened['lines'][0]


# 两轮同一批名单，第二轮倒序。实页离线验收也可将 QQ + BOOK 放在模拟时钟、名单 DATA 的环境中执行。
BOOK = r'''
const quote = (code, t, price, fields) => {
  const row = qq(code, price, code === 'sh600001' ? 10 : 20, t, 1050000).split('~');
  Object.assign(row, fields);
  return row.join('~');
};
const first = '20261207103004', second = '20261207103104';
const batch1 = quote('sh600001', first, 10.5, {9:10.49, 10:1160, 19:10.51, 20:2000}) +
               quote('sh600002', first, 22, {10:1100, 19:0, 20:0});
const batch2 = quote('sh600002', second, 22, {10:1000, 19:0, 20:0}) +
               quote('sh600001', second, 10.5, {6:1310, 9:10.49, 10:1280, 19:10.50, 20:800, 35:'10.5/1310/1375500'});
const load = async (at, reply) => {
  setClock('2026-12-07T' + at);
  get = async () => reply;
  await run('quotes');
};
S.data = DATA;
'''


@node
def test_book_two_snapshots_observe_same_price_volume_and_seal(tmp_path):
    out = _run(tmp_path, BOOK + '''
      await load('10:30:06', batch1);
      const initial = bookContent('sh600001');
      const btn = {id:'book-first-sh600001', dataset:{book:'sh600001'}};
      let opened = false, focused = false;
      document.getElementById(btn.id).focus = () => { focused = true; };
      els.book.showModal = () => { opened = true; };
      els['list-body'].click({target:{closest: s => s === 'button[data-book]' ? btn : null}});
      await load('10:31:06', batch2);
      const current = els['book-body'].innerHTML, limit = bookContent('sh600002');
      els.book.close();
      return {first:initial, second:current, limit, opened, focused, body:els['list-body'].innerHTML};''')
    assert out['opened'] and out['focused'] and '盘口快照' in out['body']
    assert '等下一次连续报价再比较' in out['first'] and '区间成交' not in out['first']
    assert all(word in out['second'] for word in ('腾讯报价 10:31:04', '10:31:06 取到（相差 2 秒）', '10.49 元', '1,280 手', '0.01 元',
                                                 '与 10:30:04 比', '间隔 60 秒', '+120 手', '10.51 → 10.50 元', '310 手 · 325,500 元'))
    assert '-1,200 手' not in out['second'] and '封单' not in out['second']
    assert all(word in out['limit'] for word in ('无挂单', '0 手', '涨停封单', '2,200,000 元', '-220,000 元'))
    assert '买卖价差</dt><dd>—' in out['limit']


@node
def test_book_duplicate_cannot_be_current_or_previous_baseline(tmp_path):
    out = _run(tmp_path, BOOK + '''
      await load('10:30:06', batch1 + batch1);
      const duplicate = bookContent('sh600001');
      await load('10:31:06', batch2);
      return [duplicate,bookContent('sh600001')];''')
    assert '报价重复' in out[0] and '上次报价不连续' in out[1] and '区间成交' not in out[1]


@node
def test_book_rejects_stale_replayed_interrupted_and_reversed_quotes(tmp_path):
    out = _run(tmp_path, BOOK + '''
      const log = [], step = async (at, text) => {
        await load(at, text); log.push(bookContent('sh600001'));
      };
      render = () => {};
      await load('10:30:06', batch1);
      await step('10:31:06', batch1);
      await step('10:32:06', batch1);
      await step('10:33:06', batch2.replaceAll(second, '20261207103304'));
      await step('10:34:06', batch1.replaceAll(first, '20261207103404'));
      await step('10:34:08', batch2.replaceAll(second, '20261207103359'));
      await step('10:35:06', '');
      await step('10:36:06', batch1.replaceAll(first, '20261207103604'));
      await step('10:37:06', quote('sh600002', '20261207103704', 22, {}));
      await step('10:38:06', batch2.replaceAll(second, '20261207103804'));
      await step('10:39:06', batch2.replaceAll(second, '20261207103945'));
      await step('12:00:06', batch2.replaceAll(second, '20261207113000'));
      await step('13:00:06', batch1.replaceAll(first, '20261207130004'));
      await step('14:57:06', batch2.replaceAll(second, '20261207145704'));
      await step('15:00:06', batch2.replaceAll(second, '20261207150004'));
      await step('15:01:06', batch2.replaceAll(second, '20261204150004'));
      return log;''')
    reasons = ['报价时间未更新', '报价已过时', '上次报价不连续', '累计成交数据回退', '报价时间回退', '取数失败',
               '等下一次连续报价', '没有这只股票的报价', '等下一次连续报价', '晚于本机时间', '午休',
               '上次报价不连续', '收盘集合竞价', '已收盘', '不是今天的报价']
    for html, reason in zip(out, reasons, strict=True):
        assert reason in html and '区间成交' not in html


@node
def test_book_missing_fields_do_not_become_zero_or_change_events(tmp_path):
    out = _run(tmp_path, BOOK + '''
      await load('10:30:06', batch1);
      await load('10:31:06', quote('sh600001', second, 11, {19:0, 20:'  ', 10:'', 35:''}) +
        quote('sh600002', second, 22, {19:0, 20:0, 10:'-1'}));
      const ask = bookContent('sh600001'), bid = bookContent('sh600002');
      await load('10:40:06', quote('sh600001', '20261207104004', 10.5, {6:'', 19:10.51, 20:500}) +
        quote('sh600002', '20261207104004', 22, {19:0, 20:0, 10:''}));
      return {ask, bid, missing:bookContent('sh600001'), events:listChanges()?.ev, rows:els['list-body'].innerHTML};''')
    assert '封板不明' in out['ask'] and '无挂单' not in out['ask'] and '0 手 · —' in out['ask']
    assert '涨停封单</dt><dd>—' in out['bid'] and '封单变化</dt><dd>—' in out['bid']
    assert '缺成交量或现价' in out['missing'] and '没成交' not in out['missing']
    assert out['events'] == [] and 'NaN' not in out['rows']


@node
def test_online_rereads_data_every_minute_around_auction(tmp_path):
    x = _run(tmp_path, '''
      const t = s => Date.parse('2026-12-07T' + s + '+08:00');
      const every = ['09:24:59', '09:25:00', '09:34:59', '09:35:00', '14:00:00'].map(s => dataEvery(t(s)) / 60e3);
      let calls = 0;
      reloadData = () => { calls += 1; };
      render = () => {};
      Object.assign(S, {ready: true, key: 'k', dataAt: t('09:25:30')});
      const seen = [];
      for (const [s, dataAt] of [['09:26:00'], ['09:26:31'], ['10:01:01', '10:00:00'], ['10:05:01']]) {
        if (dataAt) S.dataAt = t(dataAt);
        setClock('2026-12-07T' + s); tick(); seen.push(calls);
      }
      return {every, sat: dataEvery(Date.parse('2026-12-05T09:30:00+08:00')) / 60e3, seen};''', online=True)
    assert x == {'every': [5, 1, 1, 5, 5], 'sat': 5, 'seen': [0, 1, 1, 2]}


@node
def test_resume_checks_published_index_without_extra_quote_requests(tmp_path):
    got = _run(tmp_path, COUNT_SETUP + '''
      Object.assign(S, {key: 'k', dataAt: Date.now()});
      let checks = 0;
      reloadData = () => { checks++; S.dataAt = Date.now(); };
      for (const source of Object.keys(LOADERS)) S[source].next = Date.now() + 2 * MIN;
      const snapshots = [];
      for (const [time, hidden] of [['10:00:59',false], ['10:01:01',true], ['10:01:02',false], ['10:01:04',false]]) {
        setClock('2026-12-07T' + time); document.hidden = hidden;
        document.visibilitychange({type:'visibilitychange'}); await flush();
        snapshots.push([checks, calls()]);
      }
      return snapshots;
    ''', online=True, at='2026-12-07T10:00:00')
    assert got == [[0, '-'], [0, '-'], [1, '-'], [1, '-']]


@node
def test_online_shows_when_this_version_went_up(tmp_path):
    x = _run(tmp_path, '''
      chart = kpis = parts = poolBox = poolTrend = idxBox = judgeBox = listBox = () => {};
      Object.assign(S, {data: DATA, sent: Date.parse('Fri, 04 Dec 2026 10:06:00 GMT')});   // 北京 12-04 18:06
      S.quotes.day = '2026-12-07';                                                        // 今天开市了
      const out = {};
      for (const s of ['09:39:00', '09:41:00']) { setClock('2026-12-07T' + s); out[s] = sentLate(); }
      S.quotes.day = '2026-12-04'; out.closed = sentLate();                               // 今天没开市：不说
      S.quotes.day = '2026-12-07'; render();
      Object.assign(out, {made: els.made.textContent, errs: els['status-errs'].innerHTML});
      S.sent = Date.parse('Mon, 07 Dec 2026 01:31:00 GMT');                               // 今天 9:31 更新过
      out.today = sentLate(); render(); out.made2 = els.made.textContent;
      return out;''', online=True)
    late = '这一版是 12-04 18:06 更新的，今天竞价后的新版还没到（电脑没开、推送失败或网站没部署都会这样）'
    assert x['09:39:00'] == '' and x['09:41:00'] == late and x['closed'] == ''
    assert x['made'] == '名单 12-04 周五 · 生成于 12-04 18:02 · 线上这一版 12-04 18:06 更新'
    assert '<li>线上：' + late + '</li>' in x['errs']
    assert x['today'] == '' and x['made2'].endswith('线上这一版 12-07 09:31 更新')


@node
def test_online_shares_inflight_pages_and_ignores_late_versions(tmp_path):
    got = _run(tmp_path, '''
      Object.assign(S, {ready: true, data: {pages_v: '1'}, key: {}, keyFor: 's/1'});
      const seen = [];
      let release;
      unseal = async box => box.payload;
      fetchBox = async (name, tag) => {
        seen.push(name);
        const box = {salt: 's', iter: 1, tag};
        if (name === 'pages-index.json') return {...box, payload: {v: S.data.pages_v, tags: {'复盘': S.data.pages_v, '历史': 'h'}}};
        if (tag === '1') await new Promise(resolve => { release = resolve; });
        return {...box, payload: {pages: {[name.slice(5, -5)]: tag}}};
      };
      location.hash = '#v=复盘';
      const old = Promise.all([route(), route()]);
      await flush();
      location.hash = '#v=历史'; await route();
      const history = els['view-f'].srcdoc;
      S.data = {pages_v: '2'}; S.pagesStale = true;
      location.hash = '#v=复盘'; await route();
      release(); await old;
      await getPages('历史'); await getPages('复盘');
      return [seen, history, els['view-f'].srcdoc, els['view-f'].hidden];''', online=True)
    assert got == [['pages-index.json', 'page-复盘.json', 'page-历史.json', 'pages-index.json', 'page-复盘.json'],
                   'h', '2', False]


@node
def test_online_rejects_wrong_revision_and_retries_without_whole_bundle(tmp_path):
    got = _run(tmp_path, '''
      Object.assign(S, {ready: true, data: {pages_v: 'new'}, key: {}, keyFor: 's/1'});
      const seen = [];
      let stale = true;
      reloadData = async () => seen.push('refresh');
      unseal = async box => box.payload;
      fetchBox = async (name, tag) => {
        seen.push(name);
        const box = {salt: 's', iter: 1};
        if (name === 'pages-index.json') return {...box, payload: {v: 'new', tags: {'历史': 'correct'}}};
        return {...box, tag: stale ? 'old' : tag, payload: {pages: {'历史': stale ? '旧' : '新'}}};
      };
      location.hash = '#v=历史'; await route();
      const failed = [els['view-f'].hidden, els['view-msg'].innerHTML.includes('再试一次')];
      stale = false; await route();
      return [seen, failed, els['view-f'].srcdoc];''', online=True)
    assert got == [['pages-index.json', 'page-历史.json', 'refresh', 'page-历史.json'], [True, True], '新']


@node
def test_push_keeps_reader_in_place(tmp_path):
    x = _run(tmp_path, '''
      // 假 iframe：记 srcdoc 设了几次；设了以后换成新文档（scrollY 回到 0，顶上多了竞价表）
      const win = (y, secs) => ({scrollY: y, to: null, scrollTo(_, v) { this.to = v; }, document: {
        querySelectorAll: () => secs.map(([id, top]) => ({id, getClientRects: () => [1], getBoundingClientRect: () => ({top})})),
        getElementById: id => { const s = secs.find(e => e[0] === id); return s && {getBoundingClientRect: () => ({top: s[1]})}; }}});
      const f = document.getElementById('view-f');
      let doc = 'old', sets = 0, next = null, onload = null;
      Object.defineProperty(f, 'srcdoc', {get: () => doc, set: v => { doc = v; sets += 1; if (next) f.contentWindow = next; }});
      f.addEventListener = (ev, fn) => { if (ev === 'load') onload = fn; };
      f.hidden = false;
      f.contentWindow = win(1500, [['mood', -1200], ['lists', -300], ['track', 400]]);   // 正读到「名单」往下 300
      location.hash = '#v=复盘';
      Object.assign(S, {ready: true, view: '复盘', pagesStale: true});
      getPages = async () => ({'复盘': 'old', '历史': 'changed'});
      await route();
      const same = {sets, onload: !!onload};
      location.hash = '#v=盘中';
      await route();
      const liveTitle = document.title;
      location.hash = '#v=复盘';
      S.pagesStale = false;
      await route();
      const restored = [liveTitle, document.title, els.view.hidden, sets];
      S.pagesStale = true;
      next = win(0, [['auction', 0], ['mood', 600], ['lists', 1800], ['track', 2500]]);
      getPages = async () => ({'复盘': 'new'});
      await route();
      onload();
      const changed = {sets, doc, to: f.contentWindow.to};
      onload = null; location.hash = '#v=历史';
      getPages = async () => ({'复盘': 'new', '历史': 'h'});
      await route();
      return {same, restored, changed, other: {sets, onload: !!onload}};''', online=True)
    assert x['same'] == {'sets': 0, 'onload': False}             # 正看的这一栏没变：不重载
    assert x['restored'] == ['盘中', '复盘', False, 0]             # 从盘中返回，恢复标题并复用原页面
    assert x['changed'] == {'sets': 1, 'doc': 'new', 'to': 2100}  # 变了：重载后回到「名单」往下 300（1800 + 300）
    assert x['other'] == {'sets': 2, 'onload': False}            # 换到别的栏目：从顶上看


@node
def test_no_webcrypto_disables_password(tmp_path):
    x = _run(tmp_path, '''
      const look = () => ['pw', 'pw-go', 'gate-msg'].map(id => document.getElementById(id)).map((e, i) => i < 2 ? e.disabled : e.textContent);
      Object.assign(window, {isSecureContext: true, crypto: {subtle: {}}}); crypto = {subtle: {}};
      await boot();
      const ok = look();
      window.isSecureContext = false;
      await boot();
      return {ok, bad: look()};''', online=True)
    assert x['ok'] == [False, False, '']
    assert x['bad'] == [True, True, '这个浏览器解不了密：要用 https 打开，或者换一个新一点的浏览器。']


@node
def test_close_note_marked_when_recap_changed_later(tmp_path):
    x = _run(tmp_path, '''
      const seen = {mood: '偏弱', zt: 48, zb: 21, dt: 5, zb_rate: 0.29, y_zt_avg: -1.2};
      S.data = {day: '2026-12-07', lists: [], days: [
        {day: '2026-12-04', mood: '一般', zt: 60, zb: 15, dt: 3, zb_rate: 0.2, y_zt_avg: 1.1},
        {day: '2026-12-07', mood: '偏弱', zt: 50, zb: 20, dt: 5, zb_rate: 0.29, y_zt_avg: -1.2}],
        notes: {day: '2026-12-07', items: [{slot: '收盘后', at: '15:55', text: '收盘点评', seen},
                                            {slot: '午休', at: '11:40', text: '午间点评'}]}};
      setClock('2026-12-07T18:30:00');
      commentsBox();
      const changed = els['comments-body'].innerHTML;
      Object.assign(seen, {zt: 50, zb: 20});
      commentsBox();
      return {changed, same: els['comments-body'].innerHTML};''')
    assert ('</h3><p class="redo">写这条点评以后复盘又更新过，涨停、炸板变了，以页面上的数为准。</p><p>收盘点评</p>'
            in x['changed'])
    assert x['changed'].count('class="redo"') == 1 and 'redo' not in x['same']


def _day(tmp_path, monkeypatch, day='2026-12-07'):
    for name, rel in (('DATA', 'data'), ('DAILY', 'data/daily'), ('NOTES', 'data/notes.json'), ('LOG', 'data/run.log')):
        monkeypatch.setattr(paths, name, tmp_path / rel)
    d = paths.day_dir(day)
    d.mkdir(parents=True)
    return d


def test_live_data_carries_amount(tmp_path, monkeypatch):
    d = _day(tmp_path, monkeypatch)
    (d / 'summary.json').write_text(json.dumps({'mood': '一般'}), 'utf8')
    pd.DataFrame([dict(code='sh600001', name='甲', list='first', boards=1, close=10.0, amount=2.5e8),
                  dict(code='sh600002', name='乙', list='first', boards=1, close=20.0, amount=None)]).to_csv(d / 'picks.csv', index=False)
    lists = daily.live_data(pages={'复盘': 'x'})['lists']
    assert [r['amount'] for r in lists] == [2.5e8, None]
    (d / 'picks.csv').write_text('code,name,list,boards,close\nsh600001,甲,first,1,10\n', 'utf8')   # 旧名单没有这一列
    assert daily.live_data(pages={'复盘': 'x'})['lists'][0]['amount'] is None


def test_close_note_records_what_it_saw(tmp_path, monkeypatch):
    d = _day(tmp_path, monkeypatch)
    monkeypatch.setattr(daily.sources, 'trade_days', lambda beg, end: [end])
    monkeypatch.setattr(daily, '_request_refresh', lambda: None)
    (d / 'summary.json').write_text('{"day": "2026-12-07", "mood": "偏弱", "zt": 48, "zb": 21, "dt": 5, '
                                    '"zb_rate": 0.3, "y_zt_avg": NaN, "top_boards": 4}', 'utf8')
    daily.add_note('noon', '午间', now=datetime(2026, 12, 7, 11, 40))
    daily.add_note('close', '收盘', now=datetime(2026, 12, 7, 15, 55))
    text = paths.NOTES.read_text(encoding='utf-8')
    close, noon = json.loads(text)['items']
    assert 'NaN' not in text and 'seen' not in noon                 # 午间点评写在收盘复盘之前，不记
    assert close['seen'] == {'mood': '偏弱', 'zt': 48, 'zb': 21, 'dt': 5, 'zb_rate': 0.3, 'y_zt_avg': None}
