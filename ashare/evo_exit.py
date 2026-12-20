"""进化中心的离线退出实验。只使用开盘前封存的明日候选、当分钟卖一和正式收盘档。"""
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
from math import isfinite
from statistics import fmean

from . import board, evo_trials, exchange_calendar, paths


_BJ = timezone(timedelta(hours=8))
_EXITS = ('一次', '分批', '移动止盈', '趋势转弱', '资金转弱')
_DELAYS = (0, 5, 15)
_AFTER = (1, 3, 5, 10)
_COST = (evo_trials._FEE / 2 + evo_trials._SLIP) / 100
_BAD = (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError)


def _candidates(day, target):
    rec = json.loads((paths.DATA / 'recs' / f'{day.day}.json').read_bytes())
    made = datetime.strptime(rec['made'], '%Y-%m-%d %H:%M')
    codes = {r['code'] for r in rec['items']}
    if (rec['forward'] is not True or rec['day'] != day.day or rec['target'] != target
            or not datetime.fromisoformat(day.day + 'T15:00') <= made < datetime.fromisoformat(target + 'T09:15')
            or len(codes) != len(rec['items']) or rec['count']['top'] != len(codes)
            or not codes <= day.pools['picks'] or rec['count']['all'] != len(day.pools['picks'])
            or any(not board.tradable_name(r['name']) or round(r['close'], 2) != round(day.quotes[r['code']]['close'], 2)
                   for r in rec['items'])):
        raise ValueError('候选批次、时点或行情不符')
    return sorted(codes)


def _asks(day, codes):
    """保留卖一可见手数。跨池取最早收到的一档，不拼接深度。"""
    book = {}
    for delay in _DELAYS:
        hm = f'09:{30 + delay:02d}'
        for pool in ('slots', 'radar'):
            file = paths.DATA / 'minute' / day.day / pool / (hm.replace(':', '') + '.json')
            try:
                slot = json.loads(file.read_bytes())
                if (slot['day'] != day.day or slot['minute'] != hm or slot['source'] != '腾讯'
                        or not isinstance(slot['rows'], dict)):
                    continue
            except _BAD:
                continue
            for code in codes:
                try:
                    q = day.quotes[code]
                    row = slot['rows'][code]
                    stamp = datetime.strptime(row['quote_at'], '%Y%m%d%H%M%S').replace(tzinfo=_BJ)
                    at = datetime.fromisoformat(row['collected_at'])
                    ask, size = float(row['ask']), float(row['ask_volume'])
                    if (row['issues'] != [] or at.tzinfo is None or at < stamp
                            or stamp.strftime('%Y-%m-%d %H:%M') != day.day + ' ' + hm
                            or at.astimezone(_BJ).replace(second=0, microsecond=0) != stamp.replace(second=0)
                            or float(row['preclose']) != q['pre'] or float(row['limit_up']) != q['up']
                            or not isfinite(size) or size < 0):
                        continue
                    if ask == q['up'] or (ask == size == 0 and row.get('price') == q['up']):
                        size = 0
                    elif not q['down'] <= ask < q['up'] or size < 1:
                        continue
                    key = code, delay
                    if key not in book or at < book[key][0]:
                        book[key] = at, ask, min(int(size), 2)
                except _BAD:
                    continue
    return book


@dataclass
class _Result:
    net: float
    giveback: float
    end: int
    blocked: int
    after: dict


def _simulate(path, buys, method, sell_cap=2):
    """每股次预留涨停价两手含成本。收盘触发最早次日开盘卖，未成交部分保留。"""
    first = path[0]
    lots = len(buys)
    budget = first['up'] * 2 * (1 + _COST)
    cash = -sum(buys) * (1 + _COST)
    high = sum(buys) / lots
    peak = blocked = pending = 0
    for i, q in enumerate(path):
        if not q or not q['down'] <= q['open'] <= q['up'] or not q['down'] <= q['close'] <= q['up']:
            return None
        if i and abs(q['pre'] - path[i-1]['close']) > .005:
            return None  # 持仓跨除权或断档，整手数量和权益无法核实。
        if pending:
            sold = min(pending, sell_cap) if q['open'] > q['down'] else 0
            blocked += int(sold < pending)
            cash += sold * q['open'] * (1 - _COST)
            lots -= sold
            pending -= sold
            if not lots:
                after = {}
                for n, bar in enumerate(path[i+1:i+11], 1):
                    if (not bar or abs(bar['pre'] - path[i+n-1]['close']) > .005
                            or not bar['down'] <= bar['close'] <= bar['up']):
                        break
                    if n in _AFTER:
                        after[n] = bar['close'] / q['open'] - 1
                net = cash / budget
                return _Result(net, max(0., peak-net) if peak > 0 else 0., i, blocked, after)
        # 已卖部分留现金。开盘清仓后当日的高点和收盘不参与回吐。
        peak = max(peak, (cash + lots*q['close']*(1-_COST)) / budget)
        high = max(high, q['close'])
        if pending == lots:
            continue
        if i >= 2 or method == '一次':
            pending = lots
        elif method == '分批':
            pending = lots if i else 1
        elif method == '移动止盈' and q['close'] <= high * .97:
            pending = lots
        elif method == '趋势转弱' and i and q['close'] < q['pre'] < path[i-1]['pre']:
            pending = lots
        elif method == '资金转弱':
            if q['flow_pct'] is None:
                return None
            if q['flow_pct'] < 0:
                pending = lots


def _report(out, groups, delays, positions, cases):
    scores = out['scores']
    scores['卖法同批'] = f'{len(groups)} 股次，按股次等权，均以 09:30 卖一入场，至少观察到 T+3'
    if not groups:
        out['gaps'].append('五种卖法尚无同批完整结果，未结算、资金待核或未满 T+3 的股次不计入。')
    for method in _EXITS:
        rows = [g[method] for g in groups]
        scores['卖出 · ' + method] = (f'平均净收益 {fmean(r.net for r in rows):+.2%}，'
            f'平均回吐 {fmean(r.giveback for r in rows)*100:.2f} 个百分点，'
            f'浮盈转亏 {sum(r.giveback > 0 and r.net < 0 for r in rows)} 次，'
            f'平均持有 {fmean(r.end for r in rows):.1f} 天' if rows else '待核')
    for n in _AFTER:
        paired = [g for g in groups if all(n in r.after for r in g.values())]
        scores[f'卖后 {n} 日'] = (f'同批 {len(paired)} 股次，' + '、'.join(
            f'{m} {fmean(g[m].after[n] for g in paired):+.2%}' for m in _EXITS) if paired else '待核')
        if len(paired) < len(groups) or not paired:
            out['gaps'].append(f'卖后 {n} 个交易日未到期或行情不连续，可比 {len(paired)}/{len(groups)} 股次。')
    for label, data, names in [('入场延迟对照', delays, ('即时', '5 分钟', '15 分钟')),
                               ('仓位对照', positions, ('两手', '一手留现', '分批建仓', '卖出限一手'))]:
        scores[label] = (f'同批 {len(data)} 股次，T+1 起一次卖出，' + '、'.join(
            f'{name} 均值 {fmean(r.net for r in group):+.2%} / 最差 {min(r.net for r in group):+.2%}'
            for name, group in zip(names, zip(*data))) if data else '待核，暂无同批完整结果')
    out['findings'].append(dict(area=6, title='同批比较卖法和浮盈回吐', priority=2, source='data/daily',
        detail=scores['卖法同批'] + '。一次为 T+1 开盘，分批为 T+1、T+2 各一手。移动从入场价与收盘高点回落 3%，'
               '趋势为连续两天收跌，资金为当日主力净流出。收盘触发次日开盘卖，最晚 T+3 发起，开盘跌停顺延。'
               '回吐按含已卖现金的最高正收盘净收益到结算计算。卖后为最后一笔卖价至后续收盘的平均涨跌。'))
    out['findings'].append(dict(area=7, title='同预算比较分批建仓与部分成交', priority=2, source='data/minute',
        detail=scores['仓位对照'] + '。每股次以涨停价两手含费用作分母，余款留现。分批在 09:30、09:45 各买一手。'
               '按卖一手数限量，卖出压力情景每天最多一手。费用往返 0.30%，滑点单边 0.10%，按实际模拟成交额扣减。'))
    if cases:
        for kind, pick in [('失败', min), ('成功', max)]:
            net, source, title, detail = pick(cases)
            if (kind == '失败' and net < 0) or (kind == '成功' and net > 0):
                out['cases'].append(dict(kind=kind, title=title, detail=detail, source=source))


def study(day: str) -> dict:
    until = evo_trials._date(day)
    gaps = ['真实 AI 退出待核，明日候选和逐股研究意见缺同批事前退出指令与执行凭证。',
            '盘口仅为当分钟可见卖一，开盘卖出深度、排队、实际成交及最低佣金待核。仅为历史模拟，样本可能重叠。']
    scores = {'真实 AI 退出': '待核'}
    out = dict(scores=scores, findings=[], cases=[], gaps=gaps)
    files = sorted(p.stem for p in (paths.DATA / 'recs').glob('????-??-??.json') if p.stem < day)
    if not files or until.year not in exchange_calendar.HOLIDAYS:
        gaps.append('缺历史候选封存或交易日历未覆盖截止日。')
        return out
    sessions = list(exchange_calendar.confirmed_sessions(evo_trials._date(files[0]), until))
    days = [evo_trials._load(paths.DAILY / str(d), None) for d in sessions]
    missing = [d.day for d in days if not d.quotes]
    if missing:
        gaps.append('收盘行情缺档或待核，未跨日补用其他报价。' + '、'.join(missing))
    groups, delays, positions, cases = [], [], [], []
    counts = Counter()
    for i, signal in enumerate(days[:-1]):
        if signal.day not in files:
            continue
        entry = days[i+1]
        try:
            codes = _candidates(signal, entry.day)
        except _BAD:
            gaps.append(f'{signal.day} 候选封存、生成时间或原四榜待核，已排除。')
            continue
        counts['total'] += len(codes)
        book = _asks(entry, codes)
        for code in codes:
            path = [d.quotes.get(code) for d in days[i+1:]]
            trades = []
            for delay in _DELAYS:
                quote = book.get((code, delay))
                if quote is None:
                    counts[delay, 'missing'] += 1
                    continue
                _, ask, size = quote
                counts[delay, size] += 1
                if size:
                    trades.append(_simulate(path, [ask]*size, '一次'))
            if len(trades) == 3 and all(trades):
                delays.append(trades)
            now = book.get((code, 0))
            if not now or now[2] < 2:
                continue
            price = now[1]
            results = {m: _simulate(path, [price]*2, m) for m in _EXITS}
            later = book.get((code, 15))
            if later:
                staged = [price, later[1]] if later[2] else [price]
                sample = (results['一次'], _simulate(path, [price], '一次'), _simulate(path, staged, '一次'),
                          _simulate(path, [price]*2, '一次', sell_cap=1))
                if all(sample):
                    positions.append(sample)
            if len(path) < 4 or not all(path[:4]) or not all(results.values()):
                counts['unsettled'] += 1
                continue
            groups.append(results)
            for method, r in results.items():
                counts['blocked'] += r.blocked
                cases.append((r.net, f'data/recs/{signal.day}.json', f'{signal.day} 候选 {code} · {method}',
                              f'{entry.day} 即时卖一 {price:.2f} 元，{days[i+1+r.end].day} 开盘完成退出，'
                              f'模拟净收益 {r.net:+.2%}，回吐 {r.giveback*100:.2f} 个百分点，'
                              f'同股一次卖出 {results["一次"].net:+.2%}。'))
    scores['候选盘口'] = f'封存 {counts["total"]} 股次，' + '，'.join(
        f'09:{30+n} 两手可见 {counts[n,2]} / 部分一手 {counts[n,1]} / 涨停 {counts[n,0]} / 待核 {counts[n,"missing"]}'
        for n in _DELAYS)
    if any(counts[n, 'missing'] for n in _DELAYS):
        gaps.append('部分候选缺同分钟有效报价或昨收核对不通过，不用开盘价代替。')
    if counts['unsettled']:
        gaps.append(f'即时两手中 {counts["unsettled"]} 股次未满 T+3、资金或行情不全、跨除权或尚未卖完，排除出卖法对照。')
    scores['卖出受限'] = f'同批五种卖法合计开盘跌停顺延 {counts["blocked"]} 单次' if groups else '待核'
    _report(out, groups, delays, positions, cases)
    return out
