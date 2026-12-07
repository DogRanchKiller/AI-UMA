"""盘中页的大盘背景（三个指数并进腾讯请求）和涨停家数走势：用 node 跑页面里的真函数。"""
import json
import subprocess

from ashare import live, viz


def _qq(key, name, code, price, time, amount=None, pct=-1.24, n=60):
    v = [''] * n
    v[1], v[2], v[3], v[30], v[32] = name, code, str(price), time, str(pct)
    if amount is not None:
        v[35] = f'{price}/538890760/{amount}'
    return f'v_{key}="' + '~'.join(v) + '";'


def _run(tmp_path, body, text=''):
    (tmp_path / 'qq.txt').write_text(text, 'utf8')
    raw = live.page({'day': '2026-12-04', 'lists': [{'code': 'sh600001', 'name': '甲', 'list': 'first'}]})
    (tmp_path / 'page.js').write_text(raw[raw.index('const FLOW_API'):raw.index('boot().catch(')], 'utf8')
    (tmp_path / 'viz.js').write_text(viz.SCRIPT, 'utf8')
    probe = tmp_path / 'probe.cjs'
    probe.write_text(r'''
const vm = require('node:vm'), fs = require('node:fs'), els = {};
const el = id => els[id] || (els[id] = {id, hidden: true, innerHTML: '', textContent: '', addEventListener() {}});
const doc = {querySelectorAll: () => [], addEventListener() {}, getElementById: el};
const c = vm.createContext({document: doc, location: {hash: ''}, window: {}, TextEncoder, TextDecoder, AbortController,
                            CFG: {online: false, back: 10, main: [['sh', 600000, 606000]]}, setInterval() {}, els, TEXT: fs.readFileSync('qq.txt', 'utf8')});
const ev = s => vm.runInContext(s, c);
ev('Date.now = () => ' + Date.UTC(2026, 11, 7, 2, 31, 30));   // 北京时间 12-07 10:31:30
ev(fs.readFileSync('viz.js', 'utf8')); ev(fs.readFileSync('page.js', 'utf8'));
ev(`S.data = {lists: [{code: 'sh600001', name: '甲', list: 'first'}]}`);
(async () => { console.log(JSON.stringify(await ev(`(async () => {''' + body + r'''})()`))); })();
''', 'utf8')
    out = subprocess.run(['node', str(probe)], cwd=tmp_path, capture_output=True, encoding='utf8')
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_indices_ride_on_the_same_request(tmp_path):
    text = (_qq('sh600001', '甲', '600001', 10.5, '20261207103105', n=60)
            + _qq('sh000001', '上证指数', '000001', 3618.69, '20261207103105', 934160268200)
            + _qq('sz399001', '深证成指', '399001', 11520.3, '20261207103103', 1089100414192, pct=-3.03)
            + _qq('sz399006', '创业板指', '399006', 2410.5, '20261207103105', pct=-4.48))
    x = _run(tmp_path, '''
      const urls = [];
      get = async (u) => { urls.push(u); return TEXT; };
      const r = await loadQuotes();
      S.quotes.idx = r.idx; S.quotes.error = '';
      idxBox();
      const box = els.idx.innerHTML;
      return {urls, list: [...r.data.keys()], idx: [...r.idx.keys()], amount: r.idx.get('sh000001').amount,
              cyb: r.idx.get('sz399006').amount, day: r.day, box, hidden: els.idx.hidden};''', text)
    assert len(x['urls']) == 1 and x['urls'][0].endswith('q=sh600001,sh000001,sz399001,sz399006')
    assert x['list'] == ['sh600001'] and x['day'] == '2026-12-07'        # 指数不进名单
    assert x['idx'] == ['sh000001', 'sz399001', 'sz399006']
    assert x['amount'] == 934160268200 and x['cyb'] is None              # 缺成交额留空，不当 0（JSON 里 NaN 变 null）
    assert '两市成交</span><b>2.02 万亿</b>' in x['box']                   # 两行差 2 秒、同一分钟，不写「约」
    assert not x['hidden'] and '腾讯指数口径，不是去 ST 主板' in x['box']


def test_index_amount_missing_is_not_zero(tmp_path):
    text = (_qq('sh600001', '甲', '600001', 10.5, '20261204150000')
            + _qq('sh000001', '上证指数', '000001', 3618.69, '20261204161427', 934160268200))
    x = _run(tmp_path, '''
      get = async () => TEXT;
      const r = await loadQuotes();
      S.quotes.idx = r.idx;
      idxBox();
      return els.idx.innerHTML;''', text)
    assert '深成</span><span class="m">暂缺' in x and '两市成交</span><span class="m">暂缺' in x
    assert '12-04 周五 的' in x                                            # 不是今天的写日期


def test_pool_trend_breaks_on_gaps(tmp_path):
    x = _run(tmp_path, '''
      const t = Date.UTC(2026, 11, 7, 2, 0), set = n => new Set([...Array(n).keys()].map(String));
      S.pools.day = '2026-12-07';
      S.pools.hist = [{at: t}];
      S.pools.hist[0].snap = {zt: set(40), zb: set(9), dt: set(2)};
      poolTrend();
      const one = els['pool-trend'].innerHTML;
      S.pools.hist.push({at: t + 60e3, snap: {zt: set(42), zb: set(10), dt: set(2)}},
                        {at: t + 10 * 60e3, snap: {zt: set(45), zb: set(12), dt: set(3)}});
      poolTrend();
      return {one, two: els['pool-trend'].innerHTML};''')
    assert '要再取一次' in x['one'] and '10:00 起观察' in x['one']
    zt = x['two'].split('class="ln up" d="')[1].split('"')[0]
    assert zt.count('M') == 2 and zt.count('L') == 1                         # 隔了 9 分钟那段断开
    assert '涨停 <b class="up">45</b>' in x['two']
