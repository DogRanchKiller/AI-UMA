import json
import shutil
import subprocess
from pathlib import Path

import pytest

from ashare import live

pytestmark = pytest.mark.skipif(not shutil.which('node'), reason='需要 Node 运行页面时钟探针')


@pytest.fixture(scope='module')
def observations(tmp_path_factory):
    directory = tmp_path_factory.mktemp('clock-vm')
    raw = live.page({'day':'2026-12-04', 'lists':[]}, online=False)
    src = raw[raw.index('const FLOW_API'):raw.index('boot().catch(')]
    (directory/'page.js').write_text(src, encoding='utf8')
    output = subprocess.run([shutil.which('node'), str(Path(__file__).with_name('clock_vm.cjs'))],
                            cwd=directory, capture_output=True, text=True, encoding='utf8')
    assert output.returncode == 0, output.stderr
    return json.loads(output.stdout)


def test_1630_clock_warning_without_refresh(observations):
    assert '收盘后的复盘还没生成' in observations['after1630']


def test_return_from_background_respects_request_spacing(observations):
    assert observations['wakeRequests'] <= 6


def test_one_late_source_recovers_when_market_open(observations):
    assert observations['flowDayAt10'] == '2026-12-07'


def test_calendar_and_backoff(observations):
    o = observations
    assert o['phases'] == ['pre','pre','pre','am','am','lunch','pm','pm','post','closed']
    assert o['delays'] == [2,4,8,16,30,30]                   # 东财资金：2 分钟起翻倍，最慢 30 分钟
    assert o['recovered'] == [0,'']
    assert o['buttonLocks'] == [True,False]
    assert o['hiddenRequests'] == 0
