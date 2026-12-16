import json

import pytest

from ashare import lens_attribution as lens, paths


DAYS = ['2026-12-15', '2026-12-16', '2026-12-17', '2026-12-18', '2026-12-21']
CODES = [f'sh60000{i}' for i in range(8)]


@pytest.fixture
def archive(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    root = lens.sim._root()
    (root / 'plans').mkdir(parents=True)
    (root / 'book').mkdir()
    rows = [dict(code=c, action='等待', close=1000, sector='电力', method='波段趋势', qty=0,
                 against=[], missing=[], reason='上方空间不足以覆盖入场价和费用', entry={'ratio': .5}) for c in CODES[:6]]
    rows[0].update(qty=100, action='建仓', reason='方法成立', low=980, high=1020)
    rows[1]['reason'] = '组合剩余仓位不足一手'
    p = dict(day=DAYS[0], target=DAYS[1], version=2, sealed=DAYS[0]+'T21:00:00+08:00', market=dict(label='趋势分化'),
             rows=rows, scan={CODES[6]: '均值回归', CODES[7]: ''})
    file = root / 'plans' / (DAYS[1]+'.json')
    file.write_text(json.dumps(p))
    trade = dict(action='建仓', qty=100, price=1000, code=CODES[0], trigger='方法成立', fee=501)
    (root / 'book' / file.name).write_text(json.dumps(dict(day=DAYS[1], planned=True, trades=[trade])))
    markets = {day: {c: dict(prev=1000, op=1000, close=1000, down=900, up=1100) for c in CODES} for day in DAYS}
    markets[DAYS[2]][CODES[0]]['op'] = 1020
    markets[DAYS[4]][CODES[0]]['op'] = 1050
    monkeypatch.setattr(lens.sim, '_market', markets.__getitem__)
    return file, p, markets


def tables(day):
    return {t['title']: t['rows'] for t in lens.build({}, dict(day=day))['tables']}


def test_original_plan_only_and_no_future_book(archive):
    file, plan, _ = archive
    t = tables(DAYS[0])
    assert t['每批有多少只进入下一步'][0][1:7] == ['待开盘', 6, 2, 1, 1, '—']
    assert not t['模拟实际执行与退出'] and not t['开盘能否进入']
    t = tables(DAYS[1])
    assert t['模拟实际执行与退出'][0][-3:] == ['10.00', '5.01', '—']
    assert not t['增强判断与原规则 · 同日配对']
    plan['sealed'] = DAYS[0]+'T18:00:00+00:00'  # 北京时间已跨日
    file.write_text(json.dumps(plan))
    bad = lens.build({}, dict(day=DAYS[4]))
    assert bad['notes'] and not bad['tables'][0]['rows']


def test_paired_net_omissions_and_same_stock_timing(archive):
    t = tables(DAYS[2])
    # 买入含费 1005.01，卖出含费 1014.48；其余五只各净亏 10.52。
    assert t['增强判断与原规则 · 同日配对'] == [['前向', 1, 1, '-0.72%', '-0.05%', '-0.80%', '+0.66 点', '+0.75 点']]
    assert t['方向与选股 · 逐批比较'][2][4:] == ['+0.94%', '+1.74 点', '+1.99 点', 1]
    assert t['过滤后错过的上涨与避开的亏损'][0][2:] == ['增强过滤', '4/4', 0, 4, '-1.05%']
    assert not t['择时与退出 · 同股配对']
    t = tables(DAYS[4])
    assert t['择时与退出 · 同股配对'][2][1:] == ['模拟成交', 1, '-2.03 点', 1, '-2.98 点']
    assert len(t['增强判断与原规则 · 同日配对']) == 2


def test_blocked_open_missing_day_no_roll_and_sparse_peers(archive):
    _, _, m = archive
    m[DAYS[1]][CODES[1]]['op'] = 1100
    m[DAYS[1]][CODES[2]]['op'] = 979
    m[DAYS[1]][CODES[3]]['prev'] = 999
    m[DAYS[2]][CODES[4]]['op'] = 900
    del m[DAYS[3]][CODES[0]]
    t = tables(DAYS[4])
    assert t['开盘能否进入'][0][2:] == [6, 3, 1, 1, 1]
    assert t['方向与选股 · 逐批比较'][0][3:] == ['2/6', '-0.05%', '+0.50 点', '—', 0]
    assert [r[1] for r in t['增强判断与原规则 · 同日配对']] == [1]
    assert t['择时与退出 · 同股配对'][2][2:] == [0, '—', 0, '—']


def test_unfilled_has_no_return_and_no_retroactive_promotion(archive, monkeypatch):
    file, _, m = archive
    book = file.parents[1] / 'book' / file.name
    content = json.loads(book.read_text())
    content['trades'][0].update(price=None, fee=0, reason='开盘超出预案区间')
    book.write_text(json.dumps(content))
    m[DAYS[1]][CODES[0]]['op'] = 1021
    monkeypatch.setattr(lens, 'START', DAYS[1])
    t = tables(DAYS[2])
    assert t['增强判断与原规则 · 同日配对'][0][0] == '回看'
    assert t['方向与选股 · 逐批比较'][2][3:5] == ['0/0', '—']
    assert t['过滤后错过的上涨与避开的亏损'][-1][2:] == ['委托未成', '0/1', '—', '—', '—']
