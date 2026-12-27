"""在独立解释器中检查实际打包结果，防止从源码树借到缺失的模块。"""
import json
from pathlib import Path
import subprocess
import sys

import pytest


def probe():
    import importlib

    root = Path.cwd()
    sys.path.insert(0, str(root))
    missing = {}
    errors = {}
    modules = {'.'.join(p.with_suffix('').parts).removesuffix('.__init__')
               for p in Path('ashare').rglob('*.py')}
    modules.update(('ashare.daily_picks', 'ashare.pick_rank', 'ashare.web_picks',
                    'ashare.scorecard', 'ashare.day_status', 'ashare.web_hubs'))
    for name in sorted(modules):
        try:
            module = importlib.import_module(name)
            assert Path(module.__file__).resolve().is_relative_to(root / 'ashare'), module.__file__
            if name == 'ashare.pick_rank':
                module.model()
        except ModuleNotFoundError as exc:
            # 完整部署另配 DuckDB 和系统推送库，缺依赖时单列未验模块。
            if ((exc.name == 'duckdb' and name.startswith('ashare.finance_')) or
                    (exc.name == 'cryptography' and name.startswith('ashare.wealth_push_'))):
                missing.setdefault(exc.name, []).append(name)
            else:
                errors[name] = str(exc)
        except Exception as exc:
            errors[name] = repr(exc)
    print(json.dumps(dict(count=len(modules), errors=errors, missing=missing)))


@pytest.fixture(scope='module')
def imports(tmp_path_factory):
    root = Path(__file__).resolve().parents[1]
    if (root / 'deploy/build_hk.py').is_file():
        from deploy import build_hk

        dest = tmp_path_factory.mktemp('hk') / 'program'
        build_hk.build(dest)
        trees = {name: dest / name for name in ('app', build_hk.FINANCE, 'preopen/app')}
    else:
        # 发布包不带构建器，单独验证当前树。
        trees = {root.name: root}
    results = {}
    for name, tree in trees.items():
        output = subprocess.check_output([sys.executable, '-B', str(Path(__file__).resolve())], cwd=tree)
        results[name] = json.loads(output.splitlines()[-1])
        print(name, results[name])
    return results


def test_build_tree_imports(imports):
    assert not {tree: r['errors'] for tree, r in imports.items() if r['errors']}


@pytest.mark.parametrize('dependency', ['duckdb', 'cryptography'])
def test_wealth_import_dependencies(imports, dependency):
    for result in imports.values():
        if dependency in result['missing']:
            pytest.skip(f"缺 {dependency}，未验：{result['missing'][dependency]}")


if __name__ == '__main__':
    probe()
