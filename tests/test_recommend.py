import json
import re
import shutil
import subprocess
from datetime import date, datetime

import pandas as pd
import pytest

from ashare import daily, paths, recommend, sources, web, web_recommend
from test_board import store  # noqa: F401


DAY = date(2026, 12, 11)
FRIDAY = datetime(2026, 12, 11, 18)
CODE = 'sh600003'
PICK = dict(code=CODE, name='甲', close=10, net_main=0, amount=3e8, first_seal='09:30', seal_fund=0)


def test_eligible_and_missing_data(store):
    folder = paths.day_dir(DAY)
    daily._write_csv(pd.DataFrame([dict(code=CODE, net_main=0, trade_date=str(DAY))]), folder/'market.csv')
    daily._write_text('东财', folder/'source.txt')
    rows = [PICK, dict(PICK, code='sz300001'), dict(PICK, code='sz000002', name='ST乙')]
    review = pd.DataFrame([dict(list='first', rule=float('nan'))])
    rec = recommend.build(DAY, {}, {'first': pd.DataFrame(rows), 'breakout': pd.DataFrame([PICK])},
                          {CODE: {'stale': True, 'c': [50]}}, review=review,
                          rows=[dict(day='2026-12-14', zt=80)], generated=FRIDAY)
    item, = rec['items']
    assert item['lists'] == ['first', 'breakout'] and item['card'] == {}
    assert item['net_main'] == 0 and item['checks'][0]['ok'] is False
    assert item['risks'][-1]['note'] == '缺 当日日线'
    assert not rec['env']['ok'] and rec['env']['days'] == 0
    assert rec['target'] == '2026-12-14' and rec['forward']
    html = web_recommend.page(rec)
    assert 'nan%' not in html.lower()
    assert '1 只缺部分核对数据' in html and '缺数据：' in html and '不符合：' in html
    assert f'符合 {item["pass_n"]} · 不符 {item["fail_n"]} · 缺 {item["none_n"]}' in html
    assert '四榜的历史' in html and '往期候选表现' in html
    json.dumps(rec, allow_nan=False)


def test_missing_snapshot_cannot_verify_amount_from_list(store):
    lists = {'first': pd.DataFrame([dict(PICK, net_main=2e7)])}
    rec = recommend.build(DAY, {}, lists, {}, generated=FRIDAY)
    item, = rec['items']
    assert rec['source'] == '未记录' and item['net_main'] is None
    assert item['checks'][0]['ok'] is None and item['checks'][1]['ok'] is None


def test_archive_keeps_preopen_version_and_tracks_one_to_three_days(store):
    r = dict(summary={}, lists={'first': pd.DataFrame([PICK])})
    daily._write_next(DAY, r, {}, None, None, FRIDAY)
    path = paths.DATA / 'recs' / '2026-12-11.json'
    assert path.exists() and '明日' not in daily._pages() and 'data-v="明日"' not in web.nav('盘中', online=True)
    before = path.read_bytes()
    daily._write_next(DAY, dict(summary={}, lists={}), {}, None, None, datetime(2026, 12, 14, 9, 15))
    assert before == path.read_bytes() and CODE in (paths.REPORTS / '明日.html').read_text('utf-8')
    outcome = dict(date=str(DAY), list='first', code=CODE, buy=1, day1=.08, d2=-.013, d3=.02)
    df = pd.DataFrame([outcome])
    assert recommend.ledger_stats(DAY, df)['n'] == 0
    result, = recommend.ledger_stats(date(2026, 12, 16), df)['rows']
    assert (result['day1'], result['d2'], result['d3']) == (8, -1.3, 2)
    blocked, = recommend.ledger_stats(date(2026, 12, 16), df.assign(buy=0))['rows']
    assert blocked['blocked'] and blocked['day1'] is None and blocked['d3'] is None
    moved = df.assign(list='ladder')
    days = ['2026-12-14', '2026-12-15', '2026-12-16']
    assert recommend.ledger_stats(days[-1], moved, days)['rows'][0]['d3'] == 2
    assert recommend.ledger_stats(days[-1], moved, days[1:])['rows'][0]['day1'] is None
    assert recommend.ledger_stats(days[-1], moved, days, [days[1]])['rows'][0]['d2'] is None


def test_locked_page_does_not_create_forward_record(store, monkeypatch):
    write = daily._write_text
    def busy(text, file):
        if file.name == '明日.html':
            raise PermissionError('occupied')
        write(text, file)
    monkeypatch.setattr(daily, '_write_text', busy)
    daily._write_next(DAY, dict(summary={}, lists={'first': pd.DataFrame([PICK])}), {}, None, None, FRIDAY)
    assert not (paths.DATA / 'recs' / f'{DAY}.json').exists()


def test_source_consistency_and_refresh(store):
    for d in (9, 10, 11):
        folder = paths.day_dir(date(2026, 12, d))
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'source.txt').write_text('东财', encoding='utf-8')
        (folder / 'market.csv').write_text(f'code,net_main,trade_date\n{CODE},100,2026-12-{d:02}\n', encoding='utf-8')
        (folder / 'summary.json').write_text(json.dumps({'previous_day': f'2026-12-{d-1:02}'}), encoding='utf-8')
    summary = {'previous_day': '2026-12-10'}
    assert recommend._net3(DAY, summary) == {CODE: 300}
    (folder / 'source.txt').write_text('东财（腾讯补 1 只，这些没有资金和行业）', encoding='utf-8')
    assert recommend._net3(DAY, summary) == {CODE: 300}
    assert not recommend._net3(DAY, dict(summary, flow_source='新浪'))
    with pytest.raises(ValueError, match='同一批'):
        recommend.build(DAY, summary, {'first': pd.DataFrame([PICK])}, {})
    prior = paths.day_dir('2026-12-09') / 'market.csv'
    prior.write_text(f'code,net_main,trade_date\n{CODE},100,2026-12-14\n', encoding='utf-8')
    assert recommend._net3(DAY, summary) == {}
    prior.write_text(f'code,net_main,trade_date\n{CODE},100,2026-12-09\n', encoding='utf-8')
    (folder / 'source.txt').write_text('腾讯行情 + 新浪资金', encoding='utf-8')
    assert recommend._net3(DAY, summary) == {}
    env = recommend._env(DAY, dict(mood='不明', zt=53, zb_rate=.22), [])
    assert not env['ok'] and env['gates'][0]['ok'] is None


@pytest.mark.parametrize('label', [None, '', '东财？', '东财（腾讯补 错）', '待核的新浪资金',
                                   sources.QQ_SOURCE, sources.SOURCE_PENDING])
def test_uncertain_source_cannot_contribute_to_shortlist(store, label):
    folder = paths.day_dir(DAY)
    daily._write_csv(pd.DataFrame([dict(code=CODE, net_main=2e7, trade_date=str(DAY))]), folder/'market.csv')
    if label is not None:
        daily._write_text(label, folder/'source.txt')
    summary = {'flow_source': '新浪'} if label and '新浪' in label else {}
    lists = {'first': pd.DataFrame([dict(PICK, net_main=2e7)])}
    rec = recommend.build(DAY, summary, lists, {}, rows=[dict(day=str(DAY), snap='东财')], generated=FRIDAY)
    item, = rec['items']
    assert rec['source'] == sources.SOURCE_PENDING
    assert item['net_main'] is None and item['checks'][0]['ok'] is None and item['checks'][1]['ok'] is None


@pytest.mark.parametrize('label', [sources.SINA_SOURCE, sources.EM_SINA_SOURCE, sources.MIXED_SINA_SOURCE])
def test_verified_sina_keeps_same_day_amount_and_legacy_eastmoney(store, label):
    folder = paths.day_dir(DAY)
    frame = pd.DataFrame({'code': [CODE, 'sh600004', 'sh600005'], 'trade_date': str(DAY), 'net_main': [0, '-', 'inf']})
    daily._write_csv(frame, folder/'market.csv')
    daily._write_text(label, folder/'source.txt')
    assert recommend._flow_snapshot(DAY, {'flow_source': '新浪'}) == (label, {CODE: 0})
    assert recommend._flow_snapshot(DAY, {}) == (sources.SOURCE_PENDING, {})
    assert not recommend._net3(DAY, {'flow_source': '新浪'})
    legacy = '2026-12-04'
    daily._write_csv(frame.assign(trade_date=legacy), paths.day_dir(legacy)/'market.csv')
    assert recommend._flow_snapshot(legacy, {}) == ('东财', {CODE: 0})


def test_chart_missing_and_unaligned_columns():
    assert 'rc-plot' not in web_recommend._chart({}, CODE, '甲')
    assert 'rc-plot' not in web_recommend._chart({'d': ['12-11'], 'c': [10, 11]}, CODE, '甲')
    card = dict(d=['12-09', '12-10', '12-11'], c=[9, None, 10], v=[1, 2], ma5=[None, float('nan'), 9.5])
    html = web_recommend._chart(card, CODE, '甲')
    data = json.loads(re.search(r'class="rc-series">(.*?)</script>', html)[1])
    assert data['d'] == card['d'] and data['c'] == card['c'] and not data['v']
    assert data['ma5'] == [None, None, 9.5] and '近 3 日' in html and '60 日' not in html


@pytest.mark.skipif(not shutil.which('node'), reason='需要 Node')
def test_chart_scrubs_one_axis_and_preserves_ma_history(store):
    card = dict(d=[f'11-{i:02}' for i in range(21, 31)] + [f'12-{i:02}' for i in range(1, 12)],
                o=[9] * 21, h=[10] * 21, l=[8] * 21, c=[10] * 21, v=[200] * 12 + [None] + [500] * 8,
                zt=[True] + [False] * 19 + [True], pct=[0] * 21, ma20=[9] * 11 + [8.88, None] + [9] * 8)
    rec = recommend.build(DAY, {}, {'first': pd.DataFrame([PICK])}, {CODE: card}, generated=FRIDAY)
    html = web_recommend.page(rec)
    series, = re.findall(r'class="rc-series">(.*?)</script>', html)
    code = r'''
const assert = require('node:assert/strict');
const events = {}, attrs = {}, guide = {}, limit = {}, range = {value:'21'};
const read = {get textContent(){ return this.innerHTML.replace(/<[^>]*>/g,'').replace(/\s+/g,' '); }};
const listen = (type, cb) => events[type] = cb;
const plot = {clientWidth:339, clientHeight:280, getBoundingClientRect: () => ({left:18}),
  setAttribute: (k,v) => attrs[k]=String(v), querySelector: () => guide, addEventListener:listen};
guide.setAttribute = (k,v) => guide[k]=v;
const chart = {addEventListener:listen, querySelector: q => ({'.rc-plot':plot, '.rc-read':read,
  '.rc-limit':limit, '.rc-range input:checked':range, '.rc-series':{textContent:SERIES}})[q]};
global.document = {querySelectorAll:q => q==='.rc-chart' ? [chart] : [],
  getElementById:id => id==='rc-data' ? {textContent:'{}'} : null};
global.ResizeObserver = class {constructor(cb){this.observe=cb;}};
'''.replace('SERIES', json.dumps(series)) + web_recommend.RJS + r'''
assert.match(limit.textContent,/21 日收盘涨停 2 次/);
assert.match(read.textContent,/12-11/);
range.value='10'; events.change();
assert.match(limit.textContent,/10 日收盘涨停 1 次/);
assert.doesNotMatch(plot.innerHTML,/NaN|Infinity|undefined|11-30/);
assert.equal(attrs['aria-valuemax'],'10');
const key = key => events.keydown({key,preventDefault(){}});
key('Home');
assert.match(attrs['aria-valuetext'],/12-02.*200.*MA20.*8\.88/);
const centers = [...plot.innerHTML.matchAll(/<rect [^>]* x="([\d.]+)" [^>]*width="([\d.]+)"/g)]
  .map(m => +m[1] + m[2]/2);
assert.equal(centers.length, 19); // 缺一天量，十根 K 线仍各占自己的位置
assert.equal(centers[0], centers[1]);
const selected = Number(guide.transform.match(/[\d.]+/)[0]);
assert.ok(Math.abs(selected - centers[0]) < .01);
events.pointerdown({clientX:18+centers[2],pointerType:'touch'});
events.pointerleave({pointerType:'touch'});
assert.match(read.textContent,/12-03.*量 —.*MA20 —/);
key('ArrowRight'); assert.match(read.textContent,/12-04.*500/);
key('ArrowLeft'); assert.match(read.textContent,/12-03/);
events.pointermove({clientX:18,pointerType:'mouse'}); assert.match(read.textContent,/12-02/);
events.pointerleave({pointerType:'mouse'}); assert.match(read.textContent,/12-11/);
'''
    subprocess.run(['node', '-'], input=code, text=True, encoding='utf-8', check=True)


@pytest.mark.skipif(not shutil.which('node'), reason='需要 Node')
def test_quotes_only_for_target_day_and_clear_stale_values():
    code = r'''
const assert = require('node:assert/strict');
const cell = {dataset:{c:'sh600003'},classList:{add(){}}}, tip = {};
const data = {target:'2026-12-14', codes:['sh600003']};
let now = Date.parse('2026-12-11T10:00:00+08:00'), calls = 0, refresh, fail = false;
Date.now = () => now;
global.location = {hash:''};
global.document = {querySelectorAll: q => q === '.rc-now' ? [cell] : [],
  getElementById: id => id === 'rc-data' ? {textContent: JSON.stringify(data)} : id ? tip : null,
  addEventListener: (k, f) => {refresh = f}};
global.addEventListener = global.setTimeout = () => {};
let fields = Array(50).fill(''); fields[2]='600003'; fields[3]='12'; fields[30]='20261214100000';
global.fetch = async () => { calls++; if(fail) throw Error();
  return {ok:true, arrayBuffer:async () => Buffer.from('v_sh600003="'+fields.join('~')+'";')}; };
''' + web_recommend.RJS + r'''
(async () => {
  assert.equal(calls,0);
  now=Date.parse('2026-12-14T10:00:00+08:00'); await refresh(); assert.equal(cell.textContent, '12.00');
  await refresh(); assert.equal(calls,1);
  now+=61000; fields[30]='20261211100100'; await refresh(); assert.equal(cell.textContent,'—');
  now+=61000; fields[30]='20261214100200'; await refresh(); assert.equal(cell.textContent,'12.00');
  now+=61000; fail=true; await refresh(); assert.equal(cell.textContent,'—');
  now=Date.parse('2026-12-14T11:45:00+08:00'); await refresh(); assert.equal(calls,4);
})();
'''
    subprocess.run(['node', '-'], input=code, text=True, encoding='utf-8', check=True)
