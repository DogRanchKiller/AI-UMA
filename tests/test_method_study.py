import json
import shutil
import subprocess

import numpy as np
import pandas as pd
import pytest

from ashare import method_study as study, paths
from helpers import make_bars


def test_strict_high_and_seam(monkeypatch):
    base = make_bars('sh600001', [10.] * 61 + [10.01])
    monkeypatch.setattr(study.bars, 'seed', lambda _: base.iloc[:60])
    monkeypatch.setattr(study.bars, 'load', lambda: base.iloc[58:].assign(adj=1.000005))
    full = study._history()
    gap = base.drop(index=20).assign(code='sh600002')
    b = pd.concat([full, gap, base.assign(code='sh600003', name='*ST甲')], ignore_index=True)
    b['name'] = b.name.fillna('甲')
    _, allowed, (_, trend, _), *_ = study._panels(b)
    assert allowed[-1].tolist() == [True, False, False]
    assert not allowed[59, 0] and not trend[60, 0] and trend[61, 0]


def test_actual_entry_t_plus_one_and_delay():
    b = make_bars('sh600001', [10.] * 60 + [11., 11., 9.9, 10., 10., 10., 10.])
    b.loc[62, 'open'] = 9.9  # 预定开盘跌停，下一天停牌，再下一天在 10 元卖出
    b.loc[64, 'open'] = 10.
    limit = b.assign(code='sh600002')
    limit.loc[61, 'open'] = 12.1
    halt = b.assign(code='sh600003').drop(index=61)
    missing = b.assign(code='sh600004').drop(index=[63, 64, 65])
    frame = pd.concat([b.drop(index=63), limit, halt, missing], ignore_index=True).assign(name='甲')
    dates, eligible, (first, *_), buy, sell = study._panels(frame)
    r = study._period(dates, eligible, first, buy, sell, [60], 1).iloc[0]
    assert (r.n, r.blocked, r.pending, r.delayed, r.done) == (4, 2, 1, 1, 1)
    assert r.value == pytest.approx(-9.39090909)


def test_walk_uses_only_prior_year_and_purges_tail():
    dates = pd.Index([f'{year}-01-{i:02d}' for year in [2022, 2023, 2024] for i in range(1, 11)])
    eligible = np.ones((30, 2), bool)
    signal = np.zeros_like(eligible)
    signal[[0, 9, 10, 19, 20], 0] = True
    buy = np.full((30, 2), 10.)
    sell = buy.copy()
    sell[2, 0] = 11.
    sell[14, 0] = 12.
    a, b = study._walk(dates, eligible, signal, buy, sell, (1, 3))['folds']
    assert (a['hold'], a['excluded'], a['days'], a['net']) == (1, 1, 1, -.3)
    assert (b['hold'], b['train']) == (3, [2.5, 5.])
    sell[14, 0] = 8.
    c, e = study._walk(dates, eligible, signal, buy, sell, (1, 3))['folds']
    assert c == a and e['hold'] == 1


def test_cache_no_future_and_no_io_on_bars(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(study, '_history', lambda: pytest.fail('出页不应读多年日线'))
    file = study._file()
    file.parent.mkdir()
    assert study.build('2026-12-11') == {}
    data = dict(version=study.VERSION, end='2026-12-11', methods=[{}, {}, {}])
    file.write_text(json.dumps(data))
    assert study.build('2026-12-10') == {}
    assert study.build('2026-12-11') == data
    file.write_text('{')
    assert study.build('2026-12-11') == {}


@pytest.mark.skipif(not shutil.which('node'), reason='需要 Node 执行内联脚本')
def test_frontend_cutoff_per_version_and_evidence():
    script = r"""
const assert = require('node:assert/strict');
const handlers = {}, fields = {}, list = {}, error = {};
const root = {hidden:true, addEventListener(k,f){handlers[k]=f}, querySelector(k){return k==='#study-list'?list:fields}};
global.document = {getElementById(){return root},addEventListener(k,f){handlers[k]=f}};
global.FormData = class {constructor(f){this.get=k=>f[k]}};
global.Date = class extends Date {constructor(...args){super(...(args.length?args:['2026-12-11T08:00:00Z']))}};
const methods = ['短线接力','波段趋势','均值回归','事件驱动','成长投资','价值投资','红利投资','指数配置'];
const day='2026-12-11', start='2026-12-09', code='sh600001';
const plans=methods.map((method,i)=>({method,code,id:'p'+i,day:start,asof:start,due:day,reason:'原判断'+i}));
plans.push({...plans[0],id:'later',asof:day,reason:'补写'}, {...plans[0],id:'future',asof:'2026-12-12',reason:'不可见'},
  {...plans[1],id:'open',due:'2026-12-15'}, {...plans[1],id:'invalid',due:''}, {...plans[1],id:'import',imported:true});
const store={plans};
global.window = {desk:{methods,day,dates:[start,day],stocks:{[code]:{series:[20,21]}},esc:String,
  read:(k,f)=>store[k]||f,save:(k,v)=>{store[k]=v;return true}}};
require('./ashare/assets/method-study.js');
const render=()=>handlers['desk:view']({detail:'study'});
render();
assert(!list.innerHTML.includes('不可见'));
for (const word of [...methods,'事后补录','未到期','缺理由','外部导入']) assert(list.innerHTML.includes(word),word);
assert.equal(list.innerHTML.match(/\+5\.00%/g).length,3);
const form={dataset:{review:'0'},querySelector:()=>error,seen:'2026-12-12',evidence:'核对证据',outcome:'符合'};
const submit=()=>handlers.submit({target:form,preventDefault(){}});
submit(); assert(!store.studyChecks && error.textContent);
form.seen=day; submit();
assert.equal(store.studyChecks[0].id,'p0');
window.desk.stocks[code].series=[null,21];
render(); assert(list.innerHTML.includes('核对证据') && list.innerHTML.includes('+5.00%'));
assert(list.innerHTML.includes('事后补录 · 到期缺核对资料'));
const before=root.innerHTML.match(/我的前向核对[\s\S]*?<tbody>(.*?)<\/tbody>/)[1];
global.Date = class extends Date {constructor(...args){super(...(args.length?args:['2026-12-13T08:00:00Z']))}};
plans.push({...plans[0],id:'weekend',day,asof:'2026-12-13',due:'2026-12-18',reason:'周末新记录'});
render(); assert.match(list.innerHTML,/已登记 · 待行情更新[\s\S]*周末新记录/);
assert.equal(root.innerHTML.match(/我的前向核对[\s\S]*?<tbody>(.*?)<\/tbody>/)[1],before);
"""
    subprocess.run(['node', '-e', script], cwd=paths.ROOT, check=True, timeout=15)
