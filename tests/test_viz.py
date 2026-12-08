import json
import shutil
import subprocess
from datetime import datetime

import pytest

from ashare import live, viz, web

NODE = shutil.which('node')
need_node = pytest.mark.skipif(not NODE, reason='没装 node')


def _node(script, tmp_path):
    path = tmp_path / 'probe.cjs'
    path.write_text(script, encoding='utf-8')
    out = subprocess.run([NODE, str(path)], capture_output=True, encoding='utf-8', errors='replace')
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def _state(model):
    return {n['id']: n['state'] for n in model['nodes']}


def test_pipeline_marks_broken_links_red():
    status = {'close': {'at': '2026-12-04 15:41', 'result': 'error', 'msg': '取不到池子'},
              'auction': {'at': '2026-12-04 09:26', 'result': 'ok', 'msg': '完成'},
              'online': {'at': '2026-12-04 15:42', 'result': 'ok'}}
    row = {'day': '2026-12-04', 'snap': '腾讯（无主力资金、无行业）', 'source_kind': 'bars', 'source': '日线推算'}
    model = viz.pipeline(status, row, False)
    st = _state(model)
    assert st['close'] == st['em'] == st['pool'] == st['page'] == 'err'
    assert st['qq'] == st['auction'] == st['online'] == 'ok' and st['ths'] == 'warn' and st['midday'] == 'idle'
    state, text = viz.alarm(model)
    # 东财行情由腾讯顶上了：点照样红，但不算断的那几处
    assert state == 'err' and text == '链路报警：3 处断了（东财涨停池、盘后复盘、本机网页），另有 2 处要注意'


SUMMARY_PROBE = r'''
const vm = require('node:vm');
const ctx = {window: {}, document: {querySelectorAll: () => [], addEventListener() {}, body: {}},
             performance: {now: () => 0}, setInterval: () => 1, getComputedStyle: () => ({})};
ctx.window = ctx;
vm.runInNewContext(VIZ, ctx);
console.log(JSON.stringify(MODELS.map(m => ctx.V3.summary(m.nodes))));
'''


@need_node
def test_complete_fallback_is_yellow_not_alarm(tmp_path):
    status = {k: {'at': '2026-12-07 18:19', 'result': 'ok'} for k in ('auction', 'midday', 'close', 'note', 'online',
                                                                       'backup')}
    row = {'day': '2026-12-07', 'snap': '腾讯行情 + 新浪资金（口径和东财不同）', 'source_kind': '', 'source': ''}
    full = viz.pipeline(status, row, True)
    part = viz.pipeline(status, {**row, 'source': '快照只取到 3100 只（平常约 3190 只），主板成交额和涨跌家数缺数'}, True)
    assert _state(full)['em'] == _state(part)['em'] == 'err' and _state(full)['qq'] == 'ok'
    assert viz.alarm(full) == ('warn', '东财行情没取到，用了腾讯行情＋新浪资金')
    assert viz.alarm(part) == ('err', '链路报警：1 处断了（东财行情）')
    probe = SUMMARY_PROBE.replace('VIZ', json.dumps(viz.SCRIPT)).replace('MODELS', '[' + viz._json(full) + ',' + viz._json(part) + ']')
    assert _node(probe, tmp_path) == [list(viz.alarm(full)), list(viz.alarm(part))]   # 页面脚本重算的那一行也一样


def test_pipeline_all_good_and_funding_note_is_not_pool_problem():
    status = {k: {'at': '2026-12-04 15:41', 'result': 'ok'} for k in ('auction', 'midday', 'close', 'note', 'online',
                                                                       'backup')}
    row = {'day': '2026-12-04', 'snap': '东财', 'source_kind': '', 'source': '主力资金覆盖 0/3190 只'}
    model = viz.pipeline(status, row, True)
    assert set(_state(model).values()) == {'ok', 'idle'} and viz.alarm(model) == ('ok', '链路正常')
    row = {**row, 'source_kind': 'incomplete', 'source': '没取到：炸板池'}
    assert _state(viz.pipeline(status, row, True))['pool'] == 'warn'


def test_block_escapes_and_lists_every_node():
    model = viz.pipeline({'close': {'at': '2026-12-04 15:41', 'result': 'error', 'msg': '</script><b>'}}, None, None)
    html = viz.block('x', model, '链路')
    assert '</script><b>' not in html and '&lt;/script&gt;&lt;b&gt;' in html
    assert html.count('<li class="s-') == len(model['nodes']) and 'v3-alarm s-err' in html
    assert viz.block('x', None, '空') == '' and viz.bars([]) is None


def test_bars_keep_missing_as_none():
    model = viz.bars([{'day': '2026-12-03', 'zt': 40, 'zb': None, 'dt': 0}])
    assert model['cols'] == ['12-03'] and [r['values'] for r in model['rows']] == [[40], [None], [0]]


def test_pages_carry_3d_blocks():
    now = datetime(2026, 12, 6, 6)
    hist = web.history_page([{'day': '2026-12-04', 'zt': 32, 'zb': 9, 'dt': 5, 'lists': {}}], {}, now)
    assert 'id="links-3d"' in hist and 'id="days-3d"' in hist and 'href="#links"' in hist
    for online in (False, True):
        page = live.page(None if online else {'day': '2026-12-04', 'lists': []}, online=online)
        assert page.count('id="links-3d" data-live="1"') == 1 and 'window.V3' in page
        assert page.index('window.V3 = ') < page.index('const CFG = ')
    assert 'https://' not in viz.SCRIPT + viz.CSS and 'fetch(' not in viz.SCRIPT and live.SCRIPT.count('fetch(') == 2


VIZ_PROBE = r'''
const vm = require('node:vm');
const ctx = {window: {}, document: {querySelectorAll: () => [], addEventListener() {}, body: {}},
             performance: {now: () => 0}, setInterval: () => 1, getComputedStyle: () => ({})};
ctx.window = ctx;
vm.runInNewContext(VIZ, ctx);
const model = MODEL, out = {};
// 周一 15:00（任务 15:40 才到点）、周一 16:30（盘后到点没跑）、周六 16:30
for (const [k, t] of [['before', '2026-12-07T15:00:00+08:00'], ['late', '2026-12-07T16:30:00+08:00'],
                      ['weekend', '2026-12-12T16:30:00+08:00']]) {
  const v = ctx.V3.prep(model, Date.parse(t));
  out[k] = {close: v.nodes.find(n => n.id === 'close').state, alarm: ctx.V3.summary(v.nodes),
            edge: v.edges.filter(e => e.a.id === 'em' || e.b.id === 'page').map(e => e.state)};
}
console.log(JSON.stringify(out));
'''


@need_node
def test_page_script_flags_overdue_task_and_colors_edges(tmp_path):
    status = {'close': {'at': '2026-12-04 15:41', 'result': 'ok'}}
    model = viz.pipeline(status, {'day': '2026-12-04', 'snap': '腾讯', 'source_kind': ''}, True)
    out = _node(VIZ_PROBE.replace('VIZ', json.dumps(viz.SCRIPT)).replace('MODEL', viz._json(model)), tmp_path)
    assert out['before']['close'] == 'ok' and out['weekend']['close'] == 'ok'
    assert out['late']['close'] == 'warn' and out['late']['alarm'][0] == 'warn'
    assert out['late']['alarm'][1].startswith('东财行情没取到，用了腾讯行情；3 处要注意（')    # 腾讯顶上了：报黄，不报断
    # 东财没取到：东财出去的三条线照样是红的
    assert out['before']['edge'][:3] == ['err', 'err', 'err']


LIVE_PROBE = r'''
const vm = require('node:vm');
let shown = null;
const els = {};
const box = {querySelector: () => ({textContent: MODEL})};
const document = {hidden: false, getElementById: id => id === 'links-3d' ? box : (els[id] ??= {addEventListener() {}}),
                  querySelectorAll: () => [], addEventListener() {}};
const ctx = vm.createContext({document, window: {addEventListener() {}, V3: {show: (b, m) => { shown = m; }}},
  location: {hash: ''}, AbortController, TextDecoder, TextEncoder, setTimeout: () => 1, clearTimeout() {},
  setInterval: () => 1, CFG: {online: false, main: [], back: 10}, LISTS: []});
vm.runInContext(SRC, ctx);
vm.runInContext("S.data = {day: '2026-12-04', lists: [{code: 'sh600001', list: 'first'}], days: []};" +
  "S.flow.error = '连不上东财'; S.pools.at = Date.now(); S.pools.day = '2026-12-04'; linksBox('');", ctx);
const a = Object.fromEntries(shown.nodes.map(n => [n.id, n.state]));
vm.runInContext("linksBox('12-07 收盘后的复盘还没生成');", ctx);
const b = Object.fromEntries(shown.nodes.map(n => [n.id, n.state]));
console.log(JSON.stringify({a, b}));
'''


@need_node
def test_live_page_turns_failed_source_red(tmp_path):
    raw = live.page({'day': '2026-12-04', 'lists': []}, online=False)
    src = raw[raw.index('const FLOW_API'):raw.index('boot().catch(')]
    model = json.dumps(viz._json(viz.live_links(False)))
    out = _node(LIVE_PROBE.replace('SRC', json.dumps(src)).replace('MODEL', model), tmp_path)
    assert out['a'] == {'page': 'ok', 'flow': 'err', 'pools': 'ok', 'quotes': 'idle', 'list': 'ok'}
    assert out['b']['list'] == 'err'
