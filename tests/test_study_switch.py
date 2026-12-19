"""第 107 项，离线执行换股脚本与实际委托、费用函数。"""
import json
from pathlib import Path
import subprocess


def calculate(*cases):
    script = r'''
    global.window = global;
    const fs = require('node:fs');
    for (const name of ['trade-cost', 'study-orders', 'study-switch']) {
      require('node:vm').runInThisContext(fs.readFileSync(`ashare/assets/${name}.js`, 'utf8'));
    }
    const inputs = JSON.parse(fs.readFileSync(0, 'utf8'));
    console.log(JSON.stringify(inputs.map(studySwitch)));
    '''
    base = dict(qty=500, a=1000, b=1250, cash='300', orders='', events='')
    result = subprocess.run(
        ['node', '-e', script], cwd=Path(__file__).resolve().parents[1],
        input=json.dumps([base | case for case in cases]), encoding='utf8',
        capture_output=True, check=True,
    )
    return json.loads(result.stdout)


def test_partial_sale_does_not_fund_another_lot_twice():
    case = dict(orders='S 卖 300 10 部分成交', events='S A 100 10 5.51')
    short, exact, extra = calculate(case, case | dict(cash='1255.01'), case | dict(cash='1255.02'))
    assert [short[k] for k in ('sold', 'pending', 'sellNet', 'bought', 'buyCost', 'fees')] == [100, 200, 99449, 0, 0, 551]
    text = '\n'.join(short['lines'])
    assert all(s in text for s in ('尚可卖 200 股', '未成交无回款', '还差 955.01 元', '较未换 -5.51 元'))
    assert '试算余 0.00 元' in exact['lines'][-1]
    assert '试算余 0.01 元' in extra['lines'][-1]


def test_both_sides_multiple_orders_and_identical_reports():
    result, = calculate(dict(
        orders='S1 卖 300 10 撤单中\r\nS2 卖 100 10 已撤\nB1 买 200 12.5 部分成交\n'
               'B2 买 100 12.50 全部成交\nB2 买 100 12.5 全部成交',
        events='S1 A 60 10.10 3.33\nB2 A 100 12.3 4.99\nS1 A 60 10.1 3.33\n'
               'S1 B 40 10 2.18\nB1 A 100 12.40 5.01\nS2 A 50 10.2 5.27',
    ))
    text = '\n'.join(result.pop('lines'))
    assert result == dict(sold=150, bought=200, pending=200, sellNet=150522, buyCost=248000, fees=2078, actual=2522)
    assert text.count('实付费用') == 5
    assert all(s in text for s in ('去重 1 条', '撤单尚未确认', '未成交 50 股已撤', '尚可卖 150 股',
                                   '预计占用 1250.01 元', '双边费用 20.78 元', '还差 955.01 元',
                                   '未换，保留原股 500 股', '部分换', '较未换 5.22 元',
                                   '当前实际路径', '较未换 25.22 元'))


def test_frozen_orders_are_estimates_and_cancellation_does_not_change_confirmed_cash():
    waiting, released, empty = calculate(
        dict(orders='A 买 100 12.50 撤单中\nB 买 100 12.5 已挂单\nS 卖 500 10 已挂单'),
        dict(orders='A 买 100 12.50 已撤\nS 卖 500 10 已撤'), {},
    )
    assert waiting['pending'] == 500 and released['pending'] == 0
    assert '预计含费占用 2510.02 元' in '\n'.join(waiting['lines'])
    for r in (waiting, released, empty):
        assert r['fees'] == r['sellNet'] == r['buyCost'] == 0
        assert '还差 955.01 元' in r['lines'][-1]


def test_conflicts_and_unknowns_do_not_return_confirmed_amounts():
    cases = [
        (dict(orders='A 买 100 10 未知'), '未知'),
        (dict(orders='S 卖 200 10 已撤\nS 卖 200 10 撤单中'), '冲突'),
        (dict(orders='S 卖 200 10 已撤', events='S A 100 10 5\nS A 100 10 6'), '冲突'),
        (dict(orders='S 卖 100 10 全部成交', events='S A 50 10 1'), '不符'),
        (dict(orders='S 卖 500 10 撤单中\nT 卖 100 10 已撤', events='T B 10 11 1'), '超过'),
        (dict(orders='S 卖 100 10 已撤', events='S A 50 9.99 2'), '限价'),
        (dict(orders='B 买 100 10 已撤', events='B A 50 10.01 2'), '限价'),
        (dict(events='S A 100 12 1'), '委托代号'),
        (dict(orders='A 买 100 10.001 已挂单'), '限价'),
        (dict(cash=''), '可用现金'), (dict(cash='-1'), '可用现金'),
        (dict(qty=-1), '可卖'), (dict(b=0), '参考价'),
    ]
    results = calculate(*(fields for fields, _ in cases))
    for result, (_, reason) in zip(results, cases, strict=True):
        assert set(result) == {'error'} and reason in result['error']
