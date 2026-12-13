"""只读午间、收盘原档与摘要。缺档的交易日也占一个位置。"""
from dataclasses import dataclass
from datetime import date, timedelta
import json

import pandas as pd

from . import board, exchange_calendar, paths, recap, sources


def _coverage(count, total):
    pct = f'{count/total:.1%}'
    if count < total and pct == '100.0%':
        pct = '<100%'
    return f'{count}/{total}（{pct}）'


@dataclass
class Batch:
    source: str
    rows: pd.DataFrame
    issue: str = ''

    @property
    def count(self):
        return int(self.rows.net_main.count()) if len(self.rows) else 0

    @property
    def ok(self):
        return not self.issue and self.count > 0 and self.count >= .95 * len(self.rows)

    @property
    def detail(self):
        if self.rows.empty:
            return self.issue
        n = len(self.rows)
        text = f'{self.source} {_coverage(self.count,n)}'
        return text + ('，' + self.issue if self.issue else '')


def batch(folder, midday, typical):
    slot = '午间' if midday else '收盘'
    file = folder / ('midday.csv' if midday else 'market.csv')
    frame = sources.saved_table(file, require_date=not midday)
    if frame is None or frame.empty or not {'name','pct','amount'} <= set(frame):
        return Batch('', pd.DataFrame(), f'{slot}档日期或内容待核' if file.exists() else f'缺{slot}档')
    try:
        kind = sources.source_kind(sources.saved_source(folder,frame,midday=midday))
    except (OSError, ValueError):
        kind = ''
    rows = frame.loc[frame.name.fillna('').map(board.tradable_name)].set_index('code')
    rows['net_main'] = sources.flow_values(rows, kind)
    issue = ''
    if kind not in sources.FLOW_NAMES:
        issue = '仅有腾讯行情' if kind == sources.QQ_SOURCE else '资金来源待核'
    elif rows.empty:
        issue = f'{slot}缺可核个股'
    elif len(frame) < .95 * typical:
        issue = f'行情不足 {len(frame)}/{typical}'
    return Batch(sources.FLOW_NAMES.get(kind, '—'), rows, issue)


@dataclass
class Result:
    day: str
    noon: Batch
    close: Batch
    board_total: str
    split: int
    reason: str

    @property
    def split_ok(self):
        return self.close.ok and self.noon.ok and self.split >= .95 * len(self.close.rows)

    @property
    def split_detail(self):
        n = len(self.close.rows)
        if not self.split:
            return self.reason or '缺同股净额'
        text = _coverage(self.split,n)
        return text + ('，' + self.reason if self.reason else '')


def inspect(day, typical):
    folder = paths.day_dir(day)
    noon, close = batch(folder, True, typical), batch(folder, False, typical)
    try:
        s = json.loads((folder/'summary.json').read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        s = None
    if close.source:
        if not isinstance(s, dict) or s.get('day') != day or (folder/'rebuild_snapshot.pending').exists():
            close.issue = '摘要日期或重算待核'
        elif close.source != (s.get('flow_source') or '东财'):
            close.issue = '摘要来源不符'
        elif s.get('flow_count', close.count) != close.count or s.get('flow_total', len(close.rows)) != len(close.rows):
            close.issue = '摘要覆盖不符'
        elif s.get('partial_snapshot'):
            close.issue = '收盘行情不全'
    total = ''
    if close.ok and close.source == '东财':
        value = recap._yi(close.rows.net_main.sum())
        if s.get('net_main') == value:
            total = f'{value:+.2f} 亿'
        elif s.get('net_main') is not None:
            close.issue = '主板合计不符'
    elif close.source == '新浪' and not close.issue and s.get('net_main') is not None:
        close.issue = '新浪误作主板合计'
    reason = close.issue or noon.issue
    count = 0
    if not reason:
        if close.source != noon.source:
            reason = f'午间{noon.source}、收盘{close.source}异源'
        else:
            paired = close.rows.net_main.dropna().index.intersection(noon.rows.net_main.dropna().index)
            invalid = sources.invalid_amounts(close.rows.loc[paired], noon.rows.loc[paired])
            count = len(paired) - len(invalid)
            if invalid:
                reason = f'{len(invalid)} 只{next(iter(invalid.values()))}' if len(set(invalid.values())) == 1 else f'{len(invalid)} 只成交额异常'
    return Result(day, noon, close, total, count, reason)


def history(day, typical):
    rows = []
    when = date.fromisoformat(day)
    while len(rows) < 20:
        session = exchange_calendar.is_session(when)
        if session is None:
            break
        if session:
            rows.append(inspect(str(when), typical))
        when -= timedelta(days=1)
    return rows


def report(day, typical):
    rows = history(day, typical)
    lines = ['', '### 资金覆盖', '']
    if not rows:
        return lines + ['交易日历待核，未统计。', '']
    latest = rows[0]
    total = latest.board_total or ('—（新浪只核个股）' if latest.close.source == '新浪' else '—（未核实）')
    lines += [f'**收盘个股**　{latest.close.detail}。主板合计 {total}。', '',
              f'**午后分拆**　{latest.split_detail}。', '',
              '|可核天数|近 5 日|近 20 日|','|---|---|---|']
    for name, flags in [('东财收盘', [r.close.ok and r.close.source == '东财' for r in rows]),
                        ('新浪收盘', [r.close.ok and r.close.source == '新浪' for r in rows]),
                        ('午后达标', [r.split_ok for r in rows]),
                        ('主板合计', [bool(r.board_total) for r in rows])]:
        lines.append(f'|{name}|{sum(flags[:5])}/{len(flags[:5])}|{sum(flags)}/{len(flags)}|')
    lines += ['', '表中按交易日计数，缺档也计入。行情和个股净额覆盖均须达到 95%，午后还要求同源可拆达到收盘个股的 95%。', '']
    if len(rows) < 20:
        lines += [f'交易日历只可核 {len(rows)} 日。', '']
    lines += ['|日期|午间个股|收盘个股|午后可拆|主板合计|','|---|---|---|---|---|']
    for r in rows[:5]:
        lines.append(f'|{r.day[5:]}|{r.noon.detail}|{r.close.detail}|{r.split_detail}|{r.board_total or "—"}|')
    return lines + ['', '个股按各时段主板快照剔除 ST 等股票后统计。新浪为备用，只比较同日个股。主板合计另核对东财收盘净额与复盘摘要。', '']
