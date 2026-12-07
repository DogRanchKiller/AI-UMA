"""Atlas 评审（12-07）的回归：备用源多给的票补进已存快照、发布中断时链路不报正常、盘中缺字段不当 0。"""
import json
import subprocess

import pandas as pd
import pytest

from ashare import bars, daily, live, paths, sources, viz
from test_daily import env, _snap, _at, _pool_has, TODAY


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(daily.online, 'publish', lambda *args, **kwargs: True)


def test_backup_extra_codes_merged_into_saved_snapshot(env, monkeypatch):
    frame = _snap()
    daily._update_info(frame, day=TODAY)
    monkeypatch.setattr(daily, '_catch_up', lambda *a, **kw: None)
    _pool_has(monkeypatch, TODAY, frame)
    monkeypatch.setattr(sources, 'snapshot', lambda: frame.iloc[:2].copy())
    monkeypatch.setattr(sources, 'snapshot_qq', lambda codes: frame.iloc[:2].assign(net_main=float('nan')))
    daily.close(now=_at(TODAY, 15, 40))
    monkeypatch.setattr(sources, 'snapshot_qq', lambda codes: frame.assign(net_main=float('nan')))
    daily.close(now=_at(TODAY, 18))
    d = paths.day_dir(TODAY)
    saved = pd.read_csv(d / 'market.csv')
    assert sorted(saved.code) == sorted(frame.code)
    assert saved.net_main.count() == 2                      # 东财的资金还在，补进来的那只没有资金
    assert len(bars.load().query('date == @TODAY.isoformat()')) == 3
    assert json.loads((d / 'summary.json').read_text('utf8'))['amount'] == .9
    assert (d / 'source.txt').read_text('utf8').startswith('东财（腾讯补 1 只')
    em = next(n for n in viz.pipeline({'close': {'result': 'ok'}}, daily.history_rows()[-1], False)['nodes'] if n['id'] == 'em')
    assert em['state'] == 'warn'


def test_page_node_warns_when_publish_interrupted(env):
    d = paths.day_dir(TODAY)
    daily._write_text(json.dumps({'day': str(TODAY), 'pool_missing': []}), d / 'summary.json')
    daily._write_text('待发布', d / 'published.txt')
    row = daily.history_rows()[-1]
    assert row['published'] is False
    page = next(n for n in viz.pipeline({'close': {'result': 'ok'}}, row, False)['nodes'] if n['id'] == 'page')
    assert page['state'] == 'warn'


def test_live_missing_fields_and_no_canvas(tmp_path):
    raw = live.page({'day': '2026-12-04', 'lists': []})
    (tmp_path / 'page.js').write_text(raw[raw.index('const FLOW_API'):raw.index('boot().catch(')], 'utf8')
    (tmp_path / 'viz.js').write_text(viz.SCRIPT, 'utf8')
    probe = tmp_path / 'probe.cjs'
    probe.write_text(r'''
const vm = require('node:vm'), fs = require('node:fs');
const doc = {querySelectorAll: () => [], addEventListener() {}, getElementById: () => ({addEventListener() {}})};
const c = vm.createContext({document: doc, location: {hash: ''}, window: {}, TextEncoder, TextDecoder, AbortController,
                            CFG: {online: false, back: 10}, setInterval() {}});
const ev = s => vm.runInContext(s, c);
ev(fs.readFileSync('viz.js', 'utf8')); ev(fs.readFileSync('page.js', 'utf8'));
console.log(JSON.stringify(ev(`(() => {
  S.flow.at = Date.now();
  const flow = combine(['2026-12-07 10:00,,0,0,0,0'], ['2026-12-07 10:00,100000000,0,0,0,0']);
  const zero = combine(['2026-12-07 10:00,0,0,0,0,0'], ['2026-12-07 10:00,100000000,0,0,0,0']);
  const quote = {vol: 1, price: 11, up: 11, high: 11, askVol: NaN, bid: 11, bidVol: 20};
  const sealed = Object.assign({}, quote, {askVol: 0});
  const al = {className: '', textContent: ''}, box = {classList: {add() {}}, dataset: {},
    querySelector: s => s === 'canvas' ? {getContext: () => null} : s === '.v3-alarm' ? al : null};
  window.V3.show(box, {kind: 'links', nodes: [{state: 'err', label: '东财资金'}]});
  return {flow: flow.length, zero: zero[0].main, empty: linkState('flow')[0], stock: state(quote), seal: seal(quote),
          sealed: state(sealed), alarm: al.textContent, idle: window.V3.summary([{kind: 'src', state: 'idle', label: '资金'}])};
})()`)));''', 'utf8')
    x = json.loads(subprocess.run(['node', str(probe)], cwd=tmp_path, capture_output=True, check=True, encoding='utf8').stdout)
    assert x['flow'] == 0 and x['zero'] == -1               # 空字段这一分钟不要；真的 0 照算
    assert x['empty'] == 'idle'
    assert x['stock'] == 'unk' and x['seal'] == 0 and x['sealed'] == 'zt'
    assert x['alarm'].startswith('链路报警：1 处断了')
    assert x['idle'] == ['idle', '等待取数']
