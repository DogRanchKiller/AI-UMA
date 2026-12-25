"""沪深交易日历。只录入已核对的完整年度公告，不据调休推算交易日。"""
import warnings
from datetime import date, timedelta


# 上证公告〔2024〕38号、〔2025〕45号。包含首尾日期，另排除全部周末。
# https://www.sse.com.cn/disclosure/announcement/general/c/c_20241223_10767108.shtml
# https://www.sse.com.cn/disclosure/announcement/general/c/c_20251222_10802507.shtml
# 深证会〔2025〕481号，与上证公告〔2025〕45号一致。
# https://www.szse.cn/disclosure/notice/general/t20251222_618087.html
# 上证函〔2026〕4229号、深证会〔2026〕492号。
# https://www.sse.com.cn/disclosure/announcement/general/c/c_20261223_10841920.shtml
# https://www.szse.cn/disclosure/notice/general/t20261223_624535.html
HOLIDAYS = {
    2025: ((101, 101), (128, 204), (404, 406), (501, 505), (531, 602), (1001, 1008)),
    2026: ((101, 103), (215, 223), (404, 406), (501, 505), (619, 621), (925, 927), (1001, 1007)),
    2027: ((101, 103), (205, 213), (403, 405), (501, 505), (609, 609), (915, 915), (1001, 1007)),
}


def coverage_warning(day: date) -> str:
    """供自动核对展示。12 月预告下一年缺表，当年已核实的日期照常使用。"""
    if day.year not in HOLIDAYS:
        return (f'沪深交易日历未覆盖 {day.year} 年，工作日是否开市待核。'
                f'本地已核对 {min(HOLIDAYS)}-01-01 至 {max(HOLIDAYS)}-12-31，请按沪深交易所休市公告更新。')
    if day.month == 12 and day.year + 1 not in HOLIDAYS:
        return (f'沪深交易日历仅核至 {day.year}-12-31，跨年后的首个交易日待核。'
                f'请按沪深交易所 {day.year + 1} 年休市公告更新。')
    return ''


def is_session(day: date) -> bool | None:
    """周末一律休市，未核对年份的工作日返回 None。"""
    if day.weekday() >= 5:
        return False
    if day.year not in HOLIDAYS:
        # 历史研究会逐日查询休市表起点之前的年份，另有指数日线核对。
        if day.year > max(HOLIDAYS):
            warnings.warn(coverage_warning(day), RuntimeWarning)
        return None
    md = day.month * 100 + day.day
    return not any(start <= md <= end for start, end in HOLIDAYS[day.year])


def confirmed_sessions(start: date, end: date):
    """只补公告完整覆盖的日期，未知年度仍由原始行情来源核实。"""
    while start <= end:
        if start.year in HOLIDAYS and is_session(start):
            yield start
        start += timedelta(days=1)


def next_session(day: date) -> date | None:
    """遇到首个无法确认的工作日即停止，不能跳到后续已知交易日。"""
    while True:
        day += timedelta(days=1)
        status = is_session(day)
        if status is not False:
            return day if status else None
