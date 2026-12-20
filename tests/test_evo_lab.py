import ast
import json

import pytest

from ashare import evo_lab, paths


FRIDAY = '2026-12-11'
MONDAY = '2026-12-14'
PROPOSAL = dict(name='量价差', hypothesis='高分组次日平均涨跌幅较高', expression='pct')


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DAILY', tmp_path / 'daily')
    return tmp_path / 'experiments'


def _close(day, changes):
    folder = paths.DAILY / day
    folder.mkdir(parents=True, exist_ok=True)
    summary = dict(day=day, up=sum(v > 0 for v in changes), down=sum(v < 0 for v in changes),
                   flow_total=len(changes), flow_source='东财')
    (folder / 'summary.json').write_text(json.dumps(summary), encoding='utf-8')
    (folder / 'source.txt').write_text('东财', encoding='utf-8')
    data = 'trade_date,code,name,pct,close,turnover,vol_ratio,amount,net_main\n'
    for i, change in enumerate(changes):
        data += f'{day},sh600{i:03d},样本{i},{change},10,2,1.5,1000,{i*10}\n'
    data += f'{day},sh601000,*ST剔除,10,5,5,7,5000,4000\n'
    (folder / 'market.csv').write_text(data, encoding='utf-8')
    return folder


@pytest.mark.parametrize('expression', [
    '__import__("os")', 'open(pct)', 'pct.real', 'pct[0]', 'pct or 1', 'abs(pct)', 'pct#注释',
    'pct + tomorrow', 'pct**9', 'pct//2', 'pct + 1e309', '42', 'pct +', 'ｐｃｔ',
    '--------pct', '+'.join(['pct'] * 20), 'pct' * 60, True,
])
def test_rejects_before_execution(root, expression):
    with pytest.raises(ValueError):
        evo_lab.experiment(dict(PROPOSAL, expression=expression), MONDAY, root)
    assert not root.exists()


def test_exact_proposal_and_date(root):
    for bad in [dict(PROPOSAL, path='a'), dict(PROPOSAL, name=None), {}, dict(PROPOSAL, hypothesis=' ')]:
        with pytest.raises(ValueError):
            evo_lab.experiment(bad, MONDAY, root)
    with pytest.raises(ValueError):
        evo_lab.experiment(PROPOSAL, '../2026-12-14', root)
    assert not root.exists()


def test_actual_run_group_before_matching_and_replay(root):
    _close(FRIDAY, list(range(10)))
    _close(MONDAY, [1, 3, 0, 0, 0, 0, 0, 9, -4])
    proposal = dict(PROPOSAL, hypothesis='文本 __import__("os")',
                    expression='(net_main / amount * 100 + pct) * vol_ratio - turnover')
    result = evo_lab.experiment(proposal, MONDAY, root)
    assert result['passed'] and result['research_only'] and not result['promotable']
    assert result['compared'] == result['failed'] == 1
    last = result['comparisons'][-1]
    assert last['day'] == FRIDAY and last['target'] == MONDAY and last['flow'] == '东财'
    assert last['scored'] == 10 and last['spread_pp'] == -6
    assert last['high'] == dict(total=2, matched=1, missing=1, mean_pct=-4, down=1, up=0, worst='sh600008')
    assert last['low']['mean_pct'] == 2
    file = root / result['source']
    assert json.loads(file.read_text(encoding='utf-8')) == result
    manifest = json.loads(file.with_name('manifest.json').read_text(encoding='utf-8'))
    assert manifest['proposal'] == proposal
    script = file.with_name('run.py').read_text(encoding='utf-8')
    assert '__import__' not in script and 'assert score' in script
    imports = {n.module if isinstance(n, ast.ImportFrom) else n.names[0].name
               for n in ast.walk(ast.parse(script)) if isinstance(n, (ast.Import, ast.ImportFrom))}
    assert imports == {'math', 'json', 'sys'}
    stamp = file.stat().st_mtime_ns
    _close('2026-12-15', [0, 1])
    assert evo_lab.experiment(proposal, MONDAY, root) == result
    assert file.stat().st_mtime_ns == stamp and list(file.parent.parent.iterdir()) == [file.parent]
    _close(MONDAY, [-1, -2, 0, 0, 0, 0, 0, 0, 4, 3])
    revised = evo_lab.experiment(proposal, MONDAY, root)
    assert revised['source'] != result['source'] and revised['failed'] == 0
    assert json.loads(file.read_text(encoding='utf-8')) == result


def test_missing_session_ties_and_unverified_flow(root):
    folder = _close(FRIDAY, [-2, -2, 0, 2, 2])
    _close('2026-12-15', [1, 2, 3])
    result = evo_lab.experiment(PROPOSAL, '2026-12-15', root)
    assert result['passed'] and not result['compared']
    pair = result['comparisons'][-2]
    assert pair['high']['missing'] == pair['low']['missing'] == 2
    assert pair['high']['mean_pct'] is None and pair['spread_pp'] is None
    _close(MONDAY, [1, 2, 3, 4, 5])
    (folder / 'source.txt').write_text('待核', encoding='utf-8')
    result = evo_lab.experiment(dict(PROPOSAL, expression='net_main'), MONDAY, root)
    assert result['passed'] and result['comparisons'][-1]['unscored'] == 5
    flat = evo_lab.experiment(dict(PROPOSAL, expression='pct - pct'), MONDAY, root)
    assert not flat['compared'] and '同分' in flat['comparisons'][-1]['gap']
    inverse = evo_lab.experiment(dict(PROPOSAL, expression='1 / pct'), MONDAY, root)
    assert inverse['passed'] and inverse['comparisons'][-1]['unscored'] == 1
    (folder / 'rebuild_snapshot.pending').touch()
    assert not evo_lab.experiment(PROPOSAL, MONDAY, root)['compared']


def test_failed_calculation_and_corrupted_archive(root):
    good = evo_lab.experiment(PROPOSAL, MONDAY, root)
    assert good['passed'] and good['compared'] == 0
    proposal = dict(PROPOSAL, expression='pct / 0')
    failed = evo_lab.experiment(proposal, MONDAY, root)
    assert not failed['passed'] and failed['error'] and not failed['comparisons']
    assert json.loads((root / failed['source']).read_text(encoding='utf-8')) == failed
    assert json.loads((root / good['source']).read_text(encoding='utf-8')) == good
    archive = (root / good['source']).with_name('run.py')
    archive.write_text('raise RuntimeError()', encoding='utf-8')
    with pytest.raises(ValueError, match='未覆盖'):
        evo_lab.experiment(PROPOSAL, MONDAY, root)
    assert archive.read_text(encoding='utf-8') == 'raise RuntimeError()'
