import json
import shutil
import subprocess
from datetime import datetime
from html.parser import HTMLParser

import pytest

from ashare import live, patterns, recap, web, web_decision
from helpers import make_bars

NODE = shutil.which('node')
pytestmark = pytest.mark.skipif(not NODE, reason='没装 node，跳过页面脚本语法检查')


class InlineScripts(HTMLParser):
    def __init__(self):
        super().__init__()
        self.scripts = []
        self.active = False

    def handle_starttag(self, tag, attrs):
        if tag == 'script':
            attrs = dict(attrs)
            self.active = 'src' not in attrs and attrs.get('type') != 'application/json'
            if self.active:
                self.scripts.append('')

    def handle_data(self, data):
        if self.active:
            self.scripts[-1] += data

    def handle_endtag(self, tag):
        if tag == 'script':
            self.active = False


def check_page(name, html, tmp_path):
    parser = InlineScripts()
    parser.feed(html)
    parser.close()
    assert parser.scripts, f'{name} 没有内联脚本'
    for index, script in enumerate(parser.scripts, 1):
        path = tmp_path / f'{name}-{index}.js'
        path.write_text(script, encoding='utf-8')
        result = subprocess.run([NODE, '--check', path], capture_output=True, encoding='utf-8', errors='replace')
        assert result.returncode == 0, f'{name} 第 {index} 段脚本：\n{result.stderr}'


def test_invalid_script(tmp_path):
    with pytest.raises(AssertionError, match=r'(?s)反例 第 1 段脚本：.*SyntaxError'):
        check_page('反例', '<script>console.log(1</script>', tmp_path)


def test_page_scripts(tmp_path):
    now = datetime(2026, 3, 2, 18)
    bars = make_bars('sz000001', [10.] * 39 + [11.])
    r = recap.build(bars.date.iloc[-1], patterns.signals(patterns.features(bars)), {})
    summary = r['summary']
    pages = {'本地盘中': live.page({'day': summary['day'], 'lists': []}, online=False),
             '线上盘中': live.page(online=True),
             '复盘': web.page(summary, [summary], r['lists'], None, now),
             '本机决策': web_decision.page({'day': summary['day'], 'stocks': {'sh600001': {'name': '</script>甲'}}}),
             '复盘带分析所选': web.page(summary, [summary], r['lists'], None, now,
                                  advice={'day': summary['day'], 'flow': '', 'stocks': {}}),
             '历史': web.history_page([], {}, now),
             '规则': web.doc_page('规则', '# 规则\n\n示例', now), '嵌入页': web.EMBED}
    for name, html in pages.items():
        check_page(name, html, tmp_path)


POOL_HARNESS = r'''const vm = require('node:vm');
const src = SRC + '\nloadPools()', cases = CASES, out = {};
(async () => {
  for (const [name, replies] of Object.entries(cases)) {
    const ctx = {today: () => '2026-12-07', POOL_API: '', POOL_UT: '', get: async () => replies.shift(),
                 POOLS: [['zt', 'a', 's', '涨停池'], ['zb', 'b', 's', '炸板池'], ['dt', 'c', 's', '跌停池']],
                 clean: s => s, isMain: () => true, tradable: () => true};
    try {
      const r = await vm.runInNewContext(src, ctx);
      out[name] = r.day + ' ' + ['zt', 'zb', 'dt'].map(k => r.data[k].length).join(',');
    } catch (e) { out[name] = e.message; }
  }
  console.log(JSON.stringify(out));
})();
'''


def test_pool_replies(tmp_path):
    """盘中页的三个池子：缺总数、名单或日期的回包要报错，不能显示成 0 家。"""
    html = live.page({'day': '2026-12-04', 'lists': []}, online=False)
    start = html.index('const hhmm = ')
    end = html.index('\n}\n', html.index('async function loadPools()')) + 2
    two = [{'c': '600001', 'm': 1, 'n': '甲', 'lbc': 1, 'fund': 1, 'fbt': 93000},
           {'c': '000002', 'm': 0, 'n': '乙', 'lbc': 2, 'fund': 1, 'fbt': 93100}]

    def ok(rows, qdate=20261207):
        return {'rc': 0, 'data': {'tc': len(rows), 'pool': rows, 'qdate': qdate}}

    cases = {'正常': [ok(two), ok([]), {'rc': 0, 'data': {'tc': 0, 'pool': []}}],
             '出错': [{'rc': 102}],
             '缺总数和名单': [{'rc': 0, 'data': {'qdate': 20261207}}],
             '总数不是数': [{'rc': 0, 'data': {'tc': '2', 'pool': two, 'qdate': 20261207}}],
             '名单不是数组': [ok(two), {'rc': 0, 'data': {'tc': 0, 'pool': None, 'qdate': 20261207}}],
             '有票没日期': [{'rc': 0, 'data': {'tc': 2, 'pool': two}}],
             '重复': [{'rc': 0, 'data': {'tc': 2, 'pool': [two[0], two[0]], 'qdate': 20261207}}],
             '不同天': [ok(two), ok([], 20261204)]}
    script = tmp_path / 'pools.js'
    script.write_text(POOL_HARNESS.replace('CASES', json.dumps(cases, ensure_ascii=False))
                      .replace('SRC', json.dumps(html[start:end], ensure_ascii=False)), encoding='utf-8')
    result = subprocess.run([NODE, script], capture_output=True, encoding='utf-8', errors='replace')
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        '正常': '2026-12-07 2,0,0', '出错': 'nodata 涨停池', '缺总数和名单': 'broken 涨停池',
        '总数不是数': 'broken 涨停池', '名单不是数组': 'broken 炸板池', '有票没日期': 'broken 涨停池',
        '重复': 'dirty 涨停池', '不同天': 'mixed'}
