import json
import shutil
import subprocess

import pandas as pd
import pytest

from ashare import __main__ as cli
from ashare import assets, bars, daily, discover, live, paths, sources, web_discover
from helpers import make_bars, trading_days


@pytest.fixture
def archive(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(paths, 'DAILY', tmp_path / 'daily')
    monkeypatch.setattr(paths, 'REPORTS', tmp_path / 'reports')
    monkeypatch.setattr(daily, 'INFO', tmp_path / 'info.csv')
    days = trading_days(7)
    codes = ['sh600001', 'sh600002', 'sz000001', 'sz000002']
    info = pd.DataFrame({'code': codes, 'name': ['甲', '乙', '丙', '丁'], 'industry': ['电力'] * 4})
    info.to_csv(daily.INFO, index=False)
    a = make_bars(codes[0], [10, 10.1, 10.2, 10.3, 10.4, 5.46, 5.5], days=days)
    a.loc[5:, 'adj'] = 2.
    a.loc[5, 'preclose'] = 5.2
    b = make_bars(codes[1], [10, 10.1, 10.2, 10.3, 10.4, 10.3, 10.2], days=days)
    c = make_bars(codes[2], [10, 10.1, 10.2, 10.3, 10.2, 10.3, 10.4], days=days)
    d = make_bars(codes[3], [10, 10.1, 10.2, 10.3, 10.4, 10.6], days=days[:5] + days[6:])
    frame = pd.concat([a, b, c, d], ignore_index=True)
    frame.loc[frame.date == days[0], 'preclose'] = 9.9
    bars.save(frame, tmp_path / 'bars.csv.gz')
    for i, day in enumerate(days):
        folder = paths.day_dir(day)
        folder.mkdir(parents=True)
        snap = frame[frame.date == day].merge(info, on='code')
        snap['trade_date'] = day
        snap['pct'] = ((snap.close / snap.preclose - 1) * 100).round(2)
        snap['net_main'] = 0
        snap['vol_ratio'] = 1.6
        snap.loc[snap.code == codes[0], 'industry'] = None
        snap.loc[snap.code == codes[1], 'net_main'] = None
        snap.to_csv(folder / 'market.csv', index=False)
        (folder / 'source.txt').write_text('东财', encoding='utf-8')
        (folder / 'summary.json').write_text(json.dumps(dict(day=day, zt=0)), encoding='utf-8')
        (folder / 'zt.csv').write_text('code\n', encoding='utf-8')
        (folder / 'zt.empty').touch()
        pick = 'breakout,sh600002\n' if i == 2 else 'pullback,sh600001\n' if i == 5 else ''
        (folder / 'picks.csv').write_text('list,code\n' + pick, encoding='utf-8')
    return days, info


def test_snapshot_scope_and_unconfirmed_sources(archive):
    days, info = archive
    folder = paths.day_dir(days[4])
    (folder / 'source.txt').write_text(sources.SINA_SOURCE, encoding='utf-8')
    (folder / 'zt.empty').unlink()
    x = pd.read_csv(folder / 'market.csv')
    others = x.assign(code=['sz300001', 'sh600005', 'sh600006', 'sh600007'], name=['创业板', 'ST乙', '丙', '丁'])
    others.loc[2, 'trade_date'] = days[3]
    others.loc[3, 'volume'] = 0
    pd.concat([x, others]).to_csv(folder / 'market.csv', index=False)
    data = discover.build(info, through=days[4])
    assert data['dates'] == days[:5] and data['price']['sh600001'][-1] == 10.4
    m = data['market'][days[4]]
    assert set(m['rows']) == set(info.code) and m['fallback'] == 1
    assert m['flow'] == '' and m['rows']['sh600001'][5] is None
    assert m['zt'] is None and not m['complete']
    assert data['market'][days[3]]['zt'] == []


def test_broken_pool_conflict_needs_limit_price_and_does_not_invalidate_quotes(archive):
    days, info = archive
    folder = paths.day_dir(days[-1])
    snap = pd.read_csv(folder / 'market.csv')
    snap.loc[0, ['preclose', 'close']] = [10.05, 11.06]
    snap.loc[1, 'pct'] = 1.0  # 价格实际下跌，不能从涨幅字段反推涨停
    snap.to_csv(folder / 'market.csv', index=False)
    (folder / 'zb.csv').write_text('code\nsh600001\nsh600002\n')
    data = discover.build(info)
    assert len(data['errors']) == 1 and '甲收盘到涨停价' in data['errors'][0]
    assert 'sh600001' not in data['changes'][days[-1]]
    (folder / 'zb.csv').write_text('missing\n')
    data = discover.build(info)
    assert data['errors'] == [f'{days[-1]} 炸板池无法核对'] and len(data['market'][days[-1]]['rows']) == 4


def test_missing_snap_and_pool_do_not_become_market_evidence(archive):
    days, info = archive
    (paths.day_dir(days[2]) / 'picks.csv').unlink()
    (paths.day_dir(days[5]) / 'published.txt').write_text('待发布', encoding='utf-8')
    (paths.day_dir(days[6]) / 'summary.json').write_text(json.dumps(dict(day=days[6], partial_snapshot=True, zt=0)))
    data = discover.build(info)
    assert data['dates'] == days
    assert not data['market'][days[2]]['complete']
    assert days[5] not in data['market'] and 'rows' not in data['market'][days[6]]
    assert any('最近有效快照' in s for s in data['errors'])


def test_bad_archive_cannot_label_a_stock_as_absent(archive):
    days, info = archive
    d = paths.day_dir(days[-1])
    (d/'zt.csv').write_text('code\nsh600001\n')
    (d/'summary.json').write_text(json.dumps(dict(day=days[-1], zt=1)))
    (paths.day_dir(days[1])/'summary.json').write_text('[]')
    for rows in ('', 'first,600001\n', 'first,sh600001\n' * 2):
        (d/'picks.csv').write_text('list,code\n' + rows)
        assert not discover._archive(days[-1], {'zt': 1})['complete']
    (d/'picks.csv').write_text('list,code\nfirst,sh600001\nbreakout,sh600001\n')
    data = discover.build(info)
    assert data['market'][days[-1]]['complete'] and days[1] not in data['market']


def test_invalid_adjusted_history_is_a_gap_not_a_return(archive):
    days, info = archive
    path = paths.DATA / 'bars.csv.gz'
    frame = bars.load(path).astype({'volume': float, 'adj': float, 'close': float})
    for code, column in zip(info.code, ('adj', 'close', 'volume')):
        frame.loc[(frame.code == code) & (frame.date == days[-1]), column] = float('inf')
    history = discover._history(frame, days, set(info.code))
    assert [history['price'][c][-1] for c in info.code] == [None, None, None, 10.6]
    json.dumps(history, allow_nan=False)


@pytest.mark.skipif(not shutil.which('node'), reason='需要 Node 运行离线页计算脚本')
def test_research_asof_adjustment_contrast_and_gaps(archive):
    days, info = archive
    data = discover.build(info)
    script = assets.text('daily-change.js') + '\n' + assets.text('discover-research.js') + r'''
const assert = require('node:assert/strict');
const data = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
const r = research(data), d = data.dates[4], a = 'sh600001', b = 'sh600002', stop = 'sz000002';
const rows = r.snapshot(d), groups = r.breadth(d);
assert.equal(r.changes[d][a][0], 10.2);
assert.equal(r.changes[data.dates[5]][a][5], 5.15);
assert.equal(r.changes[data.dates[5]][a][6], null);
assert.equal(r.changes[data.dates[5]][stop], undefined);
assert.equal(r.trend(data.dates[5],stop), null);
assert.equal(r.trend(data.dates[6],stop).short, '待核');
assert.equal(r.trend(data.dates[5],a).short, '上行'); // 除权后复权涨幅为正
assert.equal(r.trend(data.dates[5],a).mid, '待核');
assert.match(dailyChange(r.changes[data.dates[6]][stop]).title, /历史不足/);
assert.doesNotMatch(dailyChange(r.changes[data.dates[6]][stop]).brief, /站上|跌破/);
let raw = JSON.stringify({saved:[{title:'样本'}],watch:[b]});
const localStorage = {getItem:()=>raw, setItem:(k,v)=>{raw=v;}};
const joined = toggleFollow([], a);
assert.deepEqual(joined, {saved:true, codes:[b,a]});
assert.deepEqual(JSON.parse(raw).saved,[{title:'样本'}]);
const watch = trackedRows([a], joined.codes, c=>({name:c,pct:1,values:r.changes[d][c]}), String);
assert.equal(watch.match(/data-tracked=/g).length, 2);
assert.equal(watch.match(/持仓 · 关注/g).length, 1);
localStorage.setItem = ()=>{throw Error('只读')};
assert.deepEqual(toggleFollow(joined.codes, b), {saved:false,codes:[a]});
assert.equal(groups.get('电力').up, 3);
assert.equal(groups.get('电力').n, 4);
const f = {preset:'streak', min:'', ratio:'', list:'absent'};
assert.deepEqual(r.screen(rows, f, groups).yes.map(x=>x.code), [a, stop]);
assert.deepEqual(r.screen(rows, {...f, flow:'in'}, groups).missing.map(x=>x.code), [b]);
assert.equal(r.chart(a, d).at(-1).price, 10.4);
assert.equal(r.listed(a, d), '');
const past = r.reverse(d, 1, 5);
assert.equal(past.hits.length, 1);
assert.equal(past.hits[0].stage, '后来上榜');
assert.deepEqual(past.baseline.map(x=>[x.hits,x.total]), [[1,3],[0,0],[1,3],[0,0]]);
assert.deepEqual(past.later.map(x=>[x.hits,x.total]), [[1,1],[0,2],[0,0]]);
assert.deepEqual(r.peers(past.hits[0], past.rest).map(s=>s.code), [b]);
assert.deepEqual(past.gap.map(x=>x.code), [stop]);
assert.equal(r.reverse(d, 3, 5), null);
const out = r.follow(d, [a, stop]);
assert.equal(out[0].n, 1);
assert.ok(Math.abs(out[0].mid - 5) < 1e-9);
assert.equal(out[1].n, 2);
assert.equal(out[2], null);
delete data.market[data.dates[1]];
assert.equal(r.screen(r.snapshot(d), f, groups).yes.length, 0);
data.market[data.dates[5]].lists = {};
data.market[data.dates[5]].complete = false;
assert.equal(r.reverse(d, 1, 5).hits[0].stage, '名单不全');
data.market[data.dates[6]].lists[a] = '突破';
const gap = r.reverse(d, 2, 5);
assert.equal(gap.hits[0].debut, '');
assert.equal(gap.hits[0].stage, '名单不全');
assert.equal(gap.baseline[2].total, 4);
assert.equal(gap.later[2].total, 4);
data.market[d].complete = false;
assert.equal(r.reverse(d, 2, 5).baseline[3].total, 4);
'''
    result = subprocess.run(['node', '-e', script], input=json.dumps(data), capture_output=True, encoding='utf-8')
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(not shutil.which('node'), reason='需要 Node 运行离线页计算脚本')
def test_trend_stage_levels_funds_and_asof():
    script = assets.text('discover-research.js') + r'''
const assert = require('node:assert/strict');
const dates = Array.from({length:12}, (_, i) => String(i));
const price = {a:[10,11,12,13,14,15,15,14,14,14,13,100]};
const changes = {10:{a:{11:-1}}, 9:{a:{11:1}}};
const horizons = ['r20','ma20','r60','ma60','low20','high20','cross'];
const row = ['甲','电力',-7,13,1,50,true,30,12,-5,14,9,16,0];
const market = {9:{flow:'新浪',rows:{a:['甲','电力',1,14,1,80]}},10:{flow:'新浪',rows:{a:row}}};
const r = research({dates, market, price, changes, horizons});
const t = r.trend('10','a');
assert.equal(t.stage,'中期上行，短线回调');
assert.equal(t.long,'下行');
assert.equal(t.pace,'由涨转跌');
assert.equal(t.divergence,true);
assert.equal(t.continuous,true);
assert.deepEqual([t.support,t.resistance],[9,16]);
price.a[11] = null;
assert.deepEqual(r.trend('10','a'),t);
market[9].flow='东财';
assert.equal(r.trend('10','a').continuous,false);
row[5]=null;
assert.equal(r.trend('10','a').divergence,false);
row[12]=12.5; row[13]=1;
const breakout = r.trend('10','a');
assert.equal(breakout.stage,'收盘突破前 20 日高点');
assert.deepEqual([breakout.support,breakout.resistance],[12.5,null]);
row[13]=0; row[11]=14; row[12]=16; row[7]=-1; row[8]=15;
const broken = r.trend('10','a');
assert.deepEqual([broken.support,broken.resistance],[null,14]);
assert.equal(broken.stage,'收盘跌破前 20 日低点');
row[11]=13; row[8]=13;
assert.equal(r.trend('10','a').mid,'震荡');
delete market[10].rows;
assert.equal(r.trend('10','a'),null);
'''
    result = subprocess.run(['node', '-e', script], capture_output=True, encoding='utf-8')
    assert result.returncode == 0, result.stderr


def test_offline_page_navigation_and_failed_refresh(archive, monkeypatch):
    days, info = archive
    calls = []
    monkeypatch.setattr(daily, 'write_history_page', lambda *, local_only: calls.append(local_only))
    assert cli.main(['discover']) == 0 and calls == [True]
    page = daily._pages()['发现']
    assert 'data-v="发现" aria-current=page' in page and 'id="discover-data"' in page
    shell = live.page(online=True)
    assert 'href="#v=发现"' in shell and 'id="discover-data"' not in shell
    data = discover.build(info)
    data['market'][days[0]]['rows']['sh600001'][0] = '</script>甲'
    assert '</script>甲' not in web_discover.page(data)
    monkeypatch.setattr(paths, 'DAILY', paths.DATA / 'missing')
    assert cli.main(['discover']) == 1 and daily._pages()['发现'] == page
