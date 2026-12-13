import json
import sys

import numpy as np
import pandas as pd
import pytest

from ashare.lab import learning


def _context(n=42, stocks=5):
    days = pd.bdate_range("2024-01-01", periods=n).strftime("%Y-%m-%d").tolist()
    rows = []
    for i, day in enumerate(days):
        for k in range(stocks):
            exit_i = i + (9 if k == 0 else 6)
            r5 = k - 2.0
            rows.append({"date": day, "code": f"{k + 1:06d}", "r1": 0.0, "r5": r5,
                         "r20": 2.0, "vx": 1.0, "y5": -r5 if exit_i < n else np.nan,
                         "end5": days[exit_i] if exit_i < n else None})
    return {"day": days[-1] if days else "2024-01-01", "calendar": days, "panel": pd.DataFrame(rows)}


def test_same_day_returns_latest_exit_and_training_only_scaling():
    ctx = _context()
    panel, days = ctx["panel"], ctx["calendar"]
    panel.loc[panel.date == ctx["day"], "r5"] *= 10
    original = panel.copy(deep=True)
    result = learning.run(ctx)
    pd.testing.assert_frame_equal(panel, original)
    json.dumps(result, allow_nan=False)
    assert result["paired"] == [
        {"date": days[i], "end": days[i + 9], "model": 2.0, "base": -2.0}
        for i in (29, 30, 31, 32)
    ]
    assert result["metrics"]["excess_pp"] == 4.0
    assert result["metrics"]["universe_pct"] == 0.0
    assert result["metrics"]["vs_universe_pp"] == 2.0
    assert result["metrics"]["beat_pct"] == 100.0
    assert "不可证实" in result["summary"]
    # 单一非恒定特征，单位岭惩罚使斜率从 -1 收缩到 -0.5。
    assert result["ranking"][0] == {"code": "000001", "score": 10.0}
    assert result["metrics"]["weights"]["r5"] == pytest.approx(-np.sqrt(2) / 2)


def test_no_labels_maturing_on_or_after_signal_day_and_no_future_scaling():
    ctx = _context()
    days, panel = ctx["calendar"], ctx["panel"]
    as_of = dict(ctx, day=days[29])
    before = learning.run(as_of)
    assert before["metrics"]["train_rows"] == 100
    # 第 21 批的顺延出口恰在打分日，整批不能入训；未来行情也不能改变排名。
    panel.loc[panel.date == days[20], ["r5", "y5"]] = [1e4, 1e6]
    panel.loc[panel.date > days[29], "r5"] = 1e5
    panel.loc[panel.date >= days[29], "y5"] *= -1000
    assert learning.run(as_of) == before
    # 验证日的标签反转只能改变检验结果，不能让该日模型改选另一端。
    assert learning.run(ctx)["paired"][0] == {
        "date": days[29], "end": days[38], "model": -2000.0, "base": 2000.0,
    }


def test_no_refill_or_zero_for_unknown_results_and_no_partial_validation_days():
    ctx = _context(n=40, stocks=10)
    days, panel = ctx["calendar"], ctx["panel"]
    panel.loc[(panel.date == days[29]) & (panel.code == "000001"), "end5"] = None
    panel.loc[(panel.date == days[29]) & (panel.code == "000010"), "y5"] = np.nan
    panel.loc[(panel.date == days[30]) & (panel.code <= "000002"), "end5"] = None
    result = learning.run(ctx)
    assert result["paired"] == [
        {"date": days[29], "end": days[35], "model": 1.0, "base": -6.0}
    ]
    assert result["metrics"]["slots"] == 4
    assert result["metrics"]["model_known"] == 1
    assert result["metrics"]["base_known"] == 3


def test_short_history_and_missing_features():
    for n in (0, 29):
        result = learning.run(_context(n=n))
        assert result["paired"] == result["ranking"] == []
        assert result["metrics"]["excess_pp"] is None
        assert "不可证实" in result["summary"]
        json.dumps(result, allow_nan=False)
    ctx = _context(n=30)
    panel = ctx["panel"]
    panel.loc[panel.code == "000001", "vx"] = np.nan
    result = learning.run(ctx)
    assert result["metrics"]["train_rows"] == 80
    assert result["ranking"][0]["code"] == "000002"
    assert result["paired"] == []


def test_bounded_rolling_window():
    ctx = _context(n=410)
    result = learning.run(ctx)
    assert len(result["paired"]) == 252
    assert result["metrics"]["train_days"] == 120
    assert result["paired"][-1]["end"] == ctx["day"]
    assert {r["days"] for r in result["comparison"]} == {372}
    assert any(line.startswith("|2024|") for line in result["lines"])
    assert any(line.startswith("|2025|") for line in result["lines"])


def test_challengers_use_only_fully_matured_training_batches():
    ctx = _context(n=39)
    days, panel = ctx["calendar"], ctx["panel"]
    result = learning.run(ctx)
    # 第一批检验只有第 30 天。更改最迟在当天到期的一批及之后的全部未成熟训练标签。
    panel.loc[(panel.date >= days[20]) & (panel.date < days[29]), "y5"] *= -10000
    assert learning.run(ctx)["comparison"] == result["comparison"]
    # 反转检验日的标签，若先看结果再排名，模型就不会同时由盈转亏。
    panel.loc[panel.date == days[29], "y5"] *= -1
    flipped = learning.run(ctx)["comparison"]
    assert result["comparison"]
    for before, after in zip(result["comparison"], flipped, strict=True):
        assert before["days"] == after["days"] == 1
        assert before["model_pct"] == 2.0 and after["model_pct"] == -2.0
        assert before["base_pct"] == -2.0 and after["base_pct"] == 2.0


def test_shared_days_drop_missing_logit_pick_without_changing_ridge_history():
    pytest.importorskip("sklearn.linear_model")
    ctx = _context(n=40)
    days, panel = ctx["calendar"], ctx["panel"]
    # 最右侧一次大赚使岭回归斜率为正，而净赚比例随涨幅下降，逻辑回归选最左侧。
    panel.loc[panel.date < days[20], "y5"] = [1, 1, -1, -1, 20] * 20
    panel.loc[(panel.date == days[29]) & (panel.code == "000001"), "end5"] = None
    panel.loc[panel.date == days[30], "y5"] = [4, 3, 2, 1, 0]
    result = learning.run(ctx)
    comparison = {r["name"]: r for r in result["comparison"]}
    assert len(result["paired"]) == 2
    assert comparison["逻辑回归"]["model_pct"] == 4
    assert comparison["岭回归"]["model_pct"] == 0
    for row in comparison.values():
        assert row["days"] == 1
        assert row["base_pct"] == 0 and row["universe_pct"] == 2
        assert row["vs_universe_pp"] == row["model_pct"] - 2
    assert any("逻辑回归 1" in line and "涨幅榜 2" in line for line in result["lines"])


def test_missing_optional_libraries_keep_ridge_and_report_real_availability(monkeypatch):
    ctx = _context()
    before = learning.run(ctx)
    for key in ("lightgbm", "sklearn.linear_model", "threadpoolctl"):
        monkeypatch.setitem(sys.modules, key, None)
    result = learning.run(ctx)
    for key in ("ranking", "paired", "metrics"):
        assert result[key] == before[key]
    assert result["comparison"] == [dict(name="岭回归", days=4, model_pct=2, base_pct=-2,
                                         universe_pct=0, vs_universe_pp=2)]
    assert any("LightGBM" in line and "未运行" in line for line in result["lines"])
    assert any("逻辑回归" in line and "未运行" in line for line in result["lines"])


def test_single_class_does_not_fabricate_logit_scores():
    pytest.importorskip("sklearn.linear_model")
    ctx = _context()
    ctx["panel"]["y5"] = 1.0
    result = learning.run(ctx)
    assert len(result["paired"]) == 4
    assert result["comparison"] == []
    assert any("只有一类" in line and "跳过 4" in line for line in result["lines"])


def test_lightgbm_learns_middle_bucket_instead_of_reusing_linear_ranking():
    pytest.importorskip("lightgbm")
    ctx = _context(n=59)
    ctx["panel"]["y5"] = [-2, -1, 5, -1, -2] * 59
    result = learning.run(ctx)
    comparison = {r["name"]: r for r in result["comparison"]}
    assert comparison["LightGBM"]["days"] == 21
    assert comparison["LightGBM"]["model_pct"] == 5
    assert comparison["岭回归"]["model_pct"] == -2
