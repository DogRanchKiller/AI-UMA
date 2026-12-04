"""BaoStock 停牌行：空串成交量/成交额只在停牌形态成立时归零。

回归的是实测到的失败：11/54 只抽样标的被判 "日线数值无效"，
原因是停牌日 volume/amount 为空字符串，pd.to_numeric 把空串静默转成 NaN，
再由 _validate_bars 的 isfinite 判死。真实行样例：
    ('2022-05-25','sh.600006','6.1800','6.1800','6.1800','6.1800','','','3')

归一化只把空串换成 "0"（保持原始表仍是字符串），数值转换仍由 _dated_bars 负责。
"""
import pandas as pd
import pytest

from ashare import datasource as ds


def frame(rows):
    """rows: (date, open, high, low, close, volume, amount) —— volume/amount 用字符串保留空串。"""
    df = pd.DataFrame(
        [dict(zip(("date", "open", "high", "low", "close", "volume", "amount"), r)) for r in rows]
    )
    df["adj_factor"] = "1"  # _dated_bars 要求这一列存在；本用例只关心价量。
    return df


def trading(date, close, volume="1000", amount="12000"):
    return (date, close, close, close, close, volume, amount)


def halted(date, close):
    return (date, close, close, close, close, "", "")


def test_halt_row_is_zeroed_and_passes_validation():
    raw = frame([
        trading("2022-05-24", "6.18"),
        halted("2022-05-25", "6.18"),
        halted("2022-05-26", "6.18"),
        trading("2022-05-27", "6.30"),
    ])
    out = ds._normalize_halt_rows(raw, "sh600006")
    assert out.volume.tolist() == ["1000", "0", "0", "1000"]
    assert out.amount.tolist() == ["12000", "0", "0", "12000"]
    # 未归零时 _dated_bars 后的 _validate_bars 必然抛错——这正是线上 11 只失败的原因。
    dated = ds._dated_bars(out.assign(code="sh600006"), "sh600006")
    ds._validate_bars(dated, is_index=False)
    assert dated.loc["2022-05-25", "volume"] == 0
    assert dated.loc["2022-05-25", "amount"] == 0


def test_unzeroed_frame_is_rejected_to_prove_the_fix_is_needed():
    raw = frame([trading("2022-05-24", "6.18"), halted("2022-05-25", "6.18")])
    with pytest.raises(ValueError, match="日线数值无效"):
        ds._validate_bars(ds._dated_bars(raw.assign(code="sh600006"), "sh600006"), is_index=False)


def test_original_frame_is_not_mutated():
    raw = frame([trading("2022-05-24", "6.18"), halted("2022-05-25", "6.18")])
    before = raw.copy()
    ds._normalize_halt_rows(raw, "sh600006")
    pd.testing.assert_frame_equal(raw, before)


def test_without_blank_rows_the_input_is_returned_untouched():
    raw = frame([trading("2022-05-24", "6.18"), trading("2022-05-25", "6.30")])
    assert ds._normalize_halt_rows(raw, "sh600006") is raw


def test_blank_volume_with_a_real_price_range_is_rejected_not_zeroed():
    """缺量但四个价不相等，说明当天真的成交过、只是量没给；补零会伪造一根零成交日线。"""
    raw = frame([trading("2022-05-24", "6.18"), ("2022-05-25", "6.18", "6.40", "6.10", "6.35", "", "")])
    with pytest.raises(ValueError, match="四个价不相等"):
        ds._normalize_halt_rows(raw, "sh600006")


def test_single_sided_blank_is_rejected():
    raw = frame([trading("2022-05-24", "6.18"), ("2022-05-25", "6.18", "6.18", "6.18", "6.18", "", "12000")])
    with pytest.raises(ValueError, match="停牌形态不成立"):
        ds._normalize_halt_rows(raw, "sh600006")


def test_window_starting_mid_halt_is_accepted():
    """增量抓取的窗口可能正好从一个停牌日开始，此时没有前一行可比对，也必须能归零。

    实测场景：脚本从 last+1 天开始请求，而该日恰好停牌。
    """
    raw = frame([halted("2022-05-24", "6.18"), halted("2022-05-25", "6.18"), trading("2022-05-26", "6.30")])
    out = ds._normalize_halt_rows(raw, "sh600006")
    assert out.volume.tolist() == ["0", "0", "1000"]


def test_long_halt_with_level_change_is_accepted():
    """实测 sh600027：2024-07-19 起停牌，07-25 起供应方把重复价由 6.08 改成 5.93。

    长停牌中改参考价是正常表示，不能因为"不等于前收"就判成脏数据；
    判据是四个价彼此相等（当日无价格区间）。
    """
    raw = frame([
        trading("2024-07-18", "6.08", "66269108", "397426260.85"),
        halted("2024-07-19", "6.08"),
        halted("2024-07-22", "6.08"),
        halted("2024-07-23", "6.08"),
        halted("2024-07-24", "6.08"),
        halted("2024-07-25", "5.93"),
        halted("2024-07-26", "5.93"),
        trading("2024-08-02", "5.54", "261017906", "1492757933.66"),
    ])
    out = ds._normalize_halt_rows(raw, "sh600027")
    assert out.volume.tolist() == ["66269108"] + ["0"] * 6 + ["261017906"]


def test_blank_after_multiple_halts_compares_against_last_traded_close():
    """连续停牌期间前收一直相同，逐行比对前收即可，不需要回退到最近成交日。"""
    raw = frame([
        trading("2022-05-23", "7.70"),
        halted("2022-06-27", "7.70"),
        halted("2022-06-28", "7.70"),
        halted("2022-06-29", "7.70"),
        trading("2022-06-30", "7.95"),
    ])
    out = ds._normalize_halt_rows(raw, "sh600063")
    assert out.volume.tolist() == ["1000", "0", "0", "0", "1000"]


@pytest.mark.parametrize("token", ["nan", "None", "NULL", " NaN "])
def test_nan_like_tokens_are_treated_as_blank(token):
    raw = frame([trading("2022-05-24", "6.18"), ("2022-05-25", "6.18", "6.18", "6.18", "6.18", token, token)])
    out = ds._normalize_halt_rows(raw, "sh600006")
    assert out.volume.tolist() == ["1000", "0"]


def test_zero_volume_with_real_numbers_is_left_alone():
    """来源本来就返回 0（不是空串）的零成交日不由本函数改写，交给既有校验判断。"""
    raw = frame([trading("2022-05-24", "6.18"), trading("2022-05-25", "6.18", "0", "0")])
    assert ds._normalize_halt_rows(raw, "sh600006") is raw
