"""只读午间、收盘原档与摘要。缺档的交易日也占一个位置。"""
from dataclasses import dataclass
from datetime import date, timedelta
import json

import numpy as np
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
    rejected: int = 0
    quotes_ok: bool = False
    label: str = ''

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
        if self.rejected:
            text += f'，原档有值 {self.count + self.rejected}，成交额核对剔除 {self.rejected}'
        return text + ('，' + self.issue if self.issue else '')


def batch(folder, midday, typical):
    slot = '午间' if midday else '收盘'
    file = folder / ('midday.csv' if midday else 'market.csv')
    frame = sources.saved_table(file, require_date=not midday)
    if frame is None or frame.empty or not {'name','pct','amount'} <= set(frame):
        return Batch('', pd.DataFrame(), f'{slot}档日期或内容待核' if file.exists() else f'缺{slot}档')
    try:
        label = sources.saved_source(folder, frame, midday=midday)
        kind = sources.source_kind(label)
    except (OSError, ValueError):
        label = kind = ''
    rows = frame.loc[frame.name.fillna('').map(board.tradable_name)].set_index('code')
    net = sources.flow_values(rows, kind)
    amount = pd.to_numeric(rows.amount, errors='coerce')
    rows['amount'] = amount.where(np.isfinite(amount) & amount.gt(0))
    rows['net_main'] = recap.checked_flow(net, rows.amount)
    rejected = int(net.count() - rows.net_main.count())
    issue = ''
    if rows.empty:
        issue = f'{slot}缺可核个股'
    elif len(frame) < .95 * typical:
        issue = f'行情不足 {len(frame)}/{typical}'
    elif kind not in sources.FLOW_NAMES:
        issue = '仅有腾讯行情' if kind == sources.QQ_SOURCE else '资金来源待核'
    elif midday and 'trade_date' not in frame and not file.with_suffix('.sha256').is_file():
        issue = '午间档无日期凭据'
    return Batch(sources.FLOW_NAMES.get(kind, '—'), rows, issue, rejected,
                 quotes_ok=not rows.empty and len(frame) >= .95 * typical, label=label)


def afternoon(end, first, end_label, first_label):
    """已核同日同资金口径的午间、收盘快照。比率按午后成交，速度按交易分钟。"""
    first = first.reindex(end.index)
    amount = (end.amount - first.amount).round(2)
    net = (end.net_main - first.net_main).round(2)
    valid = (first.amount.gt(0) & amount.gt(0) & np.isfinite(amount)
             & first.net_main.abs().le(first.amount) & net.abs().le(amount))
    result = pd.DataFrame(index=end.index, columns=['pm_per_minute', 'pm_share', 'pm_price_pct'], dtype=float)
    # 同为新浪资金也可能换过配套行情，混合批无法确认单股报价归属。
    if end_label != first_label or end_label not in ('东财', sources.SINA_SOURCE, sources.EM_SINA_SOURCE):
        return result
    result['pm_per_minute'] = net.where(valid) / 120
    result['pm_share'] = net.where(valid) * 100 / amount.where(valid)
    # 旧午间摘录只有相对昨收涨跌幅。不能直接把两次涨跌幅之差当成午后收益。
    start, finish = (pd.to_numeric(f.pct, errors='coerce') for f in (first, end))
    price_ok = start.gt(-100) & finish.gt(-100) & np.isfinite(start) & np.isfinite(finish)
    result['pm_price_pct'] = 100 * (finish - start).where(price_ok) / (100 + start.where(price_ok))
    return result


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
        text = f'{self.close.source}同源 ' + _coverage(self.split,n)
        return text + ('，' + self.reason if self.reason else '')


def inspect(day, typical, *, publishing=None):
    folder = paths.day_dir(day)
    noon, close = batch(folder, True, typical), batch(folder, False, typical)
    try:
        s = json.loads((folder/'summary.json').read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        s = None
    if close.source:
        raw_count = close.count + close.rejected
        # 换快照重算时，标记要到发布后才撤。只接受正在发布且与落盘逐项一致的新摘要。
        pending = (folder/'rebuild_snapshot.pending').exists() and s != publishing
        if not isinstance(s, dict) or s.get('day') != day or pending:
            close.quotes_ok = False
            close.issue = '摘要日期或重算待核'
        elif s.get('partial_snapshot') or '快照只取到' in (s.get('source') or ''):
            close.quotes_ok = False
            close.issue = '收盘行情不全'
        elif s.get('flow_total', len(close.rows)) != len(close.rows):
            close.quotes_ok = False
            close.issue = '摘要覆盖不符'
        elif close.source != (s.get('flow_source') or '东财'):
            close.issue = close.issue or '摘要来源不符'
        # 旧摘要记的是非空净额数，不能把本次金额核验剔除误判成原档被改写。
        elif s.get('flow_count', raw_count) != raw_count and not (
                close.source == '新浪' and s.get('flow_count') == close.count):
            close.issue = '摘要覆盖不符'
    total = ''
    if close.ok and close.source == '东财' and not close.rejected:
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
            invalid = sources.invalid_splits(close.rows.loc[paired], noon.rows.loc[paired])
            count = len(paired) - len(invalid)
            if invalid:
                reason = f'{len(invalid)} 只{next(iter(invalid.values()))}' if len(set(invalid.values())) == 1 else f'{len(invalid)} 只成交额异常'
                reason += '，剔除 ' + '、'.join(sorted(invalid)[:10]) + (' 等' if len(invalid)>10 else '')
    return Result(day, noon, close, total, count, reason)


def history(day, typical, *, limit=20, publishing=None):
    rows = []
    when = date.fromisoformat(day)
    while len(rows) < limit:
        session = exchange_calendar.is_session(when)
        if session is None:
            break
        if session:
            rows.append(inspect(str(when), typical, publishing=publishing if str(when) == day else None))
        when -= timedelta(days=1)
    return rows


def industry_day(result, industries):
    """复盘用当日截面。净入家数只反映方向分布，不能替代行业净额。"""
    close = result.close
    frame = close.rows
    data = dict(day=result.day, source=close.source, issue=close.issue, sectors={}, unmapped=0, fallback=0)
    if not close.quotes_ok:
        return data
    recorded = frame.get('industry', pd.Series(index=frame.index, dtype=str)).replace(['', '-'], pd.NA)
    sector = recorded.fillna(industries.reindex(frame.index).replace(['', '-'], pd.NA))
    data['unmapped'] = int(sector.isna().sum())
    data['fallback'] = int((recorded.isna() & sector.notna()).sum())
    pct = pd.to_numeric(frame.pct, errors='coerce').replace([np.inf, -np.inf], np.nan)
    net = frame.net_main if not close.issue else pd.Series(index=frame.index, dtype=float)
    for name, members in frame.groupby(sector).groups.items():
        moves = pct.loc[members].dropna()
        flows = net.loc[members].dropna()
        complete = close.source == '东财' and close.ok and len(flows) == len(members)
        data['sectors'][name] = dict(
            n=len(members), priced=len(moves), up=int(moves.gt(0).sum()) if len(moves) else None,
            down=int(moves.lt(0).sum()) if len(moves) else None,
            median=float(moves.median()) if len(moves) else None,
            covered=len(flows), inflow=int(flows.gt(0).sum()) if len(flows) else None,
            outflow=int(flows.lt(0).sum()) if len(flows) else None,
            net_yuan=round(float(flows.sum()), 2) if complete else None)
    return data


def report(day, typical):
    rows = history(day, typical)
    lines = ['', '### 资金覆盖', '']
    if not rows:
        return lines + ['交易日历待核，未统计。', '']
    latest = rows[0]
    total = latest.board_total or ('—（新浪只核个股）' if latest.close.source == '新浪' else '—（未核实）')
    lines += [f'**午间个股**　{latest.noon.detail}。', '',
              f'**收盘个股**　{latest.close.detail}。主板合计 {total}。', '',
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
