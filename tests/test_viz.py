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


def test_history_duplicate_close_requires_same_page_and_reports_real_coverage():
    day = '2026-12-11'
    status = {'close': {'result': 'skip', 'at': day + ' 18:00', 'msg': day + ' 已经整理过'},
              'midday': {'result': 'skip', 'at': day + ' 11:35', 'msg': '午间没有主力资金数据，跳过'}}
    row = dict(day=day, snap='腾讯行情 + 新浪资金（口径和东财不同）', flow_count=3039, flow_total=3052,
               latest_day=day, page=True, published=True)
    slots = {'rows': [{'day': day, 'close': {'note': '15:40'}}]}
    model = viz.pipeline(status, row, True, slots)
    assert _state(model)['close'] == 'ok' and _state(model)['midday'] == 'warn'
    assert '已完成 · 12-11 15:40 已整理，18:00 跳过重复整理' in viz.block('x', model, '链路')
    for change in (dict(latest_day='2026-12-10'), dict(latest_day=None), dict(page=False), dict(published=False)):
        states = _state(viz.pipeline(status, row | change, True, slots))
        assert states['page'] == 'warn' and states['close'] != 'ok'
    html = web.history_page([row], status, datetime(2026, 12, 13), True)
    assert '个股资金 3039/3052 只 · 主板净额 —（新浪不合计）' in html
    assert '主板净额 +0.00 亿' in web.history_page([row | dict(snap='东财', net_main=0)], {}, datetime(2026, 12, 13))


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
  const close = v.nodes.find(n => n.id === 'close');
  out[k] = {close: close.state, word: close.word, alarm: ctx.V3.summary(v.nodes),
            edge: v.edges.filter(e => e.a.id === 'em').map(e => [e.b.id, e.state])};
}
console.log(JSON.stringify(out));
'''


@need_node
def test_page_script_flags_overdue_task_and_colors_edges(tmp_path):
    status = {'close': {'at': '2026-12-04 15:41', 'result': 'ok'}}
    model = viz.pipeline(status, {'day': '2026-12-04', 'snap': '腾讯', 'source_kind': ''}, True)
    model['generated'] = '2026-12-07 15:00'
    out = _node(VIZ_PROBE.replace('VIZ', json.dumps(viz.SCRIPT)).replace('MODEL', viz._json(model)), tmp_path)
    assert out['before']['close'] == 'ok' and out['weekend']['close'] == 'ok'
    assert out['late']['close'] == 'warn' and out['late']['alarm'][0] == 'warn'
    assert out['late']['alarm'][1].startswith('东财行情没取到，用了腾讯行情；3 处要注意（')    # 腾讯顶上了：报黄，不报断
    assert out['late']['word'] == '待刷新'
    assert out['before']['edge'] == [['close', 'err']]  # 收盘来源不能推断前两档也断了


LIVE_PROBE = r'''
const vm = require('node:vm');
let shown = null;
const els = {};
const box = {querySelector: () => ({textContent: MODEL})};
let now = Date.parse('2026-12-04T10:00:00+08:00');
class Clock extends Date { static now() { return now; } }
const document = {hidden: false, getElementById: id => id === 'links-3d' ? box : (els[id] ??= {addEventListener() {}}),
                  querySelectorAll: () => [], addEventListener() {}};
const ctx = vm.createContext({Date: Clock, document, window: {addEventListener() {}, V3: {show: (b, m) => { shown = m; }}},
  location: {hash: ''}, AbortController, TextDecoder, TextEncoder, setTimeout: () => 1, clearTimeout() {},
  setInterval: () => 1, CFG: {online: false, main: [], back: 10}, LISTS: []});
vm.runInContext(SRC, ctx);
vm.runInContext("S.data = {day: '2026-12-04', lists: [{code: 'sh600001', list: 'first'}], days: []};" +
  "S.flow.error = '连不上东财'; S.pools.at = Date.now(); S.pools.day = '2026-12-04'; linksBox('');", ctx);
const a = Object.fromEntries(shown.nodes.map(n => [n.id, n.state]));
now = Date.parse('2026-12-07T16:30:00+08:00');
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
    assert out['b']['pools'] == 'warn'


# 11-16 到 12-10 这 19 个交易日的涨停、炸板、跌停家数（11-27、11-30 是全市场大涨）
ZT = [30, 32, 34, 22, 25, 117, 47, 46, 62, 314, 186, 60, 73, 74, 32, 47, 98, 49, 55]
ZB = [16, 16, 20, 20, 7, 19, 57, 30, 23, 34, 28, 29, 26, 23, 25, 22, 20, 20, 23]
DT = [59, 66, 38, 67, 57, 3, 2, 42, 3, 0, 0, 16, 0, 15, 57, 41, 4, 7, 1]
DAYS19 = [list(d) for d in zip(ZT, ZB, DT)]
CLIP_CASES = {'19 天': DAYS19, '最近 9 天': DAYS19[-9:], '最近 5 天': DAYS19[-5:], '3 天也有高的': DAYS19[8:11],
              '缺数的天不算': [[None, None, None]] * 3 + DAYS19[8:11] + [[40, None, 2]],
              '全是 0': [[0, 0, 0]] * 6, '跌停特别多': [[40, 10, 5]] * 5 + [[3, 2, 300]]}


def test_clip_top_truncates_only_outlier_days():
    # 各天最高那根的中位数是 60：314、186 超过 2.5 倍截断，纵轴按其余最高的 117 取整到 150
    assert viz.clip_top(DAYS19) == 150 and viz.clip_top(DAYS19[-9:]) == 100
    # 复盘页的最近 5 天里 98 只是中位数的 1.8 倍，不截断；不到 4 天、全是 0 也不截断
    assert viz.clip_top(DAYS19[-5:]) is None and viz.clip_top(DAYS19[8:11]) is None
    assert viz.clip_top([[0, 0, 0]] * 6) is None and viz.clip_top([]) is None
    # 三天全没取到的不算天数：剩 62、314、186、40 四天，中位数 124，只有 314 超过 310，纵轴按 186 取整到 200
    assert viz.clip_top(CLIP_CASES['缺数的天不算']) == 200 and viz.clip_top(CLIP_CASES['跌停特别多']) == 40
    assert [viz.nice_top(v) for v in (117, 98, 62, 41, 9, 3)] == [150, 100, 80, 60, 10, 10]


CLIP_PROBE = r'''
const vm = require('node:vm');
const ctx = {window: {}, document: {querySelectorAll: () => [], addEventListener() {}, body: {}},
             performance: {now: () => 0}, setInterval: () => 1, getComputedStyle: () => ({})};
ctx.window = ctx;
vm.runInNewContext(VIZ, ctx);
const out = {};
for (const [name, days] of Object.entries(CASES)) {
  const n = days.length, rows = [0, 1, 2].map(j => ({values: days.map(d => d[j])}));
  const peak = Math.max(0, ...days.flat().filter(v => v !== null)), base = ctx.V3.clipAt(rows, n);
  const top = ctx.V3.ticks(base === null ? peak : base).top;
  out[name] = base !== null && peak > top ? top : null;
}
console.log(JSON.stringify(out));
'''


@need_node
def test_page_script_clips_the_same_days_as_python(tmp_path):
    out = _node(CLIP_PROBE.replace('VIZ', json.dumps(viz.SCRIPT)).replace('CASES', json.dumps(CLIP_CASES)), tmp_path)
    assert out == {name: viz.clip_top(days) for name, days in CLIP_CASES.items()}


def _hist(zt, dt):
    return [{'day': f'2026-11-{16 + i:02d}', 'zt': a, 'dt': b, 'mood': '一般'} for i, (a, b) in enumerate(zip(zt, dt))]


def test_history_chart_cuts_tall_bars_and_keeps_real_numbers():
    from ashare import web_history
    html = web_history._hist_chart(_hist(ZT, DT))
    # 314、186 两根画满一格、挖斜缝，标签照写实际数，位置和画满一格的柱子一样；117 按 150 的比例画
    assert html.count('class="gap"') == 2 and '带断口的超过 150 家，截短了画，数字是实际家数' in html
    assert 'y="13.0">314</text>' in html and 'y="13.0">186</text>' in html and 'y="35.9">117</text>' in html
    # 跌停特别多的那天：跌停柱截断，数字写在柱子里
    html = web_history._hist_chart(_hist([40] * 5 + [3], [5] * 5 + [300]))
    assert html.count('class="gap"') == 1 and '<text class="cutv" x="121.0" y="131">300</text>' in html
    assert '带断口的超过 40 家' in html
    # 没有特别高的天：不截断，和原来一样按最高的那根定比例
    html = web_history._hist_chart(_hist(ZT[-5:], DT[-5:]))
    assert 'class="gap"' not in html and 'class="cut"' not in html and 'y="13.0">98</text>' in html


def test_bars_block_has_hidden_cut_note():
    html = viz.block('days-3d', viz.bars([{'day': '2026-12-04', 'zt': 32, 'zb': 9, 'dt': 5}]), '柱子')
    assert '<span class="v3-cut" hidden></span></p>' in html and 'v3-bars' in html
