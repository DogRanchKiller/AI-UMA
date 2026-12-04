"""隔离回测脚本只能写到 runs/ 下，不能覆盖 output/ 冻结产物。"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("iso19", ROOT / "scripts" / "19_isolated_backtest.py")
iso = importlib.util.module_from_spec(spec)
spec.loader.exec_module(iso)


@pytest.mark.parametrize("out", ["output", "output/x", "data/cache", "runs", "../elsewhere"])
def test_refuses_paths_outside_runs(out):
    with pytest.raises(SystemExit, match="runs/"):
        iso.main(["--out", out])


def test_variants_only_toggle_gem():
    assert iso.VARIANTS == {"mainboard": {"exclude_gem": True}, "allboards": {"exclude_gem": False}}
