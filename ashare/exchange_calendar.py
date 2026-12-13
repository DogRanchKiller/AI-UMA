"""明日页本地休市表。只覆盖已核对的年度公告，不据调休推算交易日。"""
from datetime import date, timedelta


# 上证公告〔2024〕38号、〔2025〕45号。包含首尾日期，另排除全部周末。
# https://www.sse.com.cn/disclosure/announcement/general/c/c_20241223_10767108.shtml
# https://www.sse.com.cn/disclosure/announcement/general/c/c_20251222_10802507.shtml
HOLIDAYS = {
    2025: ((101, 101), (128, 204), (404, 406), (501, 505), (531, 602), (1001, 1008)),
    2026: ((101, 103), (215, 223), (404, 406), (501, 505), (619, 621), (925, 927), (1001, 1007)),
}


def is_session(day: date) -> bool | None:
    if day.weekday() >= 5:
        return False
    if day.year not in HOLIDAYS:
        return None
    md = day.month * 100 + day.day
    return not any(start <= md <= end for start, end in HOLIDAYS[day.year])


def next_session(day: date) -> date | None:
    while True:
        day += timedelta(days=1)
        status = is_session(day)
        if status is not False:
            return day if status else None
