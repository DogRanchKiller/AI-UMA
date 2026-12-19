"""用 Node 运行网页的单笔委托核对函数。"""
import json
from pathlib import Path
import shutil
import subprocess

import pytest


pytestmark = pytest.mark.skipif(not shutil.which('node'), reason='需要 Node 核对实际网页脚本')


def reconcile(*orders):
    result = subprocess.run(
        ['node', '-e', """
        global.window = {};
        require('./ashare/assets/study-orders.js');
        const orders = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
        console.log(JSON.stringify(orders.map(window.studyOrder)));
        """], cwd=Path(__file__).parents[1], input=json.dumps(orders),
        capture_output=True, encoding='utf8', check=True,
    )
    return json.loads(result.stdout)


def test_撤单期间补到成交_同一回报只计一次():
    events = 'A 100 12.50 5.01\r\n\nA 100 12.5 5.01\nB 20 12.51 0'
    waiting, cancelled, complete = reconcile(
        dict(qty=300, stage='撤单中', events=events.splitlines()[0]),
        dict(qty=300, stage='已撤', events=events),
        dict(qty=120, stage='全部成交', events=events),
    )
    assert waiting['ok'] and waiting['locked'] == 200 and '尚未确认' in waiting['detail']
    for result in (cancelled, complete):
        assert result['ok'] and result['filled'] == 120 and result['locked'] == 0
        assert result['paid'] == 150521
        assert all(s in result['detail'] for s in ('120 股', '1505.21 元', '5.01 元', '去重 1 条'))
    assert '仅释放未成交的 180 股' in cancelled['detail']
    assert '释放' not in complete['detail']


def test_不同代号同价同量分开计费_空回报按状态处理():
    partial, placed, cancelling, cancelled = reconcile(
        dict(qty=300, stage='部分成交', events='01 50 0.29 0.01\n1 50 0.29 0.01'),
        *(dict(qty=300, stage=stage, events='') for stage in ('已挂单', '撤单中', '已撤')),
    )
    assert partial['ok'] and partial['filled'] == 100 and partial['paid'] == 2902
    assert partial['locked'] == 200
    for result in (placed, cancelling, cancelled):
        assert result['ok'] and result['filled'] == result['paid'] == 0
    assert placed['locked'] == cancelling['locked'] == 300
    assert cancelled['locked'] == 0 and '释放未成交的 300 股' in cancelled['detail']


def test_未知不确认成交_冲突或缺项不释放():
    one = 'A 100 10 1'
    cases = [
        ('未知', '', '无法确认'), ('未知', one, '试算'), ('无效状态', one, '状态'),
        ('部分成交', '', '不符'), ('已挂单', one, '不符'), ('全部成交', one, '不符'),
        ('已撤', 'A 201 10 0', '超过'), ('已撤', 'A 100 10', '第 1 行'),
        ('已撤', one + '\nA 100 10 2', '冲突'), ('已撤', one + '\nA 100 11 1', '冲突'),
        ('已撤', one + '\nA 50 10 1', '冲突'), ('已撤', 'A 10 1 0 B', '第 1 行'),
        ('已撤', 'A 1.5 10 0', '股数'), ('已撤', 'A 10 0 0', '单价'),
        ('已撤', 'A 1 10.001 0', '单价'), ('已撤', 'A 10 1 -1', '费用'),
        ('已撤', 'A 100 1000000000000 0', '精确核算'),
        *((stage, 'A 200 10 0', '不符') for stage in ('已撤', '撤单中', '部分成交')),
    ]
    results = reconcile(*(dict(qty=200, stage=s, events=e) for s, e, _ in cases))
    for (_, _, reason), result in zip(cases, results, strict=True):
        assert not result['ok'] and result['filled'] is result['paid'] is None
        assert result['locked'] == 200
        assert all(s in result['detail'] for s in ('待核', reason, '占用上限'))


def test_委托股数无效时无法给出占用上限():
    for result in reconcile(*(dict(qty=q, stage='已撤', events='') for q in (0, -1, 1.2, 2**53))):
        assert not result['ok'] and '正整数' in result['detail']
        assert result['locked'] is result['paid'] is result['filled'] is None
