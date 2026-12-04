"""在隔离目录重跑完整构建，比较不同股票池/参数，不碰 output/ 和 data/cache/。

    python scripts/19_isolated_backtest.py --out runs/bt-mainboard --variant mainboard
    python scripts/19_isolated_backtest.py --out runs/bt-allboards --variant allboards

variant:
    mainboard  沪深主板（剔除创业板/科创板/北交所，默认配置）
    allboards  旧口径：保留创业板，用于同窗口对照
"""

from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ashare import corporate as cp  # noqa: E402
from ashare.config import Config  # noqa: E402

VARIANTS = {
    "mainboard": {"exclude_gem": True},
    "allboards": {"exclude_gem": False},
}


def _load_build():
    spec = importlib.util.spec_from_file_location("build02", ROOT / "scripts" / "02_build.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True, help="隔离输出目录（必须在 runs/ 下）")
    ap.add_argument("--variant", choices=sorted(VARIANTS), default="mainboard")
    ap.add_argument("--corporate-mismatch", choices=("raise", "factor"), default="factor",
                    help="除权条款对不上时：raise 中止；factor 按复权因子折算并记入诊断（默认）")
    args = ap.parse_args(argv)

    out = (ROOT / args.out).resolve()
    runs = (ROOT / "runs").resolve()
    if runs not in out.parents:
        raise SystemExit("输出目录必须位于 runs/ 下，避免覆盖 output/ 冻结产物")
    (out / "cache").mkdir(parents=True, exist_ok=True)

    build = _load_build()
    build.OUT_DIR = out
    build.CACHE_DIR = out / "cache"

    cfg = Config(**VARIANTS[args.variant], corporate_mismatch=args.corporate_mismatch)
    actions = cp.load_actions()
    build.build_pipeline(cfg, use_cache=True, corporate_actions=actions)
    cfg.save(out / "config_used.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
