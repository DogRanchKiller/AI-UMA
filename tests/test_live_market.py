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


def test_only_requested_identified_dated_quotes_can_set_the_batch_day(tmp_path):
    text = (_qq('sh600001', '甲', '600001', 10, '20261207103105')
            + _qq('sh600002', '未请求', '600002', 20, '20261208150000')
            + _qq('sh600001', '代码不符', '600002', 20, '20261208150000')
            + _qq('sh000001', '错误指数', '399001', 100, '20261207103105'))
    result = _run(tmp_path, '''get = async () => TEXT; const r = await loadQuotes();
      return [r.day, [...r.data.keys()], r.data.get('sh600001')?.price, r.idx.size];''', text)
    assert result == ['2026-12-07', ['sh600001'], 10, 0]


def test_bad_quote_timestamp_is_a_failed_load(tmp_path):
    result = _run(tmp_path, '''get = async () => TEXT;
      try { await loadQuotes(); return 'accepted'; } catch (e) { return e.message; }''',
                  _qq('sh600001', '甲', '600001', 10, ''))
    assert result == 'empty'


def test_flow_errors_do_not_replace_previous_rows_with_empty_success(tmp_path):
    result = _run(tmp_path, '''const empty = {rc:0,data:{klines:[]}};
      const valid = {rc:0,data:{klines:['2026-12-07 10:31,1,1,1,1,1']}};
      const results = [];
      for (const pair of [[{rc:102}, empty], [empty,valid], [valid,empty], [empty,empty]]) {
        get = async () => pair.shift();
        try { results.push((await loadFlow()).rows.length); } catch (e) { results.push('failed'); }
      } return results;''')
    assert result == ['failed', 'failed', 'failed', 0]


def _day(date, points):
    return {'date': date, 'prec': '3600.00', 'data': [f'{hm} 3600.00 1000 {amount:.2f}' for hm, amount in points]}


def _bases(sh, sz):
    """腾讯五日分时的回包（code=0、data.<代码>.data 是一天一项），按请求里的代码取。"""
    return json.dumps({code: {'code': 0, 'msg': '', 'data': {code: {'data': days}}}
                       for code, days in (('sh000001', sh), ('sz399001', sz))})


QUOTES = (_qq('sh600001', '甲', '600001', 10.5, '20261207103105')
          + _qq('sh000001', '上证指数', '000001', 3618.69, '20261207103105', 934160268200)
          + _qq('sz399001', '深证成指', '399001', 11520.3, '20261207103103', 1089100414192, pct=-3.03))
STUB = '''
      const urls = [];
      get = async (u, gbk) => { urls.push(u); return gbk ? TEXT : BASES[u.split('code=')[1]]; };
      const idx = (sh, sz) => new Map([['sh000001', {price: 1, pct: 0, time: sh, amount: 934160268200}],
                                       ['sz399001', {price: 1, pct: 0, time: sz || sh, amount: 1089100414192}]]);'''


def test_turnover_compared_with_same_minute_of_adjacent_day(tmp_path):
    today = _day('20261207', [('0930', 1e10), ('1031', 8e11)])
    sh = [today, _day('20261204', [('1031', 9e11), ('1130', 1e12), ('1500', 1.2e12)]), _day('20261203', [('1031', 5e11)])]
    sz = [today, _day('20261204', [('1031', 1e12), ('1130', 1.1e12), ('1500', 1.3e12)]), _day('20261203', [('1031', 6e11)])]
    x = _run(tmp_path, 'const BASES = ' + _bases(sh, sz) + ';' + STUB + '''
      const r = await loadQuotes();
      S.quotes.idx = r.idx;
      await wantBase();
      const first = els.idx.innerHTML, again = wantBase();
      S.quotes.idx = idx('20261207113002'); idxBox(); const lunch = els.idx.innerHTML;
      S.quotes.idx = idx('20261207161427'); idxBox(); const close = els.idx.innerHTML;
      S.quotes.idx = idx('20261207103105', '20261207103003'); idxBox(); const apart = els.idx.innerHTML;
      return {urls, first, again: again === undefined, prev: S.base.prev, lunch, close, apart};''', QUOTES)
    assert x['urls'][1:] == ['https://web.ifzq.gtimg.cn/appstock/app/day/query?code=sh000001',
                             'https://web.ifzq.gtimg.cn/appstock/app/day/query?code=sz399001']
    assert x['again'] and len(x['urls']) == 3 and x['prev'] == '20261204'   # 这一天取到了就不再取
    # 2.02 万亿 ÷（9000 亿 + 1 万亿）：比 12-04 的 10:31 多 6.5%，不拿 12-03、也不拿今天自己的分时
    assert '<b>2.02 万亿</b><small class="m">比 12-04 同一时刻多 6.5%</small>' in x['first']
    assert '比 12-04 同一时刻少 3.7%' in x['lunch']                          # 午休按 11:30
    assert '比 12-04 全天少 19.1%' in x['close']                             # 收盘以后按 15:00
    assert '约 2.02 万亿</b></span>' in x['apart']                           # 两市不在同一分钟不比


def test_turnover_not_compared_without_adjacent_day(tmp_path):
    old = [_day('20261204', [('1031', 9e11)]), _day('20261203', [('1031', 5e11)])]
    x = _run(tmp_path, 'const BASES = ' + _bases(old, old) + ';' + STUB + '''
      const t0 = Date.now(), out = [];
      S.quotes.idx = idx('20261207092505');
      out.push(wantBase() === undefined && urls.length === 0);              // 集合竞价时不取
      S.quotes.idx = idx('20261207103105');
      for (const wait of [0, 60e3, 5 * 60e3, 10 * 60e3, 15 * 60e3]) {
        Date.now = () => t0 + wait;
        await wantBase();
        out.push([urls.length, S.base.tries, els.idx.innerHTML]);
      }
      return out;''')
    assert x[0] is True
    assert [(n, tries) for n, tries, _ in x[1:]] == [(1, 1), (1, 1), (2, 2), (3, 3), (3, 3)]   # 隔 5 分钟再试，一天最多 3 次
    assert '比 ' not in x[1][2] and '没取到' not in x[1][2]                   # 没有今天的分时，核实不了相邻
    assert '上一交易日同一时刻没取到（腾讯还没有今天的分时）' in x[-1][2]


def test_turnover_not_compared_when_markets_disagree_on_previous_day(tmp_path):
    today = _day('20261207', [('1031', 8e11)])
    sh = [today, _day('20261204', [('1031', 9e11)])]
    sz = [today, _day('20261203', [('1031', 1e12)])]
    x = _run(tmp_path, 'const BASES = ' + _bases(sh, sz) + ';' + STUB + '''
      S.quotes.idx = idx('20261207103105');
      await wantBase();
      return {prev: S.base.prev, error: S.base.error, box: els.idx.innerHTML};''')
    assert x['prev'] == '' and x['error'] == '腾讯给的沪深上一交易日对不上' and '比 ' not in x['box']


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
