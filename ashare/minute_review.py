"""分钟快照的连续变化、采集质量和事后 1–3 个市场交易日的价格表现。"""
from __future__ import annotations

import json
from collections import Counter, defaultdict, deque
from datetime import date, timedelta
from statistics import mean

import pandas as pd

from . import bars, paths, relay
from .daily import _write_csv, _write_text

WINDOW = 20
KINDS = ('封住涨停', '炸板', '回封', '跌破昨低', '短时放量', '尾盘急涨', '尾盘急跌')
COMPARISONS = ('book', 'book', 'reseal', 'low', 'volume', 'late', 'late')
EVENT_FIELDS = ['day', 'code', 'name', 'kind', 'minute', 'quote_at', 'collected_at', 'price', 'basis']


def history(day):
    """核对日和复盘日也占交易日位置，整天缺日线不能把下一天挪上来。"""
    root = paths.DATA / 'minute'
    days = {day, *(p.parent.name for p in root.glob('????-??-??/check.json'))}
    last = max(days)
    days.update(p.parent.name for p in root.glob('????-??-??/plan.json') if p.parent.name <= last)
    first = min(days)
    b = bars.load(paths.DATA / 'bars.csv.gz')
    days.update(bars.dates(b))
    for folder in paths.DAILY.glob('????-??-??'):
        if not first <= folder.name <= last:
            continue
        summary = relay._summary(folder.name) or {}
        if summary or (folder / 'market.csv').is_file() or (folder / 'auction_picks.csv').is_file():
            days.add(folder.name)
        days.update(summary.get('missing_bar_days') or [])
        if summary.get('previous_day'):
            days.add(summary['previous_day'])
    calendar = sorted(d for d in days if d <= last)
    start = calendar[max(0, calendar.index(first) - 1)]
    x = b.loc[b.date.between(start, last), ['date', 'code', 'close', 'low', 'volume', 'adj']].copy()
    for key in ('close', 'low', 'volume', 'adj'):
        x[key] = pd.to_numeric(x[key], errors='coerce').replace(float('inf'), float('nan'))
    x = x[~x.duplicated(['date', 'code'], keep=False) & x.close.gt(0) & x.volume.gt(0)]
    return x, calendar, first


def _sealed(row):
    up = row.get('limit_up')
    if not up or row['price'] > up:
        return None
    if row['price'] < up:
        return False
    if row.get('ask_volume') == 0 and row.get('ask') == 0:
        return True
    if row.get('ask_volume', 0) > 0 and row.get('ask') == up:
        return False
    return None


class Changes:
    """按报价顺序观察；同股同类每天只收首次，盘后价不参与触发。"""

    def __init__(self, history, calendar, day):
        self.day = day
        self.events = []
        self.by_code = defaultdict(Counter)
        self.recent = defaultdict(lambda: deque(maxlen=6))
        self.broken = set()
        self.seen = set()
        self.lows = {}
        previous = relay._previous(day, calendar)
        if previous:
            # 没有交易日凭据时，不把停采好几天以前的低点当成昨低。
            prior = date.fromisoformat(day) - timedelta(days=1)
            while prior.weekday() >= 5:
                prior -= timedelta(days=1)
            if previous == str(prior) or previous == (relay._summary(day) or {}).get('previous_day'):
                self.lows = {r.code: (r.low, r.close) for r in history[history.date == previous].itertuples()
                             if 0 < r.low <= r.close}

    def observe(self, code, hm, row):
        recent = self.recent[code]
        if 'delta_volume' not in row:
            recent.clear()
            self.broken.discard(code)
            if not row['issues']:
                recent.append(row)
            return

        def add(kind, basis):
            if (code, kind) in self.seen:
                return
            self.seen.add((code, kind))
            self.events.append(dict(day=self.day, code=code, name=row.get('name', ''), kind=kind,
                                    minute=hm, quote_at=row['quote_at'], collected_at=row['collected_at'],
                                    price=row['price'], basis=basis))

        counts = self.by_code[code]
        counts['intervals'] += 1
        prev = recent[-1]
        was, now = _sealed(prev), _sealed(row)
        if was is None or now is None or prev['limit_up'] != row['limit_up']:
            self.broken.discard(code)
        else:
            counts['book'] += 1
            if code in self.broken:
                counts['reseal'] += 1
            basis = f"涨停价 {row['limit_up']:.2f}，上档 {prev['price']:.2f}"
            if was and not now:
                self.broken.add(code)
                add('炸板', basis + ('，涨停价有卖单' if row['price'] == row['limit_up'] else ''))
            elif not was and now:
                add('回封' if code in self.broken else '封住涨停', basis + '，卖一为零')
                self.broken.discard(code)

        if code in self.lows and row.get('preclose') and prev.get('preclose') == row['preclose']:
            counts['low'] += 1
            low, close = self.lows[code]
            # 除权日用报价当时的昨收折算前低，不需要当日收盘或日线因子。
            level = round(low * row['preclose'] / close, 8)
            if prev['price'] >= level > row['price']:
                add('跌破昨低', f"上档 {prev['price']:.2f}，折算昨低 {level:.4f}")

        if len(recent) == 6:
            # 六个旧报价夹出五个基准区间，不把本档的量混入基准。
            volume = prev['volume'] - recent[0]['volume']
            if volume > 0:
                counts['volume'] += 1
                seconds = sum(x['seconds'] for x in list(recent)[1:])
                ratio = row['delta_volume'] * seconds / (volume * row['seconds'])
                if ratio >= 3 and row['delta_amount'] >= 5_000_000:
                    add('短时放量', f"成交速度为前 5 档的 {ratio:.2f} 倍，本档成交 {row['delta_amount']/10000:,.0f} 万元")

        if '14:35' <= hm < '14:57' and len(recent) >= 5:
            counts['late'] += 1
            start = recent[-5]['price']
            pct = round((row['price'] / start - 1) * 100, 8)
            if abs(pct) >= 2:
                add('尾盘急涨' if pct > 0 else '尾盘急跌', f'5 档前 {start:.2f}，变化 {pct:+.2f}%')
        recent.append(row)

    def states(self, code):
        return {kind: '已触发' if (code, kind) in self.seen else
                '未触发' if self.by_code[code][key] else '数据不足'
                for kind, key in zip(KINDS, COMPARISONS)}


def _outcomes(checks, history, days):
    positions = {day: i for i, day in enumerate(days)}
    prices = {(r.date, r.code): r for r in history.itertuples() if r.adj > 0}
    records = []
    for day, check in checks.items():
        for event in check.get('events', []):
            row = event.copy()
            code = row['code']
            base = prices.get((day, code))
            for n in (1, 2, 3):
                i = positions[day] + n
                target = days[i] if i < len(days) else None
                end = prices.get((target, code))
                change = None
                if not target:
                    state = '未到期'
                elif checks.get(target, {}).get('stocks', {}).get(code, {}).get('suspended'):
                    state = '停牌'
                elif not base or not end:
                    state = '缺数'
                else:
                    state = '有效'
                    change = round((end.close * end.adj / (row['price'] * base.adj) - 1) * 100, 6)
                row[f'day_{n}'], row[f'status_{n}'], row[f'pct_{n}'] = target, state, change
            records.append(row)
    return records


def _report(today, quality, records):
    current = today.get('events', [])
    counts = Counter(e['kind'] for e in current)
    compare = today.get('comparable', {})
    lines = [f"# {today['day']} 盘中变化", '']
    if today['expected']:
        lines += [f"今日有效报价 {today['valid']:,} / {today['expected']:,}（{today['coverage']:.2%}），"
                  f"整档缺失或损坏 {len(today['missing_slots'])} 次，15:00 有效 {today['end_valid']} / {len(today['stocks'])} 只。", '']
    else:
        lines += ['今天没有可确认的采集名单，覆盖率待核。', '']
    if current:
        lines += [f"今天在 {len({e['code'] for e in current})} 只股票上看到 {len(current)} 项变化。"
                  + '、'.join(f'{k} {counts[k]} 只' for k in KINDS if counts[k]) + '。', '',
                  '| 首次看到 | 股票 | 变化 | 当时报价 | 对照 |', '|---|---|---|---:|---|']
        for e in current[:10]:
            lines.append(f"| {e['minute']} | {e['name']} {e['code']} | {e['kind']} | {e['price']:.2f} | {e['basis']} |")
        if len(current) > 10:
            lines += ['', f'按时间列前 10 项，另有 {len(current) - 10} 项见明细。']
    elif any(compare.get(key) for key in COMPARISONS):
        lines.append('可比区间内未触发变化。各股缺少依据的项目见[分钟核对](分钟核对.md)。')
    else:
        lines.append('今天没有可连续比较的报价，无法判断盘中变化。')
    lines += ['', '今日可比区间（股票 × 时段）：' + '、'.join(
        f'{label} {compare.get(key, 0):,}' for label, key in
        [('相邻报价', 'intervals'), ('封板状态', 'book'), ('昨低', 'low'), ('成交速度', 'volume'), ('尾盘', 'late')]) + '。']
    expected = sum(q.get('expected') or 0 for q in quality)
    valid = sum(q.get('valid') or 0 for q in quality)
    coverage = f'{valid:,} / {expected:,}（{valid/expected:.2%}）' if expected else '待核'
    missed = [q['day'] for q in quality if q['status'] == '未核对']
    empty = sum(q['status'] == '无名单' for q in quality)
    lines += ['', f"## 近 {len(quality)} 个交易日 · {quality[0]['day']} 起", '',
              f"已核对的有效报价 {coverage}；{len(missed)} 天未核对，{empty} 天无名单。"
              f"15:00 报价有效 {sum(q.get('end_valid') or 0 for q in quality):,} 股次，"
              f"收盘价可核 {sum(q.get('compared') or 0 for q in quality):,} 股次，"
              f"有差异 {sum(q.get('different') or 0 for q in quality):,} 股次。"]
    if missed:
        lines.append('未核对：' + '、'.join(missed) + '。')
    if records:
        lines += ['', '| 变化 | 样本 | 第 1 日 | 第 2 日 | 第 3 日 |', '|---|---:|---:|---:|---:|']
        for kind in KINDS:
            group = [r for r in records if r['kind'] == kind]
            if not group:
                continue
            cells = []
            for n in (1, 2, 3):
                values = [r[f'pct_{n}'] for r in group if r[f'pct_{n}'] is not None]
                states = Counter(r[f'status_{n}'] for r in group)
                cell = [f'{mean(values):+.2f}%（{len(values)}）'] if values else []
                cell.extend(f'{k} {states[k]}' for k in ('未到期', '停牌', '缺数') if states[k])
                cells.append('，'.join(cell))
            lines.append(f"| {kind} | {len(group)} | " + ' | '.join(cells) + ' |')
        lines += ['', '每股每天每类取首次。表中是当时报价到随后第 1、2、3 个交易日收盘的复权涨跌幅均值（有效股次），'
                  '停牌、缺数不顺延。报价不能保证成交，未计费用。']
    lines += ['', '只比较连续快照，时刻为首次观察到的分钟。采样间的变化可能遗漏。',
              '[今日核对](分钟核对.md) · [逐股变化及后续表现](../data/minute/events.csv) · '
              '[逐日采集质量](../data/minute/quality.csv)']
    return '\n'.join(lines) + '\n'


def update(root, history, days):
    """逐日覆盖核对档，汇总始终按最新核对日对齐，旧日补算也不会回退。"""
    checks = {}
    for path in sorted(root.glob('????-??-??/check.json')):
        checks[path.parent.name] = json.loads(path.read_text(encoding='utf-8'))
    quality = []
    for day in days:
        c = checks.get(day)
        if not c:
            quality.append(dict(day=day, status='未核对'))
            continue
        q = dict(day=day, status='无名单' if not c['expected'] else '日终回查' if c['plan']['reconstructed'] else '已核对')
        for key in ('expected', 'valid', 'coverage', 'end_valid', 'compared', 'different', 'volume_compared',
                    'volume_different', 'amount_compared', 'amount_different'):
            q[key] = c[key]
        q.update(missing_slots=len(c['missing_slots']), events=len(c.get('events', [])),
                 **{k: c.get('comparable', {}).get(k, 0) for k in ('intervals', 'book', 'low', 'volume', 'late')})
        q['issues'] = '、'.join(f'{k} {v}' for k, v in c['issues'].items())
        quality.append(q)
    records = _outcomes(checks, history, days)
    fields = EVENT_FIELDS + [f'{k}_{n}' for n in (1, 2, 3) for k in ('day', 'status', 'pct')]
    _write_csv(pd.DataFrame(records, columns=fields), root / 'events.csv')
    _write_csv(pd.DataFrame(quality), root / 'quality.csv')
    window = quality[-WINDOW:]
    recent = [r for r in records if r['day'] >= window[0]['day']]
    _write_text(_report(checks[days[-1]], window, recent), paths.REPORTS / '盘中变化.md')
