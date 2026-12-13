"""企业研究页：披露日、修订、单季与三类估值分母。"""
import gzip
import json
import shutil
import subprocess

import pytest

from ashare import assets, company


def test_publication_and_raw_price_cutoff(tmp_path, monkeypatch):
    bars = tmp_path / 'bars.csv.gz'
    monkeypatch.setattr(company.paths, 'BARS', bars)
    with gzip.open(bars, 'wt') as f:
        f.write('date,code,close,volume,adj\n'
                '2026-05-28,sh600519,1300,125,2\n'
                '2026-05-29,sh600519,1400,0,2\n'
                '2026-06-03,sh600519,1500,200,2\n')
    assert not company.build('2026-03-27')['companies']
    result = company.build('2026-06-02')
    assert result['prices']['sh600519'] == {'2026-05-28': 1300}
    assert '28.02423' not in json.dumps(result, allow_nan=False)
    assert '2026-12-12' not in json.dumps(company.build('2026-12-11'))
    assert {r['stage'] for r in result['companies']['sh600519']['records'] if r['type'] == '分红'} == {'预案'}


@pytest.mark.skipif(not shutil.which('node'), reason='离线页面需 Node')
def test_desk_company(tmp_path, monkeypatch):
    monkeypatch.setattr(company.paths, 'BARS', tmp_path / 'absent.gz')
    payload = {'company': company.build('2026-12-11'), 'js': assets.text('company.js')}
    check = subprocess.run([shutil.which('node'), '-e', PROBE], input=json.dumps(payload, allow_nan=False),
                           encoding='utf-8', capture_output=True, timeout=15)
    assert check.returncode == 0, check.stderr


PROBE = r'''
const {company,js} = JSON.parse(require('node:fs').readFileSync(0,'utf8'));
company.prices.sh600519 = {'2026-04-17':1200,'2026-05-06':1375,'2026-06-03':1300,'2026-11-02':1542};
const assert = require('node:assert/strict');
const vm = require('node:vm');
const store = {}, events = {}, controls = {};
const input = (name,valueAsNumber) => ({name,valueAsNumber,validity:{valid:true}});
const fields = Object.entries({price:20,base:1,years:3,growth:10,multiple:16,rate:10,margin:20}).map(a=>input(...a));
const q = key => controls[key] ??= {id:key.slice(1),focus(){}};
const root = {hidden:true, querySelector:q, querySelectorAll:key=>key==='#co-inputs input'?fields:[]};
const desk = {company,day:'2026-12-11',code:'sh600519',
  stocks:{sh600519:{close:1542},sh600036:{close:42.51},sh600031:{close:18.6},sh600009:{close:33}},
  read:key=>store[key],save:(k,v)=>{store[k]=v;return true},esc:v=>String(v??'').replaceAll('<','&lt;')};
const document = {getElementById:()=>root,addEventListener:(k,f)=>events[k]=f};
vm.runInNewContext(js,{window:{desk},document});
root.hidden=false;
events['desk:view']({detail:'company'});
function stock(code) { desk.code=code; events['desk:stock'](); }
function at(date,time='23:59') {
  q('#co-day').value=date; q('#co-time').value=time;
  q('#co-time').onchange({target:q('#co-time')});
}
const html = () => root.innerHTML;
assert.match(html(),/821.61 亿/);
assert.match(html(),/199.51 亿/);
assert.match(html(),/23.46 倍/);
assert.match(html(),/此前 4 个有价日中可比 3 日/);
assert.match(html(),/431.08 亿元/);
assert.match(html(),/-335.92 亿元/);
assert.match(html(),/28.02423/);
assert.match(html(),/11.70/);
assert.doesNotMatch(html(),/NaN|undefined|Infinity/);
const result = q('#co-output').innerHTML;
assert.match(result,/18.49%/);
assert.match(result,/2.11%/);
assert.match(result,/-7.22%/);
assert.match(result,/价格安全边际<\/span><b>-25\.00%/);
assert.match(result,/12.80/);
at('2026-06-03','15:00');
assert.match(html(),/1,300.00/);
assert.match(html(),/27.993/);
assert.match(html(),/1,252,270,215/);
assert.doesNotMatch(html(),/28.02423|1250081601|1,250,081,601|2026-10-31|1542/);
at('2026-06-03');
assert.match(html(),/28.02423/);
assert.match(html(),/1,250,081,601/);
assert.doesNotMatch(html(),/2026-06-25/);
at('2026-06-12');
assert.match(html(),/末期分红 · 批准/);
at('2026-06-22');
assert.match(html(),/派息 2026-06-26（尚未到期）/);
at('2026-10-31','15:00');
assert.doesNotMatch(html(),/821.61 亿|431.08 亿元/);
stock('sh600036');
assert.match(html(),/45.40/);
at('2026-12-11');
assert.match(html(),/0.91 倍/);
assert.match(html(),/4.74%/);
assert.match(html(),/全年合计 2.016 元/);
assert.match(html(),/1,528.85 亿/);
assert.match(html(),/700.68/);
assert.doesNotMatch(html(),/经营净流量减购建|滚动市盈率/);
stock('sh600031');
assert.match(html(),/92.80 亿/);
assert.match(html(),/23.14 亿/);
assert.match(html(),/-5.38%/);
assert.match(html(),/12.22%/);
stock('sh600009');
assert.match(html(),/资料未核/);
const row={type:'财报',period:'2025-12-31',published:'2026-04-20',version:1,
  url:'https://www.sse.com.cn/example.pdf',ref:'第 1 页',note:'原版<script>',data:{profit:200,shares:100}};
function add(record,code=desk.code) {
  q('#co-json').value=JSON.stringify({code,kind:'一般企业',unit:'元',records:[record]});
  q('#co-save').onclick();
}
add(row,'sh600519');
assert.match(q('#co-result').textContent,/代码/);
add({...row,url:'https://www.sse.com.cn@fake.invalid/x'});
assert.match(q('#co-result').textContent,/HTTPS/);
add({...row,data:{profit:null}});
assert.match(q('#co-result').textContent,/数字/);
add({...row,published:'2026-02-29'});
assert.match(q('#co-result').textContent,/日期/);
assert.deepEqual(Object.keys(store),[]);
add(row);
assert.match(html(),/原版&lt;script>/);
assert.match(html(),/16.50 倍/);
add(row);
assert.match(q('#co-result').textContent,/版本须递增/);
add({...row,version:2,note:'修订报告',published:'2026-05-07',time:'15:30',data:{profit:300,shares:100}});
stock('sh600036'); stock('sh600009');
assert.match(html(),/11.00 倍/);
at('2026-05-07','15:00');
assert.doesNotMatch(html(),/修订报告|11.00 倍/);
at('2026-05-07');
assert.match(html(),/修订报告/);
assert.doesNotMatch(html(),/NaN|undefined|Infinity/);
'''
