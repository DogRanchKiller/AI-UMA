"""盘中页 9:25 先取一次竞价、线上版换版不跳回顶上、线上这一版几点更新、收盘点评后复盘又更新过：用 node 跑页面里的真函数。"""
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
                                        classList: {toggle() {}}, addEventListener() {}});
const links = ['盘中', '复盘', '历史'].map(v => ({dataset: {v}, setAttribute() {}, removeAttribute() {}}));
const doc = {hidden: false, title: '', getElementById: el, addEventListener() {},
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
COUNT = r'''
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
const take = () => REQ.splice(0).sort().join() || '-', out = {};
refreshAll(); await flush();
out.open = take();
for (const t of TIMES) { setClock('2026-12-07T' + t); tick(); await flush(); out[t] = take(); }
return out;
'''
ALL6 = 'flow,flow,pools,pools,pools,quotes'


@node
def test_quotes_alone_fetch_auction_at_0925(tmp_path):
    x = _run(tmp_path, 'const TIMES = ["09:24:50", "09:25:04", "09:25:05", "09:25:59", "09:29:59", "09:30:05"];' + COUNT)
    assert x == {'open': ALL6, '09:24:50': '-', '09:25:04': '-', '09:25:05': 'quotes', '09:25:59': '-',
                 '09:29:59': '-', '09:30:05': ALL6}


@node
def test_opened_after_0925_waits_for_the_open(tmp_path):
    # 9:27 打开：打开时取过一次竞价，下一次就是 9:30:05，不在 50 秒后再取
    x = _run(tmp_path, 'const TIMES = ["09:27:50", "09:28:05", "09:30:04", "09:30:05"];' + COUNT, at='2026-12-07T09:27:00')
    assert x == {'open': ALL6, '09:27:50': '-', '09:28:05': '-', '09:30:04': '-', '09:30:05': ALL6}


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
      next = win(0, [['auction', 0], ['mood', 600], ['lists', 1800], ['track', 2500]]);
      getPages = async () => ({'复盘': 'new'});
      await route();
      onload();
      const changed = {sets, doc, to: f.contentWindow.to};
      onload = null; location.hash = '#v=历史';
      getPages = async () => ({'复盘': 'new', '历史': 'h'});
      await route();
      return {same, changed, other: {sets, onload: !!onload}};''', online=True)
    assert x['same'] == {'sets': 0, 'onload': False}             # 正看的这一栏没变：不重载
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
