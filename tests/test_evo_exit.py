import json

import pytest

from ashare import evo_exit, paths
from ashare.evo_store import AREAS


CODE = 'sh600000'
DAYS = [f'2026-12-{d:02d}' for d in (1, 2, 3, 4, 7, 8, 9, 10, 11, 14, 15, 16, 17, 18, 21)]


def _slot(minute, ask=10, size=2, received=None):
    row = dict(issues=[], quote_at=f'2026120209{minute}11',
               collected_at=received or f'2026-12-02T09:{minute}:12+08:00', preclose=10,
               limit_up=11, ask=ask, ask_volume=size, price=ask)
    slot = dict(day=DAYS[1], minute=f'09:{minute}', source='腾讯', rows={CODE: row})
    directory = paths.DATA / 'minute' / DAYS[1] / 'slots'
    directory.mkdir(exist_ok=True, parents=True)
    (directory / f'09{minute}.json').write_text(json.dumps(slot), encoding='utf-8')


@pytest.fixture
def archive(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(paths, 'DAILY', tmp_path / 'daily')
    for day in DAYS:
        folder = paths.DAILY / day
        folder.mkdir(parents=True)
        (folder / 'summary.json').write_text(json.dumps(dict(day=day)), encoding='utf-8')
        (folder / 'source.txt').write_text('东财', encoding='utf-8')
        (folder / 'market.csv').write_text('code,name,open,close,preclose,amount,net_main,trade_date\n'
                                           f'{CODE},样本,10,10,10,2000000,-1,{day}\n', encoding='utf-8')
        (folder / 'picks.csv').write_text(f'list,code\nfirst,{CODE}\n', encoding='utf-8')
    (tmp_path / 'recs').mkdir()
    file = tmp_path / 'recs' / f'{DAYS[0]}.json'
    rec = dict(day=DAYS[0], target=DAYS[1], forward=True, made=DAYS[0]+' 15:40', count=dict(top=1, all=1),
               items=[dict(code=CODE, name='样本', close=10, reason='不可回显的备注')])
    file.write_text(json.dumps(rec), encoding='utf-8')
    _slot(30)
    _slot(35, 10.5)
    _slot(45, 9.5, 1)
    return file


def test_real_files_common_cohorts_costs_post_exit_and_cutoff(archive):
    early = evo_exit.study(DAYS[3])
    assert early['scores']['卖出 · 一次'] == '待核'
    assert early['scores']['卖后 1 日'] == '待核'
    out = evo_exit.study(DAYS[4])
    assert '不可回显' not in json.dumps(out, ensure_ascii=False)
    assert [AREAS[f['area']-1] for f in out['findings']] == ['卖出', '仓位']
    assert out['scores']['真实 AI 退出'] == '待核'
    assert '09:45 两手可见 0 / 部分一手 1' in out['scores']['候选盘口']
    for key in ('一次', '分批', '移动止盈', '趋势转弱', '资金转弱'):
        assert '平均净收益 -0.45%' in out['scores']['卖出 · '+key]
    # 10.50 买两手、10.00 卖出，净损 110.25 元，预留 2205.50 元。
    assert '5 分钟 均值 -5.00%' in out['scores']['入场延迟对照']
    assert '15 分钟 均值 +2.05%' in out['scores']['入场延迟对照']
    assert '分批建仓 均值 +1.82%' in out['scores']['仓位对照']
    assert out['cases'][0]['kind'] == '失败'
    assert out['scores']['卖后 1 日'] == '待核'
    assert evo_exit.study(DAYS[-2])['scores']['卖后 10 日'] == '待核'
    final = evo_exit.study(DAYS[-1])
    for n in (1, 3, 5, 10):
        assert '同批 1 股次，一次 +0.00%' in final['scores'][f'卖后 {n} 日']
    assert final['scores']['卖出 · 一次'] == out['scores']['卖出 · 一次']


def test_unreliable_minute_and_unavailable_liquidity(archive):
    _slot(35, received='2026-12-02T09:36:00+08:00')
    out = evo_exit.study(DAYS[4])
    assert '待核' in out['scores']['入场延迟对照']
    assert '同批 1 股次' in out['scores']['仓位对照']
    _slot(30, 11)
    out = evo_exit.study(DAYS[4])
    assert '涨停 1' in out['scores']['候选盘口']
    assert out['scores']['卖出 · 分批'] == '待核'
    assert not out['cases']


@pytest.mark.parametrize('change', [{'made': '2026-12-02 09:15'}, {'forward': False}, {'target': DAYS[2]}])
def test_reject_retroactive_or_mismatched_batch(archive, change):
    archive.write_text(json.dumps(json.loads(archive.read_bytes()) | change), encoding='utf-8')
    out = evo_exit.study(DAYS[4])
    assert not out['cases'] and any('候选封存' in gap for gap in out['gaps'])


def test_missing_session_not_skipped(archive):
    (paths.DAILY / DAYS[2] / 'summary.json').write_text('{}', encoding='utf-8')
    out = evo_exit.study(DAYS[-1])
    assert out['scores']['卖出 · 一次'] == '待核'
    assert '待核' in out['scores']['入场延迟对照']
    assert any(DAYS[2] in gap for gap in out['gaps'])


def test_t_plus_one_limit_down_partial_fill_and_giveback():
    row = dict(open=10, close=10, pre=10, up=11, down=9, flow_pct=-1)
    path = [row, row | dict(open=9), row | dict(open=9.5), row | dict(open=11)]
    assert evo_exit._simulate(path[:2], [10, 10], '一次') is None
    sold = evo_exit._simulate(path, [10, 10], '资金转弱')
    assert sold.end == 2 and sold.blocked == 1 and sold.net < 0
    assert sold.after[1] == pytest.approx(.05263158)
    partial = evo_exit._simulate(path, [10, 10], '一次', sell_cap=1)
    assert partial.end == 3 and partial.net > 0
    # 首批跌停顺延后和第二批同日到期，普通分批能卖两手，压力情景只能卖一手。
    split = evo_exit._simulate(path, [10, 10], '分批')
    assert split.end == 2 and split.net == sold.net
    assert partial.net == pytest.approx(.0180798)
    assert evo_exit._simulate([row | dict(flow_pct=None), *path], [10], '资金转弱') is None
    rising = [row | dict(close=10.5), row | dict(pre=10.5, open=10.5), row | dict(open=9.5, close=11)]
    sale = evo_exit._simulate(rising, [10, 10], '移动止盈')
    assert sale.end == 2 and sale.giveback == pytest.approx(.090456, abs=.00001)
    assert evo_exit._simulate(rising, [10, 10], '趋势转弱') is None
