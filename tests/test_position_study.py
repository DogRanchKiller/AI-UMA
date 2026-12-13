import builtins
import io
import os
import socket
from decimal import Decimal
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from ashare import checkup, paper, paths, position_study as ps


@pytest.fixture(autouse=True)
def offline(monkeypatch, tmp_path):
    def deny(*args, **kwargs):
        pytest.fail('离线实验访问网络')

    def guarded(fn):
        def wrapped(path, *args, **kwargs):
            if isinstance(path, (str, os.PathLike)) and Path(path).resolve().is_relative_to(paths.ROOT / 'data'):
                pytest.fail(f'测试访问项目数据：{path}')
            return fn(path, *args, **kwargs)
        return wrapped

    monkeypatch.setattr(socket.socket, 'connect', deny)
    monkeypatch.setattr(socket, 'getaddrinfo', deny)
    monkeypatch.setattr(builtins, 'open', guarded(builtins.open))
    monkeypatch.setattr(io, 'open', guarded(io.open))
    monkeypatch.setattr(paths, 'DAILY', tmp_path / 'daily')


def bars(*rows):
    quotes = {}
    prev = rows[0][0]
    for day, (op, high, low, close) in enumerate(rows, 1):
        quotes[day] = dict(open=op, high=high, low=low, close=close, preclose=prev, ex=False)
        prev = close
    return quotes


def flat(price):
    return (price,) * 4


@pytest.fixture
def fills(monkeypatch):
    real = paper._sell
    events = []
    def record(lot, bar, order):
        px, reason = real(lot, bar, order)
        if px is not None:
            events.append((lot['shares'], px, reason))
        return px, reason
    monkeypatch.setattr(paper, '_sell', record)
    return events


@pytest.mark.parametrize('p,n,split', [(30, 100, 0), (17, 300, 100), (10, 500, 200)])
def test_common_entry_and_round_lots(p, n, split, fills):
    q = bars((p, p*1.08, p, p*1.08), *[flat(p*1.08)]*3)
    assert ps.shares_for(Decimal(p)) == n
    fixed = ps.simulate(q, 4, 1, Decimal(p), n, 'fixed')
    assert [s for s, _, _ in fills] == [n]
    fills.clear()
    experiment = ps.simulate(q, 4, 1, Decimal(p), n, 'split')
    assert [s for s, _, _ in fills] == ([split, n-split] if split else [n])
    gross = (paper._money(p*1.08)-p) * n
    assert experiment.pnl + experiment.fees == fixed.pnl + fixed.fees == gross
    result = dict(zip(ps.FIELDS, ps.compare(q, 4, 0)[0]))
    assert result['不足两手'] == (n == 100) and result['状态'] == '结算'
    if n == 100:
        assert result['差'] == 0


def test_entry_close_triggers_once_and_separate_min_fees(fills):
    # 两次都在 10 元卖；中间的收盘连续满足 +7%。
    q = bars((10, 10.7, 10, 10.7), (10, 11, 10, 10.7), flat(10.7), flat(10))
    fixed = ps.simulate(q, 4, 1, Decimal(10), 400, 'fixed')
    assert fixed.fees == -fixed.pnl == Decimal('12.08')
    fills.clear()
    split = ps.simulate(q, 4, 1, Decimal(10), 400, 'split')
    assert split.trigger == 1 and split.fees == -split.pnl == Decimal('17.08')
    assert fills == [(200, 10, '卖单'), (200, 10, '到期')]


@pytest.mark.parametrize('high,sale', [(9.70, (200, Decimal('9.63'), '跌停打开')), (9.63, (200, 10, '卖单'))])
def test_split_open_at_down_limit(high, sale, fills):
    q = bars((10, 10.7, 10, 10.7), (9.63, high, 9.63, 9.63), flat(10), flat(10))
    ps.simulate(q, 4, 1, Decimal(10), 400, 'split')
    assert fills == [sale, (200, 10, '到期')]


def test_pending_intraday_stop_and_gap(fills):
    q = bars(flat(10), (10, 10, 9, 9), flat(8.8))
    x = ps.simulate(q, 3, 1, Decimal(10), 400, 'fixed')
    assert x.days == 2 and fills == [(400, Decimal('8.8'), '止损')]
    q = bars(flat(10), flat(9.2))
    ps.simulate(q, 2, 1, Decimal(10), 400, 'fixed')
    assert fills[-1] == (400, Decimal('9.2'), '开盘止损')


def test_trail_ratchets_from_close_next_day(fills):
    q = bars((10, 10.8, 9.3, 10.8), (10.4, 11, 10.1, 11), flat(10.5), flat(10.15))
    x = ps.simulate(q, 4, 1, Decimal(10), 400, 'trail', 10)
    assert x.days == 3 and fills == [(400, Decimal('10.15'), '开盘止损')]
    q[2].update(low=10.04)
    ps.simulate(q, 4, 1, Decimal(10), 400, 'trail')
    assert fills[-1] == (400, Decimal('10.04'), '止损')


def test_add_blocked_or_due_no_retry():
    for q, blocked in [(bars((10, 10.7, 10, 10.7), flat(11.77), flat(11), flat(11)), True),
                       (bars(flat(10), flat(10), (10, 10.7, 10, 10.7), flat(11)), False)]:
        r = dict(zip(ps.FIELDS, ps.compare(q, 4, 0)[3]))
        assert r['加仓买不进'] == blocked and r['差'] == 0


def test_add_t1_new_stop_shared_expiry_and_budget(fills):
    q = bars((10, 10.7, 10, 10.7), (10.5, 10.6, 9.9, 10.1), flat(9.8), flat(9.8))
    x = ps.simulate(q, 4, 1, Decimal(10), 500, 'add')
    assert fills == [(200, 10, '止损'), (300, Decimal('9.8'), '开盘止损')]
    r = dict(zip(ps.FIELDS, ps.compare(q, 4, 0)[3]))
    assert r['实验收益'] == float(x.pnl / Decimal('5005.05'))
    q = bars((10, 10.7, 10, 10.7), flat(10.5), flat(10.6), flat(10.7))
    fills.clear()
    ps.simulate(q, 4, 1, Decimal(10), 500, 'add')
    assert fills == [(200, Decimal('10.7'), '到期'), (300, Decimal('10.7'), '到期')]


def test_missing_ex_and_unfinished():
    q = bars(flat(10), flat(10), flat(10), flat(10))
    assert ps.compare(q, 3, 0)[0][0] == '待定'
    del q[3]
    assert ps.compare(q, 4, 0)[0][0] == '缺行情'
    q[2]['ex'] = True
    assert ps.compare(q, 4, 0)[0][0] == '除权'
    assert ps.compare({}, 1, 0)[0][0] == '次日缺行情'
    assert ps.compare({}, 0, 0)[0][0] == '待定'
    q[1]['open'] = 10.996
    assert ps.compare(q, 4, 0)[0][0] == '开盘涨停'
    assert ps.compare(bars(flat(100)), 1, 0)[0][0] == '买不起一手'


def test_day_weight_bootstrap_and_trim():
    x = pd.Series(np.arange(21, dtype=float))
    mean, trimmed, low, high = ps.day_stats(x)
    assert ps.day_stats(x[::-1]) == (mean, trimmed, low, high)
    assert (mean, trimmed) == (10, 9) and low < mean < high
    idx = np.random.default_rng(20261211).integers(17, size=(2000, 5))
    sampled = (idx[:, :, None] + np.arange(5)).reshape(2000, -1)[:, :21]
    assert np.quantile(sampled.mean(axis=1), [.025, .975]) == pytest.approx([low, high])
    frame = pd.DataFrame([['结算', True, False, False, False, 0, 0, 0, 0, 1, 1, d, t]
                          for d, t in [(1, 1), (3, 1), (6, 2)]], columns=[*ps.FIELDS, '信号日'])
    s = ps.summarize(frame)
    assert s['按天平均'] == 4 and s['按笔平均'] == pytest.approx(10/3)


def test_registration_once_and_warning(tmp_path):
    spec, code = tmp_path/'spec', tmp_path/'source'
    for file in (spec, code):
        file.write_bytes(b'first')
    reg = tmp_path / 'registration.json'
    day = '2026-12-10'
    assert ps.registration(tmp_path, day, spec, code) == (day, [])
    original = reg.read_bytes()
    for file in (spec, code):
        file.write_bytes(b'changed')
    saved, changed = ps.registration(tmp_path, '2026-12-11', spec, code)
    assert saved == day and original == reg.read_bytes() and changed == ['规格', '代码']
    frame = pd.DataFrame([dict(时段='前向', 名单='合并样本', 比较='主比较', 待定=0, 结算=120,
                               信号日数=120, 按天平均=.01, 区间下限=.001, 区间上限=.02)])
    assert ps.render(frame, day, 120, changed).splitlines()[0] == '登记后规格或代码改过（规格、代码）'
    for lo, hi, expected in [(.01, .02, '分卖好过整仓'), (-.02, -.01, '整仓好过分卖'), (-.01, 0, '分不出')]:
        frame[['区间下限', '区间上限']] = lo, hi
        assert expected in ps.render(frame, day, 120, [])
        assert '不下结论' in ps.render(frame, day, 119, [])
    frame['待定'] = 1
    assert '不下结论' in ps.render(frame, day, 120, [])


def test_registration_ignores_line_endings(tmp_path):
    spec, code = tmp_path/'spec', tmp_path/'source'
    for file in (spec, code):
        file.write_bytes(b'a\nb\n')
    assert ps.registration(tmp_path, '2026-12-11', spec, code) == ('2026-12-11', [])
    # git 重新检出成 CRLF：内容没变，不算改过；改了一个字才算
    for file in (spec, code):
        file.write_bytes(b'a\r\nb\r\n')
    assert ps.registration(tmp_path, '2026-12-14', spec, code) == ('2026-12-11', [])
    spec.write_bytes(b'a\r\nc\r\n')
    assert ps.registration(tmp_path, '2026-12-14', spec, code) == ('2026-12-11', ['规格'])


def test_offline_command_union_ex_and_forward_endpoint(tmp_path, monkeypatch):
    dates = pd.bdate_range('2026-01-01', periods=130).strftime('%Y-%m-%d')
    f = pd.DataFrame(dict(date=dates, market_day=np.arange(130), n=40, code='sh600000', boards=1,
                          open=10., close=10., low=10., high=10., preclose=10., first=True,
                          ladder=False, top=False, breakout=True, pullback=False))
    f.loc[3, 'preclose'] = 10.01
    monkeypatch.setattr(checkup, 'load', lambda: f)
    out = tmp_path / 'out'
    out.mkdir()
    reg = out / 'registration.json'
    reg.write_bytes(b'not JSON')
    ps.main(['--no-register', '--out', str(out)])
    assert reg.read_bytes() == b'not JSON'
    assert sorted(p.name for p in out.iterdir()) == ['registration.json', 'summary.csv', '报告.md']
    summary = pd.read_csv(out / 'summary.csv')
    assert len(summary) == 2*7*4 and '前向：未登记。' in (out/'报告.md').read_text(encoding='utf-8')
    merged = summary.query("时段 == '已看过' and 名单 == '合并样本' and 比较 == '主比较'").iloc[0]
    assert (merged['信号数'], merged['除权'], merged['待定']) == (130, 2, 4)
    summary, n = ps.study(f, dates[2])
    forward = summary.query("时段 == '前向' and 名单 == '合并样本' and 比较 == '主比较'").iloc[0]
    assert n == forward['信号数'] == forward['结算'] == 120
