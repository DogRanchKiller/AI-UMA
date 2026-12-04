"""每日收盘资金观察的轻量沪市日历，不加载历史行情或按工作日兜底。"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone

SHANGHAI = timezone(timedelta(hours=8), 'Asia/Shanghai')
CLOSE_TIME = time(15)


@dataclass(frozen=True)
class AnnualNotice:
    source_url: str
    closed_ranges: tuple[tuple[str, str], ...]  # 含首尾，MM-DD


# 跨年维护：核实交易所下一年度的公告后新增一个条目；即便是调休工作日，周末仍休市。
NOTICES = {
    2026: AnnualNotice(
        'https://www.sse.com.cn/disclosure/announcement/general/c/c_20251222_10802507.shtml',
        (('01-01', '01-03'), ('02-15', '02-23'), ('04-04', '04-06'),
         ('05-01', '05-05'), ('06-19', '06-21'), ('09-25', '09-27'), ('10-01', '10-07')),
    ),
}


def iso_date(text: str) -> date:
    day = date.fromisoformat(text)
    if day.isoformat() != text:
        raise ValueError('须使用 YYYY-MM-DD 格式')
    return day


def is_trading_day(day: date) -> bool | None:
    notice = NOTICES.get(day.year)
    if notice is None:
        return None
    mm_dd = day.isoformat()[5:]
    return day.weekday() < 5 and not any(lo <= mm_dd <= hi for lo, hi in notice.closed_ranges)


def next_trade_date(day: date) -> date | None:
    """不跨过未知区间找所谓下一工作日；补入连续年份的官方公告后自然可跨年。"""
    if day.year not in NOTICES:
        return None
    while day < date.max:
        day += timedelta(days=1)
        session = is_trading_day(day)
        if session is None:
            return None
        if session:
            return day
    return None


def close_gate(day: date, now: datetime) -> tuple[str, str]:
    """只对上海已收盘的、官方日历确认的目标交易日放行，不自动回退至昨天。"""
    if now.utcoffset() is None:
        raise ValueError('时钟须带时区')
    clock = now.astimezone(SHANGHAI)
    if day > clock.date():
        return 'future_date', '目标为上海未来日期，不生成观察名单。'
    session = is_trading_day(day)
    if session is None:
        return 'unknown_calendar', '缺目标年份交易所公告：交易日未知，不按工作日推算。'
    if not session:
        return 'non_trading_day', '周末或交易所公告休市，不生成观察名单。'
    if day == clock.date() and clock.time() < CLOSE_TIME:
        return 'not_closed', '上海时间尚未到 15:00 收盘，不生成观察名单。'
    return 'closed', '该交易日已收盘。'
