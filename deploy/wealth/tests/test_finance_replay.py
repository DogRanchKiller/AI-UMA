"""只在授权的隔离树内运行真实存档回放，测试库与命令行示例分开。"""
import json
import sqlite3
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from ashare import finance_replay as replay


def test_reject_other_database_directory():
    with pytest.raises(ValueError, match='health-test'):
        with replay.ledger(replay.TREE / 'data'):
            pytest.fail('不能打开其他目录下的账本')


def _process(folder, phase):
    program = ('import json, sys; from pathlib import Path; from ashare.finance_replay import replay; '
               'print(json.dumps(replay(sys.argv[1], Path(sys.argv[2]))))')
    result = subprocess.run([sys.executable, '-B', '-c', program, phase, str(folder)],
                            cwd=replay.TREE, capture_output=True, text=True, timeout=30, check=True)
    return json.loads(result.stdout)


@pytest.mark.skipif(replay.TREE.parts[-3:] != ('data', 'wt', 'finance-1217'), reason='仅授权隔离树可写试验库')
def test_reopen_deduplicate_rollback_and_recover():
    assert replay.HOME.resolve() == replay.HOME
    replay.HOME.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=replay.HOME) as tmp:
        folder = Path(tmp)
        failed = _process(folder, 'fail')
        assert failed['pending'] == 3190 and failed['remaining'] == ['close', 'net_main']
        assert failed['http'] == {'tf/day': 200, 'tf/minute': 403, 'tf/quote': 403}
        assert failed['ready'] == {'tf/day': True, 'tf/minute': False, 'tf/quote': False, 'tdx/g4day': False}
        assert failed['daily']['failures'] == 1 and failed['daily']['retry_at'] == 120
        assert _process(folder, 'fail') == failed == _process(folder, 'status')

        with pytest.raises(RuntimeError, match='模拟中断'):
            with replay.ledger(folder) as state:
                state['pending'].clear()
                state['health'].clear()
                raise RuntimeError('模拟中断')
        assert _process(folder, 'status') == failed

        quotes = _process(folder, 'quotes')
        assert quotes['daily']['failures'] == 0 and quotes['ready']['tdx/g4day']
        assert quotes['restored'] == 3189 and quotes['pending'] == 1
        assert quotes['remaining'] == ['net_main']
        assert quotes['flow_cny'] == {'qq/flow': -5451914, 'sina/flow': 41683949.82}
        with replay.ledger(folder) as state:
            task, = state['pending'].values()
            assert task['sources'] == ['sina/flow'] and task['first_seen'] == 0
            assert task['target']['code'] == 'sh600000' and task['value'] is None
        assert _process(folder, 'quotes') == quotes
        done = _process(folder, 'recover')
        assert done['pending'] == 0 and done['remaining'] == []
        assert _process(folder, 'recover') == done == _process(folder, 'status')
        assert _process(folder, 'fail')['round'] == 2
        with sqlite3.connect((folder / 'health.sqlite3').as_uri() + '?mode=ro', uri=True) as db:
            assert db.execute('PRAGMA integrity_check').fetchone() == ('ok',)
        db.close()
        assert sum(p.stat().st_size for p in folder.iterdir()) <= 1048576
